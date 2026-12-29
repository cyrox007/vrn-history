"""Приватный до явного разрешения скан и точный локатор существующего источника."""
from hashlib import sha256
from io import BytesIO

from PIL import Image, UnidentifiedImageError
from sqlalchemy import select, tuple_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import joinedload, undefer

from components.models import ArchivePage, ArchivePageRevision, ArchiveDjVuDocument, ResearchSource, User
from services.archive_djvu import is_djvu, render_page
from services.admin_audit import stage_activity
from services.bibliographic_formatter import locator_text
from services.public_sources import public_catalog_source_query

MAX_SCAN_BYTES = 6 * 1024 * 1024
MAX_SCAN_PIXELS = 20_000_000
IMAGE_TYPES = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp"}


def scan_info(stream):
    """Проверить реальный формат и декодируемость; исходные байты не изменять."""
    data = stream.read(MAX_SCAN_BYTES + 1)
    if not data or len(data) > MAX_SCAN_BYTES:
        raise ValueError("Размер скана должен быть от 1 байта до 6 МиБ.")
    try:
        with Image.open(BytesIO(data), formats=list(IMAGE_TYPES)) as image:
            fmt = image.format
            width, height = image.size
            if (fmt not in IMAGE_TYPES or width * height > MAX_SCAN_PIXELS or
                    getattr(image, "n_frames", 1) != 1):
                raise ValueError("Допустим один JPEG, PNG или WebP до 20 мегапикселей.")
            image.verify()
        with Image.open(BytesIO(data), formats=list(IMAGE_TYPES)) as image:
            image.load()
    except (OSError, UnidentifiedImageError, Image.DecompressionBombError, SyntaxError) as exc:
        raise ValueError("Не удалось прочитать изображение скана.") from exc
    return dict(scan_data=data, media_type=IMAGE_TYPES[fmt], byte_size=len(data),
                width=width, height=height, sha256=sha256(data).hexdigest())


def prepare_scan(stream, djvu_page=None):
    data = stream.read(MAX_SCAN_BYTES + 1)
    if not data or len(data) > MAX_SCAN_BYTES:
        raise ValueError("Размер скана должен быть от 1 байта до 6 МиБ.")
    if is_djvu(data):
        if djvu_page is None:
            raise ValueError("Укажите номер страницы в файле DjVu.")
        raster, count = render_page(data, djvu_page, MAX_SCAN_PIXELS, MAX_SCAN_BYTES)
        return dict(scan_info(BytesIO(raster)), djvu_sha256=sha256(data).hexdigest(),
                    djvu_page=djvu_page, _djvu=(data, count))
    if djvu_page is not None:
        raise ValueError("Номер страницы файла указывается только для DjVu.")
    return scan_info(BytesIO(data))


def _persist_djvu(db, file_data):
    values = dict(file_data)
    original = values.pop("_djvu", None)
    if original is not None:
        data, count = original
        digest = values["djvu_sha256"]
        if db.get(ArchiveDjVuDocument, digest) is None:
            try:
                with db.begin_nested():
                    db.add(ArchiveDjVuDocument(sha256=digest, data=data,
                                               byte_size=len(data), page_count=count))
                    db.flush()
            except IntegrityError:
                # A concurrent import may have inserted the identical original.
                if db.get(ArchiveDjVuDocument, digest) is None:
                    raise
    return values


def djvu_original(db, source_id, page_id, revision=None):
    """Only call after admin authorization; never accept arbitrary SHA from URL."""
    query = select(ArchiveDjVuDocument.sha256, ArchiveDjVuDocument.data)
    if revision is None:
        query = query.join(ArchivePage, ArchivePage.djvu_sha256 == ArchiveDjVuDocument.sha256)
    else:
        query = query.join(ArchivePageRevision, ArchivePageRevision.djvu_sha256 == ArchiveDjVuDocument.sha256).join(
            ArchivePage, ArchivePage.id == ArchivePageRevision.page_id).where(ArchivePageRevision.revision == revision)
    row = db.execute(query.where(ArchivePage.source_id == source_id, ArchivePage.id == page_id)).one_or_none()
    if row is None or sha256(row.data).hexdigest() != row.sha256:
        return None
    return row.data


def _actor(db, actor_id):
    # FOR SHARE удерживает роль до commit, но совместим с FK KEY SHARE
    # обычного создания статьи (не требуется глобальная блокировка редакторов).
    actor = db.scalar(select(User).where(User.id == actor_id).with_for_update(read=True)
                      .execution_options(populate_existing=True))
    if actor is None or not actor.has_access or not actor.is_admin:
        raise PermissionError("Требуются действующие полномочия администратора.")
    return actor


def _audit(db, actor, page, action, description):
    stage_activity(db_session=db, user_id=actor.id, username=actor.username,
                   action=action, entity_type="archive_page", entity_id=page.id,
                   description=description, changes={"source_id": page.source_id,
                                                     "is_public": page.is_public})


def page_identity(locator, position):
    label = locator_text(locator)
    if not label or len(label) > 96:
        raise ValueError("Укажите один точный локатор страницы (до 96 символов).")
    if type(position) is not int or not 1 <= position <= 1_000_000:
        raise ValueError("Номер порядка должен быть положительным целым числом.")
    return label, position


def add_page(db, actor_id, source_id, *, locator, position, stream, djvu_page=None):
    label, position = page_identity(locator, position)
    # Декодирование не удерживает блокировки аккаунта и источника.
    file_data = prepare_scan(stream, djvu_page)
    actor = _actor(db, actor_id)
    # Не брать FOR UPDATE на источнике: FK и UNIQUE уже защищают запись
    # и не создают обратный порядок получения блокировки генерации кеша.
    if db.get(ResearchSource, source_id) is None:
        raise ValueError("Источник не найден.")
    return stage_pages(db, actor, source_id, [(label, position, file_data)])[0]


def stage_pages(db, actor, source_id, entries):
    """Регистрация проверенных данных с явной закрытостью; commit у вызывающего."""
    pages = [ArchivePage(source_id=source_id, locator=label, position=position,
                         is_public=False, **_persist_djvu(db, file_data))
             for label, position, file_data in entries]
    if pages:
        db.add_all(pages)
        db.flush()
        for page in pages:
            _audit(db, actor, page, "archive.page.create", "Добавление закрытой страницы архива")
    return pages


def change_page_visibility(db, actor_id, source_id, page_id, *, public, expected_revision):
    if type(public) is not bool:
        raise ValueError("Некорректное состояние публичности.")
    actor = _actor(db, actor_id)
    page = db.scalar(select(ArchivePage).where(ArchivePage.id == page_id,
                     ArchivePage.source_id == source_id).with_for_update()
                     .execution_options(populate_existing=True))
    if page is None:
        raise ValueError("Страница не найдена.")
    if type(expected_revision) is not int or page.revision != expected_revision:
        raise ValueError("Скан изменился. Обновите страницу.")
    if page.is_public == public:
        return False
    page.is_public = public
    _audit(db, actor, page, "archive.page.publish" if public else "archive.page.withdraw",
           "Разрешение публикации скана" if public else "Отзыв публикации скана")
    return True


def replace_page_scan(db, actor_id, source_id, page_id, *, expected_revision, reason, stream, djvu_page=None):
    if type(expected_revision) is not int or expected_revision < 1:
        raise ValueError("Некорректная версия скана.")
    if not isinstance(reason, str) or not (reason := " ".join(reason.split())) or len(reason) > 255 or "\x00" in reason:
        raise ValueError("Укажите причину замены (до 255 символов).")
    new_data = prepare_scan(stream, djvu_page)
    actor = _actor(db, actor_id)
    page = db.scalar(select(ArchivePage).options(undefer(ArchivePage.scan_data)).where(ArchivePage.id == page_id,
                     ArchivePage.source_id == source_id).with_for_update()
                     .execution_options(populate_existing=True))
    if page is None or page.revision != expected_revision:
        raise ValueError("Скан изменился или не найден. Обновите страницу.")
    new_data.setdefault('djvu_sha256', None)
    new_data.setdefault('djvu_page', None)
    if (page.sha256, page.djvu_sha256, page.djvu_page) == (new_data['sha256'], new_data['djvu_sha256'], new_data['djvu_page']):
        return False
    new_data = _persist_djvu(db, new_data)
    old = {key: getattr(page, key) for key in new_data}
    db.add(ArchivePageRevision(page_id=page.id, revision=page.revision,
                               was_public=page.is_public, reason=reason, **old))
    for key, value in new_data.items():
        setattr(page, key, value)
    page.revision += 1
    page.is_public = False
    stage_activity(db_session=db, user_id=actor.id, username=actor.username,
                   action="archive.page.replace", entity_type="archive_page", entity_id=page.id,
                   description="Замена скана с сохранением прежнего оригинала",
                   changes={"source_id": source_id, "revision": page.revision, "is_public": False})
    db.flush()
    return True


def revision_bytes(db, source_id, page_id, revision):
    return db.execute(select(ArchivePageRevision.media_type, ArchivePageRevision.scan_data)
                      .join(ArchivePage, ArchivePage.id == ArchivePageRevision.page_id)
                      .where(ArchivePage.source_id == source_id, ArchivePage.id == page_id,
                             ArchivePageRevision.revision == revision)).one_or_none()


def public_page_filter(source_ids=None):
    """Публичность скана и независимое разрешение карточки или открытое свидетельство."""
    return (ArchivePage.is_public.is_(True) &
            ArchivePage.source_id.in_(public_catalog_source_query(source_ids)))


def page_links(db, pairs):
    """Сопоставить только точные пары источник / нормализованный локатор.

    Не интерпретировать диапазоны и не подбирать похожие страницы. Возвращать
    ID лишь открытых страниц; один запрос на ограниченную порцию пары.
    """
    originals = {(source_id, label): locator_text(label) for source_id, label in pairs
                 if source_id is not None and label and locator_text(label)}
    if not originals:
        return {}
    normalized = sorted({(source_id, label) for (source_id, _), label in originals.items()})
    result = {}
    for start in range(0, len(normalized), 400):
        keys = normalized[start:start+400]
        rows = db.execute(select(ArchivePage.source_id, ArchivePage.locator, ArchivePage.id)
                          .where(tuple_(ArchivePage.source_id, ArchivePage.locator).in_(keys),
                                 public_page_filter({key[0] for key in keys})))
        result.update({(source_id, label): page_id for source_id, label, page_id in rows})
    return {key: result[(key[0], label)] for key, label in originals.items()
            if (key[0], label) in result}


def page_metadata(db, source_id, page_id, *, public=True, revision=None, sha=None):
    query = select(ArchivePage).options(joinedload(ArchivePage.source)).where(
        ArchivePage.source_id == source_id, ArchivePage.id == page_id)
    if public:
        query = query.where(public_page_filter({source_id}))
    if revision is not None:
        query=query.where(ArchivePage.revision==revision,ArchivePage.sha256==sha)
    return db.scalar(query)


def scan_bytes(db, source_id, page_id, *, public=True, revision=None, sha=None):
    # Одна SQL-операция с текущим предикатом видимости, без кеша и
    # промежуточного чтения файла после отдельно выполненной ACL-проверки.
    query = select(ArchivePage.media_type, ArchivePage.scan_data).where(
        ArchivePage.source_id == source_id, ArchivePage.id == page_id)
    if public:
        query = query.where(public_page_filter({source_id}))
    if revision is not None:
        query=query.where(ArchivePage.revision==revision,ArchivePage.sha256==sha)
    return db.execute(query).one_or_none()


def capture_source_archive_pages(db, source_id):
    """Только изменяемая видимая часть карточки/указателя для IndexNow."""
    from setting import config
    if not config.INDEXNOW_KEY:
        return None
    from services.bibliographic_formatter import safe_reference_url
    from utils.seo import public_url_for
    import logging
    try:
        with db.begin_nested():
            row = db.execute(select(ResearchSource.id, ResearchSource.url).where(
                ResearchSource.id == source_id,
                ResearchSource.id.in_(public_catalog_source_query({source_id})))).one_or_none()
            if row is None:
                return {}
            has_archive = db.scalar(select(ArchivePage.id).where(
                ArchivePage.source_id == source_id, ArchivePage.is_public.is_(True)).limit(1)) is not None
            return {public_url_for("public.source_detail", source_id=source_id): has_archive,
                    public_url_for("public.source_catalog"): has_archive or bool(safe_reference_url(row.url))}
    except Exception as exc:
        logging.getLogger(__name__).warning("Не удалось прочитать публичный снимок архива: %s", type(exc).__name__)
        return None
