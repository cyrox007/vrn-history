import os
import uuid
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps, UnidentifiedImageError

from setting import config


def _save_image_as_webp(file, folder: str, max_size: tuple[int, int]) -> str:
    if not file or not file.filename:
        raise ValueError("Файл изображения не выбран")

    try:
        file.stream.seek(0)
        with Image.open(file.stream) as source:
            source.load()
            if source.width * source.height > 40_000_000:
                raise ValueError("Слишком большое разрешение изображения")

            image = ImageOps.exif_transpose(source)
            if image.mode not in ("RGB", "RGBA"):
                image = image.convert("RGBA" if "transparency" in image.info else "RGB")
            image.thumbnail(max_size, Image.Resampling.LANCZOS)

            Path(folder).mkdir(parents=True, exist_ok=True)
            filename = f"{uuid.uuid4().hex}.webp"
            destination = os.path.join(folder, filename)
            image.save(destination, "WEBP", quality=86, method=6)
            return filename
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise ValueError("Загруженный файл не является корректным изображением") from exc


def save_preview_image(file):
    return _save_image_as_webp(file, config.UPLOAD_FOLDER, (2400, 2400))


def _preview_font(size: int, bold: bool = False):
    names = (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold
        else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf",
    )
    for name in names:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _wrap_preview_title(draw, title: str, font, max_width: int, max_lines: int = 4):
    words = (title or "Материал").split()
    lines = []
    for word in words:
        candidate = f"{lines[-1]} {word}" if lines else word
        if lines and draw.textbbox((0, 0), candidate, font=font)[2] > max_width:
            if len(lines) == max_lines:
                break
            lines.append(word)
        elif lines:
            lines[-1] = candidate
        else:
            lines.append(word)
    if len(lines) == max_lines and len(" ".join(lines).split()) < len(words):
        while lines[-1] and draw.textbbox((0, 0), lines[-1] + "…", font=font)[2] > max_width:
            lines[-1] = lines[-1][:-1].rstrip()
        lines[-1] += "…"
    return lines or ["Материал"]


def generate_article_preview(title: str) -> str:
    """Generate a calm, copyright-safe cover when an article has no image."""
    size = (1600, 900)
    image = Image.new("RGB", size, "#e9e2d7")
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, 34, size[1]), fill="#8a3238")
    draw.ellipse((1210, -250, 1810, 350), fill="#d8c7b8")
    draw.ellipse((1300, 610, 1730, 1040), fill="#ded2c7")

    eyebrow_font = _preview_font(34, bold=True)
    title_font = _preview_font(72, bold=True)
    footer_font = _preview_font(30)
    draw.text((130, 140), "ЦЕРКОВНАЯ ГЕНЕАЛОГИЯ", fill="#7d3137", font=eyebrow_font)

    lines = _wrap_preview_title(draw, title, title_font, 1120)
    y = 265
    for line in lines:
        draw.text((130, y), line, fill="#332f2b", font=title_font)
        y += 96
    draw.line((130, 725, 520, 725), fill="#a8785f", width=5)
    draw.text((130, 760), "Историко-генеалогический материал", fill="#665e56", font=footer_font)

    Path(config.UPLOAD_FOLDER).mkdir(parents=True, exist_ok=True)
    filename = f"{uuid.uuid4().hex}.webp"
    image.save(os.path.join(config.UPLOAD_FOLDER, filename), "WEBP", quality=88, method=6)
    return filename


def save_avatar_image(file):
    return _save_image_as_webp(file, config.FULL_AVATARS_PATH, (512, 512))
