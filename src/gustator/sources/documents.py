"""Text-only capture from supplied document bytes. No network access."""

import re
from io import BytesIO

from pypdf import PdfReader, apply_configuration
from pypdf.errors import LimitReachedError, PyPdfError
from trafilatura import bare_extraction

from ..domain import GustatorError, Origin, Segment, Source

BLOCKED = re.compile(
    r"^(?:access denied|403 forbidden|404 not found|just a moment[.!…]*$|checking your browser|"
    r"(?:please )?(?:verify (?:that )?you are (?:a )?human|enable javascript|"
    r"(?:sign in|log in|subscribe) to (?:continue|read|unlock|access))|"
    r"cookie (?:preferences|settings)$|you(?: have|['’]ve) reached (?:your|the) [^.\n]*limit|"
    r"this (?:article|content) is (?:only )?available to subscribers)",
    re.IGNORECASE | re.MULTILINE,
)
MAX_PAGE_BYTES = 8_000_000
MAX_DOCUMENT_BYTES = 64_000_000
PDF_LIMITS = {
    "page_tree_maximum_entries": 2500,
    "array_based_stream_maximum_output_length": MAX_PAGE_BYTES,
    "zlib_maximum_output_length": MAX_PAGE_BYTES,
    "lzw_maximum_output_length": MAX_PAGE_BYTES,
    "run_length_maximum_output_length": MAX_PAGE_BYTES,
    "brotli_maximum_output_length": MAX_PAGE_BYTES,
    "ascii85_maximum_output_length": MAX_PAGE_BYTES,
    "jbig2dec_binary": None,
}


def paragraphs(text: str, origin: Origin) -> list[Segment]:
    lines = filter(None, map(str.strip, text.splitlines()))
    return [
        Segment(text=line, origin=origin, location=f"Paragraph {n}", start=None, speaker=None)
        for n, line in enumerate(lines, start=1)
    ]


def article(data: bytes, url: str) -> Source:
    # Disable fallback extraction: it can turn an empty page's navigation into an article.
    doc = bare_extraction(
        data, url=url, fast=True, favor_precision=True, include_comments=False, with_metadata=True
    )
    if not doc or not doc.text or BLOCKED.search(doc.title or "") or BLOCKED.search(doc.text):
        raise GustatorError("No public article text found. Paste the article text instead.")
    return Source(
        kind="Article",
        title=doc.title or url,
        author=doc.author,
        published=doc.date,
        url=url,
        duration=None,
        coverage="full",
        notes=[],
        segments=paragraphs(doc.text, "article"),
    )


def pdf(data: bytes, url: str | None, name: str) -> Source:
    segments = []
    total = 0
    try:
        with apply_configuration(**PDF_LIMITS), PdfReader(BytesIO(data)) as reader:
            if reader.is_encrypted:
                raise GustatorError("Upload an unlocked PDF.")
            info = reader.metadata
            title = info.title if info else None
            author = info.author if info else None
            for n, page in enumerate(reader.pages, start=1):
                contents = page.get_contents()
                if contents is None:
                    continue
                # Limit decoded bytes before pypdf allocates the much larger operator tree.
                size = len(contents.get_data())
                total += size
                if size > MAX_PAGE_BYTES or total > MAX_DOCUMENT_BYTES:
                    raise LimitReachedError
                text = page.extract_text().strip()
                if text:
                    segments.append(
                        Segment(
                            text=text, origin="pdf", location=f"Page {n}", start=None, speaker=None
                        )
                    )
            missing = len(reader.pages) - len(segments)
    except LimitReachedError as exc:
        raise GustatorError(
            "PDF exceeds safe extraction limits. Upload a smaller section."
        ) from exc
    except (PyPdfError, ValueError, TypeError, KeyError, OSError) as exc:
        raise GustatorError("Cannot read this PDF. Upload a valid, unlocked PDF.") from exc

    if not segments:
        raise GustatorError("No readable text in this PDF. Run OCR on scanned pages first.")
    notes = ["Only the PDF text was read. Visual content was not evaluated."]
    if missing:
        notes.append(f"Pages without extractable text: {missing}. Scanned pages need OCR.")
    return Source(
        kind="PDF",
        title=title if isinstance(title, str) and title.strip() else name,
        author=author if author and author.strip() else None,
        published=None,
        url=url,
        duration=None,
        coverage="partial" if missing else "full",
        notes=notes,
        segments=segments,
    )
