"""Generate sample purchase orders, invoices, bank statements, and a
scanned-style invoice image for demoing the reconciliation agent.

Run:  python generate_sample_data.py
"""

from __future__ import annotations

import csv
import random
from datetime import date, timedelta
from pathlib import Path

from fpdf import FPDF

DATA = Path("data")
POS = DATA / "sample_pos"
INVOICES = DATA / "sample_invoices"
STATEMENTS = DATA / "sample_statements"


def make_pdf(path: Path, title: str, lines: list[str]) -> None:
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 14)
    pdf.cell(0, 10, title, new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "", 11)
    for line in lines:
        pdf.cell(0, 7, line, new_x="LMARGIN", new_y="NEXT")
    path.parent.mkdir(parents=True, exist_ok=True)
    pdf.output(str(path))


def write_invoice_csv(path: Path, rows: list[list[str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        csv.writer(f).writerows(rows)


def generate() -> None:
    random.seed(42)
    base = date(2024, 3, 1)

    # ---- Purchase orders (PDF) ----
    make_pdf(POS / "PO-1001.pdf", "PURCHASE ORDER PO-1001", [
        "Vendor: Acme Office Supplies Inc",
        f"Date: {(base).isoformat()}",
        "",
        "Item                          Qty    Unit Price    Amount",
        "Printer Paper A4              10     45.00        450.00",
        "Toner Cartridge Black         4     80.00        320.00",
        "",
        "Subtotal: 770.00",
        "Tax: 61.60",
        "Total: 831.60",
    ])
    make_pdf(POS / "PO-1002.pdf", "PURCHASE ORDER PO-1002", [
        "Vendor: Northgate Software Ltd",
        f"Date: {(base + timedelta(days=5)).isoformat()}",
        "",
        "Item                          Qty    Unit Price    Amount",
        "SaaS License Annual           1     1200.00      1200.00",
        "",
        "Subtotal: 1200.00",
        "Tax: 96.00",
        "Total: 1296.00",
    ])
    make_pdf(POS / "PO-1003.pdf", "PURCHASE ORDER PO-1003", [
        "Vendor: Vertex Logistics Group",
        f"Date: {(base + timedelta(days=10)).isoformat()}",
        "",
        "Item                          Qty    Unit Price    Amount",
        "Freight Shipping Q1           1     2500.00      2500.00",
        "",
        "Subtotal: 2500.00",
        "Tax: 200.00",
        "Total: 2700.00",
    ])

    # ---- Invoices ----
    # 1. Clean match to PO-1001 (CSV invoice)
    write_invoice_csv(INVOICES / "INV-5001.csv", [
        ["Invoice Number", "INV-5001"],
        ["Vendor", "Acme Office Supplies Inc"],
        ["Date", (base + timedelta(days=20)).isoformat()],
        ["PO Number", "PO-1001"],
        ["Item", "Qty", "Unit Price", "Amount"],
        ["Printer Paper A4", "10", "45.00", "450.00"],
        ["Toner Cartridge Black", "4", "80.00", "320.00"],
        ["Subtotal", "", "", "770.00"],
        ["Tax", "", "", "61.60"],
        ["Amount Due", "", "", "831.60"],
    ])
    # 2. Amount mismatch: billed more than PO-1002 authorized
    write_invoice_csv(INVOICES / "INV-5002.csv", [
        ["Invoice Number", "INV-5002"],
        ["Vendor", "Northgate Software Ltd"],
        ["Date", (base + timedelta(days=25)).isoformat()],
        ["PO Number", "PO-1002"],
        ["Item", "Qty", "Unit Price", "Amount"],
        ["SaaS License Annual", "1", "1450.00", "1450.00"],
        ["Subtotal", "", "", "1450.00"],
        ["Tax", "", "", "116.00"],
        ["Amount Due", "", "", "1566.00"],
    ])
    # 3. Duplicate of INV-5001 (same vendor/number/total/date) submitted twice
    write_invoice_csv(INVOICES / "INV-5001-copy.csv", [
        ["Invoice Number", "INV-5001"],
        ["Vendor", "Acme Office Supplies Inc"],
        ["Date", (base + timedelta(days=20)).isoformat()],
        ["PO Number", "PO-1001"],
        ["Item", "Qty", "Unit Price", "Amount"],
        ["Printer Paper A4", "10", "45.00", "450.00"],
        ["Toner Cartridge Black", "4", "80.00", "320.00"],
        ["Subtotal", "", "", "770.00"],
        ["Tax", "", "", "61.60"],
        ["Amount Due", "", "", "831.60"],
    ])
    # 4. No PO reference (off-contract purchase)
    write_invoice_csv(INVOICES / "INV-5003.csv", [
        ["Invoice Number", "INV-5003"],
        ["Vendor", "Corner Cafe"],
        ["Date", (base + timedelta(days=28)).isoformat()],
        ["Item", "Qty", "Unit Price", "Amount"],
        ["Team Lunch", "1", "180.00", "180.00"],
        ["Amount Due", "", "", "180.00"],
    ])
    # 5. Amount outlier: huge invoice from a normally-small vendor
    write_invoice_csv(INVOICES / "INV-5004.csv", [
        ["Invoice Number", "INV-5004"],
        ["Vendor", "Corner Cafe"],
        ["Date", (base + timedelta(days=30)).isoformat()],
        ["Item", "Qty", "Unit Price", "Amount"],
        ["Catering Event", "1", "4200.00", "4200.00"],
        ["Amount Due", "", "", "4200.00"],
    ])

    # 6. Scanned-style invoice image (OCR demo) — rendered as PNG
    try:
        from PIL import Image, ImageDraw, ImageFont

        img = Image.new("RGB", (700, 420), color=(245, 240, 230))
        draw = ImageDraw.Draw(img)
        try:
            font = ImageFont.truetype("arial.ttf", 20)
            small = ImageFont.truetype("arial.ttf", 16)
        except OSError:
            font = ImageFont.load_default(size=20)
            small = ImageFont.load_default(size=16)
        lines = [
            ("RECEIPT #R-900", font),
            ("Vendor: Summit Print Shop", small),
            (f"Date: {(base + timedelta(days=33)).isoformat()}", small),
            ("PO Number: PO-1003", small),
            ("Freight Shipping Q1   1   2500.00   2500.00", small),
            ("Subtotal: 2500.00", small),
            ("Tax: 200.00", small),
            ("Amount Due: 2700.00", font),
        ]
        y = 30
        for text, f in lines:
            draw.text((40, y), text, fill=(30, 30, 30), font=f)
            y += 42
        INVOICES.mkdir(parents=True, exist_ok=True)
        img.save(INVOICES / "receipt_R900.png")
    except Exception as exc:  # pragma: no cover
        print(f"Skipped image receipt: {exc}")

    # ---- Bank statement (CSV) ----
    stmt_date = base + timedelta(days=40)
    write_invoice_csv(STATEMENTS / "bank_statement_march.csv", [
        ["Date", "Description", "Amount"],
        [(base + timedelta(days=45)).isoformat(), "PAYMENT Acme Office Supplies INV-5001", "-831.60"],
        [(base + timedelta(days=46)).isoformat(), "PAYMENT Northgate Software INV-5002", "-1566.00"],
        [(stmt_date.isoformat()), "PAYMENT Summit Print Shop freight", "-2700.00"],
        [(stmt_date.isoformat()), "PAYMENT Vertex Logistics Group invoice", "-9800.00"],
        [(stmt_date.isoformat()), "INTEREST CREDIT", "12.44"],
    ])

    print("Sample data generated under data/")


if __name__ == "__main__":
    generate()