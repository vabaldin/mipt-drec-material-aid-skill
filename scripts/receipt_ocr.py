"""Extract a minimal, offline JSON projection of a privately held receipt PDF."""

import argparse
from collections import Counter
import csv
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
import io
import json
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import parse_qsl


MONEY = r"[0-9]+(?:[ \u00a0][0-9]{3})*[.,][0-9]{2}"
TOTAL = re.compile(r"^\W*(?:ИТОГ(?:О)?|К\s+ОПЛАТЕ)\b", re.IGNORECASE)
PAYMENT = re.compile(
    r"^\W*(?:НАЛИЧН\w*|БЕЗНАЛ\w*|ЭЛЕКТРОННЫМИ|ЭЛЕКТРОННЫЕ\s+СРЕДСТВА\s+ПЛАТЕЖА|КАРТОЙ|СДАЧА|НДС|"
    r"КАССИР|ИНН|РН\s*ККТ|ФН|ФД|ФПД?|СМЕНА|ЧЕК|КАССОВЫЙ\s+ЧЕК)\b",
    re.IGNORECASE,
)
PHONE_REGION = r"\(?[0-9]{3}\)?"
PHONE_END = r"(?![0-9]|[.,][0-9])"
PHONE_TAIL = rf"[ .-]?[0-9]{{3}}[ .-]?[0-9]{{2}}[ .-]?[0-9]{{2}}{PHONE_END}"
LABELED_PHONE = rf"(?:(?:8[ .-]?)?{PHONE_REGION})?{PHONE_TAIL}"
CONTACT = re.compile(
    rf"^\W*(?:ТЕЛ(?:ЕФОН)?\b(?=\.?\s*(?:[:+]|ПОКУПАТЕЛЯ|ПРОДАВЦА|МАГАЗИНА|{LABELED_PHONE}))|"
    rf"МОБ(?:ИЛЬНЫЙ)?\b(?=\.?\s*(?:[:+]|{LABELED_PHONE}))|E-?MAIL|ЭЛЕКТРОННАЯ\s+ПОЧТА|"
    r"АДРЕС\s+(?:ПОКУПАТЕЛЯ|ПРОДАВЦА|РАСЧ[ЕЁ]ТА)|ПОКУПАТЕЛЬ)\b",
    re.IGNORECASE,
)
PRIVATE_TEXT = re.compile(
    rf"[\w.+-]+@[\w.-]+\.[\w-]+|(?<![0-9])(?:"
    rf"(?:(?:\+7|8)[ .-]?{PHONE_REGION}|\(?9[0-9]{{2}}\)?){PHONE_TAIL}"
    rf"|{PHONE_REGION}[ .-][0-9]{{3}}[ .-][0-9]{{2}}[ .-][0-9]{{2}}{PHONE_END})"
)
QUANTITY_PREFIX = re.compile(r"^[0-9]+(?:[.,][0-9]+)?\s*[xх×*]$", re.IGNORECASE)
ITEM_HEADER = re.compile(r"^(?:НАИМЕНОВАНИЕ|КОЛИЧЕСТВО|ЦЕНА|СТОИМОСТЬ)\b", re.IGNORECASE)
PRINT_DATE = re.compile(r"(?<!\d)([0-9]{2}\.[0-9]{2}\.[0-9]{4})\s+[0-9]{2}:[0-9]{2}")
OPERATION = re.compile(r"^\s*(ВОЗВРАТ\s+ПРИХОДА|ВОЗВРАТ\s+РАСХОДА|ПРИХОД|РАСХОД)\s*$", re.IGNORECASE)
QUANTITY = re.compile(r"[0-9]+(?:[.,][0-9]+)?\s*[xх×*]\s*" + MONEY, re.IGNORECASE)
NUMBERING = re.compile(r"^\s*(?:№\s*)?[0-9]+(?:\.(?![0-9])|\))\s*")
MARKER = re.compile(r"^(?:\[М[+\-]?\]|\[M[+\-]?\])\s*", re.IGNORECASE)
LINE_AMOUNT = re.compile(r"(" + MONEY + r")\s*(?:₽|РУБ\.?|Р\.)?\s*$", re.IGNORECASE)
NEGATIVE_AMOUNT = re.compile(
    rf"(?:(?<!\w)|[0-9][xх])[-−]\s*{MONEY}(?![0-9])|[-−]\s*{LINE_AMOUNT.pattern}",
    re.IGNORECASE,
)

FISCAL_OPERATIONS = {"1": "purchase", "2": "return", "3": "expense", "4": "expense_return"}
PRINTED_OPERATIONS = {
    "ПРИХОД": "purchase", "ВОЗВРАТ ПРИХОДА": "return",
    "РАСХОД": "expense", "ВОЗВРАТ РАСХОДА": "expense_return",
}


class ExtractionError(Exception):
    """Report a redacted processing failure."""


@dataclass(frozen=True)
class FiscalQR:
    date: str
    total: int
    operation: str
    identity: tuple[str, str, str]
    y: float = 0


def kopecks(text: str) -> int:
    rubles, fraction = re.sub(r"\s", "", text).replace(",", ".").split(".")
    return int(rubles) * 100 + int(fraction)


def fiscal_qr(payload: str, y: float = 0) -> FiscalQR | None:
    try:
        pairs = parse_qsl(payload, strict_parsing=True, keep_blank_values=True, max_num_fields=6)
        fields = dict(pairs)
        if len(pairs) != 6 or set(fields) != {"t", "s", "fn", "i", "fp", "n"}:
            return None
        dt = datetime.strptime(fields["t"], "%Y%m%dT%H%M")
        if not re.fullmatch(r"[0-9]{8}T[0-9]{4}", fields["t"]):
            return None
        if not re.fullmatch(r"[0-9]+\.[0-9]{2}", fields["s"]):
            return None
        identity = tuple(fields[key] for key in ("fn", "i", "fp"))
        if any(not re.fullmatch(r"[0-9]{1,24}", field) for field in identity):
            return None
        operation = FISCAL_OPERATIONS[fields["n"]]
        return FiscalQR(dt.date().isoformat(), kopecks(fields["s"]), operation,
                        (identity[0], str(int(identity[1])), str(int(identity[2]))), y)
    except (ValueError, KeyError):
        return None


def read_printed(lines: list[str], qr: FiscalQR | None) -> dict:
    issues = []
    items = []
    printed_totals = []
    pending = []
    date = None
    operation = None
    item_area = False
    footer = False
    awaiting_total = False
    split_quantity = False
    for original in lines:
        line = " ".join(original.split())
        if not line:
            continue
        printed_date = PRINT_DATE.search(line)
        if date is None and printed_date:
            try:
                date = datetime.strptime(printed_date[1], "%d.%m.%Y").date().isoformat()
            except ValueError:
                pass
        op = OPERATION.fullmatch(line)
        if op:
            if operation is not None or footer:
                issues.append("ambiguous_receipt_boundary")
                awaiting_total = False
                continue
            operation = PRINTED_OPERATIONS[" ".join(op[1].upper().split())]
            pending.clear()
            item_area = True
            split_quantity = False
            continue
        total_label = TOTAL.match(line)
        if (not footer or awaiting_total or total_label) and NEGATIVE_AMOUNT.search(line):
            issues.append("negative_amount")
            pending.clear()
            split_quantity = False
            awaiting_total = False
            if total_label:
                footer = True
            continue
        if awaiting_total:
            standalone_total = LINE_AMOUNT.fullmatch(line.lstrip(" =:"))
            if standalone_total:
                printed_totals.append(kopecks(standalone_total[1]))
                awaiting_total = False
                continue
            awaiting_total = False
        if total_label:
            amount = LINE_AMOUNT.search(line[total_label.end():])
            if amount:
                printed_totals.append(kopecks(amount[1]))
            else:
                awaiting_total = True
            if pending and item_area:
                issues.append("unreadable_item")
            pending.clear()
            footer = True
            continue
        if footer:
            continue
        if ITEM_HEADER.match(line):
            pending.clear()
            item_area = True
            continue
        item_line = MARKER.sub("", NUMBERING.sub("", line))
        if PAYMENT.match(line) or CONTACT.match(item_line) or printed_date:
            pending.clear()
            split_quantity = False
            continue
        if PRIVATE_TEXT.search(line):
            pending.clear()
            split_quantity = False
            if item_area:
                issues.append("private_text_in_item_area")
            continue
        line = item_line
        if QUANTITY_PREFIX.fullmatch(line):
            split_quantity = True
            continue
        tail = LINE_AMOUNT.search(line)
        quantity = QUANTITY.search(line)
        if tail is not None and quantity is not None and quantity.end() >= tail.end():
            name_before_quantity = line[:quantity.start()].strip(" =:|-")
            if name_before_quantity:
                pending.append(name_before_quantity)
            continue
        if tail is None:
            if re.search(r"[^\W\d_]", line):
                if not item_area:
                    pending.clear()
                pending.append(line)
            continue
        prefix = line[:tail.start()].strip(" =:|-")
        prefix = QUANTITY.sub("", prefix).strip(" =:|-")
        if split_quantity:
            split_quantity = False
            if re.fullmatch(MONEY, prefix):
                prefix = ""
            else:
                pending.clear()
                issues.append("unreadable_item")
                continue
        # A standalone price needs a preceding item name.
        if not prefix and not pending:
            if item_area:
                issues.append("unreadable_item")
            continue
        name = " ".join([*pending, prefix]).strip()
        pending.clear()
        if PRIVATE_TEXT.search(name):
            issues.append("private_text_in_item_area")
            continue
        if not re.search(r"[^\W\d_]", name):
            issues.append("unreadable_item")
            continue
        item_area = True
        items.append({"name": name, "amount_kopecks": kopecks(tail[1])})
    if pending and item_area:
        issues.append("unreadable_item")
    unique_totals = set(printed_totals)
    printed_total = printed_totals[0] if len(unique_totals) == 1 else None
    if len(printed_totals) > 1:
        issues.append("ambiguous_receipt_boundary")
    if len(unique_totals) > 1 or (qr and printed_total is not None and qr.total != printed_total):
        issues.append("conflicting_totals")
    if qr and operation is not None and qr.operation != operation:
        issues.append("conflicting_operation")
    if qr and date is not None and qr.date != date:
        issues.append("conflicting_date")
    date = qr.date if qr else date
    operation = qr.operation if qr else operation
    total = qr.total if qr else printed_total
    if total is None:
        issues.append("missing_total")
    if date is None:
        issues.append("missing_date")
    if operation is None:
        issues.append("unknown_operation")
    elif operation != "purchase":
        issues.append("non_purchase_operation")
    if not items:
        issues.append("no_items")
    if total is not None and sum(item["amount_kopecks"] for item in items) != total:
        issues.append("items_do_not_reconcile")
    return {
        "date": date,
        "operation": operation,
        "total_kopecks": total,
        "total_source": "fiscal_qr" if qr else "printed" if printed_total is not None else None,
        "issues": sorted(set(issues)),
        "items": items,
    }


def ocr_rows(image, tesseract: str) -> list[tuple[float, str]]:
    data = io.BytesIO()
    image.save(data, format="PNG")
    try:
        result = subprocess.run(
            [tesseract, "stdin", "stdout", "-l", "rus+eng", "--psm", "6", "tsv"],
            input=data.getvalue(), capture_output=True, timeout=90, check=True,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise ExtractionError("ocr_failed") from error
    words = csv.DictReader(io.StringIO(result.stdout.decode("utf-8")), delimiter="\t")
    rows = {}
    for word in words:
        if word["level"] != "5" or not word["text"].strip():
            continue
        key = (word["block_num"], word["par_num"], word["line_num"])
        rows.setdefault(key, []).append((int(word["left"]), int(word["top"]), word["text"]))
    return sorted(
        (min(word[1] for word in line) / image.height,
         " ".join(word[2] for word in sorted(line)))
        for line in rows.values()
    )


def page_receipts(rows: list[tuple[float, str]], codes: list[FiscalQR]) -> list[tuple[dict, FiscalQR | None]]:
    if len(codes) <= 1:
        qr = codes[0] if codes else None
        return [(read_printed([line for _, line in rows], qr), qr)]
    previous_y = -1.0
    receipts = []
    for qr in sorted(codes, key=lambda code: code.y):
        section = [line for y, line in rows if previous_y < y <= qr.y]
        receipt = read_printed(section, qr)
        if qr.y - previous_y < 0.02 or not any(TOTAL.match(line) for line in section):
            receipt["issues"].append("ambiguous_receipt_boundary")
        receipts.append((receipt, qr))
        previous_y = qr.y
    if any(TOTAL.match(line) for y, line in rows if y > previous_y):
        for receipt, _ in receipts:
            receipt["issues"].append("ambiguous_receipt_boundary")
    return receipts


def merge_duplicate(previous: dict, receipt: dict) -> None:
    def item_counts(value):
        return Counter((item["name"], item["amount_kopecks"]) for item in value["items"])

    if (previous["total_kopecks"] != receipt["total_kopecks"]
            or previous["date"] != receipt["date"]
            or previous["operation"] != receipt["operation"]
            or (previous["status"] == "ready" and not receipt["issues"]
                and item_counts(previous) != item_counts(receipt))):
        previous["issues"] = sorted(set(previous["issues"] + ["conflicting_duplicate"]))
        previous["status"] = "needs_review"
    elif ("conflicting_duplicate" not in previous["issues"]
          and previous["status"] != "ready" and not receipt["issues"]):
        receipt_id = previous["id"]
        previous.clear()
        previous.update(receipt)
        previous["id"] = receipt_id
        previous["status"] = "ready"
        for idx, item in enumerate(previous["items"], 1):
            item["id"] = f"{receipt_id}-{idx}"


def extract(path: Path, tesseract: str) -> dict:
    try:
        import pypdfium2 as pdfium
        from PIL import ImageOps
        import zxingcpp
    except ImportError as error:
        raise ExtractionError("missing_python_dependency") from error

    receipts = []
    seen = {}
    with closing(pdfium.PdfDocument(path)) as document:
        if not 1 <= len(document) <= 100:
            raise ExtractionError("unsupported_page_count")
        for index in range(len(document)):
            with closing(document[index]) as page:
                with closing(page.get_textpage()) as text:
                    layer = [line.strip() for line in text.get_text_bounded().splitlines() if line.strip()]
                width, height = page.get_size()
                scale = min(300 / 72, (24_000_000 / (width * height)) ** 0.5)
                with closing(page.render(scale=scale, grayscale=True)) as bitmap:
                    image = bitmap.to_pil().copy()
            candidates = []
            for rotation in (0, 90, 270, 180):
                rendered = image.rotate(rotation, expand=True) if rotation else image
                codes = []
                for code in zxingcpp.read_barcodes(rendered, formats=zxingcpp.BarcodeFormat.QRCode):
                    y = max(point.y for point in (code.position.bottom_left, code.position.bottom_right,
                                                  code.position.top_left, code.position.top_right))
                    fiscal = fiscal_qr(code.text, y / rendered.height)
                    if fiscal:
                        codes.append(fiscal)
                if layer and len(codes) <= 1:
                    candidate = page_receipts([(0.0, line) for line in layer], codes)
                    candidates.append(candidate)
                    if not candidate[0][0]["issues"]:
                        break
                rows = ocr_rows(ImageOps.autocontrast(rendered), tesseract)
                candidate = page_receipts(rows, codes)
                candidates.append(candidate)
                if all(not receipt["issues"] for receipt, _ in candidate):
                    break
            def score(candidate):
                return (
                    sum(qr is not None for _, qr in candidate),
                    sum(not value["issues"] for value, _ in candidate),
                    -sum(len(value["issues"]) for value, _ in candidate),
                )
            for receipt, qr in max(candidates, key=score):
                if qr:
                    previous = seen.get(qr.identity)
                    if previous is not None:
                        merge_duplicate(previous, receipt)
                        continue
                    seen[qr.identity] = receipt
                receipt_id = f"r{len(receipts) + 1}"
                receipt["id"] = receipt_id
                receipt["status"] = "needs_review" if receipt["issues"] else "ready"
                for idx, item in enumerate(receipt["items"], 1):
                    item["id"] = f"{receipt_id}-{idx}"
                receipts.append(receipt)
    return {"schema_version": 1, "currency": "RUB", "receipts": receipts}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf", type=Path)
    parser.add_argument("--tesseract", default="tesseract", help="trusted Tesseract executable")
    args = parser.parse_args()
    try:
        result = extract(args.pdf, args.tesseract)
    except ExtractionError as error:
        print(str(error), file=sys.stderr)
        return 1
    except Exception:
        print("receipt_extraction_failed", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
