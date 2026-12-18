"""Three-way match engine: purchase order <-> invoice <-> bank statement.

Matching proceeds in stages:
1. Link invoices to POs by explicit PO reference (or fuzzy vendor+amount fallback).
2. Compare invoice totals/line items against the PO within tolerances.
3. Link invoices to bank statement transactions by amount + vendor/date proximity.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from .models import (
    BankTransaction,
    Document,
    DocType,
    Exception,
    MatchResult,
    MatchStatus,
    Severity,
)

# Tolerances (configurable).
AMOUNT_TOLERANCE_PCT = 0.02  # 2% amount variance is acceptable
AMOUNT_TOLERANCE_ABS = 1.00  # ...or $1 absolute
DATE_WINDOW_DAYS = 45  # bank payment must be within this window of invoice date
VENDOR_SIMILARITY_THRESHOLD = 0.6


@dataclass
class MatchConfig:
    amount_tolerance_pct: float = AMOUNT_TOLERANCE_PCT
    amount_tolerance_abs: float = AMOUNT_TOLERANCE_ABS
    date_window_days: int = DATE_WINDOW_DAYS
    vendor_similarity_threshold: float = VENDOR_SIMILARITY_THRESHOLD


def _amounts_close(a: float, b: float, cfg: MatchConfig) -> bool:
    return abs(a - b) <= max(cfg.amount_tolerance_abs, abs(b) * cfg.amount_tolerance_pct)


def vendor_similarity(a: str, b: str) -> float:
    """Cheap token-based similarity in [0, 1]."""
    if not a or not b:
        return 0.0
    ta = {t for t in a.lower().replace(",", " ").split() if len(t) > 2}
    tb = {t for t in b.lower().replace(",", " ").split() if len(t) > 2}
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def find_purchase_order(invoice: Document, pos: list[Document], cfg: MatchConfig) -> tuple[Document | None, float]:
    """Find the best PO for an invoice. Returns (po, confidence)."""
    candidates: list[tuple[float, Document]] = []
    for po in pos:
        score = 0.0
        # Explicit PO reference on the invoice is the strongest signal.
        if invoice.po_reference and po.doc_number:
            if invoice.po_reference.lower() in po.doc_number.lower() or po.doc_number.lower() in invoice.po_reference.lower():
                score += 0.7
        # Amount sanity: invoice should not wildly exceed the PO. Vendor
        # similarity is only weighted when the PO vendor was parsed with
        # confidence, so a mis-typed document does not distort the score.
        if po.total > 0 and invoice.total > 0:
            if invoice.total <= po.total * (1 + cfg.amount_tolerance_pct):
                score += 0.1
        if po.vendor:
            score += 0.2 * vendor_similarity(invoice.vendor, po.vendor)
        if score > 0.15:
            candidates.append((score, po))
    if not candidates:
        return None, 0.0
    candidates.sort(key=lambda c: c[0], reverse=True)
    best_score, best_po = candidates[0]
    # Ambiguity: two close candidates means we are not sure.
    if len(candidates) > 1 and abs(candidates[0][0] - candidates[1][0]) < 0.15:
        return best_po, round(min(best_score, 0.6), 2)
    return best_po, round(min(best_score, 1.0), 2)


def find_bank_transactions(
    invoice: Document, txns: list[BankTransaction], cfg: MatchConfig
) -> list[BankTransaction]:
    """Find bank payments that plausibly settle this invoice.

    A transaction matches when the amount agrees (within tolerance) and at
    least one corroborating signal exists: the invoice/doc number or vendor
    name appears in the description, or the payment date is close to the
    invoice date.
    """
    matches: list[BankTransaction] = []
    invoice_tokens = {
        t.lower()
        for t in (invoice.doc_number, invoice.doc_id, invoice.vendor)
        if t and len(t) > 2
    }
    for txn in txns:
        if txn.matched_doc_id is not None:
            continue  # already claimed by another invoice
        if txn.amount >= 0:
            continue  # credits are not payments
        if not _amounts_close(abs(txn.amount), invoice.total, cfg):
            continue

        desc_lower = txn.description.lower()
        ref_hit = any(tok in desc_lower for tok in invoice_tokens)
        date_ok = bool(
            invoice.date
            and txn.date
            and abs((txn.date - invoice.date).days) <= cfg.date_window_days
        )
        vendor_ok = vendor_similarity(invoice.vendor, txn.description) >= 0.25
        if ref_hit or (date_ok and vendor_ok):
            matches.append(txn)
    return matches


def compare_invoice_to_po(invoice: Document, po: Document, cfg: MatchConfig) -> list[Exception]:
    """Compare invoice against its PO and produce plain-language exceptions."""
    exceptions: list[Exception] = []

    if not _amounts_close(invoice.total, po.total, cfg):
        diff = round(invoice.total - po.total, 2)
        direction = "more" if diff > 0 else "less"
        exceptions.append(
            Exception(
                code="AMOUNT_MISMATCH",
                severity=Severity.WARNING if abs(diff) <= po.total * 0.1 else Severity.CRITICAL,
                message=(
                    f"Invoice {invoice.doc_number or invoice.doc_id} from {invoice.vendor or 'this vendor'} "
                    f"is ${abs(diff):,.2f} {direction} than purchase order {po.doc_number}. "
                    f"The invoice total is ${invoice.total:,.2f} but the PO authorized ${po.total:,.2f}. "
                    "Someone should check whether extra items were added or prices changed."
                ),
                doc_ids=[invoice.doc_id, po.doc_id],
                details={"invoice_total": invoice.total, "po_total": po.total, "difference": diff},
            )
        )

        # Vendor similarity (only meaningful when the document was extracted
        # confidently — OCR garble should not raise false alarms).
        if (
            invoice.vendor and po.vendor
            and invoice.extraction_confidence >= 0.6
            and vendor_similarity(invoice.vendor, po.vendor) < cfg.vendor_similarity_threshold
        ):
            exceptions.append(
                Exception(
                    code="VENDOR_MISMATCH",
                    severity=Severity.CRITICAL,
                    message=(
                        f"The invoice appears to come from '{invoice.vendor}' but the purchase order "
                        f"{po.doc_number} was issued to '{po.vendor}'. Billing from a different vendor "
                        "than the one on the order is a red flag and needs verification."
                    ),
                    doc_ids=[invoice.doc_id, po.doc_id],
                    details={"invoice_vendor": invoice.vendor, "po_vendor": po.vendor},
                )
            )

    # Line-item level check when both sides have parsed items.
    if invoice.line_items and po.line_items:
        po_amounts = {li.description.lower(): li.amount for li in po.line_items}
        for item in invoice.line_items:
            key = item.description.lower()
            if key in po_amounts and not _amounts_close(item.amount, po_amounts[key], cfg):
                exceptions.append(
                    Exception(
                        code="LINE_ITEM_MISMATCH",
                        severity=Severity.WARNING,
                        message=(
                            f"Line item '{item.description}' on invoice {invoice.doc_number or invoice.doc_id} "
                            f"is ${item.amount:,.2f}, but the purchase order lists ${po_amounts[key]:,.2f} for it."
                        ),
                        doc_ids=[invoice.doc_id, po.doc_id],
                        details={"item": item.description, "invoice_amount": item.amount, "po_amount": po_amounts[key]},
                    )
                )
    return exceptions


def three_way_match(
    invoices: list[Document],
    pos: list[Document],
    bank_txns: list[BankTransaction],
    cfg: MatchConfig | None = None,
) -> list[MatchResult]:
    """Run the full three-way match and return one MatchResult per invoice."""
    cfg = cfg or MatchConfig()
    results: list[MatchResult] = []

    for invoice in invoices:
        result = MatchResult(invoice=invoice)
        po, po_confidence = find_purchase_order(invoice, pos, cfg)
        result.purchase_order = po

        if po is None:
            result.status = MatchStatus.UNMATCHED
            result.exceptions.append(
                Exception(
                    code="NO_PO_FOUND",
                    severity=Severity.WARNING,
                    message=(
                        f"No purchase order was found for invoice {invoice.doc_number or invoice.doc_id} "
                        f"from {invoice.vendor or 'an unknown vendor'} (${invoice.total:,.2f}). "
                        "This may be an off-contract purchase; a human should confirm it was authorized."
                    ),
                    doc_ids=[invoice.doc_id],
                )
            )
            result.needs_human_review = True
            result.review_reason = "No matching purchase order"
        else:
            result.exceptions.extend(compare_invoice_to_po(invoice, po, cfg))
            result.confidence = po_confidence

        # Bank settlement check.
        txns = find_bank_transactions(invoice, bank_txns, cfg)
        if not txns and invoice.doc_number:
            # Fallback: an exact-amount debit whose description mentions the
            # invoice number, even if dates are far apart.
            for txn in bank_txns:
                if (
                    txn.matched_doc_id is None
                    and txn.amount < 0
                    and _amounts_close(abs(txn.amount), invoice.total, cfg)
                    and invoice.doc_number.lower() in txn.description.lower()
                ):
                    txns.append(txn)
        for txn in txns:
            txn.matched_doc_id = invoice.doc_id
        result.bank_transactions = txns

        if txns:
            # Paid: if a PO exists and nothing is wrong, fully matched.
            if po is not None and not result.exceptions:
                result.status = MatchStatus.MATCHED
            elif result.status == MatchStatus.UNMATCHED:
                # Paid but the PO link disagrees (or other issues): mismatch
                # if the PO comparison failed, else needs review.
                has_po_dispute = any(
                    e.code in ("AMOUNT_MISMATCH", "LINE_ITEM_MISMATCH", "VENDOR_MISMATCH")
                    for e in result.exceptions
                )
                result.status = MatchStatus.MISMATCH if has_po_dispute else (
                    MatchStatus.NEEDS_REVIEW if result.needs_human_review else MatchStatus.UNMATCHED
                )
        else:
            if result.status == MatchStatus.UNMATCHED:
                if po is not None and not result.exceptions:
                    result.exceptions.append(
                        Exception(
                            code="NO_PAYMENT_FOUND",
                            severity=Severity.INFO,
                            message=(
                                f"No bank payment matching invoice {invoice.doc_number or invoice.doc_id} "
                                f"(${invoice.total:,.2f}) was found in the statement yet. "
                                "It may still be pending — this is informational unless it stays unpaid."
                            ),
                            doc_ids=[invoice.doc_id],
                        )
                    )
                    # PO and invoice agree; only payment is pending.
                    result.status = MatchStatus.MATCHED

        # Low extraction confidence always needs a human.
        if invoice.extraction_confidence < 0.6:
            result.needs_human_review = True
            result.review_reason = (
                result.review_reason
                or f"Low extraction confidence ({invoice.extraction_confidence:.0%})"
            )
            result.exceptions.append(
                Exception(
                    code="LOW_EXTRACTION_CONFIDENCE",
                    severity=Severity.WARNING,
                    message=(
                        f"We could only partially read invoice {invoice.doc_id} "
                        f"(confidence {invoice.extraction_confidence:.0%}). "
                        "The parsed values may be wrong, so a human should verify the document."
                    ),
                    doc_ids=[invoice.doc_id],
                    details={"warnings": invoice.warnings},
                )
            )

        # Ambiguous PO link needs a human.
        if po is not None and po_confidence < 0.7:
            result.needs_human_review = True
            result.review_reason = result.review_reason or "Uncertain purchase-order link"
            result.exceptions.append(
                Exception(
                    code="AMBIGUOUS_PO_LINK",
                    severity=Severity.WARNING,
                    message=(
                        f"We are not fully sure which purchase order invoice "
                        f"{invoice.doc_number or invoice.doc_id} belongs to (best guess: "
                        f"{po.doc_number}, confidence {po_confidence:.0%}). "
                        "Please confirm the link before approving."
                    ),
                    doc_ids=[invoice.doc_id, po.doc_id],
                )
            )

        # Final status.
        if result.status == MatchStatus.UNMATCHED:
            result.status = MatchStatus.NEEDS_REVIEW if result.needs_human_review else MatchStatus.UNMATCHED
        elif result.needs_human_review:
            result.status = MatchStatus.NEEDS_REVIEW
        elif any(e.code in ("AMOUNT_MISMATCH", "LINE_ITEM_MISMATCH", "VENDOR_MISMATCH") for e in result.exceptions):
            result.status = MatchStatus.MISMATCH

        results.append(result)

    return results