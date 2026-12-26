"""Транзакционные административные операции А02.1. Commit выполняет вызывающий код."""
from types import SimpleNamespace
from uuid import uuid4
from sqlalchemy import select, or_
from sqlalchemy.orm import selectinload, joinedload, with_loader_criteria
from components.models import (
    Article, User, HistoricalEntity, HistoricalEvent, HistoricalRelation,
    HistoricalRelationEvidence, ResearchSource, ArticleCitation, EventCitation,
    HistoricalAssertionGroup, HistoricalAssertion, AssertionEvidence,
    AssertionDecision, AssertionLink,
)
from components.models.historical_event import DATE_QUALIFIERS
from services.historical_access import (HistoricalAccess, scalar_data, projection, managed_article, article_visible as _article_visible,
    event_visible as _event_visible, entity_visible, relation_visible, locked_rows, lock_evidence_context)

ASSERTION_TYPES = {
    "name", "birth_date", "birth_place", "death_date", "death_place",
    "education", "church_rank", "ordination", "appointment", "transfer",
    "retirement", "service", "award", "kinship", "marriage", "origin",
    "family", "construction", "consecration", "closure", "destruction",
    "parish", "deanery", "parish_history", "jubilee", "church_feast", "other",
}
STATUSES = {"unreviewed", "tentative", "confirmed", "disputed", "refuted"}
CHARACTERS = {"supports", "refutes", "indirect", "context"}
LINK_KINDS = {"alternative", "contradiction", "variant", "compatible"}
DATE_FIELDS = {"date_qualifier", "start_year", "start_month", "start_day",
               "end_year", "end_month", "end_day", "date_original", "calendar_style"}


def _get(db, model, key):
    row = db.get(model,key,populate_existing=True) if key is not None else None
    if row is None:
        raise ValueError("Связанная запись не найдена")
    return row


def _text(value, label, limit=None, required=False):
    if value is not None and not isinstance(value, str):
        raise ValueError(f"{label}: ожидается текст")
    value = value.strip() if value else None
    if required and not value:
        raise ValueError(f"{label}: обязательное поле")
    if limit is not None and value and len(value) > limit:
        raise ValueError(f"{label}: слишком длинное значение")
    return value


def _authorize(db, actor_id, entity):
    # Каноническую сущность редактирует администратор либо редактор
    # её основной публикации; роль и владелец читаются из БД.
    actor = db.get(User, actor_id, populate_existing=True) if actor_id else None
    if actor is None or not actor.can_access_admin:
        raise PermissionError("Требуются полномочия редактора")
    if not actor.is_admin:
        entity = db.get(HistoricalEntity,entity.id,populate_existing=True)
        article = managed_article(db, actor, entity.primary_article_id, include_deleted=False) if entity.primary_article_id else None
        if article is None:
            raise PermissionError("Нет доступа к исторической сущности")
    return actor


def _check_article(db, actor, article_id):
    article = db.get(Article,article_id,populate_existing=True)
    if article is None:
        raise ValueError("Связанная запись не найдена")
    if not actor.is_admin and (article.status=="deleted" or (article.status != "published" and article.author_id != actor.id)):
        raise PermissionError("Нет доступа к статье")
    return article


def _locked_group(db, actor_id, group_id, *, lock=True):
    query = select(HistoricalAssertionGroup).where(
        HistoricalAssertionGroup.id == group_id).execution_options(populate_existing=True)
    group = db.scalar(query.with_for_update() if lock else query)
    if group is None:
        raise ValueError("Группа утверждений не найдена")
    actor = _authorize(db, actor_id, db.get(HistoricalEntity, group.entity_id,populate_existing=True))
    return group, actor


def create_group(db, actor_id, entity_id, assertion_type, fact_key):
    with db.begin_nested():
        entity = _get(db, HistoricalEntity, entity_id)
        _authorize(db, actor_id, entity)
        if assertion_type not in ASSERTION_TYPES:
            raise ValueError("Неизвестный тип утверждения")
        if assertion_type == "parish_history" and entity.kind != "church":
            raise ValueError("История прихода относится к храму")
        key = _text(fact_key, "Ключ факта", 120, True)
        row = HistoricalAssertionGroup(entity_id=entity_id, assertion_type=assertion_type, fact_key=key)
        db.add(row)
        db.flush()
    return row


def _partial_date(fields):
    if set(fields) - DATE_FIELDS:
        raise ValueError("Неизвестное поле исторической даты")
    result = {k: fields.get(k) for k in DATE_FIELDS}
    qualifier = result["date_qualifier"]
    style = result["calendar_style"]
    if qualifier not in DATE_QUALIFIERS or style not in {None, "julian", "gregorian", "unknown"}:
        raise ValueError("Недопустимый формат даты")
    for prefix in ("start", "end"):
        y, m, d = (result[f"{prefix}_{part}"] for part in ("year", "month", "day"))
        if any(v is not None and type(v) is not int for v in (y,m,d)):
            raise ValueError("Компоненты даты должны быть целыми числами")
        if y is not None and not -9999 <= y <= 9999:
            raise ValueError("Год вне диапазона")
        if m is not None and (y is None or not 1 <= m <= 12):
            raise ValueError("Недопустимый месяц")
        if d is not None:
            if m is None:
                raise ValueError("День без месяца")
            leap = y % 4 == 0 and (style != "gregorian" or y % 100 != 0 or y % 400 == 0)
            maxday = (31, 29 if leap else 28,31,30,31,30,31,31,30,31,30,31)[m-1]
            if not 1 <= d <= maxday:
                raise ValueError("Недопустимый день")
    sy, ey = result["start_year"], result["end_year"]
    if qualifier == "unknown":
        valid = sy is None and ey is None
    elif qualifier == "between":
        valid = sy is not None and ey is not None and (
            sy, result["start_month"] or 1, result["start_day"] or 1) <= (
            ey, result["end_month"] or 12, result["end_day"] or 31)
    else:
        valid = sy is not None and ey is None
    if not valid:
        raise ValueError("Противоречивые границы даты")
    result["date_original"] = _text(result["date_original"], "Исходная дата", 255)
    return result


def create_assertion(db, actor_id, group_id, *, value_kind, value_text=None,
                     reference_id=None, date=None, origin_article_id=None, provenance=None):
    """Новый вариант всегда не оценён и скрыт; не заменяет другие варианты."""
    with db.begin_nested():
        group, actor = _locked_group(db, actor_id, group_id)
        if origin_article_id is not None:
            _check_article(db, actor, origin_article_id)
        values = {}
        if value_kind == "date":
            if value_text is not None or reference_id is not None:
                raise ValueError("У даты не должно быть второго значения")
            values.update(_partial_date(date or {}))
        else:
            if date is not None:
                raise ValueError("Дата разрешена только для датированного значения")
            refs = {"entity": (HistoricalEntity, "value_entity_id"),
                    "event": (HistoricalEvent, "event_id"),
                    "relation": (HistoricalRelation, "relation_id")}
            if value_kind == "text":
                if reference_id is not None:
                    raise ValueError("Текст не является ссылкой")
            elif value_kind in refs:
                model, field = refs[value_kind]
                target = _get(db, model, reference_id)
                if value_kind == "relation" and group.entity_id not in {target.source_entity_id, target.target_entity_id}:
                    raise ValueError("Отношение не связано с сущностью")
                if value_kind == "event":
                    if not any(p.entity_id == group.entity_id for p in target.participants):
                        raise ValueError("Событие не связано с сущностью")
                    if not actor.is_admin and db.scalar(select(HistoricalEvent.id).where(HistoricalEvent.id == target.id, _event_visible(actor))) is None:
                        raise PermissionError("Нет доступа к событию")
                if not actor.is_admin and value_kind in {"entity","relation"}:
                    predicate=entity_visible(actor) if value_kind=="entity" else relation_visible(actor)
                    if db.scalar(select(model.id).where(model.id==target.id,predicate)) is None:
                        raise PermissionError("Нет доступа к историческим сведениям")
                values[field] = target.id
            else:
                raise ValueError("Неизвестный формат утверждения")
            values["value_text"] = _text(value_text, "Значение", required=True)
        identity = dict(group_id=group.id,value_kind=value_kind,**values,
                        origin_article_id=origin_article_id,provenance=_text(provenance,"Происхождение"))
        row = db.scalar(select(HistoricalAssertion).filter_by(**identity))
        if row is None:
            row = HistoricalAssertion(**identity)
            db.add(row)
            db.flush()
    return row


def _source_refs(db, actor, source_id, article_citation_id, event_citation_id):
    if article_citation_id is not None and event_citation_id is not None:
        raise ValueError("Укажите только одну конкретную ссылку")
    _get(db, ResearchSource, source_id)
    if article_citation_id is not None:
        citation = _get(db, ArticleCitation, article_citation_id)
        _check_article(db, actor, citation.article_id)
        if citation.source_id != source_id:
            raise ValueError("Ссылка относится к другому источнику")
    if event_citation_id is not None:
        citation = _get(db, EventCitation, event_citation_id)
        if not actor.is_admin and db.scalar(select(HistoricalEvent.id).where(
                HistoricalEvent.id == citation.event_id, _event_visible(actor))) is None:
            raise PermissionError("Нет доступа к событию")
        if citation.source_id != source_id:
            raise ValueError("Ссылка относится к другому источнику")
    if not actor.is_admin and article_citation_id is None and event_citation_id is None:
        articles = select(ArticleCitation.id).where(ArticleCitation.source_id == source_id,
            ArticleCitation.article.has(_article_visible(actor))).limit(1)
        events = select(EventCitation.id).where(EventCitation.source_id == source_id,
            EventCitation.event.has(_event_visible(actor))).limit(1)
        if db.scalar(articles) is None and db.scalar(events) is None:
            raise PermissionError("Нет доступной ссылки на источник")


def add_evidence(db, actor_id, assertion_id, *, source_id, character,
                 article_citation_id=None, event_citation_id=None, locator=None,
                 archive_code=None, quote=None, note=None, provenance=None):
    with db.begin_nested():
        assertion = _get(db, HistoricalAssertion, assertion_id)
        _, actor = _locked_group(db, actor_id, assertion.group_id)
        if character not in CHARACTERS:
            raise ValueError("Неизвестный характер доказательства")
        _source_refs(db, actor, source_id, article_citation_id, event_citation_id)
        scope = "article" if article_citation_id is not None else "event" if event_citation_id is not None else "source"
        identity = dict(assertion_id=assertion_id,source_id=source_id,character=character,citation_scope=scope,
            article_citation_id=article_citation_id,event_citation_id=event_citation_id,
            locator=_text(locator,"Локатор",160),archive_code=_text(archive_code,"Архивный шифр",160),
            quote=_text(quote,"Цитата"),note=_text(note,"Пояснение"),provenance=_text(provenance,"Происхождение"))
        row = db.scalar(select(AssertionEvidence).filter_by(**identity))
        if row is None:
            row=AssertionEvidence(**identity)
            db.add(row)
            db.flush()
    return row


def link_relation_source(db, actor_id, evidence_id, *, source_id, article_citation_id=None, event_citation_id=None):
    """Явная привязка. origin_article_id сам по себе ничего не доказывает."""
    with db.begin_nested():
        row = db.scalar(select(HistoricalRelationEvidence).where(HistoricalRelationEvidence.id == evidence_id).with_for_update())
        if row is None:
            raise ValueError("Доказательство отношения не найдено")
        actor = _authorize(db, actor_id, row.relation.source_entity)
        if row.origin_article_id is not None:
            _check_article(db, actor, row.origin_article_id)
        _source_refs(db, actor, source_id, article_citation_id, event_citation_id)
        row.source_id, row.article_citation_id, row.event_citation_id = source_id, article_citation_id, event_citation_id
        db.flush()
    return row


def link_alternatives(db, actor_id, left_id, right_id, kind, note=None, *, question_article_id=None, fragment=None):
    with db.begin_nested():
        if question_article_id is not None:
            from services.research_review import _article_lock
            _article_lock(db,question_article_id,actor_id)
        left, right = (_get(db, HistoricalAssertion, key) for key in sorted((left_id, right_id)))
        _locked_group(db, actor_id, left.group_id)
        if left.id == right.id or left.group_id != right.group_id or kind not in LINK_KINDS:
            raise ValueError("Недопустимая связь вариантов")
        row = db.scalar(select(AssertionLink).where(AssertionLink.left_id == left.id, AssertionLink.right_id == right.id))
        if row is None:
            row = AssertionLink(group_id=left.group_id, left_id=left.id, right_id=right.id, kind=kind)
            db.add(row)
        row.kind, row.note = kind, _text(note, "Пояснение связи")
        db.flush()
        if question_article_id is not None or fragment is not None:
            if kind != "contradiction" or question_article_id is None or fragment is None:
                raise ValueError("Для вопроса необходимы исходная статья и фрагмент противоречия")
            from services.research_review import register_assertion_question
            register_assertion_question(db,actor_id,article_id=question_article_id,
                group_id=left.group_id,fragment=fragment,reason=note or "Противоречащие свидетельства")
    return row


def _decision(db, assertion, actor, status, primary, public, argument, revision_reason, evidence, transition=None):
    row = AssertionDecision(assertion_id=assertion.id, editor_id=actor.id, editor_name=actor.username,
        previous_status=assertion.status, new_status=status, previous_primary=assertion.is_primary,
        new_primary=primary, previous_public=assertion.is_public, new_public=public,
        argument=argument, revision_reason=revision_reason, evidence_snapshot=evidence,transition_context=transition)
    db.add(row)
    assertion.status, assertion.is_primary, assertion.is_public = status, primary, public
    return row


def review_assertion(db, actor_id, assertion_id, *, status=None, primary=None, public=None,
                     argument, revision_reason=None, evidence_ids=()):
    """Изменение оценки и выбора основного варианта, с неизменяемым снимком решения."""
    with db.begin_nested():
        assertion = _get(db, HistoricalAssertion, assertion_id)
        group, actor = _locked_group(db, actor_id, assertion.group_id)
        db.refresh(assertion)
        if not HistoricalAccess(db,actor,[scalar_data(assertion)]).direct(scalar_data(assertion)):
            raise PermissionError("Нет доступа к утверждению")
        argument = _text(argument, "Аргументация", required=True)
        reason = _text(revision_reason, "Причина пересмотра")
        status = assertion.status if status is None else status
        primary = assertion.is_primary if primary is None else primary
        public = assertion.is_public if public is None else public
        if status not in STATUSES or type(primary) is not bool or type(public) is not bool:
            raise ValueError("Недопустимое редакторское решение")
        if not isinstance(evidence_ids,(list,tuple,set)) or any(type(key) is not int or key < 1 for key in evidence_ids):
            raise ValueError("Недопустимый список доказательств")
        ids = set(evidence_ids)
        selected = [row[0] for row in locked_rows(db, select(AssertionEvidence).where(
            AssertionEvidence.assertion_id == assertion.id, AssertionEvidence.id.in_(ids))
            .order_by(AssertionEvidence.id).execution_options(populate_existing=True))] if ids else []
        if len(selected) != len(ids):
            raise ValueError("Чужое или отсутствующее доказательство")
        values = [scalar_data(e) for e in selected]
        if values:
            locked = lock_evidence_context(db,actor,values)
            actor = _authorize(db,actor_id,db.get(HistoricalEntity,group.entity_id,populate_existing=True))
            access = HistoricalAccess(db,actor,values,inspect_evidence=True,locked_citations=locked)
            if not all(access.evidence_admissible(value) for value in values):
                raise PermissionError("Доказательство недоступно для научного решения")
        if status != assertion.status and status == "confirmed" and not any(e.character == "supports" for e in selected):
            raise ValueError("Подтверждение требует подтверждающего доказательства")
        def snapshots(rows):
            return [{k:getattr(e,k) for k in ("id","assertion_id","source_id","article_citation_id","event_citation_id",
                "character","locator","archive_code","quote","note","provenance","citation_scope")} for e in rows]
        snapshot=snapshots(selected)
        old=db.scalar(select(HistoricalAssertion).where(HistoricalAssertion.group_id==group.id,
                 HistoricalAssertion.is_primary.is_(True),HistoricalAssertion.id!=assertion.id)) if primary else None
        changed=(status,primary,public)!=(assertion.status,assertion.is_primary,assertion.is_public) or old is not None
        transition=None
        if changed:
            group.editor_version += 1
        if old is not None or primary!=assertion.is_primary:
            before=old.id if old else assertion.id if assertion.is_primary else None
            after=assertion.id if primary else None
            transition={"transition_id":str(uuid4()),"previous_primary_id":before,"new_primary_id":after,
                        "basis_assertion_id":assertion.id,"basis_evidence_ids":[e.id for e in selected]}
        if old is not None:
            # Снимок прежнего варианта содержит только его собственные свидетельства;
            # основание выбора находится в связанной записи нового варианта.
            old_evidence=db.scalars(select(AssertionEvidence).where(AssertionEvidence.assertion_id==old.id)
                                    .order_by(AssertionEvidence.id)).all()
            _decision(db,old,actor,old.status,False,old.is_public,argument,reason,snapshots(old_evidence),
                      {**transition,"role":"removed_primary"})
            db.flush()
        result=_decision(db,assertion,actor,status,primary,public,argument,reason,snapshot,
                         {**transition,"role":"selected_primary" if primary else "removed_primary"} if transition else None)
        db.flush()
    return result


def _decision_projection(row,access):
    data=scalar_data(row)
    projected,denied=access.sanitize(data)
    if denied:
        data={key:projected.get(key) for key in data}
        data["restricted"]=True
    else:data=projected
    return SimpleNamespace(**data)


def list_groups(db, actor_id, entity_id):
    actor = _authorize(db, actor_id, _get(db, HistoricalEntity, entity_id))
    assertions = selectinload(HistoricalAssertionGroup.assertions)
    query = select(HistoricalAssertionGroup).where(HistoricalAssertionGroup.entity_id == entity_id).options(
        assertions.joinedload(HistoricalAssertion.value_entity),
        assertions.joinedload(HistoricalAssertion.event),
        assertions.joinedload(HistoricalAssertion.relation),
        assertions.joinedload(HistoricalAssertion.origin_article),
        assertions.selectinload(HistoricalAssertion.evidence).joinedload(AssertionEvidence.source),
        assertions.selectinload(HistoricalAssertion.evidence).joinedload(AssertionEvidence.article_citation),
        assertions.selectinload(HistoricalAssertion.evidence).joinedload(AssertionEvidence.event_citation),
        assertions.selectinload(HistoricalAssertion.decisions))
    groups=db.scalars(query.order_by(HistoricalAssertionGroup.id).execution_options(populate_existing=True)).all()
    payload=[]
    for group in groups:
        for assertion in group.assertions:
            if not actor.is_admin:
                payload.append(scalar_data(assertion))
                payload.extend(scalar_data(d) for d in assertion.decisions)
            payload.extend(scalar_data(e) for e in assertion.evidence)
    access=HistoricalAccess(db,actor,payload,inspect_evidence=True)
    if actor.is_admin:
        # Чтение истории сохраняется даже для непригодного доказательства.
        for group in groups:
            for assertion in group.assertions:
                for e in assertion.evidence:
                    e.admissible=access.evidence_admissible(scalar_data(e))
        return groups
    result=[]
    for group in groups:
        rows=[]
        for assertion in group.assertions:
            data=scalar_data(assertion)
            if not access.direct(data):continue
            evidence=[]
            for e in assertion.evidence:
                original=scalar_data(e)
                if access.direct(original):
                    clean=original
                else:
                    clean={key:(value if key in {"id","assertion_id","created_at","character"} else None)
                           for key,value in original.items()}
                    if access.allows("source",e.source_id):clean["source_id"]=e.source_id
                evidence.append(SimpleNamespace(**clean,admissible=access.direct(original),
                    source=projection(e.source) if clean.get("source_id") is not None else None,
                    article_citation=projection(e.article_citation) if access.direct(original) else None,
                    event_citation=projection(e.event_citation) if access.direct(original) else None))
            rows.append(SimpleNamespace(**data,
                value_entity=projection(assertion.value_entity),event=projection(assertion.event),
                relation=projection(assertion.relation),origin_article=projection(assertion.origin_article),
                evidence=evidence,decisions=[_decision_projection(d,access) for d in assertion.decisions]))
        result.append(SimpleNamespace(**scalar_data(group),assertions=rows))
    return result


def list_links(db, actor_id, group_id):
    group = _get(db, HistoricalAssertionGroup, group_id)
    actor=_authorize(db, actor_id, db.get(HistoricalEntity, group.entity_id,populate_existing=True))
    rows=db.scalars(select(AssertionLink).where(AssertionLink.group_id == group.id).order_by(AssertionLink.id)).all()
    if actor.is_admin:return rows
    access=HistoricalAccess(db,actor,[{"assertion_id":i} for r in rows for i in (r.left_id,r.right_id)])
    return [projection(row) for row in rows if access.allows("assertion",row.left_id) and access.allows("assertion",row.right_id)]


def list_decisions(db, actor_id, assertion_id):
    assertion = _get(db, HistoricalAssertion, assertion_id)
    actor=_authorize(db, actor_id, assertion.group.entity)
    rows=db.scalars(select(AssertionDecision).where(AssertionDecision.assertion_id == assertion_id)
        .order_by(AssertionDecision.id)).all()
    if actor.is_admin:return rows
    access=HistoricalAccess(db,actor,[scalar_data(row) for row in rows])
    return [_decision_projection(row,access) for row in rows]
