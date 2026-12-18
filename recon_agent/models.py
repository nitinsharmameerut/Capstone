"""Core data models shared across the reconciliation pipeline."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import date
from enum import Enum
from typing import Optional


class DocType(str, Enum):
    PURCHASE_ORDER = "purchase_order"
    INVOICE = "invoice"
    RECEIPT = "receipt"
    BANK_STATEMENT = "bank_statement"


class MatchStatus(str, Enum):
    MATCHED = "matched"
    MISMATCH = "mismatch"
    UNMATCHED = "unmatched"
    NEEDS_REVIEW = "needs_review"


class Severity(str, Enum):
    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"


class ApprovalDecision(str, Enum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


@dataclass
class LineItem:
    description: str = ""
    quantity: float = 0.0
    unit_price: float = 0.0
    amount: float = 0.0

    def computed_amount(self) -> float:
        return round(self.quantity * self.unit_price, 2)


@dataclass
class Document:
    """A parsed source document (invoice, receipt, PO, or bank statement)."""

    doc_id: str
    doc_type: DocType
    source_path: str
    source_format: str  # pdf | image | csv | text
    vendor: str = ""
    doc_number: str = ""
    po_reference: str = ""
    date: Optional[date] = None
    currency: str = "USD"
    subtotal: float = 0.0
    tax: float = 0.0
    total: float = 0.0
    line_items: list[LineItem] = field(default_factory=list)
    raw_text: str = ""
    extraction_confidence: float = 1.0  # 0..1, how sure we are about the parse
    warnings: list[str] = field(default_factory=list)

    @property
    def content_hash(self) -> str:
        """Hash of the normalized content, used for duplicate detection."""
        payload = "|".join(
            [
                self.vendor.lower().strip(),
                f"{self.total:.2f}",
                self.doc_number.strip(),
                self.date.isoformat() if self.date else "",
            ]
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()


@dataclass
class BankTransaction:
    """A single transaction line from a bank statement."""

    txn_id: str
    date: Optional[date]
    description: str
    amount: float  # negative = debit/payment out, positive = credit
    matched_doc_id: Optional[str] = None


@dataclass
class Exception:
    """A flagged problem found during reconciliation."""

    code: str  # e.g. AMOUNT_MISMATCH, DUPLICATE_INVOICE
    severity: Severity
    message: str  # plain-language explanation
    doc_ids: list[str] = field(default_factory=list)
    details: dict = field(default_factory=dict)


@dataclass
class MatchResult:
    """Outcome of a three-way match for one invoice."""

    invoice: Document
    purchase_order: Optional[Document] = None
    bank_transactions: list[BankTransaction] = field(default_factory=list)
    status: MatchStatus = MatchStatus.UNMATCHED
    confidence: float = 0.0
    exceptions: list[Exception] = field(default_factory=list)
    needs_human_review: bool = False
    review_reason: str = ""