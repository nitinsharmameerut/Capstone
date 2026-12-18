"""Auto-draft follow-up emails to vendors for disputed items.

Generates plain, professional email drafts (saved as .txt files) for
invoices with disputes or mismatches. Drafts are never sent
automatically — a human reviews and sends them.
"""

from __future__ import annotations

from pathlib import Path

from .models import MatchResult, Severity

_TEMPLATES = {
    "AMOUNT_MISMATCH": (
        "Subject: Question about invoice {doc_number} — amount differs from our purchase order\n\n"
        "Hello {vendor} team,\n\n"
        "Thank you for invoice {doc_number} dated {date}. During reconciliation we noticed the "
        "invoice total of ${invoice_total:,.2f} differs from the ${po_total:,.2f} authorized on "
        "purchase order {po_number} (a difference of ${difference:,.2f}).\n\n"
        "Could you please confirm whether any items or prices changed since the order was placed, "
        "or send a corrected invoice if this was issued in error? We want to resolve this quickly "
        "so we can process payment.\n\n"
        "Best regards,\nAccounts Payable"
    ),
    "LINE_ITEM_MISMATCH": (
        "Subject: Clarification needed on line items in invoice {doc_number}\n\n"
        "Hello {vendor} team,\n\n"
        "We are reviewing invoice {doc_number} and some line-item amounts do not match our "
        "purchase order {po_number}. Specifically: {item_details}.\n\n"
        "Could you confirm the correct quantities and unit prices? Once confirmed we will "
        "process the invoice.\n\n"
        "Best regards,\nAccounts Payable"
    ),
    "VENDOR_MISMATCH": (
        "Subject: Vendor verification for invoice {doc_number}\n\n"
        "Hello,\n\n"
        "Invoice {doc_number} was submitted under {vendor}, but our purchase order {po_number} "
        "was issued to a different entity. Before we can process payment, please confirm the "
        "correct billing entity and remittance details for this invoice.\n\n"
        "Best regards,\nAccounts Payable"
    ),
    "NO_PO_FOUND": (
        "Subject: Purchase order confirmation for invoice {doc_number}\n\n"
        "Hello {vendor} team,\n\n"
        "We received invoice {doc_number} for ${invoice_total:,.2f} but could not locate a "
        "corresponding purchase order on our side. Could you confirm the order reference or "
        "contact person who placed this order so we can validate it internally?\n\n"
        "Best regards,\nAccounts Payable"
    ),
}

_DEFAULT_TEMPLATE = (
    "Subject: Question about invoice {doc_number}\n\n"
    "Hello {vendor} team,\n\n"
    "We are reviewing invoice {doc_number} dated {date} for ${invoice_total:,.2f} and have a "
    "question before we can process payment: {reason}.\n\n"
    "Could you please clarify? We appreciate your help resolving this.\n\n"
    "Best regards,\nAccounts Payable"
)


def _fmt_date(d) -> str:
    return d.isoformat() if d else "the date shown on the invoice"


def draft_email_for_result(result: MatchResult) -> str | None:
    """Return an email draft for the most severe dispute on a match result."""
    disputes = [
        e
        for e in result.exceptions
        if e.code in _TEMPLATES and e.severity in (Severity.WARNING, Severity.CRITICAL)
    ]
    if not disputes:
        return None

    dispute = max(disputes, key=lambda e: e.severity == Severity.CRITICAL)
    template = _TEMPLATES.get(dispute.code, _DEFAULT_TEMPLATE)

    invoice = result.invoice
    po = result.purchase_order
    fields = {
        "vendor": invoice.vendor or "Valued Partner",
        "doc_number": invoice.doc_number or invoice.doc_id,
        "date": _fmt_date(invoice.date),
        "invoice_total": invoice.total,
        "po_number": po.doc_number if po else "(unknown)",
        "po_total": po.total if po else 0.0,
        "difference": abs(invoice.total - (po.total if po else 0.0)),
        "reason": dispute.message,
        "item_details": "; ".join(
            f"{k}: invoice ${v.get('invoice_amount', 0):,.2f} vs PO ${v.get('po_amount', 0):,.2f}"
            for k, v in [(d["item"], d) for d in [dispute.details]]
        )
        if dispute.details.get("item")
        else "see attached invoice",
    }
    return template.format(**fields)


def save_drafts(results: list[MatchResult], out_dir: str | Path = "output/email_drafts") -> list[Path]:
    """Write email drafts for all disputed invoices; returns saved paths."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    saved: list[Path] = []
    for result in results:
        draft = draft_email_for_result(result)
        if draft is None:
            continue
        safe_vendor = (result.invoice.vendor or "vendor").lower()
        safe_vendor = "".join(c if c.isalnum() else "_" for c in safe_vendor)[:30]
        safe_num = "".join(c if c.isalnum() else "_" for c in (result.invoice.doc_number or result.invoice.doc_id))[:30]
        path = out_dir / f"dispute_{safe_vendor}_{safe_num}.txt"
        path.write_text(draft, encoding="utf-8")
        saved.append(path)
    return saved