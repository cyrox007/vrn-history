"""Единая очередь вопросов А01/А02: доступ, актуальность и решение без записи статьи."""
from contextlib import nullcontext
from datetime import datetime
from types import SimpleNamespace
import hashlib
import json
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import select, func, or_, distinct
from sqlalchemy.orm import selectinload

from components.models import (Article, User, ResearchSuggestion, HistoricalAssertionGroup,
    HistoricalAssertion, AssertionEvidence, ResearchSource, ArticleCitation, ArticleSource, HistoricalEntity, HistoricalEvent, EventCitation, AssertionLink)
from services.research_extraction import content_hash, html_to_text, serialize_suggestion, review_snapshot, review_outcome
from services.historical_access import HistoricalAccess, scalar_data, article_manageable, managed_article
from services.research_locator import locate_fragment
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
    if managed_article(db, actor, article.id, include_deleted=False) is None:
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


def _material_hash(db,group_id,options):
    source_ids={e["source_id"] for a in options for e in a["evidence"]}
    article_ids={e["article_citation_id"] for a in options for e in a["evidence"] if e["article_citation_id"] is not None}
    event_ids={e["event_citation_id"] for a in options for e in a["evidence"] if e["event_citation_id"] is not None}
    source_fields=("id","source_type","title","publication","publication_year","issue","archive_code","url")
    sources=[dict(r) for r in db.execute(select(*(getattr(ResearchSource,k) for k in source_fields))
        .where(ResearchSource.id.in_(source_ids)).order_by(ResearchSource.id)).mappings()] if source_ids else []
    def citations(model,ids):
        return [dict(r) for r in db.execute(select(model.id,model.source_id,model.pages,model.quote,model.note)
                 .where(model.id.in_(ids)).order_by(model.id)).mappings()] if ids else []
    links=[dict(r) for r in db.execute(select(AssertionLink.left_id,AssertionLink.right_id,AssertionLink.kind,AssertionLink.note)
          .where(AssertionLink.group_id==group_id).order_by(AssertionLink.left_id,AssertionLink.right_id)).mappings()]
    return _digest({"alternatives":options,"sources":sources,"article_citations":citations(ArticleCitation,article_ids),
                    "event_citations":citations(EventCitation,event_ids),"links":links})


def _question_payload(group,reason,options,locator):
    return {"reason":reason,"alternatives":options,"locator":locator,"basis_schema":2,"editor_version":group.editor_version}


def _stored_basis_valid(row,payload,group,options,material):
    return row.basis_hash==(_digest(options) if payload.get("basis_schema")!=2 else material)


def register_assertion_question(db, actor_id, *, article_id, group_id, fragment, reason, occurrence=None, dry_run=False, outcomes=None):
    """Идентичность места, материал и версия редакторского состояния независимы."""
    with (nullcontext() if dry_run else db.begin_nested()):
        if dry_run:
            article = db.get(Article, article_id, populate_existing=True)
            actor = article_actor(db, actor_id, article)
            group, _ = _locked_group(db, actor_id, group_id, lock=False)
        else:
            article, actor = _article_lock(db, article_id, actor_id)
            group, _ = _locked_group(db, actor_id, group_id)
        fragment = _text(fragment,"Исходный фрагмент",required=True)
        reason = _text(reason,"Причина",required=True)
        locator=locate_fragment(article.content,fragment,occurrence=occurrence)
        if locator is None:
            raise ReviewConflict("Спорный фрагмент отсутствует или неоднозначен")
        options=_basis(db,group.id)
        if len(options)<2:raise ValueError("Для противоречия требуется не менее двух вариантов")
        basis_hash=_material_hash(db,group.id,options)
        query=select(ResearchSuggestion).where(
            ResearchSuggestion.article_id==article.id,ResearchSuggestion.assertion_group_id==group.id,
            ResearchSuggestion.suggestion_type=="assertion").execution_options(populate_existing=True)
        existing=db.scalars(query if dry_run else query.with_for_update()).all()
        same=[r for r in existing if _normalized(r.evidence_text)==_normalized(fragment)]
        row=None
        for candidate in same:
            try:
                prior=json.loads(candidate.payload_json)
            except (ValueError,TypeError) as exc:
                raise ReviewConflict("Повреждён контекст прежнего вопроса") from exc
            if not isinstance(prior,dict):
                raise ReviewConflict("Повреждён контекст прежнего вопроса")
            stored=prior.get("locator")
            if stored is not None and not isinstance(stored,dict):
                raise ReviewConflict("Повреждён локатор прежнего вопроса")
            if stored is None or stored.get("key")==locator["key"]:
                if row is not None:raise ReviewConflict("Требуется вручную уточнить спорное место")
                row=candidate
            elif locate_fragment(article.content,candidate.evidence_text,locator=stored) is None:
                raise ReviewConflict("Контекст прежнего спорного места изменился")
        payload=_question_payload(group,reason,options,locator)
        before = None if row is None else review_snapshot(row)
        if dry_run and row is not None:
            row = ResearchSuggestion(**before)
        if row is None:
            fingerprint=_digest(["assertion",group.id,_normalized(fragment),locator["key"]])
            row=ResearchSuggestion(article_id=article.id,assertion_group_id=group.id,
                suggestion_type="assertion",target_key=group.assertion_type,evidence_text=fragment,
                payload_json=json.dumps(payload,ensure_ascii=False),fingerprint=fingerprint,basis_hash=basis_hash,
                extractor_version="historical-assertions-v1",content_hash=content_hash(article.content),
                status="pending",confidence=0)
            if not dry_run:
                db.add(row)
        else:
            prior=json.loads(row.payload_json)
            if not _stored_basis_valid(row,prior,group,options,basis_hash):
                previous=row.status
                if row.status in {"accepted","rejected","stale"}:row.status="pending"
                prior_basis=row.basis_hash
                row.basis_hash=basis_hash
                row.payload_json=json.dumps(payload,ensure_ascii=False)
                _history(row,actor,"new_evidence","Изменился исторический материал",
                    previous=previous,detail={"previous_basis":prior_basis,"previous_payload":prior})
            elif prior.get("basis_schema")!=2 or prior.get("editor_version",1)!=group.editor_version:
                # Совместимость старых предложений: техническая миграция отпечатка не переоткрывает вопрос.
                if prior.get("editor_version",1)!=group.editor_version:
                    row.version+=1
                row.basis_hash=basis_hash
                row.payload_json=json.dumps({**payload,"reason":prior.get("reason",reason)},ensure_ascii=False)
        if outcomes is not None:
            outcomes[review_outcome(before,row)] += 1
        if not dry_run:
            db.flush()
    return row


def _visible_questions(db, actor_id):
    # Отсутствие actor_id используется только существующими внутренними отчётами.
    if actor_id is None:
        return Article.status != "deleted"
    actor=db.get(User,actor_id,populate_existing=True)
    if actor is None or not actor.can_access_admin:raise PermissionError("Требуются полномочия редактора")
    if actor.is_admin:
        return Article.status != "deleted"
    if actor.role != "editor":
        raise PermissionError("Требуются полномочия редактора")
    groups = select(HistoricalAssertionGroup.id).join(HistoricalEntity,
        HistoricalEntity.id==HistoricalAssertionGroup.entity_id).join(Article,
        Article.id==HistoricalEntity.primary_article_id).where(article_manageable(actor, include_deleted=False)).correlate(None)
    return article_manageable(actor, include_deleted=False) & (ResearchSuggestion.suggestion_type != "ocr_entity") & or_(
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
    article=db.get(Article,article_id,populate_existing=True)
    if article is None:raise ValueError("Статья не найдена")
    article_actor(db, actor_id, article)
    if not 1 <= limit <= 100 or offset < 0:
        raise ValueError("Недопустимая пагинация")
    rows=db.scalars(select(ResearchSuggestion).join(Article, Article.id==ResearchSuggestion.article_id).where(
        _visible_questions(db,actor_id), ResearchSuggestion.article_id == article.id, ResearchSuggestion.status.in_(statuses))
        .order_by(ResearchSuggestion.id).offset(offset).limit(limit)).all()
    # Сервисный контракт сохраняет атрибуты, но не возвращает изменяемые JSON/ORM закрытых вопросов.
    actor=db.get(User,actor_id,populate_existing=True)
    if actor.is_admin:return rows
    safe=serialize_questions(db,actor_id,rows)
    result=[]
    for row,value in zip(rows,safe):
        data=scalar_data(row)
        data["payload_json"]=json.dumps(value.get("payload",{}),ensure_ascii=False)
        data["decision_history"]=value.get("decision_history",[])
        data["evidence_text"]=value.get("evidence_text")
        result.append(SimpleNamespace(**data))
    return result


def question_page(db,actor_id,article_id,*,after_id=None,offset=0,limit=100,statuses=UNRESOLVED,
                  legacy=False,excluded_ids=(),include_ocr_stale=False):
    article=db.get(Article,article_id,populate_existing=True)
    if article is None:raise ValueError("Статья не найдена")
    article_actor(db,actor_id,article)
    if not 1<=limit<=100 or offset<0 or (after_id is not None and after_id<0):
        raise ValueError("Недопустимая пагинация")
    status_predicate=ResearchSuggestion.status.in_(statuses)
    if include_ocr_stale:
        status_predicate=or_(status_predicate,(ResearchSuggestion.suggestion_type=="ocr_entity") & (ResearchSuggestion.status=="stale"))
    predicates=[_visible_questions(db,actor_id),ResearchSuggestion.article_id==article_id,status_predicate]
    if legacy:predicates.append(ResearchSuggestion.suggestion_type.notin_(("assertion","ocr_entity","correction")))
    if excluded_ids:predicates.append(ResearchSuggestion.id.notin_(excluded_ids))
    aggregate=db.execute(select(func.count(ResearchSuggestion.id),func.max(ResearchSuggestion.id),
        func.coalesce(func.sum(ResearchSuggestion.id),0),func.coalesce(func.sum(ResearchSuggestion.version),0))
        .join(Article,Article.id==ResearchSuggestion.article_id).where(*predicates)).one()
    total=aggregate[0]
    queue_token=_digest(list(aggregate))
    query=select(ResearchSuggestion).join(Article,Article.id==ResearchSuggestion.article_id).where(*predicates)
    if after_id is not None:query=query.where(ResearchSuggestion.id>after_id)
    else:query=query.offset(offset)
    rows=db.scalars(query.order_by(ResearchSuggestion.id).limit(limit+1)).all()
    return rows[:limit],total,(rows[limit-1].id if len(rows)>limit else None),queue_token


def serialize_questions(db,actor_id,rows):
    """Проверка прав также при прямой сериализации сохранённых объектов и истории."""
    actor=db.get(User,actor_id,populate_existing=True)
    if actor is None or not actor.can_access_admin:
        raise PermissionError("Требуются полномочия редактора")
    ids=[row.id for row in rows]
    valid=set(db.scalars(select(ResearchSuggestion.id).join(Article,Article.id==ResearchSuggestion.article_id)
        .where(ResearchSuggestion.id.in_(ids),_visible_questions(db,actor_id)))) if ids else set()
    if valid!=set(ids):
        raise PermissionError("Нет доступа к вопросам статьи")
    # Читаем актуальные снимки, не полагаясь на identity map прежнего запроса.
    rows=db.scalars(select(ResearchSuggestion).where(ResearchSuggestion.id.in_(ids))
        .execution_options(populate_existing=True)).all() if ids else []
    by_id={row.id:row for row in rows}
    values=[]
    for key in ids:
        row=by_id[key]
        value=serialize_suggestion(row)
        value["decision_history"]=row.decision_history or []
        values.append(value)
    access=HistoricalAccess(db,actor,values,inspect_evidence=True)
    result=[]
    for value in values:
        clean=access.sanitize(value)[0]
        if clean.get("suggestion_type")=="assertion":
            for alternative in clean.get("payload",{}).get("alternatives",[]):
                for proof in alternative.get("evidence",[]):
                    if not proof.get("restricted"):
                        proof["admissible"]=access.evidence_admissible(proof)
        result.append(clean)
    return result


def _citation_choice(db, article, actor, row, detail):
    """Техническая ссылка принадлежит вопросу; чужую существующую цитату не переписываем."""
    source = _get(db, ResearchSource, detail.get("source_id"))
    _source_refs(db, actor, source.id, detail.get("article_citation_id"), detail.get("event_citation_id"))
    from services.legacy_footnotes import _details
    from services.research_sources import CANONICAL_SOURCE_FIELDS
    from services.article_revisions import record_revision
    key=str(uuid5(NAMESPACE_URL,f"vrn-history:review:{article.id}:{row.fingerprint}"))
    existing=db.scalar(select(ArticleCitation).where(ArticleCitation.article_id==article.id,
                                                    ArticleCitation.citation_key==key))
    selected=None
    if detail.get("article_citation_id") is not None:
        selected=_get(db,ArticleCitation,detail["article_citation_id"])
    if selected is None:
        for entry in reversed(row.decision_history or []):
            prior_id=entry.get("detail",{}).get("citation_id")
            if prior_id:
                prior=db.get(ArticleCitation,prior_id,populate_existing=True)
                if prior is not None and prior.article_id==article.id:
                    selected=prior
                break
    template=existing or selected
    parsed=_details(row.evidence_text)
    def value(name,default,limit=None):
        return _text(detail[name],name,limit) if name in detail else default
    pages=value("pages",template.pages if template else (parsed["pages"] if parsed else None),80)
    note=value("note",template.note if template else "Ручное сопоставление: "+row.evidence_text)
    quote=value("quote",template.quote if template else None)
    if existing is None and selected is not None and selected.article_id==article.id and (
            selected.source_id,selected.pages,selected.note,selected.quote)==(source.id,pages,note,quote):
        # Связь фиксируется в журнале, но независимая цитата остаётся независимой.
        return selected.id
    fields={name:getattr(source,name) for name in CANONICAL_SOURCE_FIELDS}
    if existing is None:
        record_revision(db,article,user_id=actor.id,username=actor.username,reason="research_source_before")
        position=max([-1]+[c.position for c in article.citations]+[s.position for s in article.sources])+1
        article.sources.append(ArticleSource(**fields,position=position,pages=pages,note=note))
        existing=ArticleCitation(source_id=source.id,position=position,pages=pages,note=note,quote=quote,citation_key=key)
        article.citations.append(existing)
    else:
        mirrors=[item for item in article.sources if item.position==existing.position]
        if len(mirrors)!=1 or mirrors[0].pages!=existing.pages or mirrors[0].note!=existing.note:
            raise ReviewConflict("Техническая строка источника была изменена; требуется ручная проверка")
        mirror=mirrors[0]
        if ((existing.source_id,existing.pages,existing.note,existing.quote)==(source.id,pages,note,quote)
            and all(getattr(mirror,name)==item for name,item in fields.items())):
            return existing.id
        record_revision(db,article,user_id=actor.id,username=actor.username,reason="research_source_before")
        existing.source=source
        existing.pages,existing.note,existing.quote=pages,note,quote
        for name,item in fields.items():setattr(mirror,name,item)
        mirror.pages,mirror.note=pages,note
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
        if row.suggestion_type == "ocr_entity" and not actor.is_admin:
            raise PermissionError("Нет доступа к закрытому кандидату OCR")
        if row.version != expected_version:
            raise ReviewConflict("Вопрос уже изменён другим редактором")
        if row.suggestion_type == "ocr_entity":
            from services.archive_ocr_proposals import resolve_ocr_question
            return resolve_ocr_question(db,article,actor,row,action=action,reason=reason,detail=detail)
        if action == "reopen":
            if row.status not in {"accepted","rejected","deferred"}:
                raise ReviewConflict("Вопрос уже открыт или устарел")
        elif row.status not in UNRESOLVED:
            raise ReviewConflict("Вопрос уже рассмотрен")
        reason = _text(reason,"Основание решения",required=True)
        previous = row.status
        if row.suggestion_type == "assertion":
            if "evidence_ids" in detail and action not in {"accept","alternative","custom"}:
                raise ValueError("Эта операция не принимает список доказательств")
            group, _ = _locked_group(db,actor_id,row.assertion_group_id)
            payload=json.loads(row.payload_json)
            locator=locate_fragment(article.content,row.evidence_text,locator=payload.get("locator"))
            if locator is None:
                raise ReviewConflict("Исходный фрагмент или контекст изменился")
            options=_basis(db,group.id)
            material=_material_hash(db,group.id,options)
            if not _stored_basis_valid(row,payload,group,options,material):
                raise ReviewConflict("Изменился исторический материал; обновите вопрос")
            if payload.get("editor_version",1)!=group.editor_version:
                raise ReviewConflict("Редакторское состояние изменилось; обновите вопрос")
            row.basis_hash=material
            row.payload_json=json.dumps(_question_payload(group,payload.get("reason",reason),options,locator),ensure_ascii=False)
            if action in {"accept","alternative","custom","add_evidence"}:
                if action == "custom":
                    value=dict(detail["value"])
                    value["origin_article_id"]=article.id
                    chosen = create_assertion(db,actor_id,group.id,**value)
                    options=_basis(db,group.id)
                    row.basis_hash=_material_hash(db,group.id,options)
                    row.payload_json=json.dumps(_question_payload(group,reason,options,locator),ensure_ascii=False)
                else:
                    chosen = _get(db,HistoricalAssertion,detail.get("assertion_id"))
                    if chosen.group_id != group.id:
                        raise ValueError("Вариант относится к другому вопросу")
                if action == "add_evidence":
                    evidence = add_evidence(db,actor_id,chosen.id,**detail["evidence"])
                    detail = {**detail,"added_evidence_id":evidence.id}
                    options=_basis(db,group.id)
                    row.basis_hash=_material_hash(db,group.id,options)
                    row.payload_json=json.dumps(_question_payload(group,reason,options,locator),ensure_ascii=False)
                else:
                    review_assertion(db,actor_id,chosen.id,primary=True,argument=reason,
                                     revision_reason=reason,evidence_ids=detail.get("evidence_ids",()))
                    detail = {**detail,"chosen_id":chosen.id}
                    options=_basis(db,group.id)
                    row.basis_hash=_material_hash(db,group.id,options)
                    row.payload_json=json.dumps(_question_payload(group,reason,options,locator),ensure_ascii=False)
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
        elif row.suggestion_type == "correction":
            from services.research_workspace import review_correction
            review_correction(db,article,actor,row,action)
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
