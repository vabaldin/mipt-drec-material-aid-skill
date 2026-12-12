import unittest

from scripts.receipt_ocr import fiscal_qr, page_receipts, read_printed


PAYLOAD = "t=20261125T1640&s=129.90&fn=000110000105&i=44&fp=245&n=1"


class ReceiptTests(unittest.TestCase):
    def test_strict_fiscal_qr(self):
        qr = fiscal_qr(PAYLOAD)
        self.assertEqual((qr.date, qr.total, qr.operation), ("2026-11-25", 12990, "purchase"))
        self.assertIsNone(fiscal_qr(PAYLOAD.replace("&n=1", "&s=129.90")))
        self.assertIsNone(fiscal_qr(PAYLOAD.replace("1125", "0230")))
        self.assertIsNone(fiscal_qr("https://store.example/offer"))

    def test_wrapped_weighted_line_and_footer(self):
        receipt = read_printed([
            "25.11.2026 16:40",
            "ПРИХОД",
            "1. Бинт марлевый",
            "стерильный",
            "0,500 × 259,80 = 129,90",
            "ИТОГ 129,90",
            "БЕЗНАЛИЧНЫМИ 129,90",
            "НДС 21,65",
        ], fiscal_qr(PAYLOAD))
        self.assertEqual(receipt["items"], [{"name": "Бинт марлевый стерильный", "amount_kopecks": 12990}])
        self.assertEqual(receipt["issues"], [])

    def test_printed_fallback(self):
        receipt = read_printed([
            "ПРИХОД", "25.11.2026 16:40", "Пластырь 10,30", "ИТОГ 10,30",
        ], None)
        self.assertEqual(receipt["total_source"], "printed")
        self.assertEqual(receipt["total_kopecks"], 1030)
        self.assertEqual(receipt["issues"], [])

    def test_contact_header_does_not_enter_item_name(self):
        receipt = read_printed([
            "ПРИХОД", "Телефон магазина +7 (999) 555-12-34",
            "Электронный термометр 129,90", "ИТОГ 129,90",
        ], fiscal_qr(PAYLOAD))
        self.assertEqual(receipt["items"], [{"name": "Электронный термометр", "amount_kopecks": 12990}])
        self.assertEqual(receipt["issues"], [])

    def test_split_total_and_quantity_rows(self):
        receipt = read_printed([
            "ПРИХОД", "25.11.2026 16:40", "Пластырь", "2 ×", "5,15 = 10,30",
            "ИТОГ", "=10,30",
        ], None)
        self.assertEqual(receipt["items"], [{"name": "Пластырь", "amount_kopecks": 1030}])
        self.assertEqual(receipt["total_kopecks"], 1030)
        self.assertEqual(receipt["issues"], [])

    def test_bad_amount_and_return_require_review(self):
        receipt = read_printed([
            "ВОЗВРАТ ПРИХОДА", "Пластырь 2 × 30,00", "ИТОГ 128,90",
        ], fiscal_qr(PAYLOAD.replace("n=1", "n=2")))
        self.assertEqual(receipt["items"], [])
        self.assertIn("unreadable_item", receipt["issues"])
        self.assertIn("conflicting_totals", receipt["issues"])
        self.assertIn("non_purchase_operation", receipt["issues"])

    def test_stacked_receipts_use_distinct_qr_boundaries(self):
        receipts = page_receipts([
            (0.10, "Пластырь 129,90"), (0.20, "ИТОГ 129,90"),
            (0.50, "Бинт 30,00"), (0.60, "ИТОГ 30,00"),
        ], [
            fiscal_qr(PAYLOAD, y=0.30),
            fiscal_qr(PAYLOAD.replace("129.90", "30.00").replace("i=44", "i=45"), y=0.70),
        ])
        self.assertEqual([receipt["total_kopecks"] for receipt, _ in receipts], [12990, 3000])
        self.assertTrue(all(not receipt["issues"] for receipt, _ in receipts))


if __name__ == "__main__":
    unittest.main()
