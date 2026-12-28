import ast
import io
import operator
import os
import re
import zipfile
from typing import Any, Dict, List, Optional, Tuple

import pymupdf
from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt
from PIL import Image

from pdf_parser import _ofd_to_pdf_bytes, _pdf_lock

APP_DIR = os.path.dirname(os.path.abspath(__file__))
TEMPLATE_PATH = os.path.join(APP_DIR, "templates_doc", "travel_template.docx")

# Safe A4 content box (A4: 21x29.7cm, margins L=1.91 R=1.91 T=2.54 B=1.75 -> 17.18 x 25.41 cm)
MAX_SINGLE_WIDTH_CM = 16.6
MAX_SINGLE_HEIGHT_CM = 22.6  # Leaves plenty of room for title line so 1 item NEVER spills to 2nd page
MAX_PAY_ROW_WIDTH_CM = 16.4
MAX_PAY_IMG_HEIGHT_CM = 10.2  # Allows 2 rows of up to 3 screenshots on 1 page without overflow


_SAFE_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
}


def eval_subsidy_expr(expr: str) -> Optional[float]:
    """Safely evaluate simple arithmetic subsidy formulas like '180*3+100*1' or '180×3+80'."""
    s = (expr or "").strip()
    if not s:
        return None
    s = s.replace("×", "*").replace("＊", "*").replace("x", "*").replace("X", "*").replace("÷", "/")
    s = s.replace("（", "(").replace("）", ")").replace("＋", "+").replace("－", "-").replace("元", "").strip()
    if not re.fullmatch(r"[0-9.+\-*/()\s]+", s):
        return None

    def _eval(node):
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return float(node.value)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            v = _eval(node.operand)
            return v if isinstance(node.op, ast.UAdd) else -v
        if isinstance(node, ast.BinOp) and type(node.op) in _SAFE_OPS:
            left = _eval(node.left)
            right = _eval(node.right)
            if isinstance(node.op, ast.Div) and abs(right) < 1e-9:
                raise ZeroDivisionError()
            return _SAFE_OPS[type(node.op)](left, right)
        raise ValueError("Unsupported expression")

    try:
        tree = ast.parse(s, mode="eval")
        val = _eval(tree.body)
        return round(float(val), 2) if val >= 0 else None
    except Exception:
        return None


def fmt_money(val: float) -> str:
    val = round(float(val), 2)
    if abs(val - round(val)) < 1e-6:
        return str(int(round(val)))
    return f"{val:.2f}".rstrip("0").rstrip(".")


def sanitize_filename_part(s: str) -> str:
    return re.sub(r'[\\/:*?"<>|]+', "", (s or "").strip())


def _set_paragraph_text_preserve_style(paragraph, new_text: str):
    """Replace paragraph text while preserving the first run's font/rPr XML."""
    p = paragraph._p
    rPr_copy = None
    for r in paragraph.runs:
        if r._r.rPr is not None:
            import copy
            rPr_copy = copy.deepcopy(r._r.rPr)
            break
    # Remove all existing runs
    for child in list(p):
        if child.tag.endswith("}r"):
            p.remove(child)
    new_run = paragraph.add_run(new_text)
    if rPr_copy is not None:
        new_run._r.insert(0, rPr_copy)


def _set_cell_lines(cell, lines: List[str]):
    """Replace paragraphs in a table cell while preserving existing paragraph & run formatting."""
    import copy

    existing = cell.paragraphs
    template_p = existing[0] if existing else None
    template_rPr = None
    template_pPr = None
    if template_p is not None:
        if template_p._p.pPr is not None:
            template_pPr = copy.deepcopy(template_p._p.pPr)
        for r in template_p.runs:
            if r._r.rPr is not None:
                template_rPr = copy.deepcopy(r._r.rPr)
                break

    for i, text in enumerate(lines):
        if i < len(existing):
            _set_paragraph_text_preserve_style(existing[i], text)
        else:
            p = cell.add_paragraph()
            if template_pPr is not None:
                p._p.insert(0, copy.deepcopy(template_pPr))
            run = p.add_run(text)
            if template_rPr is not None:
                run._r.insert(0, copy.deepcopy(template_rPr))

    # Remove extra paragraphs if template had more than lines
    for extra_p in existing[len(lines) :]:
        extra_p._p.getparent().remove(extra_p._p)


def _file_to_pil_pages(filepath: str, dpi: int = 200) -> List[Image.Image]:
    ext = os.path.splitext(filepath)[1].lower()
    images: List[Image.Image] = []
    if ext == ".pdf":
        with _pdf_lock:
            with pymupdf.open(filepath) as doc:
                png_list = [page.get_pixmap(dpi=dpi).tobytes("png") for page in doc]
        for b in png_list:
            images.append(Image.open(io.BytesIO(b)).convert("RGB"))
    elif ext == ".ofd":
        pdf_bytes = _ofd_to_pdf_bytes(filepath)
        with _pdf_lock:
            with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
                png_list = [page.get_pixmap(dpi=dpi).tobytes("png") for page in doc]
        for b in png_list:
            images.append(Image.open(io.BytesIO(b)).convert("RGB"))
    else:
        img = Image.open(filepath)
        # Apply EXIF orientation if present
        try:
            from PIL import ImageOps
            img = ImageOps.exif_transpose(img)
        except Exception:
            pass
        images.append(img.convert("RGB"))
    return images


def _fit_size_cm(img_w: int, img_h: int, max_w: float, max_h: float) -> Tuple[float, float]:
    if img_w <= 0 or img_h <= 0:
        return max_w, max_h
    ratio = img_w / img_h
    w = max_w
    h = w / ratio
    if h > max_h:
        h = max_h
        w = h * ratio
    return w, h


def _pil_to_png_stream(img: Image.Image) -> io.BytesIO:
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    buf.seek(0)
    return buf


def _set_table_no_borders(table):
    tblPr = table._tbl.tblPr
    borders = OxmlElement("w:tblBorders")
    for side in ("top", "left", "bottom", "right", "insideH", "insideV"):
        el = OxmlElement(f"w:{side}")
        el.set(qn("w:val"), "none")
        borders.append(el)
    tblPr.append(borders)


def _add_section_heading(doc: Document, text: str):
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.LEFT
    p.paragraph_format.space_before = Pt(0)
    p.paragraph_format.space_after = Pt(6)
    run = p.add_run(text)
    run.bold = True
    run.font.size = Pt(12)
    run.font.name = "宋体"
    rPr = run._r.get_or_add_rPr()
    rFonts = rPr.find(qn("w:rFonts"))
    if rFonts is None:
        rFonts = OxmlElement("w:rFonts")
        rPr.insert(0, rFonts)
    rFonts.set(qn("w:eastAsia"), "宋体")
    return p


def _add_single_page_image(doc: Document, title: str, img: Image.Image, rotate_if_landscape: bool = False):
    """Strictly put ONE heading + ONE fitted image on its own dedicated page."""
    doc.add_page_break()
    _add_section_heading(doc, title)
    if rotate_if_landscape and img.width > img.height:
        img = img.rotate(90, expand=True)
    w_cm, h_cm = _fit_size_cm(img.width, img.height, MAX_SINGLE_WIDTH_CM, MAX_SINGLE_HEIGHT_CM)
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.space_before = Pt(2)
    p.paragraph_format.space_after = Pt(0)
    p.add_run().add_picture(_pil_to_png_stream(img), width=Cm(w_cm))


def _add_payment_pages(doc: Document, title: str, payment_paths: List[str]):
    """Put payment screenshots for an item on dedicated page(s), 2-3 side by side per row."""
    all_imgs: List[Image.Image] = []
    for pp in payment_paths:
        if os.path.isfile(pp):
            all_imgs.extend(_file_to_pil_pages(pp, dpi=180))
    if not all_imgs:
        return

    # Max 6 screenshots per page (2 rows x 3 cols)
    per_page = 6
    for page_start in range(0, len(all_imgs), per_page):
        chunk = all_imgs[page_start : page_start + per_page]
        doc.add_page_break()
        suffix = "" if page_start == 0 else f"（续{page_start // per_page + 1}）"
        _add_section_heading(doc, f"{title}{suffix}")

        cols = 1 if len(chunk) == 1 else (2 if len(chunk) in (2, 4) else 3)
        rows = (len(chunk) + cols - 1) // cols
        cell_max_w = (MAX_PAY_ROW_WIDTH_CM - 0.6 * (cols - 1)) / cols
        cell_max_h = MAX_SINGLE_HEIGHT_CM if rows == 1 else MAX_PAY_IMG_HEIGHT_CM

        tbl = doc.add_table(rows=rows, cols=cols)
        tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
        _set_table_no_borders(tbl)

        for idx, img in enumerate(chunk):
            r = idx // cols
            c = idx % cols
            cell = tbl.cell(r, c)
            p = cell.paragraphs[0]
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            p.paragraph_format.space_before = Pt(2)
            p.paragraph_format.space_after = Pt(4)
            w_cm, _ = _fit_size_cm(img.width, img.height, cell_max_w, cell_max_h)
            p.add_run().add_picture(_pil_to_png_stream(img), width=Cm(w_cm))


def _build_amount_expr(amounts: List[float]) -> Tuple[str, float]:
    clean = [round(float(a), 2) for a in amounts if a is not None and float(a) > 0]
    if not clean:
        return "0元", 0.0
    total = round(sum(clean), 2)
    if len(clean) == 1:
        return f"{fmt_money(total)}元", total
    parts = "+".join(fmt_money(a) for a in clean)
    return f"{parts}={fmt_money(total)}元", total


def _format_time_range(start_date: str, end_date: str, days: int) -> str:
    def to_dot(s: str) -> str:
        s = (s or "").strip()
        m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", s)
        if m:
            return f"{m.group(1)}.{int(m.group(2))}.{int(m.group(3))}"
        return s

    s1 = to_dot(start_date)
    s2 = to_dot(end_date)
    if s1 and s2:
        if s1[:5] == s2[:5]:  # Same year: 2026.12.1—12.4
            s2_short = s2[5:]
            return f"{s1}—{s2_short}共{days}天"
        return f"{s1}—{s2}共{days}天"
    if s1:
        return f"{s1}共{days}天"
    return f"共{days}天"


def generate_reimbursement_package(payload: Dict[str, Any]) -> Dict[str, Any]:
    folder_path = os.path.normpath(payload["folder_path"])
    if not os.path.isdir(folder_path):
        raise FileNotFoundError(f"目标文件夹不存在: {folder_path}")

    form = payload["form"]
    items = payload.get("items", [])  # Ordered list of invoice items with bound proofs & payments
    unassigned_payments = payload.get("unassigned_payments", [])
    options = payload.get("options", {})

    name = (form.get("name") or "").strip()
    student_id = (form.get("student_id") or "").strip()
    teacher = (form.get("teacher") or "").strip()
    project_short = (form.get("project_short") or "").strip()
    project_card = (form.get("project_card") or "").strip()
    project_full = (form.get("project_full") or "").strip()

    start_date = (form.get("start_date") or "").strip()
    end_date = (form.get("end_date") or "").strip()
    days = int(form.get("days") or 1)
    subsidy_rate = float(form.get("subsidy_rate") if form.get("subsidy_rate") is not None else 180)
    location = (form.get("location") or "").strip()
    location_short = (form.get("location_short") or "").strip() or location.split("/")[0].strip()
    reason = (form.get("reason") or "").strip()
    account_note = (form.get("account_note") or "").strip() or f"转账到{name}个人账户"
    ride_reward = (form.get("ride_reward") or "0").strip()
    taxi_fee = (form.get("taxi_fee") or "").strip()
    external_subsidy = (form.get("external_subsidy") or "0").strip()
    other_fee = (form.get("other_fee") or "").strip()
    second_labor_total = (form.get("second_labor_total") or "").strip()
    remark = (form.get("remark") or "").strip()

    # Compute amounts
    transport_items = [it for it in items if it.get("category") == "transport"]
    hotel_items = [it for it in items if it.get("category") == "hotel"]

    transport_expr, transport_total = _build_amount_expr([it.get("amount") for it in transport_items])
    hotel_expr, hotel_total = _build_amount_expr([it.get("amount") for it in hotel_items])

    raw_subsidy_formula = (form.get("subsidy_formula") or "").strip()
    custom_subsidy = eval_subsidy_expr(raw_subsidy_formula) if raw_subsidy_formula else None
    if custom_subsidy is not None:
        subsidy_total = custom_subsidy
        clean_formula = raw_subsidy_formula.replace("×", "*").replace("＊", "*").replace("元", "").strip()
        if any(op in clean_formula for op in ("+", "-", "*", "/")):
            subsidy_expr = f"{clean_formula}={fmt_money(subsidy_total)}元"
        else:
            subsidy_expr = f"{fmt_money(subsidy_total)}元"
    else:
        subsidy_total = round(subsidy_rate * days, 2)
        subsidy_expr = f"{fmt_money(subsidy_rate)}*{days} ={fmt_money(subsidy_total)}元"

    grand_total = round(transport_total + hotel_total + subsidy_total, 2)
    grand_total_str = fmt_money(grand_total)

    # 1. Load fixed template & fill table
    doc = Document(TEMPLATE_PATH)
    tbl = doc.tables[0]

    # R1C2: 事由项目
    proj_lines = [line for line in (project_short, project_card, project_full) if line]
    if not proj_lines:
        proj_lines = [""]
    _set_cell_lines(tbl.cell(1, 2), proj_lines)

    # R1C3: 经办人 + 指导教师
    _set_cell_lines(
        tbl.cell(1, 3),
        [
            f"经办人:{name}(学号{student_id})",
            f"工作指导教师/博士：{teacher}",
        ],
    )

    # R2C1: 财务报销主体
    time_str = _format_time_range(start_date, end_date, days)
    _set_cell_lines(
        tbl.cell(2, 1),
        [
            f"时间：{time_str} 地点/供应商:  {location}",
            f"事由：{reason}",
            "报销金额：",
            f"交通：{transport_expr}",
            f"住宿：{hotel_expr}",
            f"交通补餐补：{subsidy_expr}",
            f"合计报销：【{grand_total_str}元】",
        ],
    )

    # R3C1: 到账说明
    _set_cell_lines(tbl.cell(3, 1), [f"到账说明：{account_note}"])

    # R4-R7: 第二笔劳务费
    _set_cell_lines(tbl.cell(4, 1), [f"乘车奖励：【{ride_reward}元】"])
    _set_cell_lines(tbl.cell(4, 4), ["第二笔劳务合计", f"【{second_labor_total}】元"])
    _set_cell_lines(tbl.cell(5, 1), [f"差旅出租车费：{taxi_fee}"])
    _set_cell_lines(tbl.cell(6, 1), [f"外校人员差旅交通补餐补：{external_subsidy}"])
    _set_cell_lines(tbl.cell(7, 1), [f"其他：{other_fee}"])

    # R8C1: 备注
    _set_cell_lines(tbl.cell(8, 1), [remark])

    # 2. Append strictly paginated evidence pages
    # Order: transport groups first, then hotel groups.
    # Items sharing any payment screenshot or proof (e.g. connecting train tickets or same-hotel invoices)
    # are grouped together so each group follows the exact order:
    #   (1) Order screenshots -> Payment records (front)
    #   (2) Invoices (strictly 1 page per invoice)
    #   (3) Proofs (strictly 1 page per proof, at the end)
    ordered_items = transport_items + hotel_items
    page_counter = 1  # Page 1 is the table

    def _is_order_shot(p: Dict[str, Any]) -> bool:
        if "is_order" in p:
            return bool(p["is_order"])
        txt = p.get("ocr_text") or ""
        is_bill = any(k in txt for k in ("账单详情", "全部账单", "商户全称", "收款方全称", "付款方式", "当前状态"))
        return (not is_bill) and any(
            k in txt for k in ("订单详情", "本人车票", "酒店订单", "已评价", "再次预订", "预订确认号", "经停站", "发车时间", "已出票")
        )

    def _group_items(cat_items: List[Dict[str, Any]]) -> List[List[Dict[str, Any]]]:
        n = len(cat_items)
        if n == 0:
            return []
        parent = list(range(n))

        def find(x: int) -> int:
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def union(a: int, b: int):
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[max(ra, rb)] = min(ra, rb)

        seen_asset: Dict[str, int] = {}
        for i, it in enumerate(cat_items):
            for p in it.get("payments", []):
                pp = p.get("path", "")
                if pp:
                    if pp in seen_asset:
                        union(seen_asset[pp], i)
                    else:
                        seen_asset[pp] = i
            for prf in it.get("proofs", []):
                prp = prf.get("path", "")
                if prp:
                    if prp in seen_asset:
                        union(seen_asset[prp], i)
                    else:
                        seen_asset[prp] = i

        buckets: Dict[int, List[Dict[str, Any]]] = {}
        for i, it in enumerate(cat_items):
            buckets.setdefault(find(i), []).append(it)
        return [buckets[k] for k in sorted(buckets.keys())]

    all_groups = _group_items(transport_items) + _group_items(hotel_items)

    for grp in all_groups:
        cat_label = "交通" if grp[0].get("category") == "transport" else "住宿"
        grp_titles = [(it.get("title") or it.get("filename") or "").strip() for it in grp]
        grp_label = " + ".join(t for t in grp_titles if t) or cat_label

        # Collect unique payments in this group, sorted: order screenshots first, payment bills second
        seen_p = set()
        grp_payments: List[Dict[str, Any]] = []
        for it in grp:
            for p in it.get("payments", []):
                pp = p.get("path", "")
                if pp and pp not in seen_p and os.path.isfile(pp):
                    seen_p.add(pp)
                    grp_payments.append(p)
        grp_payments.sort(key=lambda p: (0 if _is_order_shot(p) else 1))

        # Collect unique proofs in this group
        seen_prf = set()
        grp_proofs: List[Dict[str, Any]] = []
        for it in grp:
            for prf in it.get("proofs", []):
                prp = prf.get("path", "")
                if prp and prp not in seen_prf and os.path.isfile(prp):
                    seen_prf.add(prp)
                    grp_proofs.append(prf)

        # (1) Orders & Payment records FIRST
        if grp_payments:
            has_order = any(_is_order_shot(p) for p in grp_payments)
            has_bill = any(not _is_order_shot(p) for p in grp_payments)
            if has_order and has_bill:
                pay_prefix = "订单与支付记录"
            elif has_order:
                pay_prefix = "订单记录"
            else:
                pay_prefix = "支付记录"
            pay_paths = [p["path"] for p in grp_payments]
            _add_payment_pages(doc, f"【{pay_prefix}】{grp_label}", pay_paths)
            page_counter += (len(pay_paths) + 5) // 6

        # (2) Invoices SECOND — strictly 1 invoice page per Word page
        rotate_inv = bool(options.get("rotate_invoice_landscape", True))
        for idx, it in enumerate(grp, start=1):
            title = (it.get("title") or it.get("filename") or f"项目{idx}").strip()
            amt_str = f"（¥{fmt_money(it['amount'])}）" if it.get("amount") not in (None, "") else ""
            inv_path = it.get("path", "")
            if inv_path and os.path.isfile(inv_path):
                inv_imgs = _file_to_pil_pages(inv_path, dpi=220)
                for p_i, img in enumerate(inv_imgs):
                    p_suffix = "" if len(inv_imgs) == 1 else f" - 第{p_i + 1}页"
                    _add_single_page_image(
                        doc,
                        f"【{cat_label}发票】{title}{amt_str}{p_suffix}",
                        img,
                        rotate_if_landscape=rotate_inv,
                    )
                    page_counter += 1

        # (3) Proofs LAST — strictly 1 proof page per Word page
        for prf in grp_proofs:
            prf_path = prf.get("path", "")
            prf_title = (prf.get("title") or prf.get("filename") or "证明").strip()
            prf_imgs = _file_to_pil_pages(prf_path, dpi=220)
            for p_i, img in enumerate(prf_imgs):
                p_suffix = "" if len(prf_imgs) == 1 else f" - 第{p_i + 1}页"
                _add_single_page_image(doc, f"【证明】{grp_label} - {prf_title}{p_suffix}", img)
                page_counter += 1

    # Any unassigned payment screenshots (if user chose to include them)
    unassigned_sorted = sorted(
        [p for p in unassigned_payments if p.get("path") and os.path.isfile(p.get("path", ""))],
        key=lambda p: (0 if _is_order_shot(p) else 1),
    )
    unassigned_paths = [p["path"] for p in unassigned_sorted]
    if unassigned_paths:
        _add_payment_pages(doc, "【其他订单与支付记录】", unassigned_paths)
        page_counter += (len(unassigned_paths) + 5) // 6

    # 3. Standard naming: 姓名-学号-YYYYMMDD-地点-老师-总金额
    date_compact = re.sub(r"\D", "", start_date)[:8] or "日期未填"
    base_name = "-".join(
        sanitize_filename_part(x)
        for x in (name, student_id, date_compact, location_short, teacher, grand_total_str)
        if sanitize_filename_part(x)
    )
    if not base_name:
        base_name = "差旅报销单"

    docx_filename = f"{base_name}.docx"
    docx_path = os.path.join(folder_path, docx_filename)
    doc.save(docx_path)

    # 3b. Optional auto-organize loose files into 发票/ and 支付记录/ subfolders
    organized_count = 0
    path_map: Dict[str, str] = {}
    if options.get("organize_subfolders", True):
        import shutil
        inv_dir = os.path.join(folder_path, "发票")
        pay_dir = os.path.join(folder_path, "支付记录")

        def _move_if_loose(src_path: str, target_dir: str) -> int:
            if not src_path or not os.path.isfile(src_path):
                return 0
            if os.path.normcase(os.path.dirname(src_path)) != os.path.normcase(folder_path):
                return 0
            os.makedirs(target_dir, exist_ok=True)
            dst = os.path.join(target_dir, os.path.basename(src_path))
            if os.path.normcase(dst) == os.path.normcase(src_path):
                return 0
            if not os.path.exists(dst):
                shutil.move(src_path, dst)
                path_map[src_path] = dst
                return 1
            return 0

        for it in ordered_items:
            organized_count += _move_if_loose(it.get("path", ""), inv_dir)
            for prf in it.get("proofs", []):
                organized_count += _move_if_loose(prf.get("path", ""), inv_dir)
            for p in it.get("payments", []):
                organized_count += _move_if_loose(p.get("path", ""), pay_dir)
        for prf in payload.get("all_proofs", []):
            organized_count += _move_if_loose(prf.get("path", ""), inv_dir)
        for p in payload.get("all_payments", []):
            organized_count += _move_if_loose(p.get("path", ""), pay_dir)

    # 4. Optional folder rename
    final_folder = folder_path
    renamed = False
    rename_note = ""
    if options.get("rename_folder", True):
        parent_dir = os.path.dirname(folder_path)
        target_folder = os.path.join(parent_dir, base_name)
        if os.path.normcase(target_folder) != os.path.normcase(folder_path):
            if os.path.exists(target_folder):
                rename_note = f"同级目录已存在同名文件夹 {base_name}，保留原文件夹名。"
            else:
                try:
                    os.rename(folder_path, target_folder)
                    final_folder = target_folder
                    docx_path = os.path.join(final_folder, docx_filename)
                    renamed = True
                    # Update any moved paths to reflect renamed parent folder
                    for k, v in list(path_map.items()):
                        if v.startswith(folder_path):
                            path_map[k] = final_folder + v[len(folder_path):]
                except OSError as e:
                    rename_note = f"文件夹重命名失败（可能正被资源管理器或 Word 占用）：{e}"

    # 5. Optional zip archive
    zip_path = ""
    if options.get("create_zip", False):
        parent_dir = os.path.dirname(final_folder)
        zip_path = os.path.join(parent_dir, f"{base_name}.zip")
        folder_root_name = os.path.basename(final_folder)
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for root, _, files in os.walk(final_folder):
                for fn in files:
                    abs_f = os.path.join(root, fn)
                    rel_f = os.path.relpath(abs_f, final_folder)
                    zf.write(abs_f, os.path.join(folder_root_name, rel_f))

    return {
        "base_name": base_name,
        "docx_path": docx_path,
        "old_folder": folder_path,
        "final_folder": final_folder,
        "path_map": path_map,
        "renamed": renamed,
        "rename_note": rename_note,
        "zip_path": zip_path,
        "totals": {
            "transport": transport_total,
            "hotel": hotel_total,
            "subsidy": subsidy_total,
            "grand_total": grand_total,
        },
        "estimated_pages": page_counter,
    }
