"""Local, free tools: files, images, video, documents, data, audio tags, text.

Every function here is synchronous and side-effect free apart from writing
outputs into the given outdir. Handlers call them through a worker thread.
"""

from __future__ import annotations

import base64
import binascii
import csv
import hashlib
import io
import json
import re
import secrets
import shutil
import string
import tarfile
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import config
from services import ffmpeg, pdf as pdf_service
from utils.validators import safe_filename

MAX_ARCHIVE_ENTRIES = 200
MAX_ARCHIVE_BYTES = 200 * 1024 * 1024
MAX_TEXT_INPUT = 100_000
MAX_LINES = 5000
SAFE_IMAGE_SIDES = (16, 4096)


class ToolkitError(RuntimeError):
    """User-presentable failure; ``code`` maps to a locale ``e_tk_<code>``."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(detail or code)
        self.code = code


# --------------------------------------------------------------------- files


def human_size(size: float) -> str:
    value = float(max(0, size or 0))
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{int(value)} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"


def file_hash(path: Path) -> dict:
    """Return SHA-256 and MD5 for a file in a single streaming pass."""
    sha = hashlib.sha256()
    md5 = hashlib.md5()
    size = 0
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(256 * 1024)
            if not chunk:
                break
            size += len(chunk)
            sha.update(chunk)
            md5.update(chunk)
    return {"sha256": sha.hexdigest(), "md5": md5.hexdigest(), "size": size, "name": path.name}


def _looks_binary(sample: bytes) -> bool:
    if not sample:
        return False
    if b"\x00" in sample:
        return True
    control = sum(1 for b in sample if b < 9 or 13 < b < 32)
    return control > len(sample) * 0.1


def file_info(path: Path) -> dict:
    size = path.stat().st_size
    with path.open("rb") as fh:
        head = fh.read(4096)
    suffix = path.suffix.lower().lstrip(".") or "unknown"
    info = {
        "name": path.name,
        "size": size,
        "extension": suffix,
        "binary": _looks_binary(head),
        "head_hex": head[:16].hex(" "),
        "lines": None,
    }
    if not info["binary"] and size <= 5 * 1024 * 1024:
        text = pdf_service.extract_text_file(path, max_chars=5 * 1024 * 1024)
        info["lines"] = text.count("\n") + (1 if text else 0)
    return info


def _safe_arcname(name: str) -> str:
    cleaned = (name or "").replace("\\", "/")
    parts = [part for part in cleaned.split("/") if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts) or cleaned.startswith("/"):
        raise ToolkitError("unsafe", name)
    if ":" in parts[0]:
        raise ToolkitError("unsafe", name)
    return "/".join(safe_filename(part, fallback="file") for part in parts)


def archive_unpack(path: Path, outdir: Path) -> dict:
    """Safely unpack a zip/tar archive and re-pack the files into a fresh zip.

    Re-packing guarantees only plain regular files are delivered back, so the
    original archive can never smuggle symlinks, absolute paths or traversal.
    """
    work = outdir / "unpacked"
    work.mkdir(parents=True, exist_ok=True)
    total = 0
    count = 0
    names: list[str] = []
    lower = path.name.lower()
    try:
        if lower.endswith((".zip", ".docx", ".xlsx", ".epub")) or (
            zipfile.is_zipfile(path) and not lower.endswith((".tar", ".tgz", ".gz", ".bz2", ".xz"))
        ):
            with zipfile.ZipFile(path) as zf:
                for member in zf.infolist():
                    if member.is_dir():
                        continue
                    if len(names) >= MAX_ARCHIVE_ENTRIES:
                        raise ToolkitError("unsafe", "too many entries")
                    name = _safe_arcname(member.filename)
                    if member.file_size > MAX_ARCHIVE_BYTES or total + member.file_size > MAX_ARCHIVE_BYTES:
                        raise ToolkitError("unsafe", "archive too large")
                    target = work / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(member) as src, target.open("wb") as dst:
                        shutil.copyfileobj(src, dst, length=256 * 1024)
                    total += member.file_size
                    count += 1
                    names.append(name)
        elif tarfile.is_tarfile(path):
            with tarfile.open(path) as tf:
                for member in tf.getmembers():
                    if member.isdir():
                        continue
                    if not member.isfile():
                        raise ToolkitError("unsafe", "links are not allowed")
                    if len(names) >= MAX_ARCHIVE_ENTRIES:
                        raise ToolkitError("unsafe", "too many entries")
                    name = _safe_arcname(member.name)
                    if member.size > MAX_ARCHIVE_BYTES or total + member.size > MAX_ARCHIVE_BYTES:
                        raise ToolkitError("unsafe", "archive too large")
                    src = tf.extractfile(member)
                    if src is None:
                        continue
                    target = work / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with src, target.open("wb") as dst:
                        shutil.copyfileobj(src, dst, length=256 * 1024)
                    total += member.size
                    count += 1
                    names.append(name)
        else:
            raise ToolkitError("unsupported", "unknown archive format")
    except ToolkitError:
        raise
    except (zipfile.BadZipFile, tarfile.TarError, EOFError, OSError) as exc:
        raise ToolkitError("unsupported", "broken archive") from exc
    except Exception as exc:  # noqa: BLE001 - encryption, bad compression...
        raise ToolkitError("bad_input", "cannot unpack") from exc
    if count == 0:
        raise ToolkitError("empty", "archive is empty")
    out_zip = outdir / (safe_filename(path.stem, fallback="archive")[:40] + "_unpacked.zip")
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for name in names:
            zf.write(work / name, arcname=name)
    return {"path": out_zip, "count": count, "bytes": total, "names": names[:30]}


# -------------------------------------------------------------------- images


def _open_image(path: Path):
    from PIL import Image, ImageOps

    Image.MAX_IMAGE_PIXELS = 40_000_000
    try:
        img = Image.open(path)
        img = ImageOps.exif_transpose(img)
        return img
    except Exception as exc:  # noqa: BLE001 - Pillow raises many types
        raise ToolkitError("unsupported", "cannot open image") from exc


def _flatten(img, background=(255, 255, 255)):
    from PIL import Image

    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        canvas = Image.new("RGB", rgba.size, background)
        canvas.paste(rgba, mask=rgba.split()[-1])
        return canvas
    return img.convert("RGB")


def compress_image(path: Path, outdir: Path) -> dict:
    img = _open_image(path)
    before = path.stat().st_size
    if max(img.size) > 1920:
        img.thumbnail((1920, 1920))
    rgb = _flatten(img)
    out = outdir / "compressed.jpg"
    rgb.save(out, "JPEG", quality=80, optimize=True)
    return {"path": out, "before": before, "after": out.stat().st_size, "size": rgb.size}


def image_to_webp(path: Path, outdir: Path) -> dict:
    img = _open_image(path)
    before = path.stat().st_size
    if max(img.size) > 4096:
        img.thumbnail((4096, 4096))
    out = outdir / "converted.webp"
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        img.convert("RGBA").save(out, "WEBP", quality=85, method=4)
    else:
        img.convert("RGB").save(out, "WEBP", quality=85, method=4)
    return {"path": out, "before": before, "after": out.stat().st_size}


def parse_size(spec: str) -> tuple[int, int | None]:
    """'1280' -> (1280, None); '1280x720' -> (1280, 720)."""
    text = (spec or "").strip().lower().replace(" ", "").replace("х", "x").replace("*", "x")
    match = re.fullmatch(r"(\d{2,4})(?:x(\d{2,4}))?", text)
    if not match:
        raise ToolkitError("bad_input", "size")
    width = int(match.group(1))
    height = int(match.group(2)) if match.group(2) else None
    lo, hi = SAFE_IMAGE_SIDES
    if not lo <= width <= hi or (height is not None and not lo <= height <= hi):
        raise ToolkitError("bad_input", "size range")
    return width, height


def resize_image(path: Path, outdir: Path, width: int, height: int | None) -> dict:
    from PIL import Image

    img = _open_image(path)
    original = img.size
    if height is None:
        if img.width == 0:
            raise ToolkitError("unsupported", "empty image")
        height = max(1, round(img.height * width / img.width))
    target = (width, height)
    if img.mode not in ("RGB", "RGBA", "L"):
        img = img.convert("RGBA" if "A" in img.getbands() else "RGB")
    resized = img.resize(target, Image.Resampling.LANCZOS)
    keep_png = path.suffix.lower() == ".png" or "A" in resized.getbands()
    if keep_png:
        out = outdir / "resized.png"
        resized.save(out, "PNG", optimize=True)
    else:
        out = outdir / "resized.jpg"
        resized.convert("RGB").save(out, "JPEG", quality=90, optimize=True)
    return {"path": out, "before": original, "after": resized.size}


# --------------------------------------------------------------------- video


def video_compress(path: Path, outdir: Path) -> dict:
    out = outdir / "compressed.mp4"
    ffmpeg._run(
        [
            "-i", str(path),
            "-vf", "scale='min(1280,iw)':'min(720,ih)':force_original_aspect_ratio=decrease,"
            "scale=trunc(iw/2)*2:trunc(ih/2)*2",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "28",
            "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart",
            str(out),
        ]
    )
    if not out.is_file():
        raise ToolkitError("unsupported", "ffmpeg produced no file")
    return {"path": out, "before": path.stat().st_size, "after": out.stat().st_size}


def video_to_mp3(path: Path, outdir: Path) -> dict:
    out = outdir / "audio.mp3"
    ffmpeg._run(["-i", str(path), "-vn", "-c:a", "libmp3lame", "-b:a", "128k", str(out)])
    if not out.is_file():
        raise ToolkitError("unsupported", "ffmpeg produced no file")
    return {"path": out}


def video_to_gif(path: Path, outdir: Path, seconds: int = 5) -> dict:
    out = outdir / "animation.gif"
    ffmpeg._run(
        [
            "-t", str(seconds),
            "-i", str(path),
            "-vf", "fps=10,scale=480:-1:flags=lanczos,split[s0][s1];"
            "[s0]palettegen=max_colors=128[p];[s1][p]paletteuse",
            str(out),
        ]
    )
    if not out.is_file():
        raise ToolkitError("unsupported", "ffmpeg produced no file")
    return {"path": out, "seconds": seconds}


# ----------------------------------------------------------------- documents


def docx_to_text(path: Path, outdir: Path) -> dict:
    """DOCX -> plain text (via the existing XML-based extractor)."""
    try:
        text = pdf_service.extract_docx_text(path, max_chars=200_000)
    except pdf_service.PdfError as exc:
        raise ToolkitError("unsupported", "docx") from exc
    out = outdir / "document.txt"
    out.write_text(text, encoding="utf-8")
    return {"path": out, "chars": len(text)}


def pdf_to_text(path: Path, outdir: Path) -> dict:
    try:
        text = pdf_service.extract_pdf_text(path, max_chars=200_000)
    except pdf_service.PdfError as exc:
        raise ToolkitError("unsupported", "pdf") from exc
    out = outdir / "document.txt"
    out.write_text(text, encoding="utf-8")
    return {"path": out, "chars": len(text)}


_PDF_FONT_CANDIDATES = (
    str(config.BASE_DIR / "assets" / "DejaVuSans.ttf"),
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "C:/Windows/Fonts/arial.ttf",
)


def txt_to_pdf(path: Path, outdir: Path) -> dict:
    try:
        from reportlab.lib.pagesizes import A4
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.pdfgen import canvas
    except ImportError as exc:
        raise ToolkitError("missing_lib", "reportlab") from exc
    text = pdf_service.extract_text_file(path, max_chars=200_000)
    out = outdir / "document.pdf"
    font_name = "Helvetica"
    for candidate in _PDF_FONT_CANDIDATES:
        if Path(candidate).is_file():
            try:
                if "DejaVuSans" not in pdfmetrics.getRegisteredFontNames():
                    pdfmetrics.registerFont(TTFont("DejaVuSans", candidate))
                font_name = "DejaVuSans"
                break
            except Exception:  # noqa: BLE001 - bad font file, try the next one
                continue
    page_width, page_height = A4
    left, top, bottom = 40, 50, 50
    max_width = page_width - left * 2
    size = 10
    leading = size * 1.4
    pdf = canvas.Canvas(str(out), pagesize=A4)
    pdf.setTitle(safe_filename(path.stem, fallback="document")[:60])
    pdf.setFont(font_name, size)
    y = page_height - top
    for raw_line in text.splitlines() or [""]:
        line = raw_line.rstrip()
        # Wrap by words; hard-split single words that are too long.
        pieces: list[str] = []
        current = ""
        for word in line.split(" "):
            candidate = word if not current else current + " " + word
            if pdfmetrics.stringWidth(candidate, font_name, size) <= max_width:
                current = candidate
                continue
            if current:
                pieces.append(current)
            current = ""
            while pdfmetrics.stringWidth(word, font_name, size) > max_width and len(word) > 1:
                cut = len(word)
                while cut > 1 and pdfmetrics.stringWidth(word[:cut], font_name, size) > max_width:
                    cut -= 1
                pieces.append(word[:cut])
                word = word[cut:]
            current = word
        pieces.append(current)
        for piece in pieces:
            if y < bottom:
                pdf.showPage()
                pdf.setFont(font_name, size)
                y = page_height - top
            pdf.drawString(left, y, piece)
            y -= leading
    pdf.save()
    return {"path": out, "pages": int(pdf.getPageNumber())}


# ---------------------------------------------------------------------- data


def _read_text_auto(path: Path, limit: int = 20 * 1024 * 1024) -> str:
    raw = path.read_bytes()[:limit]
    for encoding in ("utf-8-sig", "utf-16", "cp1251"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def _xlsx_safe(value: str) -> str:
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

    return ILLEGAL_CHARACTERS_RE.sub("", value)


def _sniff_delimiter(sample: str) -> str:
    first = next((line for line in sample.splitlines() if line.strip()), "")
    if first.count(";") > first.count(",") and first.count(";") > first.count("\t"):
        return ";"
    if first.count("\t") > first.count(","):
        return "\t"
    return ","


def csv_to_xlsx(path: Path, outdir: Path, max_rows: int = 5000) -> dict:
    try:
        from openpyxl import Workbook
    except ImportError as exc:
        raise ToolkitError("missing_lib", "openpyxl") from exc
    text = _read_text_auto(path)
    if not text.strip():
        raise ToolkitError("empty", "empty csv")
    delimiter = _sniff_delimiter(text[:8192])
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    wb = Workbook(write_only=True)
    sheet = wb.create_sheet("Sheet1")
    rows = 0
    for row in reader:
        if rows >= max_rows:
            break
        values = []
        for cell in row[:100]:
            if cell == "":
                values.append(None)
                continue
            cleaned = _xlsx_safe(cell)
            values.append(cleaned)
        sheet.append(values)
        rows += 1
    if rows == 0:
        raise ToolkitError("empty", "empty csv")
    out = outdir / "converted.xlsx"
    wb.save(out)
    return {"path": out, "rows": rows}


def xlsx_to_csv(path: Path, outdir: Path, max_rows: int = 10000) -> dict:
    try:
        from openpyxl import load_workbook
    except ImportError as exc:
        raise ToolkitError("missing_lib", "openpyxl") from exc
    try:
        wb = load_workbook(path, read_only=True, data_only=True)
    except Exception as exc:  # noqa: BLE001 - openpyxl raises many types
        raise ToolkitError("unsupported", "xlsx") from exc
    try:
        sheet = wb.worksheets[0]
        out = outdir / "converted.csv"
        rows = 0
        with out.open("w", encoding="utf-8-sig", newline="") as fh:
            writer = csv.writer(fh)
            for row in sheet.iter_rows(values_only=True):
                if rows >= max_rows:
                    break
                writer.writerow(["" if cell is None else str(cell) for cell in row])
                rows += 1
    finally:
        wb.close()
    if rows == 0:
        raise ToolkitError("empty", "empty sheet")
    return {"path": out, "rows": rows}


def format_json(text: str) -> str:
    raw = (text or "").strip()
    if not raw:
        raise ToolkitError("empty", "empty json")
    if len(raw) > MAX_TEXT_INPUT:
        raise ToolkitError("bad_input", "json too large")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ToolkitError("invalid_json", f"{exc.msg} (line {exc.lineno}, col {exc.colno})") from exc
    return json.dumps(data, ensure_ascii=False, indent=2, sort_keys=False)


# ------------------------------------------------------------- audio metadata


def _local_tag(tags: dict, key: str) -> str:
    for name in (key, key.lower(), key.upper(), key.capitalize()):
        value = tags.get(name)
        if value:
            if isinstance(value, (list, tuple)):
                return ", ".join(str(item) for item in value)
            return str(value)
    return ""


def audio_tags(path: Path) -> dict:
    try:
        import mutagen
    except ImportError as exc:
        raise ToolkitError("missing_lib", "mutagen") from exc
    try:
        audio = mutagen.File(path, easy=True)
    except Exception as exc:  # noqa: BLE001 - mutagen raises many types
        raise ToolkitError("unsupported", "audio") from exc
    if audio is None:
        raise ToolkitError("unsupported", "audio")
    info = getattr(audio, "info", None)
    tags = dict(getattr(audio, "tags", None) or {})
    result = {
        "name": path.name,
        "size": path.stat().st_size,
        "duration": float(getattr(info, "length", 0) or 0),
        "bitrate": int(getattr(info, "bitrate", 0) or 0),
        "sample_rate": int(getattr(info, "sample_rate", 0) or 0),
        "channels": int(getattr(info, "channels", 0) or 0),
        "title": _local_tag(tags, "title"),
        "artist": _local_tag(tags, "artist"),
        "album": _local_tag(tags, "album"),
        "albumartist": _local_tag(tags, "albumartist"),
        "genre": _local_tag(tags, "genre"),
        "date": _local_tag(tags, "date"),
        "tracknumber": _local_tag(tags, "tracknumber"),
        "composer": _local_tag(tags, "composer"),
    }
    if path.suffix.lower() == ".mp3":
        try:
            from mutagen.id3 import ID3

            id3 = ID3(path)
            result["has_cover"] = any(frame.FrameID == "APIC" for frame in id3.values())
        except Exception:  # noqa: BLE001 - no ID3 tag
            result["has_cover"] = False
    return result


def audio_cover(path: Path, outdir: Path) -> dict:
    """Extract embedded cover art as PNG/JPG."""
    data: bytes | None = None
    suffix = path.suffix.lower()
    try:
        if suffix == ".mp3":
            from mutagen.id3 import ID3

            for frame in ID3(path).values():
                if frame.FrameID == "APIC" and getattr(frame, "data", None):
                    data = frame.data
                    break
        elif suffix == ".flac":
            from mutagen.flac import FLAC

            pics = FLAC(path).pictures
            if pics:
                data = pics[0].data
        elif suffix in (".m4a", ".mp4", ".aac"):
            from mutagen.mp4 import MP4

            covr = MP4(path).tags.get("covr") if MP4(path).tags else None
            if covr:
                data = bytes(covr[0])
        elif suffix in (".ogg", ".oga", ".opus"):
            from mutagen import File

            audio = File(path)
            if audio is not None:
                blocks = audio.get("metadata_block_picture") or []
                if blocks:
                    from base64 import b64decode

                    from mutagen.flac import Picture

                    data = Picture(b64decode(blocks[0])).data
    except ImportError as exc:
        raise ToolkitError("missing_lib", "mutagen") from exc
    except Exception as exc:  # noqa: BLE001 - broken tags
        raise ToolkitError("unsupported", "cover") from exc
    if not data:
        raise ToolkitError("no_cover", "no embedded cover")
    out = outdir / "cover.img"
    out.write_bytes(data)
    try:
        img = _open_image(out)
        real = outdir / ("cover.png" if img.format == "PNG" else "cover.jpg")
        if img.format == "PNG":
            img.save(real, "PNG")
        else:
            img.convert("RGB").save(real, "JPEG", quality=92)
        out.unlink(missing_ok=True)
        return {"path": real, "size": img.size}
    except ToolkitError:
        raise ToolkitError("unsupported", "cover")
    except Exception as exc:  # noqa: BLE001
        raise ToolkitError("unsupported", "cover") from exc


def parse_tag_spec(spec: str) -> dict[str, str]:
    """'Title | Artist | Album' -> {'title': ..., 'artist': ..., 'album': ...}."""
    raw = (spec or "").strip()
    if not raw:
        raise ToolkitError("bad_input", "tags")
    parts = [part.strip() for part in raw.split("|")]
    if len(parts) > 3 or not any(parts):
        raise ToolkitError("bad_input", "tags")
    keys = ("title", "artist", "album")
    values = {key: (parts[i] if i < len(parts) else "") for i, key in enumerate(keys)}
    if any(len(value) > 200 for value in values.values()):
        raise ToolkitError("bad_input", "tags")
    return values


def audio_set_tags(path: Path, outdir: Path, values: dict[str, str]) -> dict:
    try:
        import mutagen
    except ImportError as exc:
        raise ToolkitError("missing_lib", "mutagen") from exc
    values = {key: str(value).strip()[:200] for key, value in (values or {}).items() if str(value).strip()}
    if not values:
        raise ToolkitError("bad_input", "tags")
    safe_suffix = safe_filename(path.suffix.lstrip("."), fallback="audio")[:8] or "audio"
    out = outdir / f"tagged.{safe_suffix}"
    shutil.copyfile(path, out)
    try:
        audio = mutagen.File(out, easy=True)
    except Exception as exc:  # noqa: BLE001
        raise ToolkitError("unsupported", "audio") from exc
    if audio is None:
        raise ToolkitError("unsupported", "audio")
    if audio.tags is None:
        try:
            audio.add_tags()
        except Exception as exc:  # noqa: BLE001 - format may refuse
            raise ToolkitError("unsupported", "audio") from exc
    for key, value in values.items():
        audio[key] = [value]
    try:
        audio.save()
    except Exception as exc:  # noqa: BLE001
        raise ToolkitError("unsupported", "audio") from exc
    return {"path": out, "tags": values}


# ------------------------------------------------------------------ text tools


def generate_password(spec: str = "") -> dict:
    raw = (spec or "").strip().lower()
    if raw in ("", "16", "сложный", "strong", "сильный"):
        length = 16
        symbols = True
    else:
        match = re.fullmatch(r"(\d{1,3})(?:\s+(simple|letters|буквы))?", raw)
        if not match:
            raise ToolkitError("bad_input", "password length")
        length = int(match.group(1))
        if not 8 <= length <= 128:
            raise ToolkitError("bad_input", "range 8-128")
        symbols = match.group(2) is None
    alphabet = string.ascii_uppercase + string.ascii_lowercase + string.digits
    if symbols:
        alphabet += "!@#$%^&*-_=+?"
    pools = [string.ascii_lowercase, string.ascii_uppercase, string.digits]
    if symbols:
        pools.append("!@#$%^&*-_=+?")
    chars = [secrets.choice(pool) for pool in pools if length >= len(pools)]
    while len(chars) < length:
        chars.append(secrets.choice(alphabet))
    secrets.SystemRandom().shuffle(chars)
    password = "".join(chars)
    return {"password": password, "length": length, "symbols": symbols}


def base64_encode(text: str) -> str:
    raw = text or ""
    if not raw.strip():
        raise ToolkitError("empty", "empty text")
    if len(raw.encode("utf-8")) > MAX_TEXT_INPUT:
        raise ToolkitError("bad_input", "too large")
    return base64.b64encode(raw.encode("utf-8")).decode("ascii")


def base64_decode(text: str) -> str:
    raw = re.sub(r"\s+", "", text or "")
    if not raw:
        raise ToolkitError("empty", "empty text")
    if len(raw) > MAX_TEXT_INPUT * 2:
        raise ToolkitError("bad_input", "too large")
    padded = raw + "=" * (-len(raw) % 4)
    try:
        decoded = base64.b64decode(padded, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ToolkitError("invalid_base64", "not base64") from exc
    if len(decoded) > MAX_TEXT_INPUT * 2:
        raise ToolkitError("bad_input", "too large")
    try:
        return decoded.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ToolkitError("invalid_base64", "not utf-8") from exc


def text_stats(text: str) -> dict:
    raw = text or ""
    if not raw.strip():
        raise ToolkitError("empty", "empty text")
    words = [token for token in re.split(r"\s+", raw.strip()) if token]
    sentences = [s for s in re.split(r"[.!?…]+(?:\s|$)", raw.strip()) if s.strip()]
    return {
        "chars": len(raw),
        "chars_no_spaces": len(re.sub(r"\s", "", raw)),
        "words": len(words),
        "lines": raw.count("\n") + 1,
        "sentences": max(1, len(sentences)) if words else 0,
        "reading_minutes": max(1, round(len(words) / 180)) if words else 0,
    }


def utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def elapsed_text(start: float) -> str:
    return f"{time.monotonic() - start:.1f}s"


__all__ = [name for name in dir() if not name.startswith("_")]
