"""Встроенная закрытая OCR-очередь: неизменяемые сканы, короткие транзакции."""
from datetime import datetime, timedelta
from hashlib import sha256
from io import BytesIO
import re
import subprocess
import unicodedata
from uuid import uuid4

from PIL import Image
from sqlalchemy import and_, or_, select

from components.models import ArchiveOCR, ArchiveOCRReview, ArchivePage
from services.archive_pages import _actor, MAX_SCAN_BYTES, MAX_SCAN_PIXELS
from services.admin_audit import stage_activity
from services.archive_ocr_profiles import default_profile, validate_profile, run_profile, ProfileUnavailable

MAX_TEXT = 100_000
LEASE_MINUTES = 5
MAX_ATTEMPTS = 3


def canonical_newlines(text):
    return text.replace('\r\n', '\n').replace('\r', '\n')


def normalize_transcription(text):
    """Только поисковая копия; оригинальная орфография не меняется."""
    folded = unicodedata.normalize('NFC', text).casefold().translate(str.maketrans('ѣіѳѵё', 'еифие'))
    folded = re.sub(r'ъ(?![а-яѣіѳѵ])', '', folded)
    return ' '.join(folded.split())


def _text(value):
    if not isinstance(value, str) or not value.strip() or len(value) > MAX_TEXT or any(ord(c) < 32 and c not in '\n\r\t' for c in value):
        raise ValueError('Текст должен содержать 1–100 000 допустимых символов.')
    return value


def current_page(db, source_id, page_id, *, lock=False):
    query = select(ArchivePage).where(ArchivePage.source_id == source_id, ArchivePage.id == page_id)
    if lock:
        query = query.with_for_update()
    return db.scalar(query.execution_options(populate_existing=True))


def _locked_job(db, page):
    return db.scalar(select(ArchiveOCR).where(ArchiveOCR.page_id == page.id, ArchiveOCR.revision == page.revision)
                     .with_for_update().execution_options(populate_existing=True))


def _record(db, actor, page, action, description, **details):
    stage_activity(db_session=db, user_id=actor.id, username=actor.username,
                   action=action, entity_type='archive_page', entity_id=page.id,
                   description=description, changes={'source_id': page.source_id,
                                                     'revision': page.revision, **details})


def request_ocr(db, actor_id, source_id, page_id, revision, *, expected_generation=0, profile=None):
    actor = _actor(db, actor_id)
    page = current_page(db, source_id, page_id, lock=True)
    if page is None or revision != page.revision:
        raise ValueError('Версия скана изменилась. Обновите страницу.')
    job = _locked_job(db, page)
    profile = validate_profile(profile if profile is not None else (job.ocr_profile if job and job.ocr_profile else default_profile()))
    if job is None:
        if type(expected_generation) is not int or expected_generation != 0:
            raise ValueError('OCR-задание изменилось. Обновите страницу.')
        job = ArchiveOCR(page_id=page.id, revision=page.revision, scan_sha256=page.sha256, ocr_profile=profile)
        db.add(job)
    elif job.status == 'failed' and job.scan_sha256 == page.sha256:
        if type(expected_generation) is not int or expected_generation != job.queue_generation:
            raise ValueError('OCR-задание изменилось. Обновите страницу.')
        job.status, job.attempts, job.error_code = 'queued', 0, None
        job.queue_generation += 1
        job.ocr_profile = profile
        job.model_provenance = None
    else:
        return False
    _record(db, actor, page, 'archive.ocr.queue', 'Поставлено закрытое OCR-задание', profile=profile, queue_generation=job.queue_generation or 1)
    db.flush()
    return True


def review_ocr(db, actor_id, source_id, page_id, revision, text, *, expected_version=0, reason=None, manual=False, expected_generation=None):
    text = _text(text)
    actor = _actor(db, actor_id)
    page = current_page(db, source_id, page_id, lock=True)
    if page is None or page.revision != revision:
        raise ValueError('Версия скана изменилась. Обновите страницу.')
    job = _locked_job(db, page)
    if (job is None or job.scan_sha256 != page.sha256
            or type(expected_version) is not int or expected_version != job.review_version):
        raise ValueError('Версия проверки OCR изменилась. Обновите страницу.')
    if manual:
        # Only a final failure of this exact queue generation. No active lease,
        # no fake raw OCR/engine and no manual fallback for a damaged/changed scan.
        if (job.status != 'failed' or job.error_code not in ArchiveOCR.MANUAL_FAILURE_CODES
                or job.raw_text is not None or job.engine is not None or job.lease_token is not None
                or job.lease_until is not None or job.review_version != 0
                or type(expected_generation) is not int or expected_generation != job.queue_generation):
            raise ValueError('OCR-задание или версия скана изменились. Обновите страницу.')
        if not page.scan_data or len(page.scan_data)>MAX_SCAN_BYTES or sha256(page.scan_data).hexdigest()!=page.sha256:
            raise ValueError('Нарушена целостность оригинала.')
        if not isinstance(reason, str) or not (reason := ' '.join(reason.split())) or len(reason) > 200 or '\x00' in reason:
            raise ValueError('Укажите основание ручного ввода (до 200 символов).')
        reason = 'Ручной ввод после ошибки OCR: ' + reason
    elif job.status not in ('recognized','reviewed'):
        raise ValueError('Версия проверки OCR изменилась. Обновите страницу.')
    elif job.status == 'reviewed':
        if canonical_newlines(job.reviewed_text) == canonical_newlines(text):
            return False
        if not isinstance(reason, str) or not (reason := ' '.join(reason.split())) or len(reason) > 255 or '\x00' in reason:
            raise ValueError('Укажите причину исправления (до 255 символов).')
    else:
        reason = 'Первичное подтверждение'
    job.review_version += 1
    job.reviewed_text = text
    job.normalized_text = normalize_transcription(text)
    job.reviewed_by = actor.id
    job.reviewed_at = datetime.utcnow()
    job.status = 'reviewed'
    db.add(ArchiveOCRReview(page_id=page_id, revision=revision, review_version=job.review_version,
                            text=text, reason=reason, reviewed_at=job.reviewed_at,
                            reviewed_by=actor.id, reviewer_name=actor.username))
    _record(db, actor, page, 'archive.ocr.review', 'Проверена закрытая транскрипция', review_version=job.review_version,
            origin='manual' if job.manual_transcription else 'engine', **({'engine_error': job.error_code} if job.manual_transcription else {}))
    return True


def recognize_scan(data, language=None):
    # Запускается только для сохранённых и проверенных страниц, без внешнего API.
    profile = validate_profile(language if language is not None else default_profile())
    if not data or len(data) > MAX_SCAN_BYTES:
        raise ValueError('invalid_scan')
    with Image.open(BytesIO(data), formats=['PNG','JPEG','WEBP']) as image:
        if image.width * image.height > MAX_SCAN_PIXELS or getattr(image, 'n_frames', 1) != 1:
            raise ValueError('invalid_scan')
        png = BytesIO()
        image.convert('L').save(png, format='PNG')
    raw, engine, provenance = run_profile(png.getvalue(), profile)
    return _text(raw), engine, provenance


def _take(factory):
    now = datetime.utcnow()
    with factory() as db:
        job = db.scalar(select(ArchiveOCR).where(or_(ArchiveOCR.status == 'queued',
             and_(ArchiveOCR.status == 'running', ArchiveOCR.lease_until <= now)))
             .order_by(ArchiveOCR.created_at, ArchiveOCR.page_id, ArchiveOCR.revision)
             .with_for_update(skip_locked=True).limit(1))
        if job is None:
            return None
        if job.attempts >= MAX_ATTEMPTS:
            job.status, job.error_code, job.lease_token, job.lease_until = 'failed', 'lease_expired', None, None
            db.commit()
            return None
        token = uuid4().hex
        job.status, job.attempts, job.lease_token, job.lease_until = 'running', job.attempts + 1, token, now + timedelta(minutes=LEASE_MINUTES)
        # Pending-задание старой схемы получает профиль только при первой аренде.
        if job.ocr_profile is None:
            try:
                job.ocr_profile = default_profile()
            except ValueError:
                job.status, job.error_code, job.lease_token, job.lease_until = 'failed', 'engine_failed', None, None
                db.commit()
                return None
        identity = job.page_id, job.revision, job.scan_sha256, token, job.ocr_profile
        db.commit()
        return identity


def process_one(factory, recognise=recognize_scan):
    """Берёт максимум одну страницу; тяжёлый OCR выполняется вне транзакции."""
    identity = _take(factory)
    if identity is None:
        return False
    page_id, revision, checksum, token, profile = identity
    with factory() as db:
        data = db.scalar(select(ArchivePage.scan_data).where(ArchivePage.id == page_id,
                         ArchivePage.revision == revision, ArchivePage.sha256 == checksum))
    error = raw = engine = provenance = None
    try:
        if data is None or sha256(data).hexdigest() != checksum:
            error = 'scan_changed'
        else:
            raw, engine, provenance = recognise(data, profile)
            raw = _text(raw)
            if not isinstance(engine, str) or not 1 <= len(engine) <= 80:
                raise ValueError('invalid_engine')
    except ProfileUnavailable as exc:
        error = str(exc)
    except (OSError, ValueError, UnicodeError, subprocess.SubprocessError):
        # Не журналировать закрытые строки, stderr или исходное изображение.
        error = 'engine_failed'
    with factory() as db:
        page = db.scalar(select(ArchivePage).where(ArchivePage.id == page_id).with_for_update())
        job = db.scalar(select(ArchiveOCR).where(ArchiveOCR.page_id == page_id, ArchiveOCR.revision == revision)
                        .with_for_update())
        if job is None or job.status != 'running' or job.lease_token != token:
            return False  # другой worker уже получил истёкшую аренду
        job.lease_token = job.lease_until = None
        if page is None or page.revision != revision or page.sha256 != checksum:
            job.status, job.error_code = 'obsolete', 'scan_changed'
        elif error:
            job.status, job.error_code = 'failed', error
        else:
            job.status, job.error_code, job.raw_text, job.engine = 'recognized', None, raw, engine
            job.model_provenance = provenance
        db.commit()
    return True
