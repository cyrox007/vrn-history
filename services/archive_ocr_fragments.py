"""Административная привязка точной цитаты к прямоугольнику оригинальных пикселей."""
from hashlib import sha256
from io import BytesIO

from PIL import Image
from sqlalchemy import select

from components.models import ArchiveOCRFragment, ArchiveOCRReview, ArchivePage, ArchivePageRevision
from services.archive_ocr import current_page, _locked_job, _record, canonical_newlines
from services.archive_pages import _actor, MAX_SCAN_BYTES, MAX_SCAN_PIXELS

MAX_QUOTE = 5000
MAX_FRAGMENTS = 200
PREVIEW_SIZE = 1800


def scan_metadata(db, page, revision):
    if revision == page.revision:
        return page
    return db.get(ArchivePageRevision, (page.id, revision))


def scan_preview(db, source_id, page_id, revision):
    """Уменьшенная копия необёрнутых пикселей (EXIF не применяется), закрытая."""
    row = db.execute(select(ArchivePage.scan_data, ArchivePage.sha256, ArchivePage.width, ArchivePage.height)
        .where(ArchivePage.source_id == source_id, ArchivePage.id == page_id, ArchivePage.revision == revision)).one_or_none()
    if row is None:
        row = db.execute(select(ArchivePageRevision.scan_data, ArchivePageRevision.sha256,
             ArchivePageRevision.width, ArchivePageRevision.height).join(ArchivePage, ArchivePage.id == ArchivePageRevision.page_id)
             .where(ArchivePage.source_id == source_id, ArchivePage.id == page_id, ArchivePageRevision.revision == revision)).one_or_none()
    if row is None:
        return None
    data, digest, width, height = row
    if not data or len(data) > MAX_SCAN_BYTES or sha256(data).hexdigest() != digest:
        raise ValueError('Нарушена целостность оригинала.')
    with Image.open(BytesIO(data), formats=['PNG','JPEG','WEBP']) as image:
        if image.size != (width,height) or width*height > MAX_SCAN_PIXELS or getattr(image,'n_frames',1) != 1:
            raise ValueError('Некорректные размеры оригинала.')
        # Не переносим EXIF и не поворачиваем ориентацию декодированных пикселей.
        image.thumbnail((PREVIEW_SIZE, PREVIEW_SIZE), Image.Resampling.LANCZOS)
        rgba = image.convert('RGBA')
        preview = Image.new('RGB', rgba.size, 'white')
        preview.paste(rgba, mask=rgba.getchannel('A'))
        result = BytesIO()
        preview.save(result, 'JPEG', quality=90)
        result.seek(0)
        return result


def _positions(text):
    """Сопоставление textarea LF с исходными Unicode codepoint-индексами."""
    positions = [0]
    i = 0
    while i < len(text):
        i += 2 if text[i:i+2] == '\r\n' else 1
        positions.append(i)
    return positions


def exact_quote(text, quote, start=None, occurrence=None):
    if not isinstance(quote, str) or not quote.strip() or len(quote) > MAX_QUOTE:
        raise ValueError('Выберите точный текст фрагмента длиной до 5000 символов.')
    if start is not None and occurrence is not None:
        raise ValueError('Не указывайте два разных локатора текста.')
    canonical, chosen = canonical_newlines(text), canonical_newlines(quote)
    if start is not None:
        if type(start) is not int or start < 0 or canonical[start:start+len(chosen)] != chosen:
            raise ValueError('Фрагмент не совпадает с выбранным местом текста.')
    else:
        if occurrence is not None and (type(occurrence) is not int or not 1 <= occurrence <= MAX_FRAGMENTS):
            raise ValueError('Укажите допустимое вхождение фрагмента.')
        start = canonical.find(chosen)
        if start < 0:
            raise ValueError('Фрагмент отсутствует в проверенном тексте.')
        if occurrence is None and canonical.find(chosen,start+1) >= 0:
            raise ValueError('Фрагмент повторяется. Выделите нужное место текста или укажите номер вхождения.')
        for _ in range((occurrence or 1)-1):
            start = canonical.find(chosen,start+1)
            if start < 0:
                raise ValueError('Такого вхождения нет.')
    positions = _positions(text)
    a,b = positions[start],positions[start+len(chosen)]
    if b-a > MAX_QUOTE:
        raise ValueError('Фрагмент слишком длинный.')
    return a,b,text[a:b]


def save_fragment(db, actor_id, source_id, page_id, revision, review_version, *, x,y,width,height,quote,start=None,occurrence=None):
    actor = _actor(db, actor_id)
    page = current_page(db, source_id, page_id, lock=True)
    if page is None or page.revision != revision:
        raise ValueError('Версия скана изменилась. Обновите страницу.')
    job = _locked_job(db,page)
    if (job is None or job.status != 'reviewed' or job.scan_sha256 != page.sha256
        or type(review_version) is not int or review_version != job.review_version):
        raise ValueError('Версия проверки изменилась. Обновите страницу.')
    if (any(type(v) is not int for v in (x,y,width,height)) or min(x,y) < 0 or min(width,height) <= 0
        or x+width > page.width or y+height > page.height):
        raise ValueError('Область должна находиться внутри оригинального скана.')
    review = db.get(ArchiveOCRReview,(page_id,revision,review_version))
    if review is None:
        raise ValueError('Подтверждённая версия текста отсутствует.')
    a,b,raw = exact_quote(review.text,quote,start,occurrence)
    identity = dict(page_id=page_id,revision=revision,review_version=review_version,x=x,y=y,width=width,height=height,text_start=a,text_end=b)
    # Блокировка страницы и задания сериализует создание и повторное подтверждение.
    if db.scalar(select(ArchiveOCRFragment.id).filter_by(**identity).limit(1)) is not None:
        return False
    if db.scalar(select(ArchiveOCRFragment.id).where(ArchiveOCRFragment.page_id==page_id,
        ArchiveOCRFragment.revision==revision,ArchiveOCRFragment.review_version==review_version).order_by(ArchiveOCRFragment.id).offset(MAX_FRAGMENTS-1).limit(1)) is not None:
        raise ValueError('Достигнут предел фрагментов версии (200).')
    fragment = ArchiveOCRFragment(**identity,quote=raw,created_by=actor.id)
    db.add(fragment)
    db.flush()
    _record(db,actor,page,'archive.ocr.fragment','Сохранён закрытый фрагмент транскрипции',
            review_version=review_version,fragment_id=fragment.id)
    return True
