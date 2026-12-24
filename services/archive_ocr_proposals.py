"""Закрытые кандидаты OCR в существующей ResearchSuggestion, без записи фактов."""
import json
from datetime import datetime

from sqlalchemy import select

from components.models import (ArchiveOCR, ArchiveOCRFragment, ArchiveOCRReview, ArchivePage,
    Article, ArticleCitation, HistoricalEntity, ResearchSource, ResearchSuggestion, User)
from services.admin_audit import stage_activity
from services.bibliographic_formatter import locator_text, source_reference
from services.historical_access import article_manageable, locked_rows
from services.research_extraction import content_hash
from services.research_locator import digest, locate_fragment, normalized
from services.research_review import ReviewConflict

OCR_TYPE = 'ocr_entity'
EXTRACTOR = 'ocr-fragment-v1'
MAX_EXCERPT = 5000
MAX_ARTICLE = 2_000_000


class OCRStale(ReviewConflict):
    """Материал действительно изменился, в отличие от временной блокировки."""


def _problem(message):
    return OCRStale(message)


def _require_admin(actor):
    # Доступ к статье не является доступом к приватной транскрипции/истории.
    if actor is None or not actor.has_access or not actor.is_admin:
        raise PermissionError('Для закрытого OCR требуются полномочия администратора.')
    return actor


def _lock_admin(db, actor_id):
    locked_rows(db,select(User.id).where(User.id==actor_id))
    return _require_admin(db.get(User,actor_id,populate_existing=True))


def current_fragment(db, actor, source_id, page_id, fragment_id, *, lock=False):
    _require_admin(actor)
    if lock:
        locked_rows(db,select(ArchivePage.id).where(ArchivePage.id==page_id,ArchivePage.source_id==source_id))
    page=db.scalar(select(ArchivePage).where(ArchivePage.id==page_id,ArchivePage.source_id==source_id)
                   .execution_options(populate_existing=True))
    if page is None:
        raise _problem('Страница источника больше недоступна.')
    if lock:
        locked_rows(db,select(ArchiveOCR.page_id).where(ArchiveOCR.page_id==page_id,ArchiveOCR.revision==page.revision))
        locked_rows(db,select(ArchiveOCRFragment.id).where(ArchiveOCRFragment.id==fragment_id,ArchiveOCRFragment.page_id==page_id))
    job=db.get(ArchiveOCR,(page_id,page.revision),populate_existing=True)
    fragment=db.scalar(select(ArchiveOCRFragment).where(ArchiveOCRFragment.id==fragment_id,ArchiveOCRFragment.page_id==page_id)
                       .execution_options(populate_existing=True))
    if (job is None or job.status!='reviewed' or job.scan_sha256!=page.sha256 or fragment is None
            or fragment.revision!=page.revision or fragment.review_version!=job.review_version):
        raise _problem('Скан или подтверждённая транскрипция изменились; выберите актуальный фрагмент.')
    if lock:
        locked_rows(db,select(ArchiveOCRReview.page_id).where(ArchiveOCRReview.page_id==page_id,
            ArchiveOCRReview.revision==fragment.revision,ArchiveOCRReview.review_version==fragment.review_version))
    review=db.get(ArchiveOCRReview,(page_id,fragment.revision,fragment.review_version),populate_existing=True)
    if (review is None or not 0<=fragment.text_start<fragment.text_end<=len(review.text) or review.text[fragment.text_start:fragment.text_end]!=fragment.quote
            or fragment.x+fragment.width>page.width or fragment.y+fragment.height>page.height):
        raise _problem('Нарушена точная привязка фрагмента.')
    return page,fragment


def citation_choices(db,actor,page,query='',after=0):
    _require_admin(actor)
    if type(after) is not int or after<0:
        raise ValueError('Некорректная страница поиска.')
    query=str(query or '').strip()[:100]
    criteria=[ArticleCitation.source_id==page.source_id,ArticleCitation.id>after,
              ArticleCitation.pages.is_not(None),article_manageable(actor,include_deleted=False)]
    if query:
        criteria.append(Article.title.icontains(query,autoescape=True))
    # Ограниченная порция ссылок; локатор проверяем тем же Python-форматтером,
    # что и публичные точные ссылки, без эвристики по диапазонам страниц.
    rows=db.execute(select(ArticleCitation.id,ArticleCitation.article_id,ArticleCitation.pages,Article.title,Article.status)
                   .join(Article,Article.id==ArticleCitation.article_id).where(*criteria).order_by(ArticleCitation.id).limit(31)).all()
    return [dict(row._mapping) for row in rows[:30] if locator_text(row.pages)==page.locator], (rows[29].id if len(rows)>30 else None)


def cited_article(db,actor,page,citation_id):
    _require_admin(actor)
    row=db.execute(select(ArticleCitation,Article).join(Article,Article.id==ArticleCitation.article_id)
                   .where(ArticleCitation.id==citation_id,ArticleCitation.source_id==page.source_id,
                          article_manageable(actor,include_deleted=False))).one_or_none()
    if row is None or locator_text(row[0].pages)!=page.locator:
        raise _problem('Нужна действующая точная ссылка этой статьи на данную страницу источника.')
    return row


def _context(db,actor,article,source_id,page_id,fragment_id,citation_id,entity_id,excerpt,*,locator=None,occurrence=None):
    _lock_admin(db,actor.id)
    page,fragment=current_fragment(db,actor,source_id,page_id,fragment_id,lock=True)
    locked_rows(db,select(ArticleCitation.id).where(ArticleCitation.id==citation_id))
    citation,cited=cited_article(db,actor,page,citation_id)
    if cited.id!=article.id:
        raise _problem('Цитата относится к другой статье.')
    locked_rows(db,select(ResearchSource.id).where(ResearchSource.id==source_id))
    source=db.get(ResearchSource,source_id,populate_existing=True)
    locked_rows(db,select(HistoricalEntity.id).where(HistoricalEntity.id==entity_id))
    entity=db.get(HistoricalEntity,entity_id,populate_existing=True)
    if source is None or entity is None:
        raise _problem('Источник или выбранная историческая сущность больше недоступны.')
    if (not isinstance(excerpt,str) or not normalized(excerpt) or len(excerpt)>MAX_EXCERPT
            or len(article.content or '')>MAX_ARTICLE or '\x00' in excerpt):
        raise ValueError('Укажите точный фрагмент сохранённой статьи до 5000 символов.')
    location=locate_fragment(article.content,excerpt,locator=locator,occurrence=occurrence)
    if location is None:
        raise _problem('Фрагмент статьи отсутствует, контекст изменился или место неоднозначно; уточните вхождение.')
    payload={'locator':location,'article_citation_id':citation.id,'citation_key':citation.citation_key,
        'source_id':source.id,'source_title':source_reference(source).text,'page_id':page.id,'page_locator':page.locator,
        'scan_revision':fragment.revision,'review_version':fragment.review_version,'ocr_fragment_id':fragment.id,
        'scan_was_public':bool(page.is_public),
        'entity_id':entity.id,'candidate_name':entity.canonical_name,'candidate_kind':entity.kind,
        'box':[fragment.x,fragment.y,fragment.width,fragment.height]}
    # Отпечаток относится к материалу, а не к редакторской аргументации. Не
    # дублируем закрытую OCR-цитату: она доступна по неизменяемому FK.
    basis=digest({'location':location['key'],'evidence':normalized(excerpt),'fragment':[fragment.id,page.sha256,
        fragment.revision,fragment.review_version,fragment.text_start,fragment.text_end,digest(fragment.quote),payload['box']],
        'citation':[citation.id,citation.article_id,citation.citation_key,citation.source_id,citation.pages,citation.quote,citation.note],
        'source':[source.id,source.fingerprint,source_reference(source).text,bool(page.is_public)],
        'entity':[entity.id,entity.kind,entity.canonical_name,entity.primary_article_id]})
    return payload,basis


def _audit(db,actor,row,action):
    stage_activity(db_session=db,user_id=actor.id,username=actor.username,
        action='archive.ocr.suggestion.'+action,entity_type='research_suggestion',entity_id=row.id,
        description='Проверка закрытого кандидата OCR (без изменения исторических фактов)',
        changes={'article_id':row.article_id,'fragment_id':row.ocr_fragment_id,'status':row.status,'version':row.version})


def register_ocr_question(db,actor_id,*,source_id,page_id,fragment_id,citation_id,entity_id,excerpt,reason,occurrence=None):
    from services.research_review import _article_lock
    if any(type(value) is not int or value<=0 for value in (source_id,page_id,fragment_id,citation_id,entity_id)):
        raise ValueError('Выберите источник, фрагмент, статью и сущность.')
    if occurrence is not None and (type(occurrence) is not int or occurrence<0 or occurrence>10000):
        raise ValueError('Недопустимый номер вхождения.')
    if not isinstance(reason,str) or not (reason:=reason.strip()) or len(reason)>2000 or '\x00' in reason:
        raise ValueError('Укажите основание предложения (до 2000 символов).')
    _require_admin(db.get(User,actor_id,populate_existing=True))
    citation=db.get(ArticleCitation,citation_id,populate_existing=True)
    if citation is None:
        raise _problem('Цитата статьи больше недоступна.')
    with db.begin_nested():
        article,actor=_article_lock(db,citation.article_id,actor_id)
        _require_admin(actor)
        payload,basis=_context(db,actor,article,source_id,page_id,fragment_id,citation_id,entity_id,excerpt,occurrence=occurrence)
        fingerprint=digest([OCR_TYPE,basis])
        existing=db.scalar(select(ResearchSuggestion).where(ResearchSuggestion.article_id==article.id,
            ResearchSuggestion.fingerprint==fingerprint).with_for_update())
        if existing is not None:
            if existing.suggestion_type!=OCR_TYPE or existing.ocr_fragment_id!=fragment_id:
                raise _problem('Конфликт существующего кандидата.')
            return existing,False
        payload.update(reason=reason,proposed_by=actor.username,proposed_at=datetime.utcnow().isoformat())
        row=ResearchSuggestion(article_id=article.id,suggestion_type=OCR_TYPE,target_key='entity_candidate',
            ocr_fragment_id=fragment_id,payload_json=json.dumps(payload,ensure_ascii=False),evidence_text=excerpt,
            confidence=0,fingerprint=fingerprint,basis_hash=basis,extractor_version=EXTRACTOR,
            content_hash=content_hash(article.content),status='pending')
        db.add(row);db.flush();_audit(db,actor,row,'create');db.flush()
        return row,True


def _verify(db,article,actor,row):
    data=json.loads(row.payload_json)
    if (row.ocr_fragment_id is None or data.get('ocr_fragment_id')!=row.ocr_fragment_id
            or not isinstance(data.get('locator'),dict)):
        raise _problem('Нарушена сохранённая привязка закрытого кандидата.')
    try:
        current,basis=_context(db,actor,article,data['source_id'],data['page_id'],row.ocr_fragment_id,
            data['article_citation_id'],data['entity_id'],row.evidence_text,locator=data['locator'])
    except ReviewConflict:
        raise
    except (ValueError,TypeError,KeyError) as exc:
        raise _problem('Контекст сохранённого кандидата больше не совпадает.') from exc
    if data.get('scan_was_public') and not current['scan_was_public']:
        raise _problem('Разрешение публикации скана отозвано; проверьте контекст кандидата.')
    if basis!=row.basis_hash:
        raise _problem('Изменился материал кандидата; подготовьте новое предложение.')


def resolve_ocr_question(db,article,actor,row,*,action,reason,detail):
    """Только состояние ResearchSuggestion и аудит; никаких canonical-операций."""
    from services.research_review import _history, ReviewConflict
    _lock_admin(db,actor.id)
    if detail:
        raise ValueError('Кандидат OCR не принимает команды создания факта или изменения публикации.')
    if not isinstance(reason,str) or not (reason:=reason.strip()) or len(reason)>2000 or '\x00' in reason:
        raise ValueError('Укажите основание решения (до 2000 символов).')
    previous=row.status
    if action=='check':
        try:
            _verify(db,article,actor,row)
        except OCRStale:
            if previous not in ('pending','deferred','accepted'):
                return row
            row.status='stale'
        else:
            return row
    elif action=='reject' and previous in ('pending','deferred'):
        # Отказ допустим, даже если исходный контекст уже утрачен.
        row.status='rejected'
    elif action=='defer' and previous=='pending':
        _verify(db,article,actor,row);row.status='deferred'
    elif action=='accept' and previous in ('pending','deferred'):
        _verify(db,article,actor,row);row.status='accepted'
    elif action=='reopen' and previous in ('accepted','rejected','deferred','stale'):
        _verify(db,article,actor,row);row.status='pending'
    else:
        raise ReviewConflict('Недоступная команда для состояния кандидата OCR.')
    _history(row,actor,action,reason,previous=previous)
    _audit(db,actor,row,action)
    db.flush()
    return row
