"""Human-in-the-loop routing: an approval queue for uncertain cases.

Match results that are uncertain, low-confidence, or contain critical
exceptions are routed here. A human reviews each item and records an
approve/reject decision, which is persisted to a JSON queue file.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .models import ApprovalDecision, MatchResult, Severity


@dataclass
class ApprovalItem:
    item_id: str
    match_result_summary: dict
    reason: str
    decision: str = ApprovalDecision.PENDING.value
    decided_by: str = ""
    decided_at: str = ""
    note: str = ""


class ApprovalQueue:
    """Persistent queue of items awaiting human approval."""

    def __init__(self, path: str | Path = "output/approval_queue.json"):
        self.path = Path(path)
        self.items: list[ApprovalItem] = []
        if self.path.exists():
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self.items = [ApprovalItem(**d) for d in data]

    def route(self, result: MatchResult) -> ApprovalItem | None:
        """Add a match result to the queue if it needs human review."""
        if not result.needs_human_review and not any(
            e.severity == Severity.CRITICAL for e in result.exceptions
        ):
            return None
        reason = result.review_reason or "Critical exception requires sign-off"
        item = ApprovalItem(
            item_id=f"APR-{uuid.uuid4().hex[:8]}",
            reason=reason,
            match_result_summary={
                "invoice_id": result.invoice.doc_id,
                "vendor": result.invoice.vendor,
                "doc_number": result.invoice.doc_number,
                "total": result.invoice.total,
                "po_number": result.purchase_order.doc_number if result.purchase_order else None,
                "status": result.status.value,
                "confidence": result.confidence,
                "exceptions": [
                    {"code": e.code, "severity": e.severity.value, "message": e.message}
                    for e in result.exceptions
                ],
            },
        )
        self.items.append(item)
        return item

    def pending(self) -> list[ApprovalItem]:
        return [i for i in self.items if i.decision == ApprovalDecision.PENDING.value]

    def decide(self, item_id: str, decision: ApprovalDecision, decided_by: str = "reviewer", note: str = "") -> ApprovalItem:
        for item in self.items:
            if item.item_id == item_id:
                item.decision = decision.value
                item.decided_by = decided_by
                item.decided_at = datetime.now(timezone.utc).isoformat()
                item.note = note
                self.save()
                return item
        raise KeyError(f"Unknown approval item: {item_id}")

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps([asdict(i) for i in self.items], indent=2), encoding="utf-8"
        )

    def load(self) -> "ApprovalQueue":
        return ApprovalQueue(self.path)