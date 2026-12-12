# Private receipt extraction

Use Python 3.12 and install `scripts/receipt-requirements.txt` into the private service environment. Install Tesseract 5 and verify that `tesseract --list-langs` includes both `rus` and `eng`. Run the following in the private environment with a registered receipt PDF.

```sh
python scripts/receipt_ocr.py /private/path/receipts.pdf
```

The optional `--tesseract` flag selects a trusted executable. The extractor runs offline. It returns a JSON object with `schema_version` (1), `currency` (`RUB`), and `receipts`. Each receipt includes `id`, `date` (local ISO date), `operation`, `total_kopecks`, `total_source` (`fiscal_qr` or `printed`), `items`, `status`, and `issues`. Each item includes `id`, `name`, and `amount_kopecks`. Unknown scalar values are null. IDs are local to the extraction result.

One receipt per page is the default assumption. Vertically stacked receipts can be separated when each has a distinct, readable fiscal QR and subtotal boundary. An ambiguous page goes to review. Receipts with detected extraction or reconciliation issues have status `needs_review`. An accepted purchase has status `ready`. Non-fiscal QR codes are ignored and the raw payloads are kept out of the result.

The fiscal format comes from [Appendix 2 of ФНС Order ЕД-7-20/662@](https://www.consultant.ru/document/cons_doc_LAW_362322/be0c5f9845adc7d099a6538edd7604b2561f36dd/).
