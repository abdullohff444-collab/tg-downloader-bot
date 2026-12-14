"""Pillow/rembg image tools (all synchronous)."""

from __future__ import annotations

import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

import config

Image.MAX_IMAGE_PIXELS = 40_000_000

_FONT_CANDIDATES = (
    str(config.BASE_DIR / "assets" / "DejaVuSans-Bold.ttf"),
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
    "C:/Windows/Fonts/arial.ttf",
)

_REMBG_SESSION = None


class ImageError(RuntimeError):
    pass


def _open(path: Path) -> Image.Image:
    try:
        img = Image.open(path)
        img = ImageOps.exif_transpose(img)
        return img.convert("RGB")
    except Exception as exc:  # noqa: BLE001 - Pillow raises many types
        raise ImageError("cannot open image") from exc


def _font(size: int):
    for candidate in _FONT_CANDIDATES:
        try:
            return ImageFont.truetype(candidate, size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _wrap(draw: ImageDraw.ImageDraw, text: str, font, max_width: int) -> list[str]:
    words = (text or "").split()
    if not words:
        return []
    lines: list[str] = []
    current = words[0]
    for word in words[1:]:
        candidate = f"{current} {word}"
        if draw.textlength(candidate, font=font) <= max_width:
            current = candidate
        else:
            lines.append(current)
            current = word
    lines.append(current)
    return lines[:3]


def make_thumbnail(image_path: Path, title: str, outdir: Path) -> Path:
    img = _open(image_path)
    width, height = 1280, 720
    # Cover background with blur.
    bg = ImageOps.fit(img, (width, height), method=Image.Resampling.LANCZOS)
    bg = bg.filter(ImageFilter.GaussianBlur(radius=18))
    overlay = Image.new("RGBA", (width, height), (0, 0, 0, 110))
    bg = Image.alpha_composite(bg.convert("RGBA"), overlay)
    draw = ImageDraw.Draw(bg)

    title = (title or "").strip()
    if title:
        font = _font(72)
        max_width = width - 160
        lines = _wrap(draw, title, font, max_width)
        line_height = 86
        total = len(lines) * line_height
        y = height - total - 80
        for line in lines:
            tw = draw.textlength(line, font=font)
            x = (width - tw) / 2
            draw.text((x + 3, y + 3), line, font=font, fill=(0, 0, 0, 180))
            draw.text((x, y), line, font=font, fill="white")
            y += line_height
        draw.rectangle([(80, height - 52), (200, height - 46)], fill=(255, 196, 0, 255))
    else:
        draw.rectangle([(80, height - 52), (200, height - 46)], fill=(255, 196, 0, 255))

    out = outdir / "thumbnail.jpg"
    bg.convert("RGB").save(out, quality=92, optimize=True)
    return out


def enhance_photo(image_path: Path, outdir: Path) -> Path:
    img = _open(image_path)
    if max(img.size) > 2200:
        img.thumbnail((2200, 2200), Image.Resampling.LANCZOS)
    target = (img.width * 2, img.height * 2)
    if max(target) > config.MAX_IMAGE_SIDE:
        ratio = config.MAX_IMAGE_SIDE / max(target)
        target = (max(1, int(img.width * ratio)), max(1, int(img.height * ratio)))
    img = img.resize(target, Image.Resampling.LANCZOS)
    img = ImageOps.autocontrast(img, cutoff=1)
    img = img.filter(ImageFilter.UnsharpMask(radius=2.2, percent=140, threshold=3))
    img = ImageEnhance.Contrast(img).enhance(1.08)
    img = ImageEnhance.Color(img).enhance(1.05)
    out = outdir / "enhanced.jpg"
    img.save(out, quality=92, optimize=True)
    return out


def make_collage(paths: list[Path], outdir: Path) -> Path:
    paths = paths[:6]
    if len(paths) < 2:
        raise ImageError("need at least 2 images")
    cols = 2 if len(paths) <= 4 else 3
    rows = math.ceil(len(paths) / cols)
    cell = 600
    margin = 16
    width = cols * cell + (cols + 1) * margin
    height = rows * cell + (rows + 1) * margin
    canvas = Image.new("RGB", (width, height), (22, 22, 26))
    for index, path in enumerate(paths):
        img = _open(path)
        tile = ImageOps.fit(img, (cell, cell), method=Image.Resampling.LANCZOS)
        row, col = divmod(index, cols)
        x = margin + col * (cell + margin)
        y = margin + row * (cell + margin)
        canvas.paste(tile, (x, y))
    out = outdir / "collage.jpg"
    canvas.save(out, quality=92, optimize=True)
    return out


def remove_background(image_path: Path, outdir: Path) -> Path:
    if not config.ENABLE_REMBG:
        raise ImageError("rembg disabled")
    try:
        from rembg import new_session, remove
    except Exception as exc:  # noqa: BLE001 - optional dependency
        raise ImageError("rembg is not installed") from exc

    global _REMBG_SESSION
    if _REMBG_SESSION is None:
        _REMBG_SESSION = new_session(config.REMBG_MODEL)

    img = Image.open(image_path)
    img = ImageOps.exif_transpose(img)
    if max(img.size) > 1600:
        img.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
    try:
        result = remove(img, session=_REMBG_SESSION)
    finally:
        # Free the ONNX session: on a 512 MB host keeping it alive starves
        # video downloads. Loading u2netp again takes only a couple of seconds.
        _REMBG_SESSION = None
        import gc

        gc.collect()
    out = outdir / "no_bg.png"
    result.save(out)
    return out
