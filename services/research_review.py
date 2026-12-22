"""Единая очередь вопросов А01/А02: доступ, актуальность и решение без записи статьи."""
from datetime import datetime
import hashlib
import json
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import select, func, or_, distinct
from sqlalchemy.orm import selectinload

from components.models import (Article, User, ResearchSuggestion, HistoricalAssertionGroup,
    HistoricalAssertion, AssertionEvidence, ResearchSource, ArticleCitation, ArticleSource, HistoricalEntity, HistoricalEvent, EventCitation)
from services.research_extraction import content_hash, html_to_text, serialize_suggestion
from services.historical_assertions import (
    _authorize, _get, _text, _source_refs, _locked_group, _article_visible, _event_visible, create_assertion,
    add_evidence, review_assertion,
)

UNRESOLVED = ("pending", "deferred")


class ReviewConflict(ValueError):
    """Предложение изменилось после получения его редактором."""


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
        separators=(",",":")).encode()).hexdigest()


def _normalized(value):
    return " ".join((value or "").split())


def article_actor(db, actor_id, article):
    actor = db.get(User, actor_id, populate_existing=True) if actor_id else None
    if actor is None or actor.role not in {"editor","admin"} or (
            not actor.is_admin and article.author_id != actor.id):
        raise PermissionError("Нет доступа к вопросам статьи")
    return actor


def _article_lock(db, article_id, actor_id):
    article = db.get(Article, article_id, with_for_update=True, populate_existing=True)
    if article is None:
        raise ValueError("Статья не найдена")
    return article, article_actor(db, actor_id, article)


def _history(row, actor, action, reason, *, previous, detail=None):
    row.decision_history = [*(row.decision_history or []), {
        "actor_id": actor.id, "actor_name": actor.username,
        "at": datetime.utcnow().isoformat(), "action": action, "reason": reason,
        "previous": previous, "status": row.status, "basis_hash": row.basis_hash,
        "basis_payload": json.loads(row.payload_json),
        "detail": detail or {},
    }]
    row.version += 1
    row.reviewed_by, row.reviewed_at = actor.id, datetime.utcnow()


def _basis(db, group_id):
    assertions = db.scalars(select(HistoricalAssertion).where(
        HistoricalAssertion.group_id == group_id).options(
        selectinload(HistoricalAssertion.evidence)).order_by(HistoricalAssertion.id)
        .execution_options(populate_existing=True)).all()
    fields = ("id","value_kind","value_text","value_entity_id","event_id","relation_id",
              "date_qualifier","start_year","start_month","start_day","end_year","end_month",
              "end_day","date_original","calendar_style","provenance","origin_article_id")
    evidence_fields = ("id","source_id","article_citation_id","event_citation_id","character",
                       "locator","archive_code","quote","note","provenance")
    return [{**{key:getattr(a,key) for key in fields},
             "evidence":[{key:getattr(e,key) for key in evidence_fields} for e in a.evidence]}
            for a in assertions]


def register_assertion_question(db, actor_id, *, article_id, group_id, fragment, reason):
    """Вход пакетного анализатора: только реально найденный вопрос, не сканирование при чтении."""
    with db.begin_nested():
        article, actor = _article_lock(db, article_id, actor_id)
        group, _ = _locked_group(db, actor_id, group_id)
        fragment = _text(fragment,"Исходный фрагмент",required=True)
        reason = _text(reason,"Причина",required=True)
        if _normalized(fragment) not in _normalized(html_to_text(article.content)):
            raise ReviewConflict("Исходный фрагмент отсутствует в статье")
        options = _basis(db, group.id)
        if len(options) < 2:
            raise ValueError("Для противоречия требуется не менее двух вариантов")
        # Версия анализатора не меняет тождество уже рассмотренного вопроса.
        fingerprint = _digest(["assertion", group.id, _normalized(fragment)])
        basis_hash = _digest(options)
        row = db.scalar(select(ResearchSuggestion).where(
            ResearchSuggestion.article_id == article.id, ResearchSuggestion.fingerprint == fingerprint)
            .with_for_update().execution_options(populate_existing=True))
        payload = {"reason":reason, "alternatives":options}
        if row is None:
            row = ResearchSuggestion(article_id=article.id, assertion_group_id=group.id,
                suggestion_type="assertion", target_key=group.assertion_type, evidence_text=fragment,
                payload_json=json.dumps(payload,ensure_ascii=False), fingerprint=fingerprint,
                basis_hash=basis_hash, extractor_version="historical-assertions-v1",
                content_hash=content_hash(article.content), status="pending", confidence=0)
            db.add(row)
        elif row.basis_hash != basis_hash:
            previous = row.status
            if row.status in {"accepted","rejected","stale"}:
                row.status = "pending"
            prior_basis = row.basis_hash
            prior_payload = json.loads(row.payload_json)
            row.basis_hash = basis_hash
            row.payload_json = json.dumps(payload,ensure_ascii=False)
            _history(row,actor,"new_evidence","Изменился состав вариантов или доказательств",
                     previous=previous,detail={"previous_basis":prior_basis,"previous_payload":prior_payload})
        db.flush()
    return row


def _visible_questions(db, actor_id):
    # Отсутствие actor_id используется только существующими внутренними отчётами.
    if actor_id is None:
        return Article.status != "deleted"
    actor = _get(db,User,actor_id)
    if actor.is_admin:
        return Article.status != "deleted"
    if actor.role != "editor":
        raise PermissionError("Требуются полномочия редактора")
    groups = select(HistoricalAssertionGroup.id).join(HistoricalEntity,
        HistoricalEntity.id==HistoricalAssertionGroup.entity_id).join(Article,
        Article.id==HistoricalEntity.primary_article_id).where(Article.author_id==actor.id).correlate(None)
    return (Article.author_id==actor.id) & (Article.status!="deleted") & or_(
        ResearchSuggestion.assertion_group_id.is_(None),ResearchSuggestion.assertion_group_id.in_(groups))


def question_article_ids(db,actor_id=None,suggestion_type=None,status=None):
    query = select(ResearchSuggestion.article_id).join(Article, Article.id==ResearchSuggestion.article_id).where(
        _visible_questions(db,actor_id),ResearchSuggestion.status.in_(UNRESOLVED if status is None else (status,)))
    if suggestion_type is not None:
        query = query.where(ResearchSuggestion.suggestion_type==suggestion_type)
    return query.distinct()


def question_stats(db,actor_id=None):
    row = db.execute(select(func.count(distinct(ResearchSuggestion.article_id)),func.count(ResearchSuggestion.id),
        func.count().filter(ResearchSuggestion.status=="deferred")).join(Article,Article.id==ResearchSuggestion.article_id)
        .where(_visible_questions(db,actor_id),ResearchSuggestion.status.in_(UNRESOLVED))).one()
    return {"research_articles":row[0],"research_questions":row[1],"research_deferred":row[2]}


def get_article_questions(db, actor_id, article_id, *, offset=0, limit=50, statuses=UNRESOLVED):
    article = _get(db, Article, article_id)
    article_actor(db, actor_id, article)
    if not 1 <= limit <= 100 or offset < 0:
        raise ValueError("Недопустимая пагинация")
    return db.scalars(select(ResearchSuggestion).join(Article, Article.id==ResearchSuggestion.article_id).where(
        _visible_questions(db,actor_id), ResearchSuggestion.article_id == article.id, ResearchSuggestion.status.in_(statuses))
        .order_by(ResearchSuggestion.id).offset(offset).limit(limit)).all()


def serialize_questions(db,actor_id,rows):
    """Пакетная фильтрация ссылок при передаче в редактор; закрытые объекты не раскрываются."""
    actor = _get(db,User,actor_id)
    values = [serialize_suggestion(row) for row in rows]
    if actor.is_admin:
        return values
    sources, article_refs, event_refs = set(),set(),set()
    for value in values:
        payload=value["payload"]
        sources.update(payload.get("candidate_source_ids",[]))
        for alternative in payload.get("alternatives",[]):
            for e in alternative.get("evidence",[]):
                sources.add(e["source_id"])
                if e["article_citation_id"] is not None:
                    article_refs.add(e["article_citation_id"])
                if e["event_citation_id"] is not None:
                    event_refs.add(e["event_citation_id"])
    if not sources:
        return values
    article_allowed = db.execute(select(ArticleCitation.id, ArticleCitation.source_id).where(
        ArticleCitation.source_id.in_(sources),ArticleCitation.article.has(_article_visible(actor)))).all()
    event_allowed = db.execute(select(EventCitation.id,EventCitation.source_id).where(
        EventCitation.source_id.in_(sources),EventCitation.event.has(_event_visible(actor)))).all()
    valid_sources = {source for _,source in (*article_allowed,*event_allowed)}
    valid_articles = {key:source for key,source in article_allowed if key in article_refs}
    valid_events = {key:source for key,source in event_allowed if key in event_refs}
    for value in values:
        payload=value["payload"]
        if "candidate_source_ids" in payload:
            payload["candidate_source_ids"]=[key for key in payload["candidate_source_ids"] if key in valid_sources]
        for alternative in payload.get("alternatives",[]):
            alternative["evidence"]=[e for e in alternative.get("evidence",[])
                if e["source_id"] in valid_sources and
                (e["article_citation_id"] is None or valid_articles.get(e["article_citation_id"])==e["source_id"]) and
                (e["event_citation_id"] is None or valid_events.get(e["event_citation_id"])==e["source_id"])]
    return values


def _citation_choice(db, article, actor, row, detail):
    # Один существующий каталог; решение добавляет только явную связь и не вставляет маркер в HTML.
    source = _get(db, ResearchSource, detail.get("source_id"))
    _source_refs(db, actor, source.id, detail.get("article_citation_id"), detail.get("event_citation_id"))
    if detail.get("article_citation_id") is not None:
        existing = _get(db, ArticleCitation, detail["article_citation_id"])
        if existing.article_id == article.id:
            return existing.id
    from services.legacy_footnotes import _details
    parsed = _details(row.evidence_text)
    pages = _text(detail.get("pages") or (parsed["pages"] if parsed else None),"Страницы",80)
    key = str(uuid5(NAMESPACE_URL,f"vrn-history:review:{article.id}:{row.fingerprint}"))
    existing = db.scalar(select(ArticleCitation).where(ArticleCitation.article_id == article.id,
                                                         ArticleCitation.citation_key == key))
    if existing is None:
        from services.research_sources import CANONICAL_SOURCE_FIELDS
        from services.article_revisions import record_revision
        record_revision(db,article,user_id=actor.id,username=actor.username,
                        reason="research_source_before")
        position = max([-1]+[c.position for c in article.citations]+[s.position for s in article.sources])+1
        note = "Ручное сопоставление: " + row.evidence_text
        fields = {name:getattr(source,name) for name in CANONICAL_SOURCE_FIELDS}
        article.sources.append(ArticleSource(**fields,position=position,pages=pages,note=note))
        existing = ArticleCitation(source_id=source.id,position=position,pages=pages,note=note,citation_key=key)
        article.citations.append(existing)
        db.flush()
        record_revision(db,article,user_id=actor.id,username=actor.username,
                        reason="research_source_after",skip_if_unchanged=False)
    return existing.id


def resolve_question(db, actor_id, question_id, *, expected_version, action, reason, detail=None):
    """Версионная команда. Подтверждение факта и публикация остаются отдельными командами."""
    detail = detail or {}
    if type(expected_version) is not int or expected_version < 1 or not isinstance(detail,dict):
        raise ValueError("Недопустимая версия или содержимое решения")
    with db.begin_nested():
        initial = _get(db, ResearchSuggestion, question_id)
        article, actor = _article_lock(db, initial.article_id, actor_id)
        row = db.get(ResearchSuggestion,question_id,with_for_update=True,populate_existing=True)
        if row.version != expected_version:
            raise ReviewConflict("Вопрос уже изменён другим редактором")
        if action == "reopen":
            if row.status not in {"accepted","rejected","deferred"}:
                raise ReviewConflict("Вопрос уже открыт или устарел")
        elif row.status not in UNRESOLVED:
            raise ReviewConflict("Вопрос уже рассмотрен")
        reason = _text(reason,"Основание решения",required=True)
        previous = row.status
        if row.suggestion_type == "assertion":
            group, _ = _locked_group(db,actor_id,row.assertion_group_id)
            if _normalized(row.evidence_text) not in _normalized(html_to_text(article.content)):
                raise ReviewConflict("Исходный фрагмент изменился")
            if _digest(_basis(db,group.id)) != row.basis_hash:
                raise ReviewConflict("Появились новые варианты или доказательства; обновите вопрос")
            if action in {"accept","alternative","custom","add_evidence"}:
                if action == "custom":
                    chosen = create_assertion(db,actor_id,group.id,**detail["value"])
                    row.basis_hash = _digest(_basis(db,group.id))
                    row.payload_json = json.dumps({"reason":reason,"alternatives":_basis(db,group.id)},ensure_ascii=False)
                else:
                    chosen = _get(db,HistoricalAssertion,detail.get("assertion_id"))
                    if chosen.group_id != group.id:
                        raise ValueError("Вариант относится к другому вопросу")
                if action == "add_evidence":
                    evidence = add_evidence(db,actor_id,chosen.id,**detail["evidence"])
                    detail = {**detail,"added_evidence_id":evidence.id}
                    row.basis_hash = _digest(_basis(db,group.id))
                    row.payload_json = json.dumps({"reason":reason,"alternatives":_basis(db,group.id)},ensure_ascii=False)
                else:
                    review_assertion(db,actor_id,chosen.id,primary=True,argument=reason,
                                     revision_reason=reason,evidence_ids=detail.get("evidence_ids",()))
                    detail = {**detail,"chosen_id":chosen.id}
                    row.status = "accepted"
        elif row.suggestion_type == "citation":
            from services.legacy_footnotes import current_citation_question
            if not current_citation_question(db,article,row):
                raise ReviewConflict("Исходная библиографическая ссылка изменилась")
            if action in {"accept","alternative","custom"}:
                detail = {**detail,"citation_id":_citation_choice(db,article,actor,row,detail)}
                from services.legacy_footnotes import _candidate_source_ids
                payload = json.loads(row.payload_json)
                candidates = _candidate_source_ids(db,article,row.evidence_text,{})
                if candidates:
                    payload["candidate_source_ids"] = candidates
                else:
                    payload.pop("candidate_source_ids",None)
                material = {key:value for key,value in payload.items() if key not in {"occurrences","run"}}
                row.basis_hash = content_hash(json.dumps(material,sort_keys=True))
                row.payload_json = json.dumps(payload,ensure_ascii=False)
                row.status = "accepted"
        elif row.suggestion_type in {"profile","event","relation"}:
            if row.content_hash != content_hash(article.content):
                raise ReviewConflict("Обновите извлечённое предложение")
            if action not in {"reject","defer","reopen"}:
                raise ValueError("Используйте штатную команду приёма данного типа")
        else:
            raise ValueError("Неизвестный тип предложения")
        if action == "reject":
            row.status = "rejected"
        elif action == "defer":
            row.status = "deferred"
        elif action == "reopen":
            row.status = "pending"
        elif action == "keep_conflict":
            if row.suggestion_type != "assertion":
                raise ValueError("Противоречие относится к историческим утверждениям")
            row.status = "accepted"
        elif action not in {"accept","alternative","custom","add_evidence"}:
            raise ValueError("Неизвестное действие")
        _history(row,actor,action,reason,previous=previous,detail=detail)
        db.flush()
    return row
