"""CLI entry point for the reconciliation agent.

Usage:
    python main.py run data/                     # run full pipeline on a folder
    python main.py approve list                  # show pending approvals
    python main.py approve <id> --decision approve|reject [--by NAME] [--note TEXT]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from recon_agent.models import ApprovalDecision
from recon_agent.pipeline import SUPPORTED_EXTENSIONS, ReconciliationPipeline


def collect_files(target: Path) -> list[Path]:
    if target.is_file():
        return [target]
    return sorted(
        p for p in target.rglob("*")
        if p.is_file() and p.suffix.lower() in SUPPORTED_EXTENSIONS
    )


def cmd_run(args) -> int:
    files = collect_files(Path(args.input))
    if not files:
        print(f"No supported files found in {args.input}")
        return 1
    pipeline = ReconciliationPipeline(queue_path=Path(args.output) / "approval_queue.json")
    outcome = pipeline.run(files, out_dir=args.output)

    print(f"Parsed {outcome['ingestion']['parsed']} documents "
          f"({outcome['ingestion']['by_type']}), "
          f"{len(pipeline.bank_txns)} bank transactions.")
    print(f"Failed: {len(outcome['ingestion']['failed'])}")
    for f in outcome["ingestion"]["failed"]:
        print(f"  - {f['path']}: {f['error']}")

    totals = outcome["results"]["totals"]
    print(f"\nInvoices processed: {totals['invoices_processed']} | "
          f"matched: {totals['matched']} | flagged: {totals['flagged']} | "
          f"pending human review: {totals['pending_human_review']}")

    print("\n--- Exceptions needing attention ---\n")
    print(Path(outcome["summary_path"]).read_text(encoding="utf-8"))

    if outcome["email_drafts"]:
        print(f"\nDrafted {len(outcome['email_drafts'])} vendor follow-up email(s):")
        for d in outcome["email_drafts"]:
            print(f"  - {d}")
    return 0


def cmd_approve(args) -> int:
    queue_path = Path(args.output) / "approval_queue.json"
    from recon_agent.routing import ApprovalQueue

    queue = ApprovalQueue(queue_path)
    if args.action == "list":
        pending = queue.pending()
        if not pending:
            print("No pending approvals.")
            return 0
        for item in pending:
            print(f"\n{item.item_id} — {item.reason}")
            print(json.dumps(item.match_result_summary, indent=2))
        return 0

    if not args.decision:
        parser.error("--decision is required when approving/rejecting an item")
    decision = ApprovalDecision.APPROVED if args.decision == "approve" else ApprovalDecision.REJECTED
    item = queue.decide(args.action, decision, args.by or "reviewer", args.note or "")
    print(f"{item.item_id} -> {item.decision}")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="recon-agent", description="Agentic transaction reconciliation")
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run", help="Run the reconciliation pipeline")
    p_run.add_argument("input", help="Folder or file containing documents")
    p_run.add_argument("--output", default="output", help="Output directory")
    p_run.set_defaults(func=cmd_run)

    p_appr = sub.add_parser("approve", help="Manage the human approval queue")
    p_appr.add_argument("action", help="'list' or an approval item id")
    p_appr.add_argument("--decision", choices=["approve", "reject"])
    p_appr.add_argument("--by", default="reviewer")
    p_appr.add_argument("--note", default="")
    p_appr.add_argument("--output", default="output")
    p_appr.set_defaults(func=cmd_approve)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())