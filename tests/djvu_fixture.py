"""Синтетическая двухстраничная книга; реальные утилиты DjVuLibre."""
from pathlib import Path
from tempfile import TemporaryDirectory
import subprocess
from PIL import Image, ImageDraw, ImageFont


def synthetic_djvu():
    with TemporaryDirectory() as directory:
        folder = Path(directory)
        pages = []
        for n, color in [(1, "white"), (2, "gray")]:
            image = Image.new("RGB", (800, 480), color)
            font = ImageFont.truetype("DejaVuSans.ttf", 48)
            ImageDraw.Draw(image).text((40,60), f"PAGE {n}", font=font, fill="black")
            image.save(folder / f"{n}.ppm")
            page = folder / f"{n}.djvu"
            subprocess.run(["c44", str(folder / f"{n}.ppm"), str(page)], check=True, timeout=15)
            pages.append(str(page))
        book = folder / "book.djvu"
        subprocess.run(["djvm", "-c", str(book), *pages], check=True, timeout=15)
        return book.read_bytes()
