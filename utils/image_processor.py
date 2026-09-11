import os
import uuid
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError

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


def save_avatar_image(file):
    return _save_image_as_webp(file, config.FULL_AVATARS_PATH, (512, 512))
