"""Tests for extraction, matching, anomaly detection, routing, and email drafts."""

from datetime import date

import pytest

from recon_agent.extractor import extract_document, parse_bank_statement
from recon_agent.anomaly import detect_amount_anomalies, detect_duplicates
from recon_agent.matching import (
    MatchConfig,
    compare_invoice_to_po,
    find_bank_transactions,
    find_purchase_order,
    three_way_match,
    vendor_similarity,
)
from recon_agent.models import (
    BankTransaction,
    Document,
    DocType,
    Severity,
)
from recon_agent.routing import ApprovalQueue
from recon_agent.email_drafts import draft_email_for_result


# ---------- fixtures ----------

def make_doc(doc_id, doc_type, vendor="", doc_number="", po_ref="", total=0.0,
             date_=None, items=None, conf=1.0):
    return Document(
        doc_id=doc_id, doc_type=doc_type, source_path="test", source_format="csv",
        vendor=vendor, doc_number=doc_number, po_reference=po_ref,
        date=date_, total=total, line_items=items or [], extraction_confidence=conf,
    )


INVOICE_TEXT = """Invoice Number: INV-7001
Vendor: Acme Office Supplies Inc
Date: 2024-03-21
PO Number: PO-2001
Printer Paper A4 10 45.00 450.00
Toner Cartridge Black 4 80.00 320.00
Subtotal: 770.00
Tax: 61.60
Amount Due: 831.60"""

PO_TEXT = """PURCHASE ORDER PO-2001
Vendor: Acme Office Supplies Inc
Date: 2024-03-01
Printer Paper A4 10 45.00 450.00
Toner Cartridge Black 4 80.00 320.00
Subtotal: 770.00
Tax: 61.60
Total: 831.60"""


# ---------- extraction ----------

def test_extract_invoice_fields():
    doc = extract_document(INVOICE_TEXT, DocType.INVOICE, "inv.txt", "text", "INV-7001")
    assert doc.vendor == "Acme Office Supplies Inc"
    assert doc.doc_number == "INV-7001"
    assert doc.po_reference == "PO-2001"
    assert doc.date == date(2024, 3, 21)
    assert doc.total == pytest.approx(831.60)
    assert len(doc.line_items) == 2
    assert doc.extraction_confidence >= 0.8


def test_extract_po_title_and_total():
    doc = extract_document(PO_TEXT, DocType.PURCHASE_ORDER, "po.txt", "text", "PO-2001")
    assert doc.doc_number == "PO-2001"
    assert doc.vendor == "Acme Office Supplies Inc"
    # Must not mistake the Subtotal line for the total.
    assert doc.total == pytest.approx(831.60)


def test_parse_bank_statement_rows():
    text = (
        "Date | Description | Amount\n"
        "2024-04-05 | PAYMENT Acme INV-7001 | -831.60\n"
        "2024-04-06 | INTEREST CREDIT | 12.44\n"
    )
    rows = parse_bank_statement(text, "stmt.csv", "csv")
    assert len(rows) == 2
    assert rows[0]["amount"] == pytest.approx(-831.60)
    assert rows[0]["date"] == date(2024, 4, 5)
    assert rows[1]["amount"] == pytest.approx(12.44)


# ---------- matching ----------

def test_find_purchase_order_by_reference():
    inv = make_doc("I1", DocType.INVOICE, vendor="Acme Office Supplies Inc",
                   doc_number="INV-7001", po_ref="PO-2001", total=831.60)
    po = make_doc("P1", DocType.PURCHASE_ORDER, vendor="Acme Office Supplies Inc",
                  doc_number="PO-2001", total=831.60)
    found, conf = find_purchase_order(inv, [po], MatchConfig())
    assert found is po
    assert conf > 0.7


def test_vendor_similarity():
    assert vendor_similarity("Acme Office Supplies Inc", "Acme Office Supplies Inc") == 1.0
    assert vendor_similarity("Acme", "") == 0.0
    assert vendor_similarity("Acme Office", "Northgate Software") < 0.2


def test_amount_mismatch_exception():
    inv = make_doc("I1", DocType.INVOICE, vendor="Northgate Software Ltd",
                   doc_number="INV-2", total=1566.00, po_ref="PO-2")
    po = make_doc("P1", DocType.PURCHASE_ORDER, vendor="Northgate Software Ltd",
                  doc_number="PO-2", total=1296.00)
    exceptions = compare_invoice_to_po(inv, po, MatchConfig())
    codes = [e.code for e in exceptions]
    assert "AMOUNT_MISMATCH" in codes
    mismatch = next(e for e in exceptions if e.code == "AMOUNT_MISMATCH")
    assert "366" in mismatch.message or "$270" in mismatch.message or "270.00" in mismatch.message
    assert mismatch.severity == Severity.CRITICAL


def test_bank_transaction_matching_by_reference():
    inv = make_doc("I1", DocType.INVOICE, vendor="Acme Office Supplies Inc",
                   doc_number="INV-7001", total=831.60, date_=date(2024, 3, 21))
    txn = BankTransaction(txn_id="T1", date=date(2024, 4, 5),
                          description="PAYMENT Acme Office Supplies INV-7001",
                          amount=-831.60)
    found = find_bank_transactions(inv, [txn], MatchConfig())
    assert found == [txn]


def test_three_way_match_clean_invoice_is_matched():
    inv = make_doc("I1", DocType.INVOICE, vendor="Acme", doc_number="INV-1",
                   po_ref="PO-1", total=100.0, date_=date(2024, 3, 1))
    po = make_doc("P1", DocType.PURCHASE_ORDER, vendor="Acme", doc_number="PO-1", total=100.0)
    txn = BankTransaction(txn_id="T1", date=date(2024, 3, 20),
                          description="PAYMENT Acme INV-1", amount=-100.0)
    results = three_way_match([inv], [po], [txn])
    assert results[0].status.value == "matched"
    assert not results[0].needs_human_review


def test_three_way_match_no_po_routes_to_review():
    inv = make_doc("I1", DocType.INVOICE, vendor="Corner Cafe", doc_number="INV-9", total=180.0)
    results = three_way_match([inv], [], [])
    assert results[0].needs_human_review
    assert any(e.code == "NO_PO_FOUND" for e in results[0].exceptions)


def test_low_extraction_confidence_routes_to_review():
    inv = make_doc("I1", DocType.INVOICE, vendor="X", doc_number="INV-1",
                   total=50.0, conf=0.3)
    po = make_doc("P1", DocType.PURCHASE_ORDER, vendor="X", doc_number="PO-1", total=50.0)
    results = three_way_match([inv], [po], [])
    assert results[0].needs_human_review
    assert any(e.code == "LOW_EXTRACTION_CONFIDENCE" for e in results[0].exceptions)


# ---------- anomalies ----------

def test_detect_exact_duplicates():
    a = make_doc("I1", DocType.INVOICE, vendor="Acme", doc_number="INV-1", total=100.0, date_=date(2024, 1, 1))
    b = make_doc("I2", DocType.INVOICE, vendor="Acme", doc_number="INV-1", total=100.0, date_=date(2024, 1, 1))
    exceptions = detect_duplicates([a, b])
    assert len(exceptions) >= 1
    assert exceptions[0].code == "DUPLICATE_INVOICE"
    assert exceptions[0].severity == Severity.CRITICAL


def test_detect_amount_outlier():
    docs = []
    for i in range(6):
        docs.append(make_doc(f"I{i}", DocType.INVOICE, vendor="Corner Cafe",
                             doc_number=f"INV-{i}", total=50.0 + i))
    docs.append(make_doc("I99", DocType.INVOICE, vendor="Corner Cafe",
                         doc_number="INV-99", total=4200.0))
    exceptions = detect_amount_anomalies(docs)
    assert any(e.code == "AMOUNT_OUTLIER" and e.doc_ids == ["I99"] for e in exceptions)


# ---------- routing ----------

def test_approval_queue_roundtrip(tmp_path):
    path = tmp_path / "queue.json"
    queue = ApprovalQueue(path)
    inv = make_doc("I1", DocType.INVOICE, vendor="Corner Cafe", doc_number="INV-9", total=180.0)
    from recon_agent.models import MatchResult
    result = MatchResult(invoice=inv, needs_human_review=True, review_reason="No PO")
    item = queue.route(result)
    assert item is not None
    queue.save()

    reloaded = ApprovalQueue(path)
    assert len(reloaded.pending()) == 1
    from recon_agent.models import ApprovalDecision
    reloaded.decide(item.item_id, ApprovalDecision.APPROVED, decided_by="alice")
    assert ApprovalQueue(path).pending() == []


# ---------- email drafts ----------

def test_draft_email_for_amount_dispute():
    inv = make_doc("I1", DocType.INVOICE, vendor="Northgate Software Ltd",
                   doc_number="INV-2", total=1566.00, date_=date(2024, 3, 25))
    po = make_doc("P1", DocType.PURCHASE_ORDER, vendor="Northgate Software Ltd",
                  doc_number="PO-2", total=1296.00)
    from recon_agent.models import Exception, MatchResult
    result = MatchResult(
        invoice=inv, purchase_order=po,
        exceptions=[Exception(
            code="AMOUNT_MISMATCH", severity=Severity.CRITICAL,
            message="amount differs", doc_ids=["I1", "P1"],
            details={"invoice_total": 1566.0, "po_total": 1296.0, "difference": 270.0},
        )],
    )
    draft = draft_email_for_result(result)
    assert draft is not None
    assert "Northgate Software Ltd" in draft
    assert "INV-2" in draft
    assert "PO-2" in draft


def test_no_draft_when_clean():
    inv = make_doc("I1", DocType.INVOICE, vendor="Acme", doc_number="INV-1", total=100.0)
    from recon_agent.models import MatchResult
    assert draft_email_for_result(MatchResult(invoice=inv)) is None