import base64
import io
import itertools
import os
import re
import threading
import xml.etree.ElementTree as ET
import zipfile
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pymupdf  # PyMuPDF
from PIL import Image, ImageOps

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}
PDF_EXTS = {".pdf"}
OFD_EXTS = {".ofd"}
SUPPORTED_EXTS = IMAGE_EXTS | PDF_EXTS | OFD_EXTS

PROOF_KEYWORDS = ("证明", "说明", "情况", "收款", "代付", "一致")
PROOF_TEXT_KEYWORDS = ("特此证明", "情况说明", "收款证明", "开票证明", "一致性说明", "委托收款", "代收款", "兹证明")
PAYMENT_TEXT_KEYWORDS = (
    "账单详情", "支付成功", "交易成功", "支付时间", "商户全称", "收款方全称",
    "付款方式", "当前状态", "收单机构", "全部账单", "本人车票", "已评价", "再次预订", "交易详情",
)
INVOICE_TEXT_KEYWORDS = ("电子发票", "发票号码", "价税合计", "国家税务总局", "铁路电子客票", "电子客票号", "购买方", "销售方")
TRAIN_KEYWORDS = ("铁路电子客票", "中国铁路", "12306", "二等座", "一等座", "商务座", "硬卧", "软卧")
FLIGHT_KEYWORDS = ("航空运输电子客票", "行程单", "民航发展基金", "燃油附加费", "航班号", "机票", "承运人")
HOTEL_KEYWORDS = ("住宿", "酒店", "宾馆", "旅馆", "民宿", "旅店", "客房")

PAY_TRANSPORT_KEYWORDS = ("中国铁路", "中铁网络", "12306", "铁路", "火车", "航空", "机票", "航旅", "国航", "东航", "南航", "海航")
PAY_HOTEL_KEYWORDS = ("酒店", "宾馆", "民宿", "旅馆", "如家", "全季", "华住", "汉庭", "亚朵", "维也纳", "美团", "携程", "飞猪", "同程", "去哪儿", "大床房", "标间", "开发票", "再次预订")
THIRD_PARTY_PLATFORMS = ("美团", "携程", "飞猪", "同程", "去哪儿", "华住", "和美", "首旅如家", "艺龙", "途牛", "智行")

_ocr_engine = None
_ocr_lock = threading.Lock()
_pdf_lock = threading.Lock()
_ofd_pdf_cache: Dict[Tuple[str, float], bytes] = {}


def _extract_ofd_text(filepath: str) -> Tuple[str, int]:
    """Fast XML text extraction from an OFD archive (ZIP + XML)."""
    texts: List[str] = []
    page_count = 0
    try:
        with zipfile.ZipFile(filepath, "r") as z:
            xml_names = sorted(z.namelist())
            for name in xml_names:
                low = name.lower()
                if low.endswith("content.xml") and "page" in low:
                    page_count += 1
                if low.endswith(".xml") and ("content.xml" in low or "customtag" in low):
                    try:
                        root = ET.fromstring(z.read(name))
                        for el in root.iter():
                            if el.tag.endswith("TextCode") and el.text and el.text.strip():
                                texts.append(el.text.strip())
                    except Exception:
                        pass
    except Exception:
        return "", 1
    # Merge split station suffix lines like ["西安北", "站"] -> ["西安北站"]
    merged: List[str] = []
    for t in texts:
        if t == "站" and merged and not merged[-1].endswith("站") and len(merged[-1]) <= 8:
            merged[-1] = merged[-1] + "站"
        else:
            merged.append(t)
    return "\n".join(merged), max(1, page_count)


def _ofd_to_pdf_bytes(filepath: str) -> bytes:
    """Convert an OFD file to PDF bytes using easyofd (cached by path+mtime)."""
    mtime = os.path.getmtime(filepath) if os.path.isfile(filepath) else 0.0
    key = (filepath, mtime)
    if key in _ofd_pdf_cache:
        return _ofd_pdf_cache[key]

    from easyofd.ofd import OFD

    def _convert(raw_bytes: bytes) -> bytes:
        b64 = base64.b64encode(raw_bytes).decode("utf-8")
        ofd = OFD()
        try:
            ofd.read(b64, save_xml=False)
            return ofd.to_pdf()
        finally:
            try:
                ofd.del_data()
            except Exception:
                pass

    with open(filepath, "rb") as f:
        raw = f.read()

    with _pdf_lock:
        if key in _ofd_pdf_cache:
            return _ofd_pdf_cache[key]
        try:
            pdf_bytes = _convert(raw)
        except Exception:
            # Strip digital signature XML if easyofd fails on SignedValue
            buf = io.BytesIO()
            with zipfile.ZipFile(io.BytesIO(raw), "r") as zin, zipfile.ZipFile(buf, "w") as zout:
                for item in zin.infolist():
                    if "sign" in item.filename.lower():
                        continue
                    data = zin.read(item.filename)
                    if item.filename.lower().endswith("ofd.xml"):
                        txt = data.decode("utf-8", errors="ignore")
                        txt = re.sub(r"<[^>]*Signatures[^>]*>.*?</[^>]*Signatures>", "", txt, flags=re.S)
                        data = txt.encode("utf-8")
                    zout.writestr(item, data)
            pdf_bytes = _convert(buf.getvalue())
        if len(_ofd_pdf_cache) > 64:
            _ofd_pdf_cache.clear()
        _ofd_pdf_cache[key] = pdf_bytes
        return pdf_bytes


def _get_ocr_engine():
    global _ocr_engine
    if _ocr_engine is None:
        with _ocr_lock:
            if _ocr_engine is None:
                from rapidocr_onnxruntime import RapidOCR
                _ocr_engine = RapidOCR()
    return _ocr_engine


def _ocr_image_file(filepath: str) -> List[str]:
    """Run local RapidOCR on an image or PDF first page, resizing large images for speed."""
    try:
        ext = os.path.splitext(filepath)[1].lower()
        if ext == ".pdf":
            with _pdf_lock:
                with pymupdf.open(filepath) as doc:
                    if len(doc) == 0:
                        return []
                    txt = doc[0].get_text("text").strip()
                    if len(txt) >= 15:
                        return [ln.strip() for ln in txt.splitlines() if ln.strip()]
                    pix = doc[0].get_pixmap(dpi=130)
                    png_bytes = pix.tobytes("png")
            img = Image.open(io.BytesIO(png_bytes)).convert("RGB")
        else:
            img = Image.open(filepath)
            try:
                img = ImageOps.exif_transpose(img)
            except Exception:
                pass
            img = img.convert("RGB")

        # Resize large mobile screenshots to max 1000px for 2-3x faster OCR with same accuracy
        max_side = 1000
        if max(img.width, img.height) > max_side:
            scale = max_side / max(img.width, img.height)
            img = img.resize((int(img.width * scale), int(img.height * scale)), Image.LANCZOS)

        arr = np.array(img)
        ocr = _get_ocr_engine()
        with _ocr_lock:
            res, _ = ocr(arr)
        return [item[1].strip() for item in (res or []) if item and item[1].strip()]
    except Exception:
        return []


def _fmt_num(val: Optional[float]) -> Optional[float]:
    if val is None:
        return None
    return round(float(val), 2)


def _extract_amounts(text: str) -> List[float]:
    matches = re.findall(r"[￥¥]\s*(\d+(?:\.\d{1,2})?)", text)
    vals = []
    for m in matches:
        try:
            vals.append(float(m))
        except ValueError:
            pass
    return vals


def _extract_dates(text: str) -> List[str]:
    dates = []
    for y, m, d in re.findall(r"(20\d{2})年(\d{1,2})月(\d{1,2})日", text):
        dates.append(f"{y}-{int(m):02d}-{int(d):02d}")
    for y, m, d in re.findall(r"(20\d{2})-(\d{1,2})-(\d{1,2})", text):
        ds = f"{y}-{int(m):02d}-{int(d):02d}"
        if ds not in dates:
            dates.append(ds)
    return dates


def _parse_train_ticket(text: str, filename: str) -> Dict[str, Any]:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    stations = [ln for ln in lines if ln.endswith("站") and 2 <= len(ln) <= 10]
    route = ""
    if len(stations) >= 2:
        s1 = stations[0].rstrip("站")
        s2 = stations[1].rstrip("站")
        route = f"{s1}-{s2}"

    train_no = ""
    for ln in lines:
        if re.fullmatch(r"[GDCTZKYLS]\d{1,5}", ln):
            train_no = ln
            break

    travel_date = ""
    for ln in lines:
        if "开票日期" in ln:
            continue
        m = re.search(r"(20\d{2})年(\d{1,2})月(\d{1,2})日", ln)
        if m:
            travel_date = f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
            break
    if not travel_date:
        ds = _extract_dates(text)
        if ds:
            travel_date = ds[-1]

    amounts = _extract_amounts(text)
    amount = _fmt_num(amounts[-1]) if amounts else None

    title = route or os.path.splitext(filename)[0]
    if train_no and route:
        title = f"{route} ({train_no})"

    return {
        "category": "transport",
        "title": title,
        "route": route,
        "train_no": train_no,
        "date": travel_date,
        "amount": amount,
        "seller": "中国铁路",
    }


def _parse_flight_ticket(text: str, filename: str) -> Dict[str, Any]:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]

    # 1. Extract amounts: aviation e-tickets use "CNY 620.00" (and occasionally ¥ / ￥ / RMB)
    amounts = _extract_amounts(text)
    for m in re.findall(r"(?:CNY|RMB)\s*(\d+(?:\.\d{1,2})?)", text, flags=re.IGNORECASE):
        try:
            amounts.append(float(m))
        except ValueError:
            pass
    amount = _fmt_num(max(amounts)) if amounts else None

    # 2. Extract actual flight date (adjacent to HH:MM departure time), not 填开日期 (issue date)
    travel_date = ""
    for i, ln in enumerate(lines):
        m_d = re.search(r"(20\d{2})年(\d{1,2})月(\d{1,2})日", ln)
        if not m_d:
            m_d = re.search(r"(20\d{2})-(\d{1,2})-(\d{1,2})", ln)
        if m_d:
            # Check if next line (or same line) has HH:MM departure time
            next_ln = lines[i + 1] if i + 1 < len(lines) else ""
            if re.search(r"\b\d{2}:\d{2}\b", ln) or re.fullmatch(r"\d{2}:\d{2}", next_ln):
                travel_date = f"{m_d.group(1)}-{int(m_d.group(2)):02d}-{int(m_d.group(3)):02d}"
                break
    if not travel_date:
        # In Chinese aviation e-tickets, 填开日期 appears before flight date; prefer the last date
        ds = _extract_dates(text)
        if ds:
            travel_date = ds[-1]

    # 3. Extract flight number (e.g. JD5510, MU2377, CZ3207, 9C8888, 3U8888)
    flight_no = ""
    for ln in lines:
        if re.fullmatch(r"(?:[A-Z]{2}|[A-Z]\d|\d[A-Z])\d{3,4}", ln):
            flight_no = ln
            break
    if not flight_no:
        m_fn = re.search(r"(?<![A-Za-z0-9])((?:MU|CA|CZ|HU|JD|ZH|MF|SC|3U|9C|HO|FM|KN|GS|PN|EU|GJ|TV|QW|DR|DZ|AQ|GY|RY|UQ|Y8)\d{3,4})(?![0-9])", text)
        if m_fn:
            flight_no = m_fn.group(1)

    # 4. Extract airline seller
    seller = "航空客票"
    for ln in lines:
        if "航空" in ln and ("公司" in ln or "有限" in ln) and len(ln) <= 40:
            seller = ln
            break

    # 5. Clean title
    stem = os.path.splitext(filename)[0]
    title = stem
    if (stem.startswith("dzfp_") or re.fullmatch(r"\d{8,}", stem)) and flight_no:
        title = f"机票 ({flight_no})"

    return {
        "category": "transport",
        "title": title,
        "route": "",
        "train_no": flight_no,
        "date": travel_date,
        "amount": amount,
        "seller": seller,
    }


def _has_breakfast(text: str) -> bool:
    """Detect whether hotel invoice or order screenshot mentions included breakfast, excluding '不含早'/'无早'."""
    if not text:
        return False
    cleaned = re.sub(r"(?:不含早|不含早餐|无早餐|无早|不带早|没有早餐)", "", text)
    return bool(re.search(r"(?:含[一二两单双\d]*早|赠[一二两单双\d]*早|免费早餐|双早|单早|早餐)", cleaned))


def _parse_hotel_invoice(text: str, filename: str) -> Dict[str, Any]:
    amount = None
    m_total = re.search(r"[圆元整角分]\s*[￥¥]\s*(\d+(?:\.\d{1,2})?)", text)
    if m_total:
        try:
            amount = _fmt_num(float(m_total.group(1)))
        except ValueError:
            pass
    if amount is None:
        amounts = _extract_amounts(text)
        if amounts:
            amount = _fmt_num(max(amounts))

    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    seller = ""
    for ln in lines:
        if "西安电子科技大学" in ln or "购买方" in ln or "国家税务总局" in ln:
            continue
        if any(k in ln for k in ("酒店", "宾馆", "旅馆", "民宿", "有限公司", "有限责任公司")):
            if len(ln) <= 35 and "地址" not in ln and "银行" not in ln and "：" not in ln and ":" not in ln:
                seller = ln
                break

    ds = _extract_dates(text)
    inv_date = ds[0] if ds else ""

    stem = os.path.splitext(filename)[0]
    if stem.startswith("dzfp_") or re.fullmatch(r"\d{10,}", stem):
        title = seller or stem
    else:
        title = stem

    return {
        "category": "hotel",
        "title": title,
        "route": "",
        "train_no": "",
        "date": inv_date,
        "amount": amount,
        "seller": seller,
        "has_breakfast": _has_breakfast(text),
    }


def parse_invoice_file(filepath: str) -> Dict[str, Any]:
    filename = os.path.basename(filepath)
    ext = os.path.splitext(filename)[1].lower()
    stem = os.path.splitext(filename)[0]

    page_count = 1
    text = ""
    if ext == ".pdf":
        try:
            with _pdf_lock:
                with pymupdf.open(filepath) as doc:
                    page_count = len(doc)
                    text = "\n".join(page.get_text("text") for page in doc).strip()
        except Exception:
            text = ""
    elif ext == ".ofd":
        text, page_count = _extract_ofd_text(filepath)

    if any(kw in stem for kw in PROOF_KEYWORDS):
        return {
            "filename": filename,
            "path": filepath,
            "ext": ext,
            "page_count": page_count,
            "category": "proof",
            "title": stem,
            "date": "",
            "amount": None,
            "seller": "",
            "needs_proof": False,
        }

    if any(kw in text for kw in FLIGHT_KEYWORDS) or any(kw in stem for kw in ("机票", "航班", "航空")):
        info = _parse_flight_ticket(text, filename)
        info.update({"filename": filename, "path": filepath, "ext": ext, "page_count": page_count, "needs_proof": False})
        return info

    if any(kw in text for kw in TRAIN_KEYWORDS):
        info = _parse_train_ticket(text, filename)
        info.update({"filename": filename, "path": filepath, "ext": ext, "page_count": page_count, "needs_proof": False})
        return info

    if any(kw in text for kw in HOTEL_KEYWORDS) or any(kw in stem for kw in HOTEL_KEYWORDS) or "电子发票" in text or "发票" in stem:
        info = _parse_hotel_invoice(text, filename)
        info.update({"filename": filename, "path": filepath, "ext": ext, "page_count": page_count, "needs_proof": False})
        return info

    if ext == ".pdf" and len(text) < 10:
        return {
            "filename": filename,
            "path": filepath,
            "ext": ext,
            "page_count": page_count,
            "category": "proof",
            "title": stem,
            "date": "",
            "amount": None,
            "seller": "",
            "needs_proof": False,
        }

    return {
        "filename": filename,
        "path": filepath,
        "ext": ext,
        "page_count": page_count,
        "category": "hotel",
        "title": stem,
        "date": "",
        "amount": None,
        "seller": "",
        "needs_proof": False,
    }


TRAIN_NO_RE = re.compile(r"(?<![A-Za-z0-9])[GDCKTZ]\d{1,4}(?![0-9])")
TRANSPORT_HINTS = ("二等座", "一等座", "商务座", "硬卧", "软卧", "硬座", "无座", "车次", "检票", "乘车", "车票", "火车票", "改签", "退票", "航班", "登机", "客票", "滴滴", "出租车", "网约车", "经停站", "历时", "发车", "出票", "乘机", "机票", "航旅纵横")


def _guess_pay_category(full_text: str) -> str:
    t_score = sum(2 for kw in PAY_TRANSPORT_KEYWORDS if kw in full_text)
    t_score += sum(1 for kw in TRANSPORT_HINTS if kw in full_text)
    t_score += 3 * len(set(TRAIN_NO_RE.findall(full_text)))
    st_text = re.sub(r"[\u4e00-\u9fa5]*站店", "", full_text)
    t_score += len(re.findall(r"[\u4e00-\u9fa5]{1,6}(?:南|北|东|西)?站", st_text))
    h_score = sum(1 for kw in PAY_HOTEL_KEYWORDS if kw in full_text)
    h_score += 2 * sum(1 for kw in ("酒店", "宾馆", "间夜", "入住", "离店", "大床房", "双床房", "标准间", "住宿") if kw in full_text)
    if t_score == 0 and h_score == 0:
        return ""
    return "transport" if t_score >= h_score else "hotel"


def _travel_dates_from_lines(lines: List[str], default_year: str) -> List[str]:
    """Extract the primary departure date from a 12306/flight order screenshot, skipping payment/ad dates."""
    skip_next = False
    for ln in lines:
        if skip_next:
            skip_next = False
            continue
        if any(k in ln for k in ("支付时间", "下单时间", "交易时间", "创建时间", "付款时间", "活动", "有效期", "优惠", "促销")):
            skip_next = not re.search(r"\d", ln)
            continue
        m_full = re.search(r"(20\d{2})[年.\-/](\d{1,2})[月.\-/](\d{1,2})", ln)
        if m_full:
            return [f"{m_full.group(1)}-{int(m_full.group(2)):02d}-{int(m_full.group(3)):02d}"]
        if default_year:
            m_md = re.search(r"(?<!\d)(\d{1,2})月(\d{1,2})日\s*[（(]?周", ln)
            if m_md:
                return [f"{default_year}-{int(m_md.group(1)):02d}-{int(m_md.group(2)):02d}"]
    return []


def _parse_payment_from_lines(filepath: str, pay_id: str, lines: List[str]) -> Dict[str, Any]:
    """Parse already-OCR'd lines of a payment screenshot into structured metadata."""
    filename = os.path.basename(filepath)
    ext = os.path.splitext(filename)[1].lower()
    full_text = "\n".join(lines)

    category = _guess_pay_category(full_text)

    # Extract negative payment amounts first (WeChat/Alipay bill details: -634.00, -309.00)
    neg_amounts = []
    for ln in lines:
        m = re.fullmatch(r"[-−–]\s*[￥¥]?\s*(\d+(?:\.\d{1,2})?)", ln.strip())
        if m:
            try:
                neg_amounts.append(round(float(m.group(1)), 2))
            except ValueError:
                pass

    # Extract ¥ amounts (order list screenshots like ￥508, ￥762)
    yen_amounts = _extract_amounts(full_text)

    amounts = neg_amounts if neg_amounts else yen_amounts
    is_ticket_order = (
        "本人车票" in full_text or "乘车日期" in full_text or "车票当日" in full_text
        or "发车时间" in full_text or "经停站" in full_text or "已出票" in full_text
    )
    if not neg_amounts and is_ticket_order and yen_amounts:
        primary_amount = yen_amounts[0]
    else:
        primary_amount = amounts[0] if len(amounts) == 1 else (round(sum(amounts), 2) if amounts else None)

    # Extract merchant (after 商户全称 or known platform/hotel header)
    merchant = ""
    for i, ln in enumerate(lines):
        if "商户全称" in ln and i + 1 < len(lines):
            merchant = lines[i + 1]
            break
    if not merchant:
        for kw in ("中国铁路", "中铁网络", "美团", "携程", "飞猪", "同程", "华住", "首旅如家"):
            if kw in full_text:
                merchant = kw
                break
    if not merchant:
        for ln in lines:
            if any(k in ln for k in ("酒店", "宾馆", "旅馆", "航空")):
                merchant = ln[:26]
                break

    # Extract product description (after 商品)
    product = ""
    for i, ln in enumerate(lines):
        if ln == "商品" and i + 1 < len(lines):
            product = lines[i + 1]
            break
    if not product:
        for ln in lines:
            if any(k in ln for k in ("酒店", "宾馆", "12306", "机票")):
                product = ln[:30]
                break

    dates = _extract_dates(full_text)
    pay_date = dates[0] if dates else ""
    travel_dates: List[str] = []
    if category == "transport" and not neg_amounts:
        year = pay_date[:4] if pay_date else ""
        if not year:
            m_y = re.search(r"(20\d{2})", full_text)
            year = m_y.group(1) if m_y else ""
        travel_dates = _travel_dates_from_lines(lines, year)

    # Distinguish order screenshot (12306/hotel/flight order) vs payment bill detail (-xxx.xx / 账单详情 / 商户全称)
    is_bill = bool(neg_amounts) or any(
        k in full_text for k in ("账单详情", "全部账单", "商户全称", "收款方全称", "付款方式", "收单机构", "当前状态")
    )
    is_order = (not is_bill) and (
        is_ticket_order
        or any(k in full_text for k in ("订单详情", "酒店订单", "已评价", "再次预订", "预订确认号", "开发票", "入住", "离店", "已出票"))
    )

    return {
        "id": pay_id,
        "filename": filename,
        "path": filepath,
        "ext": ext,
        "is_order": is_order,
        "has_breakfast": _has_breakfast(full_text),
        "ocr_category": category,
        "ocr_amount": primary_amount,
        "ocr_amounts": amounts,
        "ocr_merchant": merchant,
        "ocr_product": product,
        "ocr_date": pay_date,
        "ocr_travel_dates": travel_dates,
        "ocr_text": full_text[:500],
    }


def parse_payment_file(filepath: str, pay_id: str) -> Dict[str, Any]:
    """OCR a payment screenshot to extract amount(s), merchant, product, date, and category."""
    lines = _ocr_image_file(filepath)
    return _parse_payment_from_lines(filepath, pay_id, lines)


def _classify_mixed_file(filepath: str) -> Tuple[str, Optional[List[str]]]:
    """
    Auto-classify a file dropped in a flat folder into ('invoice' | 'proof' | 'payment').
    Returns (role, cached_ocr_lines_or_None) to avoid running OCR twice.
    """
    filename = os.path.basename(filepath)
    stem, ext = os.path.splitext(filename)
    ext = ext.lower()

    # 1. Explicit filename hints first
    if any(kw in stem for kw in PROOF_KEYWORDS):
        return "proof", None
    if any(kw in stem for kw in ("支付", "付款", "账单", "交易")):
        return "payment", None

    # 2. PDF / OFD files: fast text inspection first
    if ext == ".ofd":
        text, _ = _extract_ofd_text(filepath)
        if any(kw in text for kw in TRAIN_KEYWORDS + FLIGHT_KEYWORDS + INVOICE_TEXT_KEYWORDS):
            return "invoice", None
        if any(kw in text for kw in PAYMENT_TEXT_KEYWORDS):
            return "payment", [ln.strip() for ln in text.splitlines() if ln.strip()]
        return "invoice", None

    if ext == ".pdf":
        text = ""
        try:
            with _pdf_lock:
                with pymupdf.open(filepath) as doc:
                    text = "\n".join(page.get_text("text") for page in doc).strip()
        except Exception:
            text = ""

        if any(kw in text for kw in TRAIN_KEYWORDS + FLIGHT_KEYWORDS + INVOICE_TEXT_KEYWORDS):
            return "invoice", None
        if any(kw in text for kw in PAYMENT_TEXT_KEYWORDS):
            return "payment", [ln.strip() for ln in text.splitlines() if ln.strip()]
        if any(kw in stem for kw in ("发票", "车票", "客票", "机票")):
            return "invoice", None

        # Scanned PDF (<10 chars text): OCR page 1 to distinguish proof vs payment vs scanned invoice
        lines = _ocr_image_file(filepath)
        ocr_txt = "\n".join(lines)
        if any(kw in ocr_txt for kw in PAYMENT_TEXT_KEYWORDS):
            return "payment", lines
        if any(kw in ocr_txt for kw in INVOICE_TEXT_KEYWORDS):
            return "invoice", lines
        return "proof", lines

    # 3. Image files (.jpg/.png/...): OCR once and classify
    if any(kw in stem for kw in ("发票", "客票")):
        return "invoice", None
    lines = _ocr_image_file(filepath)
    ocr_txt = "\n".join(lines)
    if any(kw in ocr_txt for kw in PAYMENT_TEXT_KEYWORDS):
        return "payment", lines
    if any(kw in ocr_txt for kw in PROOF_TEXT_KEYWORDS):
        return "proof", lines
    if any(kw in ocr_txt for kw in INVOICE_TEXT_KEYWORDS):
        return "invoice", lines
    # Default for mobile screenshots -> payment
    return "payment", lines


def _clean_match_str(s: str) -> str:
    noise = (
        "扫描件", "发票", "证明", "酒店", "电子", "普通", "管理", "有限", "公司",
        "集团", "股份", "责任", "精选", "国际", "高铁站店", "站店", "美团", "App",
        "_", "-", " ", "（", "）", "(", ")", "@", "市", "省",
    )
    out = s or ""
    for n in noise:
        out = out.replace(n, "")
    return out.strip()


def _keyword_score(a: str, b: str) -> int:
    ca = _clean_match_str(a)
    cb = _clean_match_str(b)
    if len(ca) < 2 or len(cb) < 2:
        return 0
    score = 0
    seen = set()
    for k in range(len(ca) - 1):
        bi = ca[k : k + 2]
        if bi not in seen and bi in cb:
            seen.add(bi)
            score += 1
    return score


def _auto_match_proofs(invoices: List[Dict[str, Any]], proofs: List[Dict[str, Any]]) -> None:
    hotel_invs = [inv for inv in invoices if inv["category"] == "hotel"]
    if not hotel_invs or not proofs:
        return

    distinct_sellers = {inv.get("seller", "").strip() for inv in hotel_invs if inv.get("seller", "").strip()}

    for proof in proofs:
        p_stem = os.path.splitext(proof["filename"])[0]
        matched_invs: List[Dict[str, Any]] = []

        # 1. Try filename keyword match
        best_score = 0
        for inv in hotel_invs:
            hay = f"{inv.get('title', '')} {inv.get('seller', '')} {inv.get('filename', '')}"
            sc = _keyword_score(p_stem, hay)
            if sc > best_score:
                best_score = sc
                matched_invs = [inv]
            elif sc > 0 and sc == best_score:
                matched_invs.append(inv)

        # 2. If only 1 proof and all hotel invoices are from the same hotel (or only 1 hotel invoice), bind to all of them
        if not matched_invs and len(proofs) == 1 and (len(hotel_invs) == 1 or len(distinct_sellers) <= 1):
            matched_invs = list(hotel_invs)

        # 3. Fallback: OCR the proof PDF/image to match hotel seller name inside the proof text
        if not matched_invs:
            proof_text = " ".join(_ocr_image_file(proof["path"]))
            if proof_text:
                best_score = 0
                for inv in hotel_invs:
                    hay = f"{inv.get('title', '')} {inv.get('seller', '')}"
                    sc = _keyword_score(proof_text, hay)
                    if sc > best_score:
                        best_score = sc
                        matched_invs = [inv]
                    elif sc > 0 and sc == best_score:
                        matched_invs.append(inv)

        for inv in matched_invs:
            if proof["id"] not in inv.setdefault("proof_ids", []):
                inv["proof_ids"].append(proof["id"])


def _auto_match_payments(invoices: List[Dict[str, Any]], payments: List[Dict[str, Any]]) -> None:
    """Automatically bind payment screenshots to invoices using OCR amount, subset-sum, and merchant."""
    used_pays = set()

    def _cat_compatible(inv: Dict[str, Any], pay: Dict[str, Any]) -> bool:
        pc = pay.get("ocr_category") or ""
        return not pc or pc == inv.get("category")

    def _pay_haystack(pay: Dict[str, Any]) -> str:
        return f"{pay.get('ocr_merchant', '')} {pay.get('ocr_product', '')} {pay.get('ocr_text', '')}"

    def _inv_haystack(inv: Dict[str, Any]) -> str:
        return f"{inv.get('title', '')} {inv.get('seller', '')} {inv.get('filename', '')}"

    # Pass 1: Exact 1-to-1 amount match
    for pay in payments:
        p_amt = pay.get("ocr_amount")
        if p_amt is None or len(pay.get("ocr_amounts") or []) > 1:
            continue
        candidates = []
        for inv in invoices:
            i_amt = inv.get("amount")
            if i_amt is None:
                continue
            if abs(i_amt - p_amt) <= 0.05 and _cat_compatible(inv, pay):
                # Prefer invoices without payments yet, and higher keyword overlap
                no_pay_bonus = 100 if not inv["payment_ids"] else 0
                kw_bonus = _keyword_score(_pay_haystack(pay), _inv_haystack(inv)) * 10
                exact_cat_bonus = 20 if pay.get("ocr_category") == inv.get("category") else 0
                candidates.append((no_pay_bonus + kw_bonus + exact_cat_bonus, inv))
        if candidates:
            candidates.sort(key=lambda x: x[0], reverse=True)
            best_inv = candidates[0][1]
            if pay["id"] not in best_inv["payment_ids"]:
                best_inv["payment_ids"].append(pay["id"])
            used_pays.add(pay["id"])

    # Pass 2: 1 payment covering 2~3 invoices (e.g., 12306 connecting train tickets 255.5 + 430 = 685.5)
    for pay in payments:
        if pay["id"] in used_pays:
            continue
        p_amt = pay.get("ocr_amount")
        if p_amt is None:
            continue
        matched_combo = None
        for prefer_unbound in (True, False):
            pool = [
                inv for inv in invoices
                if inv.get("amount") is not None
                and _cat_compatible(inv, pay)
                and (not prefer_unbound or not inv["payment_ids"])
            ]
            for r in (2, 3):
                for combo in itertools.combinations(pool, r):
                    if len({c["category"] for c in combo}) != 1:
                        continue
                    s = round(sum(c["amount"] for c in combo), 2)
                    if abs(s - p_amt) <= 0.05:
                        matched_combo = combo
                        break
                if matched_combo:
                    break
            if matched_combo:
                break
        if matched_combo:
            for inv in matched_combo:
                if pay["id"] not in inv["payment_ids"]:
                    inv["payment_ids"].append(pay["id"])
            used_pays.add(pay["id"])

    # Pass 3: Multiple unbound payments summing to 1 invoice (e.g., 3 hotel nights 762+508+508 = 1778)
    for inv in invoices:
        if inv["payment_ids"] or inv.get("amount") is None:
            continue
        i_amt = inv["amount"]
        pool = [
            p for p in payments
            if p["id"] not in used_pays
            and p.get("ocr_amount") is not None
            and len(p.get("ocr_amounts") or []) == 1
            and _cat_compatible(inv, p)
        ]
        found_combo = None
        for r in range(2, min(len(pool), 6) + 1):
            for combo in itertools.combinations(pool, r):
                s = round(sum(p["ocr_amount"] for p in combo), 2)
                if abs(s - i_amt) <= 0.05:
                    found_combo = combo
                    break
            if found_combo:
                break
        if found_combo:
            for p in found_combo:
                inv["payment_ids"].append(p["id"])
                used_pays.add(p["id"])

    # Pass 4: Remaining unbound payments (e.g., Meituan order list screenshots or partial-discount payments)
    for pay in payments:
        if pay["id"] in used_pays:
            continue
        p_cat = pay.get("ocr_category") or ""
        # Unrelated screenshots (e.g. chat logs) with no category and no amount stay unbound
        if not p_cat and pay.get("ocr_amount") is None:
            continue
        same_cat_invs = [inv for inv in invoices if not p_cat or inv["category"] == p_cat]
        if not same_cat_invs:
            continue

        # Only 1 hotel invoice: attach hotel screenshots directly (transport may be a different train/flight)
        if p_cat == "hotel" and len(same_cat_invs) == 1:
            same_cat_invs[0]["payment_ids"].append(pay["id"])
            used_pays.add(pay["id"])
            continue

        # Otherwise match by train_no / individual ocr_amount / keyword overlap
        best_inv = None
        best_sc = 0
        p_text = _pay_haystack(pay)
        p_amts = pay.get("ocr_amounts") or []
        for inv in same_cat_invs:
            sc = _keyword_score(p_text, _inv_haystack(inv))
            tno = (inv.get("train_no") or "").strip()
            if tno and tno in p_text:
                sc += 50
            i_amt = inv.get("amount")
            if i_amt is not None and any(abs(a - i_amt) <= 0.05 for a in p_amts):
                sc += 30
            if sc > best_sc:
                best_sc = sc
                best_inv = inv
        if best_inv and best_sc >= 1:
            if pay["id"] not in best_inv["payment_ids"]:
                best_inv["payment_ids"].append(pay["id"])
            used_pays.add(pay["id"])

    # Pass 5: Auto-flag `needs_proof` for hotel invoices when payment merchant != invoice seller
    pay_map = {p["id"]: p for p in payments}
    for inv in invoices:
        if inv.get("category") != "hotel":
            continue
        seller = inv.get("seller") or ""
        for pid in inv.get("payment_ids", []):
            pay = pay_map.get(pid)
            if not pay:
                continue
            merchant = pay.get("ocr_merchant") or ""
            if not merchant:
                continue
            if any(tp in merchant for tp in THIRD_PARTY_PLATFORMS):
                inv["needs_proof"] = True
                break
            if seller and _keyword_score(merchant, seller) < 2:
                inv["needs_proof"] = True
                break


def _infer_trip_metadata(folder_path: str, invoices: List[Dict[str, Any]], payments: List[Dict[str, Any]] = None) -> Dict[str, Any]:
    folder_name = os.path.basename(os.path.normpath(folder_path))
    # Priority 1: official transport ticket PDF travel dates (never hotel issue dates)
    dates = sorted({inv["date"] for inv in invoices if inv.get("category") == "transport" and inv.get("date")})
    # Priority 2: only if no transport ticket PDFs exist, use departure dates from transport order screenshots
    if not dates:
        shot_dates = set()
        for p in payments or []:
            if p.get("ocr_category") == "transport":
                shot_dates.update(p.get("ocr_travel_dates") or [])
        dates = sorted(shot_dates)
    start_date = dates[0] if dates else ""
    end_date = dates[-1] if dates else ""
    days = 1
    if start_date and end_date:
        try:
            from datetime import datetime
            d1 = datetime.strptime(start_date, "%Y-%m-%d")
            d2 = datetime.strptime(end_date, "%Y-%m-%d")
            days = max(1, (d2 - d1).days + 1)
        except Exception:
            days = 1

    location = ""
    teacher = ""
    parts = folder_name.split("-")
    if len(parts) >= 5 and re.fullmatch(r"\d{8}", parts[2]):
        location = parts[3]
        teacher = parts[4]
        if not start_date:
            s = parts[2]
            start_date = f"{s[:4]}-{s[4:6]}-{s[6:8]}"

    return {
        "folder_name": folder_name,
        "start_date": start_date,
        "end_date": end_date,
        "days": days,
        "location": location,
        "teacher": teacher,
    }


def scan_folder(folder_path: str) -> Dict[str, Any]:
    folder_path = os.path.normpath(folder_path)
    if not os.path.isdir(folder_path):
        raise FileNotFoundError(f"文件夹不存在: {folder_path}")

    inv_dir = os.path.join(folder_path, "发票")
    pay_dir = os.path.join(folder_path, "支付记录")

    raw_invoice_items: List[Dict[str, Any]] = []
    payments: List[Dict[str, Any]] = []
    p_idx = 1

    # 1. Scan existing 发票/ subfolder if present
    if os.path.isdir(inv_dir):
        for fn in sorted(os.listdir(inv_dir)):
            fp = os.path.join(inv_dir, fn)
            if os.path.isfile(fp) and os.path.splitext(fn)[1].lower() in SUPPORTED_EXTS:
                raw_invoice_items.append(parse_invoice_file(fp))

    # 2. Scan existing 支付记录/ subfolder if present
    if os.path.isdir(pay_dir):
        for fn in sorted(os.listdir(pay_dir)):
            fp = os.path.join(pay_dir, fn)
            if os.path.isfile(fp) and os.path.splitext(fn)[1].lower() in SUPPORTED_EXTS:
                payments.append(parse_payment_file(fp, f"pay_{p_idx}"))
                p_idx += 1

    # 3. Also scan any loose files directly inside folder_path (zero-subfolder flat mode!)
    loose_count = 0
    for fn in sorted(os.listdir(folder_path)):
        fp = os.path.join(folder_path, fn)
        ext = os.path.splitext(fn)[1].lower()
        if not os.path.isfile(fp) or ext not in SUPPORTED_EXTS:
            continue
        loose_count += 1
        role, cached_lines = _classify_mixed_file(fp)
        if role == "payment":
            if cached_lines is not None:
                payments.append(_parse_payment_from_lines(fp, f"pay_{p_idx}", cached_lines))
            else:
                payments.append(parse_payment_file(fp, f"pay_{p_idx}"))
            p_idx += 1
        elif role == "proof":
            stem = os.path.splitext(fn)[0]
            page_count = 1
            if ext == ".pdf":
                try:
                    with _pdf_lock:
                        with pymupdf.open(fp) as doc:
                            page_count = len(doc)
                except Exception:
                    pass
            raw_invoice_items.append(
                {
                    "filename": fn,
                    "path": fp,
                    "ext": ext,
                    "page_count": page_count,
                    "category": "proof",
                    "title": stem,
                    "date": "",
                    "amount": None,
                    "seller": "",
                    "needs_proof": False,
                }
            )
        else:
            item = parse_invoice_file(fp)
            if item.get("category") == "proof":
                item["category"] = "hotel"
            raw_invoice_items.append(item)

    invoices: List[Dict[str, Any]] = []
    proofs: List[Dict[str, Any]] = []
    idx_inv = 1
    idx_prf = 1
    for item in raw_invoice_items:
        if item["category"] == "proof":
            item["id"] = f"proof_{idx_prf}"
            idx_prf += 1
            proofs.append(item)
        else:
            item["id"] = f"inv_{idx_inv}"
            item["payment_ids"] = []
            item["proof_ids"] = []
            idx_inv += 1
            invoices.append(item)

    invoices.sort(key=lambda x: (0 if x["category"] == "transport" else 1, x.get("date") or "9999", x["filename"]))
    _auto_match_proofs(invoices, proofs)
    _auto_match_payments(invoices, payments)

    meta = _infer_trip_metadata(folder_path, invoices, payments)

    return {
        "folder_path": folder_path,
        "flat_mode": loose_count > 0,
        "missing_dirs": [],
        "invoices": invoices,
        "proofs": proofs,
        "payments": payments,
        "meta": meta,
    }


def render_file_to_png_bytes(filepath: str, page_index: int = 0, dpi: int = 120) -> Tuple[bytes, str]:
    ext = os.path.splitext(filepath)[1].lower()
    if ext == ".pdf":
        with _pdf_lock:
            with pymupdf.open(filepath) as doc:
                page = doc[min(page_index, len(doc) - 1)]
                pix = page.get_pixmap(dpi=dpi)
                return pix.tobytes("png"), "image/png"
    elif ext == ".ofd":
        pdf_bytes = _ofd_to_pdf_bytes(filepath)
        with _pdf_lock:
            with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
                page = doc[min(page_index, len(doc) - 1)]
                pix = page.get_pixmap(dpi=dpi)
                return pix.tobytes("png"), "image/png"
    else:
        with open(filepath, "rb") as f:
            data = f.read()
        mime = "image/png" if ext == ".png" else "image/jpeg"
        if ext == ".webp":
            mime = "image/webp"
        elif ext == ".bmp":
            mime = "image/bmp"
        return data, mime
