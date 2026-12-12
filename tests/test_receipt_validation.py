import unittest

from scripts import receipt_ocr


class ReceiptValidationTests(unittest.TestCase):
    def test_fiscal_qr_rejects_invalid_or_repeated_fields(self):
        valid = "t=20240229T1200&s=12.34&fn=123&i=0007&fp=0008&n=1"
        for payload in [
            valid.replace("20240229", "20230229"),
            valid.replace("12.34", "12.3"),
            valid.replace("fp=0008", "i=0008"),
            valid.replace("n=1", "n=9"),
            valid + "&extra=1",
        ]:
            with self.subTest(payload=payload):
                self.assertIsNone(receipt_ocr.fiscal_qr(payload))
        code = receipt_ocr.fiscal_qr(valid)
        self.assertEqual(code.identity, ("123", "7", "8"))
        self.assertEqual(code.total, 1234)

    def test_printed_conflicts_are_reported_against_fiscal_qr(self):
        code = receipt_ocr.fiscal_qr("t=20250102T1200&s=19.99&fn=123&i=7&fp=8&n=1")
        receipt = receipt_ocr.read_printed([
            "ВОЗВРАТ ПРИХОДА", "03.01.2025 12:00", "Чай 10.00", "ИТОГ 10.00",
        ], code)
        self.assertEqual(receipt["date"], "2025-01-02")
        self.assertEqual(receipt["operation"], "purchase")
        self.assertEqual(receipt["total_kopecks"], 1999)
        self.assertEqual(receipt["total_source"], "fiscal_qr")
        self.assertEqual(receipt["issues"], [
            "conflicting_date", "conflicting_operation", "conflicting_totals",
            "items_do_not_reconcile",
        ])

    def test_trailing_total_marks_every_section_ambiguous(self):
        codes = [
            receipt_ocr.fiscal_qr("t=20250102T1200&s=10.00&fn=123&i=7&fp=8&n=1", 0.3),
            receipt_ocr.fiscal_qr("t=20250102T1200&s=20.00&fn=123&i=8&fp=9&n=1", 0.6),
        ]
        receipts = receipt_ocr.page_receipts([
            (0.1, "Чай 10.00"), (0.2, "ИТОГ 10.00"),
            (0.4, "Кофе 20.00"), (0.5, "ИТОГ 20.00"),
            (0.8, "ИТОГ 30.00"),
        ], list(reversed(codes)))
        self.assertEqual([code for _, code in receipts], codes)
        for receipt, _ in receipts:
            self.assertIn("ambiguous_receipt_boundary", receipt["issues"])
