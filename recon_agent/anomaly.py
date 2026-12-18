"""Anomaly detection: duplicates and statistical outliers.

Runs over the full set of parsed documents and bank transactions,
independent of the three-way match, and returns plain-language exceptions.
"""

from __future__ import annotations

import statistics
from collections import defaultdict

from .models import (
    BankTransaction,
    Document,
    Exception,
    Severity,
)

Z_SCORE_THRESHOLD = 2.0  # flag amounts more than 2 std deviations from the mean
MIN_SAMPLE_FOR_ZSCORE = 5


def detect_duplicates(documents: list[Document]) -> list[Exception]:
    """Detect duplicate invoices/receipts by content hash and doc number."""
    exceptions: list[Exception] = []
    by_hash: dict[str, list[Document]] = defaultdict(list)
    by_number: dict[str, list[Document]] = defaultdict(list)

    for doc in documents:
        if doc.doc_type.value not in ("invoice", "receipt"):
            continue
        by_hash[doc.content_hash].append(doc)
        if doc.doc_number:
            by_number[doc.doc_number.strip().lower()].append(doc)

    seen_pairs: set[frozenset] = set()
    for group in list(by_hash.values()) + list(by_number.values()):
        if len(group) < 2:
            continue
        for i in range(len(group)):
            for j in range(i + 1, len(group)):
                a, b = group[i], group[j]
                pair = frozenset((a.doc_id, b.doc_id))
                if pair in seen_pairs:
                    continue
                seen_pairs.add(pair)
                exact = a.content_hash == b.content_hash
                exceptions.append(
                    Exception(
                        code="DUPLICATE_INVOICE",
                        severity=Severity.CRITICAL if exact else Severity.WARNING,
                        message=(
                            (
                                f"{a.doc_id} and {b.doc_id} look like the exact same document "
                                f"(same vendor, number, date, and total of ${a.total:,.2f}). "
                                "Paying both would mean paying twice — one of them should be rejected."
                                if exact
                                else
                                f"{a.doc_id} and {b.doc_id} share the same document number "
                                f"({a.doc_number or 'n/a'}) from {a.vendor or 'the same vendor'}. "
                                "They may be the same invoice submitted twice; please check."
                            )
                        ),
                        doc_ids=[a.doc_id, b.doc_id],
                        details={"exact_content_match": exact},
                    )
                )
    return exceptions


def detect_amount_anomalies(documents: list[Document]) -> list[Exception]:
    """Flag invoices whose total is a statistical outlier for their vendor."""
    exceptions: list[Exception] = []
    by_vendor: dict[str, list[Document]] = defaultdict(list)
    for doc in documents:
        if doc.doc_type.value in ("invoice", "receipt") and doc.total > 0:
            by_vendor[doc.vendor.lower().strip()].append(doc)

    for vendor, docs in by_vendor.items():
        if len(docs) < MIN_SAMPLE_FOR_ZSCORE:
            continue
        totals = [d.total for d in docs]
        mean = statistics.mean(totals)
        stdev = statistics.pstdev(totals)
        if stdev == 0:
            continue
        for doc in docs:
            z = (doc.total - mean) / stdev
            if z >= Z_SCORE_THRESHOLD:
                exceptions.append(
                    Exception(
                        code="AMOUNT_OUTLIER",
                        severity=Severity.WARNING,
                        message=(
                            f"Invoice {doc.doc_number or doc.doc_id} from {doc.vendor or 'this vendor'} "
                            f"is ${doc.total:,.2f}, which is much higher than the usual "
                            f"${mean:,.2f} for this vendor (about {z:.1f}x the typical deviation). "
                            "Unusually large invoices deserve a second look."
                        ),
                        doc_ids=[doc.doc_id],
                        details={"vendor": vendor, "z_score": round(z, 2), "vendor_mean": round(mean, 2)},
                    )
                )
    return exceptions


def detect_transaction_anomalies(txns: list[BankTransaction]) -> list[Exception]:
    """Flag unusual bank transactions (large debits, round-amount patterns)."""
    exceptions: list[Exception] = []
    debits = [t for t in txns if t.amount < 0]
    if len(debits) < MIN_SAMPLE_FOR_ZSCORE:
        return exceptions

    amounts = [abs(t.amount) for t in debits]
    mean = statistics.mean(amounts)
    stdev = statistics.pstdev(amounts)
    if stdev == 0:
        return exceptions

    for txn in debits:
        z = (abs(txn.amount) - mean) / stdev
        if z >= Z_SCORE_THRESHOLD:
            exceptions.append(
                Exception(
                    code="UNUSUAL_PAYMENT",
                    severity=Severity.WARNING,
                    message=(
                        f"A payment of ${abs(txn.amount):,.2f} on {txn.date or 'an unknown date'} "
                        f"('{txn.description}') is far larger than the typical payment "
                        f"(~${mean:,.2f}). Please verify this payment is legitimate."
                    ),
                    doc_ids=[txn.txn_id],
                    details={"z_score": round(z, 2)},
                )
            )
    return exceptions