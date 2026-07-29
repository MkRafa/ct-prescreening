"""PDF text extraction.

Both the CorEvitas protocols and the EzDerm progress notes are true text PDFs, so
no OCR is needed. Two quirks are worth handling:

- The EzDerm notes repeat a patient banner and a clinic footer on every page.
  Roughly a third of the extracted characters in a 10-page note are that chrome.
- Some notes come out tab-separated rather than space-separated.
"""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

try:
    from pypdf import PdfReader
except ImportError:  # pypdf is the maintained successor; PyPDF2 works identically here
    from PyPDF2 import PdfReader


def extract_pages(path: Path) -> list[str]:
    reader = PdfReader(str(path))
    return [normalize(page.extract_text() or "") for page in reader.pages]


def normalize(text: str) -> str:
    text = text.replace("\t", " ").replace("\xa0", " ")
    lines = [re.sub(r" {2,}", " ", line).strip() for line in text.splitlines()]
    return "\n".join(lines)


def strip_page_chrome(pages: list[str], threshold: float = 0.5) -> str:
    """Drop lines that repeat on more than `threshold` of pages.

    Page banners, clinic addresses, and "Page N of M" footers all repeat; clinical
    content does not. Numeric-only and page-marker lines are always dropped.
    """
    if len(pages) < 3:
        return "\n".join(pages)

    counts: Counter[str] = Counter()
    for page in pages:
        counts.update({line for line in page.splitlines() if line})

    cutoff = len(pages) * threshold
    boilerplate = {line for line, n in counts.items() if n > cutoff}

    kept: list[str] = []
    for page in pages:
        for line in page.splitlines():
            if not line or line in boilerplate:
                continue
            if re.fullmatch(r"Page \d+\s*of\s*\d+", line):
                continue
            kept.append(line)
    return "\n".join(kept)


def read_document(path: Path, *, strip_chrome: bool = False) -> str:
    pages = extract_pages(path)
    if strip_chrome:
        return strip_page_chrome(pages)
    return "\n".join(f"\n=== PAGE {i} ===\n{page}" for i, page in enumerate(pages, 1))
