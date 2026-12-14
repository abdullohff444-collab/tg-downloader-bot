"""PDF and plain-document helpers based on pypdf and the standard library."""

from __future__ import annotations

import zipfile
from pathlib import Path
from xml.etree import ElementTree


class PdfError(RuntimeError):
    pass


def parse_page_ranges(spec: str, max_pages: int) -> list[int]:
    """'1-3,5' -> [0,1,2,4] (zero-based, validated)."""
    pages: list[int] = []
    spec = (spec or "").replace(" ", "")
    if not spec:
        raise PdfError("empty range")
    for chunk in spec.split(","):
        if not chunk:
            continue
        if "-" in chunk:
            start_s, end_s = chunk.split("-", 1)
            start = int(start_s)
            end = int(end_s)
        else:
            start = end = int(chunk)
        if start > end:
            start, end = end, start
        for page in range(start, end + 1):
            if 1 <= page <= max_pages and (page - 1) not in pages:
                pages.append(page - 1)
    if not pages:
        raise PdfError("no pages")
    return sorted(pages)


def merge(paths: list[Path], out: Path) -> Path:
    try:
        from pypdf import PdfReader, PdfWriter
    except ImportError as exc:
        raise PdfError("pypdf is not installed") from exc
    writer = PdfWriter()
    for path in paths:
        try:
            reader = PdfReader(str(path))
            if reader.is_encrypted:
                raise PdfError("encrypted pdf")
            for page in reader.pages:
                writer.add_page(page)
        except PdfError:
            raise
        except Exception as exc:  # noqa: BLE001 - pypdf raises many types
            raise PdfError(f"cannot read {path.name}") from exc
    with out.open("wb") as fh:
        writer.write(fh)
    return out


def split(path: Path, pages: list[int], outdir: Path) -> list[Path]:
    try:
        from pypdf import PdfReader, PdfWriter
    except ImportError as exc:
        raise PdfError("pypdf is not installed") from exc
    try:
        reader = PdfReader(str(path))
        if reader.is_encrypted:
            raise PdfError("encrypted pdf")
    except PdfError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise PdfError("cannot read pdf") from exc
    outputs: list[Path] = []
    for page_index in pages:
        writer = PdfWriter()
        writer.add_page(reader.pages[page_index])
        out = outdir / f"page_{page_index + 1}.pdf"
        with out.open("wb") as fh:
            writer.write(fh)
        outputs.append(out)
    return outputs


def compress(path: Path, out: Path) -> Path:
    try:
        from pypdf import PdfReader, PdfWriter
    except ImportError as exc:
        raise PdfError("pypdf is not installed") from exc
    try:
        reader = PdfReader(str(path))
        if reader.is_encrypted:
            raise PdfError("encrypted pdf")
        writer = PdfWriter()
        for page in reader.pages:
            try:
                page.compress_content_streams()
            except Exception:  # noqa: BLE001 - best effort per page
                pass
            writer.add_page(page)
        writer.compress_identical_objects()
        with out.open("wb") as fh:
            writer.write(fh)
    except PdfError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise PdfError("cannot compress pdf") from exc
    return out


def extract_pdf_text(path: Path, max_chars: int = 20000) -> str:
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise PdfError("pypdf is not installed") from exc
    try:
        reader = PdfReader(str(path))
        if reader.is_encrypted:
            raise PdfError("encrypted pdf")
        chunks: list[str] = []
        length = 0
        for page in reader.pages:
            text = page.extract_text() or ""
            chunks.append(text)
            length += len(text)
            if length > max_chars:
                break
        return "\n".join(chunks)[:max_chars].strip()
    except PdfError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise PdfError("cannot extract pdf text") from exc


def extract_docx_text(path: Path, max_chars: int = 20000) -> str:
    try:
        with zipfile.ZipFile(path) as zf:
            xml = zf.read("word/document.xml")
        root = ElementTree.fromstring(xml)
        texts = [node.text or "" for node in root.iter() if node.tag.endswith("}t")]
        return "\n".join(texts)[:max_chars].strip()
    except Exception as exc:  # noqa: BLE001
        raise PdfError("cannot read docx") from exc


def extract_text_file(path: Path, max_chars: int = 20000) -> str:
    raw = path.read_bytes()[: max_chars * 4]
    for encoding in ("utf-8", "utf-16", "cp1251"):
        try:
            return raw.decode(encoding)[:max_chars].strip()
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")[:max_chars].strip()


def extract_document_text(path: Path, max_chars: int = 20000) -> str:
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        return extract_pdf_text(path, max_chars)
    if suffix == ".docx":
        return extract_docx_text(path, max_chars)
    if suffix in {".txt", ".srt", ".md", ".csv", ".json"}:
        return extract_text_file(path, max_chars)
    raise PdfError("unsupported document")
