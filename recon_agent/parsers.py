"""Document parsers: PDF (pdfplumber), image (pytesseract OCR), CSV, plain text.

Each parser returns raw text plus a format tag and an extraction-confidence
hint. OCR quality is estimated heuristically because real OCR engines vary.
"""

from __future__ import annotations

import csv
import io
from pathlib import Path

from .models import DocType

# Column-name aliases used when a CSV looks like a bank statement.
BANK_COLUMN_ALIASES = {
    "date": ["date", "txn_date", "transaction_date", "posting_date", "posted"],
    "description": ["description", "memo", "details", "narrative", "payee", "reference"],
    "amount": ["amount", "value", "transaction_amount", "debit_credit", "net"],
}


class ParseError(Exception):
    """Raised when a file cannot be parsed."""


def parse_file(path: str | Path) -> tuple[str, str]:
    """Parse any supported file into (raw_text, source_format).

    Supported formats: .pdf, .png/.jpg/.jpeg/.tiff/.bmp (OCR), .csv, .txt.
    """
    path = Path(path)
    if not path.exists():
        raise ParseError(f"File not found: {path}")

    suffix = path.suffix.lower()
    if suffix == ".pdf":
        return _parse_pdf(path)
    if suffix in {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".gif", ".webp"}:
        return _parse_image(path)
    if suffix == ".csv":
        return _parse_csv(path)
    if suffix in {".txt", ".text", ".md"}:
        return path.read_text(encoding="utf-8", errors="replace"), "text"
    raise ParseError(f"Unsupported file type: {suffix}")


def _parse_pdf(path: Path) -> tuple[str, str]:
    try:
        import pdfplumber
    except ImportError as exc:  # pragma: no cover
        raise ParseError("pdfplumber is required for PDF parsing: pip install pdfplumber") from exc

    chunks: list[str] = []
    with pdfplumber.open(path) as pdf:
        for page in pdf.pages:
            text = page.extract_text() or ""
            chunks.append(text)
            # Also try table extraction for structured invoices.
            for table in page.extract_tables() or []:
                for row in table:
                    cells = [c.strip() if c else "" for c in row]
                    if any(cells):
                        chunks.append(" | ".join(cells))
    text = "\n".join(chunks).strip()
    if not text:
        raise ParseError(f"PDF produced no extractable text (scanned PDF?): {path}")
    return text, "pdf"


# Engine 1: Tesseract. Check the binary explicitly so a missing install is
# detected even when the PATH of the current process is stale.
_TESSERACT_CANDIDATES = [
    "tesseract",
    r"C:\Program Files\Tesseract-OCR\tesseract.exe",
    r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
]


def _find_tesseract() -> str | None:
    import shutil

    for candidate in _TESSERACT_CANDIDATES:
        found = shutil.which(candidate)
        if found:
            return found
    return None


def _parse_image(path: Path) -> tuple[str, str]:
    try:
        from PIL import Image
    except ImportError as exc:
        raise ParseError("Pillow is required for image parsing: pip install Pillow") from exc

    image = Image.open(path)

    # Engine 1: Tesseract (if the binary is installed).
    tesseract_cmd = _find_tesseract()
    if tesseract_cmd:
        try:
            import pytesseract

            pytesseract.pytesseract.tesseract_cmd = tesseract_cmd
            text = pytesseract.image_to_string(image).strip()
            if text:
                return text, "image"
        except ImportError:
            pass
        except OSError as exc:
            # Binary disappeared mid-run — fall through to next engine.
            pass

    # Engine 2: easyocr (pure pip, PyTorch-based; no system binary needed).
    try:
        import easyocr

        reader = easyocr.Reader(["en"], verbose=False)
        results = reader.readtext(str(path))
        text = "\n".join(item[1] for item in results).strip()
        if text:
            return text, "image"
    except ImportError:
        pass
    except Exception as exc:
        raise ParseError(f"OCR engines failed on {path}: {exc}") from exc

    raise ParseError(
        f"No OCR engine available for image {path}. "
        "Install Tesseract-OCR (winget install UB-Mannheim.TesseractOCR) or easyocr (pip install easyocr)."
    )


def _parse_csv(path: Path) -> tuple[str, str]:
    raw = path.read_text(encoding="utf-8-sig", errors="replace")
    # Keep the raw text (useful for debugging) but normalize to CSV rows.
    reader = csv.reader(io.StringIO(raw))
    rows = [row for row in reader if any(cell.strip() for cell in row)]
    if not rows:
        raise ParseError(f"CSV is empty: {path}")
    normalized = "\n".join(" | ".join(cell.strip() for cell in row) for row in rows)
    return normalized, "csv"


def looks_like_bank_statement(header_line: str) -> bool:
    """Heuristic: does a CSV header look like a bank statement?"""
    lowered = header_line.lower()
    hits = 0
    for aliases in BANK_COLUMN_ALIASES.values():
        if any(alias in lowered for alias in aliases):
            hits += 1
    return hits >= 2


def detect_doc_type(text: str, fallback: DocType | None = None) -> DocType:
    """Guess document type from keywords in the raw text."""
    lowered = text.lower()
    keywords = {
        DocType.PURCHASE_ORDER: ("purchase order", "po number", "po #", "p.o.", "procurement"),
        DocType.INVOICE: ("invoice", "bill to", "amount due", "invoice no", "inv #"),
        DocType.RECEIPT: ("receipt", "cashier", "thank you for your purchase", "change due"),
        DocType.BANK_STATEMENT: ("statement of account", "bank statement", "beginning balance", "ending balance", "account number"),
    }
    scores: dict[DocType, int] = {}
    tiebreak: dict[DocType, int] = {}
    for doc_type, keys in keywords.items():
        positions = [lowered.find(k) for k in keys if k in lowered]
        scores[doc_type] = len(positions)
        # Ties are broken by document position: the strongest keyword found
        # earliest (usually the title/header) wins, so a receipt referencing
        # a PO is still typed as a receipt.
        tiebreak[doc_type] = min(positions) if positions else len(lowered)

    best = max(scores, key=lambda t: (scores[t], -tiebreak[t]))
    if scores[best] == 0:
        return fallback or DocType.INVOICE
    return best