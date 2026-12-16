import json
import os
import re
import xml.etree.ElementTree as ET
import zipfile
from typing import Any, Dict, List

APP_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(APP_DIR, "config.json")

DEFAULT_CONFIG: Dict[str, Any] = {
    "history_bootstrapped": False,
    "name": "",
    "student_id": "",
    "default_subsidy_rate": 180,
    "default_base_dir": os.path.join(os.path.expanduser("~"), "Desktop", "发票"),
    "names": [],
    "student_ids": [],
    "teachers": [],
    "locations": [],
    "location_shorts": [],
    "reasons": [],
    "projects": [],
    "recent_folders": [],
}


def _dedup_prepend(lst: List[str], item: str, limit: int = 30) -> List[str]:
    item = (item or "").strip()
    if not item:
        return lst
    out = [x for x in lst if x != item]
    out.insert(0, item)
    return out[:limit]


def _extract_docx_history(docx_path: str) -> Dict[str, Any]:
    """Fast XML read of a travel reimbursement .docx to harvest common fields."""
    info: Dict[str, Any] = {}
    try:
        with zipfile.ZipFile(docx_path) as z:
            xml_bytes = z.read("word/document.xml")
        root = ET.fromstring(xml_bytes)
        ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
        body = root.find("w:body", ns)
        if body is None:
            return info
        tbl = body.find("w:tbl", ns)
        if tbl is None:
            return info
        rows = tbl.findall("w:tr", ns)
        if len(rows) < 3:
            return info

        # Check title row is travel reimbursement
        r0_text = "".join(t.text or "" for t in rows[0].findall(".//w:t", ns))
        if "差旅" not in r0_text:
            return info

        # Helper to get paragraphs of each tc in a row
        def row_tcs(row) -> List[List[str]]:
            out = []
            for tc in row.findall("w:tc", ns):
                ps = ["".join(t.text or "" for t in p.findall(".//w:t", ns)).strip() for p in tc.findall("w:p", ns)]
                out.append([p for p in ps if p])
            return out

        r1 = row_tcs(rows[1])
        # R1 usually has 4 cells: [事由项目, 简称/卡号/全称, 项目值, 经办人+老师]
        if len(r1) >= 4:
            proj_lines = r1[2]
            if proj_lines:
                short_name = ""
                card_no = ""
                full_name = ""
                if len(proj_lines) == 1:
                    raw = proj_lines[0]
                    # Check if card number like 6002/90413250026 is inline
                    m_card = re.search(r"(\d{4,}/\d{6,}|\d{8,})", raw)
                    if m_card and len(raw) > len(m_card.group(1)) + 4:
                        card_no = m_card.group(1)
                        parts = [p.strip("/ ") for p in raw.split(card_no) if p.strip("/ ")]
                        short_name = parts[0] if parts else raw
                        full_name = parts[1] if len(parts) > 1 else ""
                    else:
                        short_name = raw
                elif len(proj_lines) == 2:
                    short_name, full_name = proj_lines[0], proj_lines[1]
                else:
                    short_name, card_no, full_name = proj_lines[0], proj_lines[1], proj_lines[2]
                info["project"] = {
                    "short_name": short_name,
                    "card_no": card_no,
                    "full_name": full_name,
                }

            person_text = "\n".join(r1[3])
            m_name = re.search(r"经办人[:：]\s*([^\s(（]+)", person_text)
            if m_name:
                info["name"] = m_name.group(1).strip()
            m_sid = re.search(r"学号\s*([0-9A-Za-z]+)", person_text)
            if m_sid:
                info["student_id"] = m_sid.group(1).strip()
            m_teacher = re.search(r"(?:工作指导教师/博士|指导教师)[:：]\s*([^\s]+)", person_text)
            if m_teacher:
                info["teacher"] = m_teacher.group(1).strip()

        r2 = row_tcs(rows[2])
        if len(r2) >= 2:
            r2_lines = r2[1]
            for ln in r2_lines:
                m_loc = re.search(r"地点/供应商[:：]\s*(.+)", ln)
                if m_loc:
                    loc = m_loc.group(1).strip()
                    if loc:
                        info["location"] = loc
                m_reason = re.search(r"事由[:：]\s*(.+)", ln)
                if m_reason:
                    rsn = m_reason.group(1).strip()
                    if rsn:
                        info["reason"] = rsn
    except Exception:
        pass
    return info


def scan_history_into_config(base_dir: str = "", cfg: Dict[str, Any] = None) -> Dict[str, Any]:
    """Scan historical folders & .docx files under base_dir to populate dropdown presets."""
    if cfg is None:
        cfg = json.loads(json.dumps(DEFAULT_CONFIG))

    target_dir = base_dir or cfg.get("default_base_dir") or DEFAULT_CONFIG["default_base_dir"]
    if base_dir and os.path.isdir(base_dir):
        cfg["default_base_dir"] = os.path.normpath(base_dir)
    if not os.path.isdir(target_dir):
        cfg["history_bootstrapped"] = True
        return save_config(cfg)

    names: List[str] = list(cfg.get("names", []))
    student_ids: List[str] = list(cfg.get("student_ids", []))
    teachers: List[str] = list(cfg.get("teachers", []))
    locations: List[str] = list(cfg.get("locations", []))
    location_shorts: List[str] = list(cfg.get("location_shorts", []))
    reasons: List[str] = list(cfg.get("reasons", []))
    projects: List[Dict[str, str]] = list(cfg.get("projects", []))

    def add_project(p_short: str, p_card: str, p_full: str):
        p_short = (p_short or "").strip()
        p_card = (p_card or "").strip()
        p_full = (p_full or "").strip()
        if not (p_short or p_card or p_full):
            return
        label = p_short or p_full or p_card
        if p_card and p_card not in label:
            label = f"{label} ({p_card.split('/')[0]})"
        for existing in projects:
            if (
                existing.get("short_name") == p_short
                and existing.get("card_no") == p_card
                and existing.get("full_name") == p_full
            ):
                return
        projects.insert(
            0,
            {
                "label": label,
                "short_name": p_short,
                "card_no": p_card,
                "full_name": p_full,
            },
        )

    # Sort top-level entries oldest -> newest so newer entries end up at the front
    entries = sorted(os.listdir(target_dir))
    for entry in entries:
        if entry in ("例子",):
            continue
        full_p = os.path.join(target_dir, entry)
        if not os.path.isdir(full_p):
            continue

        # Parse folder name pattern: 姓名-学号-YYYYMMDD-地点-老师-...
        parts = entry.split("-")
        if len(parts) >= 5 and re.fullmatch(r"\d{8}", parts[2]):
            names = _dedup_prepend(names, parts[0], 10)
            student_ids = _dedup_prepend(student_ids, parts[1], 10)
            location_shorts = _dedup_prepend(location_shorts, parts[3], 30)
            teachers = _dedup_prepend(teachers, parts[4], 20)

        # Parse .docx files directly inside this folder
        try:
            for fn in sorted(os.listdir(full_p)):
                if fn.lower().endswith(".docx") and not fn.startswith("~$"):
                    h = _extract_docx_history(os.path.join(full_p, fn))
                    if h.get("name"):
                        names = _dedup_prepend(names, h["name"], 10)
                    if h.get("student_id"):
                        student_ids = _dedup_prepend(student_ids, h["student_id"], 10)
                    if h.get("teacher"):
                        teachers = _dedup_prepend(teachers, h["teacher"], 20)
                    if h.get("location"):
                        locations = _dedup_prepend(locations, h["location"], 30)
                        short_loc = h["location"].split("/")[0].strip()
                        if short_loc:
                            location_shorts = _dedup_prepend(location_shorts, short_loc, 30)
                    if h.get("reason"):
                        reasons = _dedup_prepend(reasons, h["reason"], 30)
                    if h.get("project"):
                        p = h["project"]
                        add_project(p.get("short_name", ""), p.get("card_no", ""), p.get("full_name", ""))
        except Exception:
            continue

    cfg["names"] = names
    cfg["student_ids"] = student_ids
    if names:
        cfg["name"] = names[0]
    if student_ids:
        cfg["student_id"] = student_ids[0]
    cfg["teachers"] = teachers
    cfg["locations"] = locations
    cfg["location_shorts"] = location_shorts
    cfg["reasons"] = reasons
    cfg["projects"] = projects[:30]
    cfg["history_bootstrapped"] = True

    return save_config(cfg)


def load_config() -> Dict[str, Any]:
    if not os.path.exists(CONFIG_PATH):
        return scan_history_into_config()
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        merged = json.loads(json.dumps(DEFAULT_CONFIG))
        merged.update(data)
        if not merged.get("history_bootstrapped"):
            return scan_history_into_config(cfg=merged)
        return merged
    except Exception:
        return scan_history_into_config()


def save_config(cfg: Dict[str, Any]) -> Dict[str, Any]:
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    return cfg


def remember_submission(
    name: str,
    student_id: str,
    teacher: str,
    project_short: str,
    project_card: str,
    project_full: str,
    location: str,
    location_short: str,
    reason: str,
    folder_path: str,
) -> Dict[str, Any]:
    cfg = load_config()
    if name:
        cfg["name"] = name.strip()
        cfg["names"] = _dedup_prepend(cfg.get("names", []), name, 10)
    if student_id:
        cfg["student_id"] = student_id.strip()
        cfg["student_ids"] = _dedup_prepend(cfg.get("student_ids", []), student_id, 10)

    cfg["teachers"] = _dedup_prepend(cfg.get("teachers", []), teacher, 20)
    cfg["locations"] = _dedup_prepend(cfg.get("locations", []), location, 30)
    cfg["location_shorts"] = _dedup_prepend(cfg.get("location_shorts", []), location_short, 30)
    cfg["reasons"] = _dedup_prepend(cfg.get("reasons", []), reason, 30)

    p_short = (project_short or "").strip()
    p_card = (project_card or "").strip()
    p_full = (project_full or "").strip()
    if p_short or p_card or p_full:
        label = p_short or p_full or p_card
        if p_card and p_card not in label:
            label = f"{label} ({p_card.split('/')[0]})"
        projects = [
            p
            for p in cfg.get("projects", [])
            if not (
                p.get("short_name") == p_short
                and p.get("card_no") == p_card
                and p.get("full_name") == p_full
            )
        ]
        projects.insert(
            0,
            {
                "label": label,
                "short_name": p_short,
                "card_no": p_card,
                "full_name": p_full,
            },
        )
        cfg["projects"] = projects[:30]

    if folder_path:
        recents = [r for r in cfg.get("recent_folders", []) if r != folder_path]
        recents.insert(0, folder_path)
        cfg["recent_folders"] = recents[:12]

    return save_config(cfg)
