"""Attachment downloader and text extractor for PDF and HWPX files (Zone 1)."""

from __future__ import annotations

import logging
import re
import tempfile
from pathlib import Path
from urllib.parse import unquote, urlparse

import pymupdf
import requests
from hwpx import TextExtractor

logger = logging.getLogger(__name__)

DEFAULT_MAX_TEXT_CHARS = 15000
SUPPORTED_EXTENSIONS = {".pdf", ".hwpx"}

_CD_FILENAME_STAR_RE = re.compile(r"filename\*\s*=\s*(?:UTF-8''|utf-8'')?([^;\r\n]+)")
_CD_FILENAME_RE = re.compile(r'filename\s*=\s*"?([^";\r\n]+)"?')


def truncate_text(text: str, max_chars: int = DEFAULT_MAX_TEXT_CHARS) -> str:
    """Normalize surrounding whitespace and truncate text safely to max_chars."""
    if max_chars <= 0 or not text:
        return ""

    cleaned = text.strip()
    if len(cleaned) <= max_chars:
        return cleaned
    return cleaned[:max_chars]


def extract_text_from_pdf(
    source: Path | bytes,
    max_chars: int = DEFAULT_MAX_TEXT_CHARS,
) -> str:
    """Extract text from a PDF file path or raw bytes, returning '' on error."""
    if max_chars <= 0:
        return ""

    doc = None
    try:
        if isinstance(source, (bytes, bytearray)):
            doc = pymupdf.open(stream=bytes(source), filetype="pdf")
        else:
            path = Path(source)
            if not path.exists():
                logger.warning("PDF file not found: %s", path)
                return ""
            doc = pymupdf.open(str(path))

        chunks: list[str] = []
        total_len = 0
        for page in doc:
            page_text = page.get_text("text") or ""
            if page_text:
                chunks.append(page_text)
                total_len += len(page_text) + 1
                if total_len >= max_chars:
                    break

        return truncate_text("\n".join(chunks), max_chars=max_chars)
    except Exception as exc:
        logger.warning("Failed to parse PDF attachment: %s", exc)
        return ""
    finally:
        if doc is not None:
            try:
                doc.close()
            except Exception as close_exc:
                logger.debug("Failed to close PDF document cleanly: %s", close_exc)


def extract_text_from_hwpx(
    source: Path | bytes,
    max_chars: int = DEFAULT_MAX_TEXT_CHARS,
) -> str:
    """Extract text from an HWPX file path or raw bytes, returning '' on error."""
    if max_chars <= 0:
        return ""

    try:
        if isinstance(source, (bytes, bytearray)):
            with tempfile.TemporaryDirectory() as tmp_dir:
                tmp_path = Path(tmp_dir) / "attachment.hwpx"
                tmp_path.write_bytes(bytes(source))
                with TextExtractor(tmp_path) as extractor:
                    extracted = extractor.extract_text() or ""
        else:
            path = Path(source)
            if not path.exists():
                logger.warning("HWPX file not found: %s", path)
                return ""
            with TextExtractor(path) as extractor:
                extracted = extractor.extract_text() or ""

        return truncate_text(extracted, max_chars=max_chars)
    except Exception as exc:
        logger.warning("Failed to parse HWPX attachment: %s", exc)
        return ""


def _extract_filename_from_cd(content_disposition: str | None) -> str:
    """Parse filename from Content-Disposition HTTP header."""
    if not content_disposition:
        return ""

    star_match = _CD_FILENAME_STAR_RE.search(content_disposition)
    if star_match:
        return unquote(star_match.group(1).strip().strip('"'))

    plain_match = _CD_FILENAME_RE.search(content_disposition)
    if plain_match:
        return unquote(plain_match.group(1).strip().strip('"'))

    return ""


def detect_attachment_extension(
    url: str,
    filename_hint: str | None = None,
    content_disposition: str | None = None,
    content_type: str | None = None,
    data: bytes | None = None,
) -> str:
    """Determine attachment file extension from hints, headers, URL, or magic bytes."""
    candidates = [
        filename_hint or "",
        _extract_filename_from_cd(content_disposition),
        urlparse(url).path,
    ]
    for candidate in candidates:
        suffix = Path(candidate.strip()).suffix.lower()
        if suffix:
            return suffix

    if content_type:
        ct_lower = content_type.lower()
        if "pdf" in ct_lower:
            return ".pdf"
        if "hwpx" in ct_lower:
            return ".hwpx"

    if data and data.startswith(b"%PDF-"):
        return ".pdf"

    return ""


def _parse_single_attachment_url(
    url: str,
    max_chars: int,
    filename_hint: str | None,
    timeout: int,
) -> str:
    """Download and extract text from a single URL with full error isolation."""
    try:
        response = requests.get(url, timeout=timeout)
        response.raise_for_status()
    except requests.RequestException as exc:
        logger.warning("Failed to download attachment (%s): %s", url, exc)
        return ""

    raw_bytes = response.content or b""
    if not raw_bytes:
        logger.warning("Downloaded attachment is empty: %s", url)
        return ""

    headers = getattr(response, "headers", {}) or {}
    ext = detect_attachment_extension(
        url=url,
        filename_hint=filename_hint,
        content_disposition=headers.get("Content-Disposition"),
        content_type=headers.get("Content-Type"),
        data=raw_bytes,
    )

    if ext == ".pdf":
        return extract_text_from_pdf(raw_bytes, max_chars=max_chars)
    if ext == ".hwpx":
        return extract_text_from_hwpx(raw_bytes, max_chars=max_chars)

    logger.info("Unsupported attachment format '%s' for URL: %s", ext or "unknown", url)
    return ""


def parse_attachment_from_url(
    url: str,
    max_chars: int = DEFAULT_MAX_TEXT_CHARS,
    filename_hint: str | None = None,
    timeout: int = 20,
) -> str:
    """Download and extract text from one or '@'-separated attachment URLs."""
    if not url or max_chars <= 0:
        return ""

    urls = [part.strip() for part in url.split("@") if part.strip()]
    hints = (
        [part.strip() for part in filename_hint.split("@")]
        if filename_hint
        else []
    )

    extracted_parts: list[str] = []
    remaining = max_chars

    for idx, single_url in enumerate(urls):
        hint = hints[idx] if idx < len(hints) else None
        text = _parse_single_attachment_url(
            url=single_url,
            max_chars=remaining,
            filename_hint=hint,
            timeout=timeout,
        )
        if text:
            extracted_parts.append(text)
            remaining -= len(text) + 1
            if remaining <= 0:
                break

    return truncate_text("\n".join(extracted_parts), max_chars=max_chars)
