"""What an uploaded file really is, decided from its bytes, never from its name or the browser's type.

A name ending in .pdf, .txt, .md or .markdown must agree with the bytes, or the file is refused.

Accepted: PDF (not encrypted, 1 to UPLOAD_MAX_PAGES pages), and UTF-8 text (shown as Markdown when the
name ends in .md). Anything else is refused with a message the user can act on.
"""

import io
import re
import unicodedata
from dataclasses import dataclass
from pathlib import PurePath

from pypdf import PdfReader
from pypdf.errors import PdfReadError


class FileRefused(ValueError):
    """The message is safe to show the user."""


@dataclass(frozen=True)
class CheckedFile:
    mime_type: str
    page_count: int | None


MARKDOWN_SUFFIXES = frozenset({".md", ".markdown"})
TEXT_SUFFIXES = MARKDOWN_SUFFIXES | {".txt"}
# Shown to the person (GET /api/me) so the upload sheet states what is really accepted.
ACCEPTED_SUFFIXES = (".pdf", ".txt", ".md", ".markdown")
NOT_A_PDF = "This file's name says PDF but it isn't one. Upload the original file."
NOT_TEXT = (
    "This file's name says text but it is a PDF. Upload the original file, or rename it to end in .pdf."
)


def check_file(data: bytes, filename: str, *, max_pages: int) -> CheckedFile:
    if not data:
        raise FileRefused("The file is empty.")
    suffix = PurePath(filename).suffix.lower()
    # The PDF header may follow a few junk bytes; readers accept it within the first kilobyte.
    is_pdf = b"%PDF-" in data[:1024]
    # A known extension must match the bytes, so a file is never stored as something its name denies.
    # Other names (no extension, or one we do not list) are decided from the bytes alone.
    if suffix == ".pdf" and not is_pdf:
        raise FileRefused(NOT_A_PDF)
    if suffix in TEXT_SUFFIXES and is_pdf:
        raise FileRefused(NOT_TEXT)
    if is_pdf:
        return CheckedFile("application/pdf", _pdf_pages(data, max_pages))
    if b"\x00" not in data:
        try:
            data.decode("utf-8-sig")
        except UnicodeDecodeError:
            pass
        else:
            return CheckedFile("text/markdown" if suffix in MARKDOWN_SUFFIXES else "text/plain", None)
    raise FileRefused("Only PDF, plain text and Markdown files can be added.")


def _pdf_pages(data: bytes, max_pages: int) -> int:
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise FileRefused("This PDF is password protected. Remove the password and add it again.")
        pages = len(reader.pages)
    except FileRefused:
        raise
    except (PdfReadError, ValueError, KeyError, TypeError, OSError) as exc:
        raise FileRefused("This PDF could not be read. It may be damaged.") from exc
    if pages == 0:
        raise FileRefused("This PDF has no pages.")
    if pages > max_pages:
        raise FileRefused(f"This PDF has {pages} pages. The limit is {max_pages}.")
    return pages


_UNSAFE = re.compile(r"[\x00-\x1f\x7f/\\]")


def clean_filename(raw: str | None) -> str:
    """The name shown in the library: last path part only, no control characters, at most 300 chars."""
    name = PurePath((raw or "").replace("\\", "/")).name
    name = _UNSAFE.sub("", unicodedata.normalize("NFC", name)).strip()
    return name[:300] or "Untitled"


def title_from(filename: str) -> str:
    stem = PurePath(filename).stem.replace("_", " ").strip()
    return (stem or filename)[:300]
