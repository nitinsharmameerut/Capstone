"""End-to-end reconciliation pipeline.

Ingests a directory of documents, classifies and parses them, runs
three-way matching + anomaly detection, routes exceptions to the
approval queue, and drafts vendor follow-up emails.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path

from .anomaly import detect_amount_anomalies, detect_duplicates, detect_transaction_anomalies
from .email_drafts import save_drafts
from .extractor import extract_document, parse_bank_statement
from .matching import MatchConfig, three_way_match
from .models import BankTransaction, Document, DocType, MatchResult, MatchStatus, Severity
from .models import Exception as ReconException
from .parsers import detect_doc_type, looks_like_bank_statement, parse_file
from .routing import ApprovalQueue

SUPPORTED_EXTENSIONS = {".pdf", ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".csv", ".txt"}


class ReconciliationPipeline:
    def __init__(self, config: MatchConfig | None = None, queue_path: str | Path = "output/approval_queue.json"):
        self.config = config or MatchConfig()
        self.queue = ApprovalQueue(queue_path)
        self.documents: list[Document] = []
        self.bank_txns: list[BankTransaction] = []
        self.results: list[MatchResult] = []
        self.global_exceptions: list[ReconException] = []

    def ingest(self, paths: list[str | Path]) -> dict:
        """Parse and classify every file. Returns ingestion stats."""
        stats = {"parsed": 0, "failed": [], "by_type": {}}
        for path in paths:
            path = Path(path)
            if path.suffix.lower() not in SUPPORTED_EXTENSIONS:
                stats["failed"].append({"path": str(path), "error": "unsupported file type"})
                continue
            try:
                raw_text, fmt = parse_file(path)
            except Exception as exc:
                stats["failed"].append({"path": str(path), "error": str(exc)})
                continue

            doc_type = detect_doc_type(raw_text)
            stem = path.stem.upper().replace("-", "").replace("_", "")
            prefix = {"purchase_order": "PO", "invoice": "INV", "receipt": "RCPT", "bank_statement": "STMT"}[doc_type.value]
            doc_id = f"{prefix}-{stem[:24]}"

            if doc_type == DocType.BANK_STATEMENT or (
                fmt == "csv" and looks_like_bank_statement(raw_text.splitlines()[0] if raw_text else "")
            ):
                rows = parse_bank_statement(raw_text, str(path), fmt)
                for row in rows:
                    self.bank_txns.append(
                        BankTransaction(
                            txn_id=f"{doc_id}-{row['txn_id']}",
                            date=row["date"],
                            description=row["description"],
                            amount=row["amount"],
                        )
                    )
                stats["by_type"]["bank_statement"] = stats["by_type"].get("bank_statement", 0) + 1
                stats["parsed"] += 1
                continue

            doc = extract_document(raw_text, doc_type, str(path), fmt, doc_id)
            self.documents.append(doc)
            stats["by_type"][doc_type.value] = stats["by_type"].get(doc_type.value, 0) + 1
            stats["parsed"] += 1
        return stats

    def reconcile(self) -> list[MatchResult]:
        """Run three-way match + anomaly detection over ingested documents."""
        invoices = [d for d in self.documents if d.doc_type in (DocType.INVOICE, DocType.RECEIPT)]
        pos = [d for d in self.documents if d.doc_type == DocType.PURCHASE_ORDER]

        self.results = three_way_match(invoices, pos, self.bank_txns, self.config)

        self.global_exceptions = []
        self.global_exceptions.extend(detect_duplicates(self.documents))
        self.global_exceptions.extend(detect_amount_anomalies(self.documents))
        self.global_exceptions.extend(detect_transaction_anomalies(self.bank_txns))

        # Attach duplicate/anomaly exceptions to the relevant match results too.
        for exc in self.global_exceptions:
            for doc_id in exc.doc_ids:
                for result in self.results:
                    if result.invoice.doc_id == doc_id:
                        result.exceptions.append(exc)
                        if exc.severity == Severity.CRITICAL:
                            result.needs_human_review = True
                            result.review_reason = result.review_reason or exc.code.replace("_", " ").lower()
                        # A critical exception (e.g. duplicate) forces review
                        # even if the three-way match itself looked clean.
                        if exc.severity == Severity.CRITICAL and result.status in (
                            MatchStatus.MATCHED,
                            MatchStatus.UNMATCHED,
                        ):
                            result.status = MatchStatus.NEEDS_REVIEW
        return self.results

    def route(self) -> list:
        """Route results needing review into the approval queue."""
        routed = []
        for result in self.results:
            item = self.queue.route(result)
            if item:
                routed.append(item)
        self.queue.save()
        return routed

    def draft_emails(self, out_dir: str | Path = "output/email_drafts") -> list[Path]:
        return save_drafts(self.results, out_dir)

    def run(self, paths: list[str | Path], out_dir: str | Path = "output") -> dict:
        """Full pipeline: ingest -> reconcile -> route -> draft emails -> report."""
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)

        stats = self.ingest(paths)
        self.reconcile()
        routed = self.route()
        drafts = self.draft_emails(out_dir / "email_drafts")

        report = self.build_report()
        (out_dir / "reconciliation_report.json").write_text(
            json.dumps(report, indent=2, default=str), encoding="utf-8"
        )
        (out_dir / "exceptions_summary.txt").write_text(
            self.render_summary(), encoding="utf-8"
        )
        return {
            "ingestion": stats,
            "results": report,
            "routed_items": [i.item_id for i in routed],
            "email_drafts": [str(p) for p in drafts],
            "report_path": str(out_dir / "reconciliation_report.json"),
            "summary_path": str(out_dir / "exceptions_summary.txt"),
        }

    def build_report(self) -> dict:
        matched = sum(1 for r in self.results if r.status.value == "matched")
        return {
            "totals": {
                "documents_parsed": len(self.documents),
                "bank_transactions": len(self.bank_txns),
                "invoices_processed": len(self.results),
                "matched": matched,
                "flagged": len(self.results) - matched,
                "pending_human_review": len(self.queue.pending()),
            },
            "match_results": [
                {
                    "invoice_id": r.invoice.doc_id,
                    "vendor": r.invoice.vendor,
                    "doc_number": r.invoice.doc_number,
                    "total": r.invoice.total,
                    "po_number": r.purchase_order.doc_number if r.purchase_order else None,
                    "status": r.status.value,
                    "confidence": r.confidence,
                    "needs_human_review": r.needs_human_review,
                    "review_reason": r.review_reason,
                    "exceptions": [asdict(e) for e in r.exceptions],
                }
                for r in self.results
            ],
            "global_exceptions": [asdict(e) for e in self.global_exceptions],
        }

    def render_summary(self) -> str:
        """Plain-language summary of everything that needs attention."""
        lines = ["=" * 72, "RECONCILIATION EXCEPTIONS SUMMARY", "=" * 72, ""]
        flagged = [r for r in self.results if r.status.value != "matched"]
        if not flagged and not self.global_exceptions:
            lines.append("No exceptions found. Everything reconciled cleanly.")
            return "\n".join(lines)

        lines.append(f"{len(flagged)} of {len(self.results)} invoices need attention:\n")
        for r in flagged:
            lines.append(f"- {r.invoice.doc_id} | {r.invoice.vendor or 'unknown vendor'} | ${r.invoice.total:,.2f} | {r.status.value.upper()}")
            for e in r.exceptions:
                lines.append(f"    [{e.severity.value.upper()}] {e.message}")
            lines.append("")
        if self.queue.pending():
            lines.append(f"{len(self.queue.pending())} item(s) are waiting in the human approval queue "
                         f"({self.queue.path}).")
        return "\n".join(lines)