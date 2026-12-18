"""Structured data extraction from messy document text.

Uses regex heuristics (no external LLM required) to pull vendor names,
document numbers, PO references, dates, totals, and line items out of
raw parsed text. Extraction confidence is reported so downstream logic
can route low-confidence parses to a human.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Optional

from .models import Document, DocType, LineItem

_MONEY = r"[-+]?\$?\s*([0-9][0-9,]*\.?[0-9]*)"

_DATE_PATTERNS = [
    (re.compile(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b"), (1, 2, 3)),  # ISO
    (re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b"), (3, 1, 2)),  # US m/d/Y
    (re.compile(r"\b(\d{1,2})-([A-Za-z]{3,9})-(\d{4})\b"), None),  # 12-Mar-2024
]

_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}


def _to_float(raw: str) -> float:
    return float(raw.replace(",", "").replace("$", "").strip())


def _extract_date(text: str) -> Optional[date]:
    for pattern, groups in _DATE_PATTERNS:
        m = pattern.search(text)
        if m:
            try:
                if groups:
                    y, mo, d = (int(m.group(i)) for i in groups)
                else:
                    d = int(m.group(1))
                    mo = _MONTHS.get(m.group(2)[:3].lower(), 0)
                    y = int(m.group(3))
                    if mo == 0:
                        continue
                return date(y, mo, d)
            except (ValueError, TypeError):
                continue
    return None


def _extract_labeled(text: str, labels: list[str]) -> Optional[str]:
    """Find 'Label: value' or 'Label #value' patterns.

    Handles both inline text ('PO Number: PO-1001') and pipe-delimited CSV
    rows ('PO Number | PO-1001'). The value ends at a pipe or line end.
    """
    for label in sorted(labels, key=len, reverse=True):
        # Inline form: require a colon or '#' so bare words like "purchase order"
        # inside a title ("PURCHASE ORDER PO-1001") are not treated as labels.
        # The value must not start with a digit (that would be a money label
        # like "Subtotal: 770.00" matching the shorter label "total").
        inline = re.compile(
            rf"{re.escape(label)}\s*[:#]\s*([A-Za-z][A-Za-z0-9 ._&'/-]{{1,60}}?)(?=\s*\||\s*$)",
            re.IGNORECASE | re.MULTILINE,
        )
        m = inline.search(text)
        if m:
            return m.group(1).strip(" .-")
        # Pipe-delimited form: label cell followed by the value cell.
        row = re.compile(
            rf"^{re.escape(label)}\s*\|\s*([A-Za-z0-9][A-Za-z0-9 ._&'/-]{{1,60}}?)\s*(?:\||$)",
            re.IGNORECASE | re.MULTILINE,
        )
        m = row.search(text)
        if m:
            return m.group(1).strip(" .-")
    return None


def _extract_money_after(text: str, labels: list[str]) -> Optional[float]:
    """Find a labeled amount. Handles both 'Total: 123.45' and pipe-delimited
    CSV rows like 'Amount Due |  |  | 831.60' (value in a later cell).

    A label only matches when it stands alone at the start of a line (or after
    a pipe), so 'total' never matches inside 'Subtotal: 770.00'.
    """
    for label in sorted(labels, key=len, reverse=True):
        # Inline form: label at line start, followed by the amount.
        inline = re.compile(
            rf"(?:^|\|)\s*{re.escape(label)}\s*[:#]?\s*[-+]?\$?\s*([0-9][0-9,]*\.?[0-9]*)",
            re.IGNORECASE | re.MULTILINE,
        )
        m = inline.search(text)
        if m:
            try:
                return _to_float(m.group(1))
            except ValueError:
                pass
        # Pipe-delimited form: label cell, then the last numeric cell on the line.
        row = re.compile(
            rf"(?:^|\|)\s*{re.escape(label)}\s*(?:\|[^|]*)*\|\s*[-+]?\$?\s*([0-9][0-9,]*\.?[0-9]*)\s*(?:\||$)",
            re.IGNORECASE | re.MULTILINE,
        )
        m = row.search(text)
        if m:
            try:
                return _to_float(m.group(1))
            except ValueError:
                continue
    return None


def _extract_vendor(text: str) -> tuple[str, float]:
    """Vendor is usually after 'Vendor:'/'From:'/'Sold by:', else the first text line."""
    labeled = _extract_labeled(text, ["vendor", "supplier", "sold by", "merchant", "from"])
    if labeled and len(labeled) > 2:
        # Strip a leading label remnant like "Vendor: Acme" -> "Acme".
        labeled = re.sub(r"^(vendor|supplier|sold by|merchant|from)\s*[:#]?\s*", "", labeled, flags=re.IGNORECASE).strip()
        if labeled:
            return labeled, 0.9
    for line in text.splitlines():
        # CSV rows may be pipe-delimited: take the value cell after a vendor-ish label.
        if "|" in line:
            cells = [c.strip() for c in line.split("|")]
            for i, cell in enumerate(cells[:-1]):
                if re.search(r"^(vendor|supplier|merchant)$", cell, re.IGNORECASE):
                    value = cells[i + 1].strip()
                    if value:
                        return value[:60], 0.9
            continue
        line = line.strip()
        if len(line) < 3:
            continue
        if re.search(r"(invoice|receipt|statement|purchase order|date|total|page)", line, re.IGNORECASE):
            continue
        # Skip lines that are mostly numbers (addresses, phone numbers).
        digits = sum(c.isdigit() for c in line)
        if digits / max(len(line), 1) < 0.4:
            return line[:60], 0.6
    return "", 0.2


def _extract_line_items(text: str) -> list[LineItem]:
    """Parse 'description  qty  unit_price  amount' style rows.

    Handles both space-separated text and pipe-delimited CSV rows.
    """
    items: list[LineItem] = []
    skip = re.compile(r"(subtotal|total|tax|vat|amount due|balance|qty|unit price|amount)", re.IGNORECASE)

    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue

        if "|" in line:
            cells = [c.strip() for c in line.split("|")]
            if len(cells) < 3 or skip.search(cells[0]):
                continue
            try:
                qty = float(cells[1])
            except ValueError:
                continue
            unit = 0.0
            amount = 0.0
            if len(cells) >= 4:
                try:
                    unit = _to_float(cells[2])
                    amount = _to_float(cells[3])
                except ValueError:
                    continue
            elif len(cells) == 3:
                try:
                    amount = _to_float(cells[2])
                except ValueError:
                    continue
            if amount <= 0:
                continue
            items.append(LineItem(description=cells[0], quantity=qty, unit_price=unit, amount=amount))
            continue

        row_pattern = re.compile(
            r"^(?P<desc>[A-Za-z][A-Za-z0-9 ._/&'-]{2,50}?)\s+"
            r"(?P<qty>\d+(?:\.\d+)?)\s+"
            r"(?:\$?\s*(?P<unit>\d[\d,]*\.?\d*)\s+)?"
            r"(?:\$?\s*(?P<amount>\d[\d,]*\.?\d*))?\s*$"
        )
        m = row_pattern.match(line)
        if not m:
            continue
        desc = m.group("desc").strip()
        if skip.search(desc):
            continue
        qty = float(m.group("qty"))
        unit = _to_float(m.group("unit")) if m.group("unit") else 0.0
        amount = _to_float(m.group("amount")) if m.group("amount") else round(qty * unit, 2)
        if amount <= 0:
            continue
        items.append(LineItem(description=desc, quantity=qty, unit_price=unit, amount=amount))
    return items


def extract_document(
    raw_text: str,
    doc_type: DocType,
    source_path: str,
    source_format: str,
    doc_id: str,
) -> Document:
    """Extract structured fields from raw parsed text."""
    warnings: list[str] = []

    vendor, vendor_conf = _extract_vendor(raw_text)
    doc_number = _extract_labeled(
        raw_text,
        ["invoice number", "invoice no", "inv no", "invoice #", "inv #", "receipt no", "receipt number", "order number"],
    ) or ""
    if not doc_number:
        # Titles like "PURCHASE ORDER PO-1001" or "RECEIPT #R-900": take the id token.
        m = re.search(
            r"(?:purchase order|invoice|receipt|bill)\s*[:#]?\s*([A-Z]{0,4}[-_]?\d[\w-]*)",
            raw_text,
            re.IGNORECASE,
        )
        if m:
            doc_number = m.group(1)
    po_reference = _extract_labeled(raw_text, ["po number", "po #", "p.o. number", "purchase order", "po ref", "order ref"]) or ""
    # A PO reference should look like a PO id, not a document title.
    if po_reference and not re.search(r"(PO|order)\s*[-#]?\s*\d+", po_reference, re.IGNORECASE):
        po_reference = ""
    doc_date = _extract_date(raw_text)

    total = _extract_money_after(
        raw_text,
        ["amount due", "total due", "grand total", "total amount", "total"],
    )
    subtotal = _extract_money_after(raw_text, ["subtotal", "sub total", "net amount"])
    tax = _extract_money_after(raw_text, ["sales tax", "tax", "vat", "gst"])
    # If no explicit total was found but subtotal + tax are, derive it.
    if total is None and subtotal and tax:
        total = round(subtotal + tax, 2)
        warnings.append("Total derived as subtotal + tax.")
    # Sanity check: a total far below the sum of parsed line items is likely
    # a mis-parsed label (e.g. 'Subtotal' picked up as 'Total'). Prefer the
    # line-item sum when it is clearly larger.
    line_items = _extract_line_items(raw_text)
    line_sum = round(sum(li.amount for li in line_items), 2)
    if total and line_sum > total * 1.5:
        warnings.append(f"Extracted total ${total:,.2f} looks too low vs line items ${line_sum:,.2f}; using line-item sum.")
        total = line_sum

    if doc_date is None:
        warnings.append("No date found in document.")
    if not vendor:
        warnings.append("Could not identify vendor name.")
    if not doc_number:
        warnings.append("Could not identify document number.")

    # Confidence: average of the individual field confidences, penalized by warnings.
    has_explicit_total = _extract_money_after(
        raw_text, ["amount due", "total due", "grand total", "total amount", "total"]
    ) is not None
    field_confs = [
        vendor_conf,
        0.9 if doc_number else 0.3,
        0.9 if doc_date else 0.3,
        0.9 if has_explicit_total else 0.3,
    ]
    confidence = round(sum(field_confs) / len(field_confs), 2)
    if source_format == "image":
        confidence = round(confidence * 0.85, 2)  # OCR is noisier than digital text
        warnings.append("Parsed via OCR; confidence reduced.")

    return Document(
        doc_id=doc_id,
        doc_type=doc_type,
        source_path=source_path,
        source_format=source_format,
        vendor=vendor,
        doc_number=doc_number,
        po_reference=po_reference,
        date=doc_date,
        subtotal=subtotal if subtotal is not None else 0.0,
        tax=tax if tax is not None else 0.0,
        total=total,
        line_items=line_items,
        raw_text=raw_text,
        extraction_confidence=confidence,
        warnings=warnings,
    )


def parse_bank_statement(raw_text: str, source_path: str, source_format: str) -> list[dict]:
    """Parse bank-statement rows into transaction dicts.

    Handles both pipe-delimited normalized CSV rows and free-form text lines.
    """
    transactions: list[dict] = []
    for idx, line in enumerate(raw_text.splitlines()):
        line = line.strip()
        if not line:
            continue
        if "|" in line:
            cells = [c.strip() for c in line.split("|")]
            if len(cells) < 3:
                continue
            lowered = [c.lower() for c in cells]
            if any(k in lowered[0] for k in ("date", "txn_date")) and any(
                "amount" in c or "value" in c for c in lowered
            ):
                continue  # header row
            txn_date = _extract_date(line)
            try:
                amount = _to_float(cells[-1])
            except ValueError:
                continue
            description = cells[1] if len(cells) > 2 else cells[0]
            transactions.append(
                {
                    "txn_id": f"TXN-{idx:04d}",
                    "date": txn_date,
                    "description": description,
                    "amount": amount,
                }
            )
        else:
            # Free-form: try to find a trailing amount and a leading date.
            m = re.search(rf"({_MONEY})\s*$", line)
            if not m:
                continue
            txn_date = _extract_date(line)
            try:
                amount = _to_float(m.group(1))
            except ValueError:
                continue
            description = line[: m.start()].strip(" -|")
            transactions.append(
                {
                    "txn_id": f"TXN-{idx:04d}",
                    "date": txn_date,
                    "description": description[:80],
                    "amount": amount,
                }
            )
    return transactions