import os
import shutil
import tempfile
import unittest
import zipfile
import xml.etree.ElementTree as ET
from PIL import Image

from docx_generator import eval_subsidy_expr, generate_reimbursement_package
from pdf_parser import _auto_match_payments, _has_breakfast, _infer_trip_metadata, _parse_flight_ticket


class TestSubsidyFormula(unittest.TestCase):
    def test_standard_and_overnight_formulas(self):
        self.assertEqual(eval_subsidy_expr("180*4"), 720.0)
        self.assertEqual(eval_subsidy_expr("180*3+100*1"), 640.0)
        self.assertEqual(eval_subsidy_expr("180×3+80"), 620.0)
        self.assertEqual(eval_subsidy_expr("180*2 + 100*2 + 80"), 640.0)
        self.assertEqual(eval_subsidy_expr("640"), 640.0)
        self.assertEqual(eval_subsidy_expr("640元"), 640.0)
        self.assertEqual(eval_subsidy_expr("180*3.5"), 630.0)

    def test_invalid_or_unsafe_expressions_rejected(self):
        self.assertIsNone(eval_subsidy_expr(""))
        self.assertIsNone(eval_subsidy_expr("180/0"))
        self.assertIsNone(eval_subsidy_expr("__import__('os').system('dir')"))
        self.assertIsNone(eval_subsidy_expr("-100"))


class TestFlightAndTripInference(unittest.TestCase):
    def test_flight_cny_and_actual_travel_date(self):
        sample_text = "\n".join([
            "电子发票（航空运输电子客票行程单）",
            "填开单位：", "中国东方航空股份有限公司",
            "填开日期：", "2026年12月29日",
            "CNY 520.00", "CNY 20.00", "CNY 50.00", "CNY 590.00",
            "MU2377", "2026年12月23日", "08:30",
        ])
        info = _parse_flight_ticket(sample_text, "西安-杭州机票.pdf")
        self.assertEqual(info["category"], "transport")
        self.assertEqual(info["amount"], 590.0)
        self.assertEqual(info["date"], "2026-12-23")
        self.assertEqual(info["train_no"], "MU2377")
        self.assertIn("东方航空", info["seller"])

    def test_trip_dates_ignore_hotel_issue_date(self):
        invs = [
            {"category": "transport", "date": "2026-12-23"},
            {"category": "transport", "date": "2026-12-28"},
            {"category": "hotel", "date": "2026-12-22"},  # Earlier pre-issued invoice
            {"category": "hotel", "date": "2026-12-30"},  # Later issued invoice
        ]
        meta = _infer_trip_metadata("C:/tmp/test", invs, [])
        self.assertEqual(meta["start_date"], "2026-12-23")
        self.assertEqual(meta["end_date"], "2026-12-28")
        self.assertEqual(meta["days"], 6)

    def test_breakfast_detection(self):
        self.assertTrue(_has_breakfast("豪华大床房 含双早 2026-12-20"))
        self.assertTrue(_has_breakfast("高级大床房 含单早"))
        self.assertTrue(_has_breakfast("订单包含免费早餐"))
        self.assertFalse(_has_breakfast("豪华大床房 不含早 2026-12-20"))
        self.assertFalse(_has_breakfast("商务标间 无早餐"))
        self.assertFalse(_has_breakfast("无早 1间1晚"))

    def test_flight_payments_auto_binding(self):
        invs = [
            {"id": "inv_1", "category": "transport", "title": "西安-杭州机票", "amount": 590.0, "date": "2026-12-23", "seller": "中国东方航空", "filename": "a.pdf", "payment_ids": [], "proof_ids": []},
            {"id": "inv_2", "category": "transport", "title": "杭州-西安机票", "amount": 626.0, "date": "2026-12-28", "seller": "中国东方航空", "filename": "b.pdf", "payment_ids": [], "proof_ids": []},
        ]
        pays = [
            {"id": "pay_1", "ocr_category": "transport", "ocr_amount": 590.0, "ocr_amounts": [590.0], "ocr_merchant": "中国东方航空", "ocr_product": "机票", "ocr_text": "中国东方航空 -590.00"},
            {"id": "pay_2", "ocr_category": "transport", "ocr_amount": 626.0, "ocr_amounts": [626.0], "ocr_merchant": "中国东方航空", "ocr_product": "机票", "ocr_text": "中国东方航空 -626.00"},
        ]
        _auto_match_payments(invs, pays)
        self.assertEqual(invs[0]["payment_ids"], ["pay_1"])
        self.assertEqual(invs[1]["payment_ids"], ["pay_2"])


class TestDocxGeneratorOvernightAndLayout(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="baoxiao_test_")
        self.inv_img = os.path.join(self.tmp, "hotel_inv.png")
        self.prf_img = os.path.join(self.tmp, "hotel_proof.png")
        self.ord_img = os.path.join(self.tmp, "hotel_order.png")
        self.pay_img = os.path.join(self.tmp, "hotel_pay.png")
        # Landscape invoice (800x500), portrait proof/order/pay (400x700)
        Image.new("RGB", (800, 500), (240, 240, 255)).save(self.inv_img)
        Image.new("RGB", (400, 700), (255, 240, 240)).save(self.prf_img)
        Image.new("RGB", (400, 700), (240, 255, 240)).save(self.ord_img)
        Image.new("RGB", (400, 700), (255, 255, 240)).save(self.pay_img)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_custom_overnight_subsidy_and_page_order(self):
        res = generate_reimbursement_package({
            "folder_path": self.tmp,
            "form": {
                "name": "测试员", "student_id": "25000001", "teacher": "张老师",
                "project_short": "测试项目", "project_card": "", "project_full": "",
                "start_date": "2026-12-20", "end_date": "2026-12-23", "days": 4,
                "subsidy_rate": 180, "subsidy_formula": "180*3+100*1",
                "location": "杭州", "location_short": "杭州", "reason": "过夜出差测试",
            },
            "items": [{
                "id": "i1", "category": "hotel", "title": "测试酒店", "filename": "hotel_inv.png",
                "path": self.inv_img, "amount": 300.0,
                "proofs": [{"path": self.prf_img, "title": "酒店证明"}],
                "payments": [
                    {"path": self.pay_img, "is_order": False},
                    {"path": self.ord_img, "is_order": True},
                ],
            }],
            "unassigned_payments": [],
            "options": {
                "rotate_invoice_landscape": True,
                "organize_subfolders": False,
                "rename_folder": False,
                "create_zip": False,
            },
        })
        self.assertEqual(res["totals"]["subsidy"], 640.0)
        self.assertEqual(res["totals"]["grand_total"], 940.0)
        self.assertIn("940", res["base_name"])

        with zipfile.ZipFile(res["docx_path"]) as z:
            root = ET.fromstring(z.read("word/document.xml"))
        ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
        all_text = "\n".join("".join(t.text or "" for t in p.findall(".//w:t", ns)) for p in root.findall(".//w:p", ns))
        self.assertIn("交通补餐补：180*3+100*1=640元", all_text)
        # Verify order: 订单与支付记录 -> 住宿发票 -> 证明
        i_pay = all_text.index("【订单与支付记录】")
        i_inv = all_text.index("【住宿发票】")
        i_prf = all_text.index("【证明】")
        self.assertTrue(i_pay < i_inv < i_prf)


if __name__ == "__main__":
    unittest.main()
