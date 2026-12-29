"""Локальное декодирование встроенной страницы DjVu без чтения текстового слоя."""
from io import BytesIO
from pathlib import Path
import shutil
import re
import subprocess
from tempfile import TemporaryDirectory

from PIL import Image

MAX_DJVU_PAGES = 100
# Не принимать косвенные (indirect) DjVu с внешними файлами.
MAGIC = b"AT&TFORM"


def is_djvu(data):
    return data.startswith(MAGIC)


def page_count(data):
    if len(data) < 16 or not is_djvu(data):
        raise ValueError("Некорректный заголовок DjVu.")
    if int.from_bytes(data[8:12], 'big') != len(data) - 12:
        raise ValueError("Некорректная длина документа DjVu.")
    if data[12:16] == b"DJVU":
        _check_chunks(data, 16, len(data), False)
        return 1
    if data[12:16] != b"DJVM" or data[16:20] != b"DIRM" or len(data) < 27:
        raise ValueError("Поддерживаются только автономные DjVu-документы.")
    size = int.from_bytes(data[20:24], 'big')
    if size < 3 or size > len(data)-24 or not data[24] & 0x80:
        raise ValueError("Внешние части DjVu не поддерживаются.")
    # DIRM count includes shared components, so use it as an upper bound;
    # djvused reports the actual pages below.
    count = int.from_bytes(data[25:27], 'big')
    if not 1 <= count <= MAX_DJVU_PAGES:
        raise ValueError("DjVu содержит слишком много частей (максимум 100).")
    _check_chunks(data, 16, len(data), True)
    return count


def _check_chunks(data, start, end, bundled, depth=0):
    if depth > 3:
        raise ValueError("Недопустимая структура DjVu.")
    while start < end:
        if start+8 > end:
            raise ValueError("Некорректная структура DjVu.")
        kind = data[start:start+4]
        size = int.from_bytes(data[start+4:start+8], 'big')
        content, stop = start+8, start+8+size
        if stop > end:
            raise ValueError("Некорректная длина части DjVu.")
        if kind == b'FORM':
            if size < 4:
                raise ValueError("Некорректная структура DjVu.")
            _check_chunks(data, content+4, stop, bundled, depth+1)
        elif kind == b'INCL':
            name = data[content:stop]
            if not bundled or not re.fullmatch(rb'[A-Za-z0-9_.-]{1,128}', name) or name in (b'.', b'..'):
                raise ValueError("Внешние части DjVu не поддерживаются.")
        start = stop + (size & 1)


def _tool(name, args, folder, output):
    executable = shutil.which(name)
    limiter = shutil.which("prlimit")
    if not executable or not limiter:
        raise ValueError("Для DjVu требуется локальный пакет DjVuLibre и prlimit.")
    try:
        # No shell, no user-chosen path, output/CPU/address space bounded.
        # Avoid preexec_fn in the threaded web server.
        with output.open("wb") as stream:
            subprocess.run([limiter, "--as=536870912", "--fsize=67108864", "--cpu=12",
                            "--", executable, *args], cwd=folder, stdin=subprocess.DEVNULL,
                           stdout=stream, stderr=subprocess.DEVNULL, timeout=15, check=True)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError("Не удалось декодировать страницу DjVu.") from exc


def render_page(data, selected, max_pixels, max_bytes):
    bound = page_count(data)
    if type(selected) is not int or not 1 <= selected <= bound:
        raise ValueError("Укажите допустимый номер страницы DjVu.")
    with TemporaryDirectory(prefix="archive-djvu-") as directory:
        folder = Path(directory)
        original = folder / "document.djvu"
        original.write_bytes(data)
        count_file = folder / "count"
        _tool("djvused", ["-e", "n", str(original)], folder, count_file)
        if count_file.stat().st_size > 32:
            raise ValueError("Некорректное число страниц DjVu.")
        try:
            count = int(count_file.read_text().strip())
        except (UnicodeError, ValueError) as exc:
            raise ValueError("Не удалось определить число страниц DjVu.") from exc
        if not 1 <= selected <= count <= MAX_DJVU_PAGES:
            raise ValueError("Страница DjVu отсутствует или документ слишком велик.")
        raster = folder / "page.ppm"
        _tool("ddjvu", ["-format=ppm", f"-page={selected}", str(original), str(raster)], folder, folder / "out")
        try:
            with Image.open(raster, formats=["PPM"]) as image:
                if image.width < 1 or image.height < 1 or image.width * image.height > max_pixels:
                    raise ValueError("Страница DjVu превышает 20 мегапикселей.")
                out = BytesIO()
                image.save(out, format="PNG")
                raster_data = out.getvalue()
        except (OSError, SyntaxError, Image.DecompressionBombError) as exc:
            raise ValueError("Не удалось прочитать страницу DjVu.") from exc
        if len(raster_data) > max_bytes:
            raise ValueError("Растровая страница DjVu превышает 6 МиБ.")
        return raster_data, count
