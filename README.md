# Agentic Transaction Reconciliation System

Automates the accounts-payable reconciliation loop: it ingests **invoices,
receipts, and bank statements** (PDF / image / CSV), performs a **three-way
match** against purchase orders, flags **mismatches, duplicates, and
anomalies**, explains every exception in **plain language**, routes uncertain
cases to a **human approval queue**, and **auto-drafts follow-up emails** to
vendors for disputed items.

Only the exceptions that need human attention are surfaced — clean
invoices are matched silently.

## Architecture

```mermaid
flowchart LR
    A[Files: PDF / image / CSV] --> B[Parsers\npdfplumber, pytesseract OCR, csv]
    B --> C[Extractor\nvendor, doc no, PO ref, dates, totals, line items]
    C --> D[Three-way match\nPO vs invoice vs bank]
    C --> E[Anomaly detection\nduplicates, z-score outliers]
    D --> F[Exception explanations\nplain language]
    E --> F
    F --> G{Needs human?}
    G -- yes --> H[Approval queue\nJSON, approve/reject]
    G -- disputed --> I[Vendor email drafts]
    F --> J[Report + summary]
```

| Module | Responsibility |
|---|---|
| [parsers.py](recon_agent/parsers.py) | Format-aware parsing: PDF text+tables (pdfplumber), image OCR (pytesseract), CSV, plain text; document-type detection |
| [extractor.py](recon_agent/extractor.py) | Regex/heuristic extraction of structured fields with per-field confidence; handles messy CSV label rows and title-style documents |
| [matching.py](recon_agent/matching.py) | Three-way match: PO linkage (explicit ref + fuzzy fallback), amount/line-item/vendor comparison with tolerances, bank settlement linkage |
| [anomaly.py](recon_agent/anomaly.py) | Duplicate detection (content hash + doc number), per-vendor z-score amount outliers, unusual-payment detection |
| [routing.py](recon_agent/routing.py) | Persistent human-in-the-loop approval queue (approve/reject with reviewer + note) |
| [email_drafts.py](recon_agent/email_drafts.py) | Template-based vendor follow-up email drafts for disputes (never auto-sent) |
| [pipeline.py](recon_agent/pipeline.py) | End-to-end orchestration and report generation |
| [main.py](main.py) | CLI |

## Setup

```powershell
pip install -r requirements.txt
```

For image OCR you need one OCR engine; [parsers.py](recon_agent/parsers.py)
tries them in order and uses whichever is available:

1. **Tesseract** — `winget install UB-Mannheim.TesseractOCR` (the parser also
   checks the default install location, so a stale PATH is fine).
2. **easyocr** — `pip install easyocr` (pure pip, no system binary; note it
   has no wheels for Python 3.15 yet).

With neither installed, PDF/CSV/TXT files still work and image files are
reported as failed parses with instructions instead of crashing.

## Usage

```powershell
# 1. Generate demo data (3 POs, 5 invoices incl. a duplicate and an OCR
#    receipt image, 1 bank statement with planted problems)
python generate_sample_data.py

# 2. Run the full pipeline on a folder
python main.py run data

# 3. Review what needs a human
python main.py approve list

# 4. Decide an item
python main.py approve APR-ab12cd34 --decision approve --by alice --note "verified with vendor"
```

Outputs (under `output/`):

- `reconciliation_report.json` — full machine-readable results
- `exceptions_summary.txt` — plain-language summary of what needs attention
- `approval_queue.json` — persisted human review queue
- `email_drafts/*.txt` — drafted vendor follow-up emails for disputes

## Exception types

| Code | Meaning | Severity |
|---|---|---|
| `AMOUNT_MISMATCH` | Invoice total differs from PO beyond tolerance | warning/critical |
| `LINE_ITEM_MISMATCH` | A line item's amount differs from the PO | warning |
| `VENDOR_MISMATCH` | Invoice vendor differs from PO vendor | critical |
| `NO_PO_FOUND` | No purchase order for the invoice (off-contract) | warning |
| `NO_PAYMENT_FOUND` | No matching bank payment yet | info |
| `DUPLICATE_INVOICE` | Same invoice submitted twice | critical/warning |
| `AMOUNT_OUTLIER` | Invoice unusually large for its vendor (z-score) | warning |
| `UNUSUAL_PAYMENT` | Bank debit far larger than typical | warning |
| `LOW_EXTRACTION_CONFIDENCE` | Parse was uncertain; verify manually | warning |
| `AMBIGUOUS_PO_LINK` | Not sure which PO the invoice belongs to | warning |

Tolerances (2% / $1 amount variance, 45-day payment window, z-score 2.0) are
configurable via `MatchConfig` in [matching.py](recon_agent/matching.py) and
constants in [anomaly.py](recon_agent/anomaly.py).

## Human-in-the-loop design

- Anything uncertain is routed, never silently approved: no PO match,
  low extraction confidence (<60%), ambiguous PO linkage, or any critical
  exception (e.g. duplicates).
- The queue persists decisions (reviewer, timestamp, note) to JSON so an
  approver can work through items asynchronously.
- Email drafts are generated but **never sent automatically** — a human
  reviews and sends them.

## Learning takeaways

- **Document parsing & OCR**: PDF text + table extraction vs. raster OCR are
  fundamentally different reliability profiles; OCR output should carry a
  confidence penalty and route to humans more often.
- **Structured extraction from messy inputs**: label-based regexes need
  careful anchoring (`$` requires `re.MULTILINE` for per-line matching;
  substring traps like "Subtotal" matching "total"); always compute a
  per-field confidence and prefer deriving totals (subtotal + tax, or
  line-item sums) when labels are ambiguous.
- **Matching logic**: explicit references (PO numbers) beat fuzzy matching;
  use tolerances, and treat ambiguity itself as an exception rather than
  picking a winner.
- **Anomaly detection**: content hashing catches exact duplicates;
  per-vendor z-scores catch outliers without per-vendor training data.
- **Human-in-the-loop**: the goal is not zero touch but *few, well-
  explained* touches — every exception should say what happened, why it
  matters, and what to check.