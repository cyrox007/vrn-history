"""История прихода: типизированные события как варианты научных утверждений."""
from collections import defaultdict
from sqlalchemy import select, and_, or_, func, distinct, case
from sqlalchemy.orm import joinedload, selectinload

from components.models import (Article, ArticleCitation, AssertionEvidence, HistoricalAssertion,
    HistoricalAssertionGroup, HistoricalEntity, HistoricalEvent, HistoricalEventParticipant)
from components.models.historical_event import PARISH_EVENT_LABELS
from services.historical_access import entity_visible
from services.historical_assertions import _partial_date, _text, _source_refs, create_assertion, add_evidence
from services.historical_entities import public_event_visibility, public_parish_assertion_visibility, format_historical_event_date
from services.public_historical_assertions import _evidence, _STATUSES
from services.archive_pages import page_links

CLERGY_ROLES = {"rector": "Настоятель", "priest": "Священник", "deacon": "Диакон",
                "psalmist": "Псаломщик", "clergy": "Член причта"}
CLERGY_TYPES = {"parish_appointment", "parish_service", "parish_service_period", "parish_transfer"}
MAX_EVENTS = 300


def add_parish_variant(db, actor, article, group, data):
    """Вариант и точное свидетельство создаются атомарно; публичность отдельно."""
    church = db.get(HistoricalEntity, group.entity_id)
    if group.assertion_type != "parish_history" or church.kind != "church":
        raise ValueError("Выберите группу «История прихода» на карточке храма")
    kind = data.get("event_type")
    if kind not in PARISH_EVENT_LABELS:
        raise ValueError("Неизвестный вид приходского события")
    title = _text(data.get("title"), "Заголовок свидетельства", 255, required=True)
    description = _text(data.get("description"), "Сведения", 4000, required=True)
    date = _partial_date(data.get("date") or {})
    if any(v is not None and not 1 <= v <= 9999 for v in (date["start_year"],date["end_year"])):
        raise ValueError("Год должен быть от 1 до 9999")
    if date["calendar_style"] or date["date_original"]:
        raise ValueError("Исходный календарь укажите в описании свидетельства")
    if kind == "parish_service_period" and date["date_qualifier"] != "between":
        raise ValueError("Для периода служения нужны обе явно засвидетельствованные границы")
    people = [(church.id, "parish")]
    def entity(key, expected):
        value = data.get(key)
        if type(value) is not int or value <= 0:
            raise ValueError("Выберите связанную историческую сущность")
        row = db.get(HistoricalEntity, value)
        if row is None or row.kind != expected or row.id == church.id:
            raise ValueError("Недопустимый вид связанной сущности")
        if not actor.is_admin and db.scalar(select(HistoricalEntity.id).where(
                HistoricalEntity.id == row.id, entity_visible(actor))) is None:
            raise PermissionError("Нет доступа к исторической сущности")
        return row.id
    if kind in CLERGY_TYPES:
        role = data.get("role")
        if role not in CLERGY_ROLES:
            raise ValueError("Выберите явно указанный в источнике чин причта")
        people.append((entity("person_id", "person"), role))
    elif data.get("person_id") or data.get("role"):
        raise ValueError("Член причта допустим только для сведений о служении")
    if kind in {"parish_transfer", "parish_affiliation"}:
        role = data.get("related_role")
        allowed = {"transfer_from", "transfer_to"} if kind == "parish_transfer" else {"affiliated_church"}
        if role not in allowed:
            raise ValueError("Укажите характер связи с другим храмом")
        people.append((entity("related_church_id", "church"), role))
    elif data.get("related_church_id") or data.get("related_role"):
        raise ValueError("Связанный храм допустим для перевода и приписного храма")
    citation_id = data.get("article_citation_id")
    citation = db.get(ArticleCitation, citation_id) if type(citation_id) is int else None
    if citation is None:
        raise ValueError("Выберите точную цитату статьи")
    _source_refs(db, actor, citation.source_id, citation.id, None)
    values = {k: v for k,v in date.items() if k not in {"calendar_style", "date_original"}}
    # Повторный запрос с тем же материалом не создаёт второе событие.
    candidates = db.scalars(select(HistoricalEvent).join(HistoricalAssertion,
        HistoricalAssertion.event_id == HistoricalEvent.id).where(
        HistoricalAssertion.group_id == group.id,
        HistoricalEvent.event_type == kind, HistoricalEvent.title == title,
        HistoricalEvent.description == description, HistoricalEvent.origin_article_id == article.id,
        *[getattr(HistoricalEvent,k) == v for k,v in values.items()])
        .options(selectinload(HistoricalEvent.participants))).all()
    event = next((v for v in candidates if sorted((p.entity_id,p.role) for p in v.participants) == sorted(people)), None)
    if event is None:
        event = HistoricalEvent(event_type=kind, title=title, description=description,
                                origin_article_id=article.id, **values)
        event.participants = [HistoricalEventParticipant(entity_id=i, role=r) for i,r in people]
        db.add(event)
        db.flush()
    assertion = create_assertion(db, actor.id, group.id, value_kind="event", value_text=title,
                                 reference_id=event.id, origin_article_id=article.id)
    add_evidence(db, actor.id, assertion.id, source_id=citation.source_id,
                 article_citation_id=citation.id, character="supports")
    return assertion


def _year_relation(event, year):
    """Не превращать приблизительную дату в период фактического служения."""
    if year is None:
        return "all"
    start,end,qualifier = event.start_year,event.end_year,event.date_qualifier
    if start is None or qualifier == "unknown":
        return "uncertain"
    if qualifier == "exact":
        return "dated" if start == year else None
    if qualifier == "between":
        if end is None or not start <= year <= end:
            return None
        return "dated" if event.event_type == "parish_service_period" else "uncertain"
    if qualifier == "before":
        return "uncertain" if year <= start else None
    if qualifier == "after":
        return "uncertain" if year >= start else None
    # «Около» не имеет вычислимой погрешности. Показываем отдельно, не
    # отбрасываем и не присваиваем произвольный диапазон.
    return "uncertain"


def public_parish_history(db, church_id, year=None):
    """Источник истины — действующее утверждение и его точная публичная цитата."""
    base = select(HistoricalAssertionGroup, HistoricalAssertion, HistoricalEvent).join(
        HistoricalAssertion, HistoricalAssertion.group_id == HistoricalAssertionGroup.id).join(
        HistoricalEvent, HistoricalEvent.id == HistoricalAssertion.event_id).where(
        HistoricalAssertionGroup.entity_id == church_id,
        public_parish_assertion_visibility(),
        HistoricalEvent.event_type.in_(tuple(PARISH_EVENT_LABELS)),
        HistoricalEvent.participants.any((HistoricalEventParticipant.entity_id == church_id) &
                                         (HistoricalEventParticipant.role == "parish")),
        public_event_visibility())
    # Вычислять альтернативность до годового ограничения; не выдавать противоречащие
    # датировки за достоверные только потому, что другая датировка вне выбранного года.
    candidates = base.with_only_columns(HistoricalAssertionGroup.id.label("group_id"),
        HistoricalEvent.id.label("event_id")).where(HistoricalAssertion.status != "refuted").subquery()
    if year is not None:
        q = HistoricalEvent.date_qualifier
        sy,ey = HistoricalEvent.start_year, HistoricalEvent.end_year
        base = base.where(or_(sy.is_(None), q.in_(("unknown", "circa")),
            and_(q == "exact", sy == year), and_(q == "between", sy <= year, ey >= year),
            and_(q == "before", sy >= year), and_(q == "after", sy <= year)))
    priority = case((or_(HistoricalEvent.date_qualifier == "exact",
                         HistoricalEvent.event_type == "parish_service_period"),0),else_=1) if year is not None else case((HistoricalEvent.id.is_not(None),0),else_=1)
    rows = db.execute(base.options(
        selectinload(HistoricalAssertion.evidence).joinedload(AssertionEvidence.source),
        selectinload(HistoricalAssertion.evidence).joinedload(AssertionEvidence.article_citation),
        selectinload(HistoricalEvent.participants).joinedload(HistoricalEventParticipant.entity))
        .order_by(priority, HistoricalEvent.start_year.asc().nulls_last(), HistoricalEvent.id, HistoricalAssertion.id)
        .limit(MAX_EVENTS + 1).execution_options(populate_existing=True)).all()
    truncated = len(rows) > MAX_EVENTS
    rows = rows[:MAX_EVENTS]
    group_ids = {g.id for g,_,_ in rows}
    conflicting_groups = set(db.scalars(select(candidates.c.group_id).where(candidates.c.group_id.in_(group_ids))
        .group_by(candidates.c.group_id).having(func.count(distinct(candidates.c.event_id)) > 1))) if group_ids else set()
    evidence = _evidence(db, [a for _,a,_ in rows])
    # Изображение — исключительно опубликованный скан точной ссылки фотографии.
    pairs = [(e.source_id, e.article_citation.pages) for _,a,event in rows if event.event_type == "parish_photo"
             for e in a.evidence if e.article_citation and e.citation_scope == "article"]
    scans = page_links(db, pairs)
    alternatives = defaultdict(list)
    for group,a,event in rows:
        proofs = evidence.get(a.id, [])
        required = {"confirmed":"supports", "refuted":"refutes"}.get(a.status)
        if not proofs or (required and not any(c == required for c,_ in proofs)):
            continue
        # Дополнительная проверка каждого варианта (один опубликованный вариант
        # того же события не делает точную ссылку другого варианта доступной).
        valid = [e for e in a.evidence if e.citation_scope == "article" and e.article_citation and
                 e.article_citation.source_id == e.source_id and
                 (not required or e.character == required)]
        if not valid:
            continue
        # _evidence проверяет публикацию ссылки; для точного доказательства
        # также проверяем живой статус статьи пакетно ниже.
        alternatives[group.id].append((group,a,event,proofs,valid))
    citation_ids = {e.article_citation_id for values in alternatives.values() for _,_,_,_,valid in values for e in valid}
    open_citations = set(db.scalars(select(ArticleCitation.id).where(ArticleCitation.id.in_(citation_ids),
        ArticleCitation.article.has(Article.status == "published")))) if citation_ids else set()
    entries=[]
    for items in alternatives.values():
        items = [item for item in items if any(e.article_citation_id in open_citations for e in item[4])]
        # Если вариантов несколько, сохраняем их все, не решаем спор за редактора.
        conflict = items[0][0].id in conflicting_groups if items else False
        for group,a,event,proofs,valid in items:
            relation = _year_relation(event, year)
            if relation is None:
                continue
            members = tuple((p.entity, CLERGY_ROLES[p.role]) for p in event.participants if p.role in CLERGY_ROLES)
            other = tuple((p.entity, {"transfer_from":"Из храма", "transfer_to":"В храм", "affiliated_church":"Приписной храм"}[p.role])
                          for p in event.participants if p.role in {"transfer_from","transfer_to","affiliated_church"})
            photos = tuple(dict.fromkeys((e.source_id, scans[(e.source_id,e.article_citation.pages)])
                for e in valid if event.event_type == "parish_photo" and e.article_citation_id in open_citations
                and (e.source_id,e.article_citation.pages) in scans))
            entries.append(dict(id=a.id, label=PARISH_EVENT_LABELS[event.event_type], title=event.title,
                description=event.description, date=format_historical_event_date(event), status=_STATUSES[a.status],
                conflict=conflict, relation=relation, members=members, other=other, photos=photos,
                sources=tuple(dict.fromkeys(p for _,p in proofs)),
                roster=bool(members and event.event_type in {"parish_service", "parish_service_period"}
                    and relation == "dated" and a.status == "confirmed" and not conflict)))
    roster = {}
    if not truncated:
        for entry in entries:
            if entry["roster"]:
                for person,role in entry["members"]:
                    member = roster.setdefault((person.id,role), {"person": person, "role": role, "entries": []})
                    member["entries"].append(entry)
    return {"entries": entries, "truncated": truncated, "year": year,
            "roster": sorted(roster.values(), key=lambda row: (row["person"].canonical_name.casefold(), row["person"].id,row["role"]))}
