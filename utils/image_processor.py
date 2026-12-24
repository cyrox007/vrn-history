import os
import logging
import uuid
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps, UnidentifiedImageError

from setting import config


def _atomic_save_webp(image: Image.Image, destination: str, *, quality: int) -> None:
    """Write a WebP completely before exposing the final filename."""
    folder = os.path.dirname(destination)
    Path(folder).mkdir(parents=True, exist_ok=True)
    temporary = f"{destination}.{uuid.uuid4().hex}.tmp"
    try:
        image.save(temporary, "WEBP", quality=quality, method=6)
        # A successful Pillow save is normally enough, but reopening catches a
        # truncated/invalid file before its name is persisted in PostgreSQL.
        with Image.open(temporary) as check:
            check.load()
            if check.format != "WEBP" or check.width < 1 or check.height < 1:
                raise OSError("Некорректный WebP после сохранения")
        os.replace(temporary, destination)
    finally:
        if os.path.exists(temporary):
            try:
                os.remove(temporary)
            except OSError:
                pass


def preview_image_path(filename: str) -> str:
    """Return a safe filesystem path inside the configured preview directory."""
    safe_name = os.path.basename(filename or "")
    if not safe_name or safe_name != filename:
        raise ValueError("Некорректное имя файла превью")
    return os.path.join(config.UPLOAD_FOLDER, safe_name)


def preview_image_is_valid(filename: str | None) -> bool:
    if not filename:
        return False
    try:
        path = preview_image_path(filename)
        with Image.open(path) as image:
            image.load()
            return image.width > 0 and image.height > 0
    except (ValueError, FileNotFoundError, UnidentifiedImageError, OSError, Image.DecompressionBombError):
        return False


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
            _atomic_save_webp(image, destination, quality=86)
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


def generate_article_preview(title: str, *, filename: str | None = None) -> str:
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
    filename = filename or f"{uuid.uuid4().hex}.webp"
    destination = preview_image_path(filename)
    _atomic_save_webp(image, destination, quality=88)
    return filename


def ensure_article_preview(title: str, preferred: str | None = None, *, fallback: str | None = None):
    """Сохраняет валидную обложку или генерирует её; при ошибке сохраняет прежнюю валидную."""
    if preview_image_is_valid(preferred):
        return preferred, False, None
    try:
        return generate_article_preview(title), True, None
    except (OSError, ValueError):
        logging.getLogger(__name__).warning("Не удалось создать автоматическое превью", exc_info=True)
        if preview_image_is_valid(fallback):
            return fallback, False, "Не удалось создать автоматическое превью; сохранено предыдущее изображение."
        return None, False, "Не удалось создать автоматическое превью; статья сохранится без него."


def discard_new_preview(filename, original=None):
    """Убирает только новый файл после отката записи; исторические изображения не трогает."""
    if filename and filename != original:
        try:
            os.remove(preview_image_path(filename))
        except FileNotFoundError:
            pass
        except (OSError, ValueError):
            logging.getLogger(__name__).warning("Не удалось удалить несохранённое превью", exc_info=True)


def save_avatar_image(file):
    return _save_image_as_webp(file, config.FULL_AVATARS_PATH, (512, 512))
