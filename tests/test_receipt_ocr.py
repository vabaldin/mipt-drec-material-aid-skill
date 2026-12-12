import unittest

from scripts.receipt_ocr import fiscal_qr, merge_duplicate, page_receipts, read_printed


PAYLOAD = "t=20261125T1640&s=129.90&fn=000110000105&i=44&fp=245&n=1"


class ReceiptTests(unittest.TestCase):
    def test_strict_fiscal_qr(self):
        qr = fiscal_qr(PAYLOAD)
        self.assertEqual((qr.date, qr.total, qr.operation), ("2026-11-25", 12990, "purchase"))
        self.assertIsNone(fiscal_qr(PAYLOAD.replace("&n=1", "&s=129.90")))
        self.assertIsNone(fiscal_qr(PAYLOAD.replace("1125", "0230")))
        self.assertIsNone(fiscal_qr("https://store.example/offer"))

    def test_fiscal_qr_rejects_printed_operation_name(self):
        self.assertIsNone(fiscal_qr(PAYLOAD.replace("&n=1", "&n=ПРИХОД")))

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

    def test_numbered_and_unlabeled_contacts_do_not_enter_item_names(self):
        for contact in [
            "1. Телефон покупателя: 999 555 12 34",
            "Моб. 999 555 12 34",
            "Тел. 9995551234",
            "Тел. 555-12-34",
            "Телефон 5551234",
            "Пользователь 999 555 12 34",
            "Контакт 9995551234",
            "Контакт 999.555.12.34",
        ]:
            with self.subTest(contact=contact):
                receipt = read_printed([
                    "ПРИХОД", contact, "Электронная книга 129,90", "ИТОГ 129,90",
                ], fiscal_qr(PAYLOAD))
                self.assertEqual(receipt["items"], [
                    {"name": "Электронная книга", "amount_kopecks": 12990},
                ])

    def test_labeled_phone_with_domestic_prefix_is_ignored(self):
        receipt = read_printed([
            "ПРИХОД", "Телефон 8 999 555 12 34", "Чай 129,90", "ИТОГ 129,90",
        ], fiscal_qr(PAYLOAD))
        self.assertEqual(receipt["items"], [{"name": "Чай", "amount_kopecks": 12990}])
        self.assertEqual(receipt["issues"], [])

    def test_phone_number_split_across_rows_is_not_exported(self):
        receipt = read_printed([
            "ПРИХОД", "Контакт 999 555", "12 34 Чай 129,90", "ИТОГ 129,90",
        ], fiscal_qr(PAYLOAD))
        self.assertEqual(receipt["items"], [])
        self.assertIn("private_text_in_item_area", receipt["issues"])

    def test_negative_amounts_cannot_reconcile_as_positive_purchases(self):
        for item, total_rows in [
            ("Чай -10,00", ["ИТОГ -10,00"]),
            ("Чай 10,00", ["ИТОГ", "= −10,00"]),
            ("Чай 2 × -5,00 = 10,00", ["ИТОГ 10,00"]),
            ("Чай 2x-5.00 = 10.00", ["ИТОГ 10,00"]),
            ("Чай-10,00", ["ИТОГ 10,00"]),
        ]:
            with self.subTest(item=item, total_rows=total_rows):
                receipt = read_printed(["ПРИХОД", "25.11.2026 16:40", item, *total_rows], None)
                self.assertIn("negative_amount", receipt["issues"])
                if item != "Чай 10,00":
                    self.assertEqual(receipt["items"], [])

    def test_phone_product_and_hyphenated_product_code_are_retained(self):
        for name in ["Телефон", "Адаптер USB-C-3.00"]:
            with self.subTest(name=name):
                receipt = read_printed([
                    "ПРИХОД", "25.11.2026 16:40", f"{name} 10,00", "ИТОГ 10,00",
                ], None)
                self.assertEqual(receipt["items"], [{"name": name, "amount_kopecks": 1000}])
                self.assertEqual(receipt["issues"], [])

    def test_phone_label_with_decimal_price_is_a_product(self):
        for price, expected in [("1234567,89", 123456789), ("9995551234.56", 999555123456)]:
            with self.subTest(price=price):
                receipt = read_printed([
                    "ПРИХОД", "25.11.2026 16:40", f"Телефон {price}", f"ИТОГ {price}",
                ], None)
                self.assertEqual(receipt["items"], [{"name": "Телефон", "amount_kopecks": expected}])
                self.assertEqual(receipt["issues"], [])

    def test_second_receipt_after_total_requires_review_without_second_total(self):
        receipt = read_printed([
            "ПРИХОД", "25.11.2026 16:40", "Чай 10,00", "ИТОГ 10,00",
            "ВОЗВРАТ ПРИХОДА", "Кофе 20,00",
        ], None)
        self.assertEqual(receipt["operation"], "purchase")
        self.assertIn("ambiguous_receipt_boundary", receipt["issues"])

    def test_operation_headers_before_total_mark_page_ambiguous(self):
        receipt = read_printed([
            "ВОЗВРАТ ПРИХОДА", "25.11.2026 16:40", "ПРИХОД",
            "Чай 10,00", "ИТОГ 10,00",
        ], None)
        self.assertEqual(receipt["operation"], "return")
        self.assertIn("ambiguous_receipt_boundary", receipt["issues"])

    def test_duplicate_with_conflicting_itemization_does_not_stay_ready(self):
        qr = fiscal_qr(PAYLOAD)
        receipt = read_printed(["Чай 100,00", "Кофе 29,90", "ИТОГ 129,90"], qr)
        previous = {**receipt, "id": "r1", "status": "ready", "items": [
            {"id": "r1-1", **receipt["items"][0]}, {"id": "r1-2", **receipt["items"][1]},
        ]}
        merge_duplicate(previous, {**receipt, "items": list(reversed(receipt["items"]))})
        self.assertEqual(previous["status"], "ready")
        conflict = read_printed(["Кофе 129,90", "ИТОГ 129,90"], qr)
        merge_duplicate(previous, conflict)
        self.assertEqual(previous["status"], "needs_review")
        self.assertEqual(previous["issues"], ["conflicting_duplicate"])

    def test_split_total_and_quantity_rows(self):
        receipt = read_printed([
            "ПРИХОД", "25.11.2026 16:40", "Пластырь", "2 ×", "5,15 = 10,30",
            "ИТОГ", "=10,30",
        ], None)
        self.assertEqual(receipt["items"], [{"name": "Пластырь", "amount_kopecks": 1030}])
        self.assertEqual(receipt["total_kopecks"], 1030)
        self.assertEqual(receipt["issues"], [])

    def test_dot_decimal_amount_is_not_item_numbering(self):
        for amount_rows in [["10.30"], ["2 ×", "5.15 = 10.30"]]:
            with self.subTest(amount_rows=amount_rows):
                receipt = read_printed([
                    "ПРИХОД", "25.11.2026 16:40", "1. Пластырь", *amount_rows, "ИТОГ 10.30",
                ], None)
                self.assertEqual(receipt["items"], [{"name": "Пластырь", "amount_kopecks": 1030}])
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
