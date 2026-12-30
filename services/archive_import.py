"""Ограниченный импорт закрытых сканов по явно утверждённому манифесту."""
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
import stat

from sqlalchemy import or_, select
from components.models import ArchivePage, ResearchSource, User
from services.archive_pages import MAX_SCAN_BYTES, _actor, page_identity, prepare_scan, stage_pages

MAX_MANIFEST_BYTES = 256 * 1024
MAX_PAGES = 50
MAX_TOTAL_BYTES = 32 * 1024 * 1024


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Повтор поля манифеста.")
        result[key] = value
    return result


def _file(directory_fd, name, maximum):
    # Только обычный файл в указанном оператором каталоге, без ссылок и подкаталогов.
    if not isinstance(name, str) or name in {"", ".", ".."} or any(c in name for c in "/\\\x00"):
        raise ValueError("Недопустимое имя файла манифеста.")
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory_fd)
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("Нужен обычный файл.")
        data = stream.read(maximum + 1)
    if not data or len(data) > maximum:
        raise ValueError("Недопустимый размер файла.")
    return data


def prepare_manifest(path):
    path = Path(path)
    directory_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        manifest = json.loads(_file(directory_fd, path.name, MAX_MANIFEST_BYTES), object_pairs_hook=_unique_pairs)
        if not isinstance(manifest, dict) or set(manifest) != {"source_id", "pages"}:
            raise ValueError("Манифест содержит недопустимые поля.")
        source_id, rows = manifest["source_id"], manifest["pages"]
        if type(source_id) is not int or source_id < 1:
            raise ValueError("Требуется ID существующего источника.")
        if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_PAGES:
            raise ValueError("Манифест должен содержать от 1 до 50 страниц.")
        entries, locators, positions, total, raster_total = [], set(), set(), 0, 0
        # A manifest can select multiple pages from one immutable snapshot.
        # Distinct filenames still consume the input budget, even with identical
        # content; the per-page raster budget is independent of reused inputs.
        originals = {}
        for row in rows:
            if not isinstance(row, dict) or set(row) not in ({"locator", "position", "file", "sha256"}, {"locator", "position", "file", "sha256", "djvu_page"}):
                raise ValueError("Некорректная запись страницы.")
            if not isinstance(row["locator"], str) or "\x00" in row["locator"] or not isinstance(row["sha256"], str) or not re.fullmatch(r"[a-f0-9]{64}", row["sha256"]):
                raise ValueError("Требуются точный локатор и SHA-256.")
            label, position = page_identity(row["locator"], row["position"])
            if label in locators or position in positions:
                raise ValueError("Повтор локатора или порядка в манифесте.")
            locators.add(label)
            positions.add(position)
            filename = row["file"]
            if not isinstance(filename, str):
                raise ValueError("Недопустимое имя файла манифеста.")
            if filename not in originals:
                data = _file(directory_fd, filename, min(MAX_SCAN_BYTES, MAX_TOTAL_BYTES - total))
                total += len(data)
                originals[filename] = (data, sha256(data).hexdigest())
            data, digest = originals[filename]
            if digest != row["sha256"]:
                raise ValueError("Контрольная сумма файла не совпадает.")
            prepared = prepare_scan(BytesIO(data), row.get('djvu_page'))
            raster_total += len(prepared['scan_data'])
            if raster_total > MAX_TOTAL_BYTES:
                raise ValueError("Суммарный размер растров превышает допустимый предел импорта.")
            entries.append((label, position, prepared))
        return source_id, sorted(entries, key=lambda row: row[1])
    finally:
        os.close(directory_fd)


def run(db, *, actor_id, manifest_path, apply=False):
    """План без DML по умолчанию; применение атомарно в выделенной сессии."""
    if type(apply) is not bool or type(actor_id) is not int or actor_id < 1:
        raise ValueError("Требуется явный ID администратора и корректный режим.")
    if db.new or db.dirty or db.deleted:
        raise ValueError("Импорт требует отдельной чистой ORM-сессии.")
    actor = db.get(User, actor_id, populate_existing=True)
    if actor is None or not actor.has_access or not actor.is_admin:
        raise PermissionError("Требуются действующие полномочия администратора.")
    source_id, entries = prepare_manifest(manifest_path)
    if apply:
        actor = _actor(db, actor_id)
    if db.get(ResearchSource, source_id) is None:
        raise ValueError("Источник не найден.")
    rows = db.execute(select(ArchivePage.id, ArchivePage.locator, ArchivePage.position, ArchivePage.sha256, ArchivePage.djvu_sha256, ArchivePage.djvu_page)
                      .where(ArchivePage.source_id == source_id,
                             or_(ArchivePage.locator.in_([r[0] for r in entries]),
                                 ArchivePage.position.in_([r[1] for r in entries])))).all()
    by_locator = {r.locator: r for r in rows}
    by_position = {r.position: r for r in rows}
    planned, unchanged, conflicts = [], 0, []
    for label, position, data in entries:
        existing = by_locator.get(label) or by_position.get(position)
        if existing is None:
            planned.append((label, position, data))
        elif existing.locator == label and existing.position == position and (existing.sha256, existing.djvu_sha256, existing.djvu_page) == (data["sha256"], data.get("djvu_sha256"), data.get("djvu_page")):
            unchanged += 1
        else:
            conflicts.append(position)
    result = {"mode": "apply" if apply else "dry-run", "source_id": source_id,
              "selected": len(entries), "new": len(planned), "unchanged": unchanged,
              "conflict_positions": conflicts, "ready": not conflicts, "created": 0}
    if apply and not conflicts:
        stage_pages(db, actor, source_id, planned)
        result["created"] = len(planned)
    return result
