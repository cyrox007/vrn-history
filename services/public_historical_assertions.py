"""Публичная проекция исторических утверждений. Не включает служебные снимки и ACL редактора."""
from collections import defaultdict
from dataclasses import dataclass

from sqlalchemy import or_, select
from sqlalchemy.orm import joinedload, selectinload

from components.models import (Article, ArticleCitation, ArticleProfile, AssertionEvidence,
    EventCitation, HistoricalAssertion, HistoricalAssertionGroup, HistoricalEntity,
    HistoricalEvent, HistoricalRelation)
from services.bibliographic_formatter import source_reference
from services.historical_entities import public_entity_has_profile, public_event_visibility
from services.historical_format import format_value, relation_label
from services.historical_access import evidence_binding_valid, scalar_data
from services.historical_relations import public_relation_visibility
from services.public_sources import public_research_source_ids

_TYPES={
    "name":"Имя","birth_date":"Дата рождения","birth_place":"Место рождения",
    "death_date":"Дата смерти","death_place":"Место смерти","education":"Образование",
    "church_rank":"Церковный сан","ordination":"Рукоположение","appointment":"Назначение",
    "transfer":"Перевод","retirement":"Покой","service":"Служение","award":"Награда",
    "kinship":"Родство","marriage":"Брак","origin":"Происхождение","family":"Семья",
    "construction":"Строительство","consecration":"Освящение","closure":"Закрытие",
    "destruction":"Утрата","parish":"Приход","deanery":"Благочиние","parish_history":"История прихода","jubilee":"Юбилей","church_feast":"Церковная дата","other":"Другие сведения",
}
_STATUSES={"confirmed":"Подтверждено","tentative":"Предположительно",
           "disputed":"Спорная версия","refuted":"Опровергнуто"}
_CHARACTERS={"supports":"Подтверждает","refutes":"Опровергает","indirect":"Косвенное свидетельство",
             "context":"Контекст"}
_DATE_FIELDS=("date_qualifier","start_year","start_month","start_day","end_year","end_month",
              "end_day","date_original","calendar_style")


@dataclass(frozen=True)
class PublicEvidence:
    source_id:int
    reference:str
    url:str|None
    character:str
    archive_code:str|None


@dataclass(frozen=True)
class PublicAssertion:
    value:str
    status:str
    primary:bool
    sources:tuple[PublicEvidence,...]
    entity_kind:str|None=None
    entity_slug:str|None=None
    value_kind:str|None=None


@dataclass(frozen=True)
class PublicAssertionGroup:
    label:str
    entity_name:str
    alternatives:tuple[PublicAssertion,...]


def _references(db, rows):
    """Только открытые на момент запроса связанные объекты, без запасного закрытого текста."""
    entity_ids={a.value_entity_id for a in rows if a.value_entity_id is not None}
    event_ids={a.event_id for a in rows if a.event_id is not None}
    relation_ids={a.relation_id for a in rows if a.relation_id is not None}
    entities={}
    events={}
    relations={}
    if entity_ids:
        entities={row.id:(row.canonical_name,row.kind,row.slug) for row in db.scalars(
            select(HistoricalEntity).where(HistoricalEntity.id.in_(entity_ids),
                                           public_entity_has_profile(HistoricalEntity.id)))}
    if event_ids:
        events=dict(db.execute(select(HistoricalEvent.id,HistoricalEvent.title).where(
            HistoricalEvent.id.in_(event_ids),public_event_visibility())).all())
    if relation_ids:
        relations={row.id:relation_label(row) for row in db.scalars(
            select(HistoricalRelation).where(HistoricalRelation.id.in_(relation_ids),public_relation_visibility())
            .options(joinedload(HistoricalRelation.source_entity),joinedload(HistoricalRelation.target_entity)))}
    return entities,events,relations


def _evidence(db, rows):
    """Проверить источники/точные цитаты пакетно и не раскрыть служебную аргументацию."""
    proofs=[e for a in rows for e in a.evidence]
    article_ids={e.article_citation_id for e in proofs if e.article_citation_id is not None}
    event_ids={e.event_citation_id for e in proofs if e.event_citation_id is not None}
    direct_ids={e.source_id for e in proofs if e.citation_scope=="source"}
    live_article={}
    live_event={}
    if article_ids:
        live_article={i:(source,pages) for i,source,pages in db.execute(
            select(ArticleCitation.id,ArticleCitation.source_id,ArticleCitation.pages)
            .where(ArticleCitation.id.in_(article_ids),ArticleCitation.article.has(Article.status=="published")))}
    if event_ids:
        live_event={i:(source,pages) for i,source,pages in db.execute(
            select(EventCitation.id,EventCitation.source_id,EventCitation.pages)
            .where(EventCitation.id.in_(event_ids),EventCitation.event.has(public_event_visibility() & HistoricalEvent.participants.any())))}
    live_sources=public_research_source_ids(db,direct_ids)
    article_sources={key:value[0] for key,value in live_article.items()}
    event_sources={key:value[0] for key,value in live_event.items()}
    result=defaultdict(list)
    for e in proofs:
        if not evidence_binding_valid(scalar_data(e),article_sources,event_sources,live_sources):
            continue
        pages=None
        if e.citation_scope=="article":
            pages=live_article[e.article_citation_id][1]
        elif e.citation_scope=="event":
            pages=live_event[e.event_citation_id][1]
        if e.source is None:
            continue
        ref=source_reference(e.source,pages=e.locator or pages)
        if not ref.text:
            continue
        code=e.archive_code if e.archive_code and e.archive_code!=e.source.archive_code else None
        item=PublicEvidence(e.source_id,ref.text,ref.url,_CHARACTERS[e.character],code)
        result[e.assertion_id].append((e.character,item))
    return result


def public_relation_claims(db, relation_ids, *, max_assertions=480, max_evidence=1440):
    """Научные статусы для ограниченной порции отношений.

    Использует тот же публичный порог источников, что карточка А02. Если
    порция не помещается в лимит, не выбираем произвольно первые доказательства
    или версии: вызывающий отмечает неполноту, а вся порция не публикуется.
    """
    from types import SimpleNamespace
    if not relation_ids:
        return {}, False
    # Сначала конечные точки, чтобы задействовать существующие индексы
    # group(entity_id, assertion_type) и assertion(group_id, id), вместо
    # обхода всего корпуса утверждений по неиндексированному relation_id.
    relations={r.id:(r.source_entity_id,r.target_entity_id) for r in db.execute(
        select(HistoricalRelation.id,HistoricalRelation.source_entity_id,HistoricalRelation.target_entity_id)
        .where(HistoricalRelation.id.in_(relation_ids),public_relation_visibility()))}
    if not relations:
        return {}, False
    entities={i for pair in relations.values() for i in pair}
    rows=db.execute(select(HistoricalAssertion.id,HistoricalAssertion.relation_id,
                           HistoricalAssertion.status,HistoricalAssertionGroup.entity_id)
        .select_from(HistoricalAssertionGroup)
        .join(HistoricalAssertion,HistoricalAssertion.group_id==HistoricalAssertionGroup.id)
        .where(HistoricalAssertionGroup.entity_id.in_(entities),
               HistoricalAssertion.relation_id.in_(relations),
               HistoricalAssertion.value_kind=="relation",
               HistoricalAssertionGroup.assertion_type.in_(("kinship","marriage","family")),
               HistoricalAssertion.is_public.is_(True),
               HistoricalAssertion.status.in_(tuple(_STATUSES)),
               HistoricalAssertion.origin_article.has(Article.status=="published"))
        .order_by(HistoricalAssertion.id).limit(max_assertions+1)).all()
    if len(rows)>max_assertions:
        return {}, True
    rows=[row for row in rows if row.entity_id in relations[row.relation_id]]
    if not rows:
        return {}, False
    proofs=db.scalars(select(AssertionEvidence).where(
        AssertionEvidence.assertion_id.in_([r.id for r in rows]))
        .options(joinedload(AssertionEvidence.source)).order_by(AssertionEvidence.id)
        .limit(max_evidence+1).execution_options(populate_existing=True)).all()
    if len(proofs)>max_evidence:
        return {}, True
    by_id=defaultdict(list)
    for proof in proofs:
        by_id[proof.assertion_id].append(proof)
    admissible=_evidence(db,[SimpleNamespace(id=r.id,evidence=by_id[r.id]) for r in rows])
    claims=defaultdict(list)
    for row in rows:
        values=admissible.get(row.id,[])
        required={"confirmed":"supports","refuted":"refutes"}.get(row.status)
        if values and (not required or any(c==required for c,_ in values)):
            claims[row.relation_id].append((row.status,tuple(dict.fromkeys(item for _,item in values))))
    return dict(claims), False


def _projection(db, entity_predicate, *, max_assertions=None, max_evidence=None, raise_on_limit=False):
    # Не использовать кеш статьи или ранее загруженные связи: разрешение может
    # быть отозвано без пересохранения публикации.
    query=(select(HistoricalAssertionGroup,HistoricalAssertion,HistoricalEntity.canonical_name)
        .select_from(HistoricalAssertionGroup)
        .join(HistoricalAssertion,HistoricalAssertion.group_id==HistoricalAssertionGroup.id)
        .join(HistoricalEntity,HistoricalEntity.id==HistoricalAssertionGroup.entity_id)
        .where(entity_predicate,HistoricalAssertion.is_public.is_(True),
               HistoricalAssertion.status.in_(tuple(_STATUSES)),
               HistoricalAssertion.origin_article.has(Article.status=="published"))
        .order_by(HistoricalAssertionGroup.id,HistoricalAssertion.is_primary.desc(),HistoricalAssertion.id)
        .execution_options(populate_existing=True))
    if max_assertions is None:
        rows=db.execute(query.options(selectinload(HistoricalAssertion.evidence).joinedload(AssertionEvidence.source))).all()
        proof_rows=None
    else:
        rows=db.execute(query.limit(max_assertions+1)).all()
        if len(rows)>max_assertions:
            if raise_on_limit:raise ValueError("Слишком много научных версий для полного сравнения.")
            return None
        # No unbounded selectinload of arbitrary evidence in the API projection.
        proof_rows=db.scalars(select(AssertionEvidence).where(AssertionEvidence.assertion_id.in_([a.id for _,a,_ in rows]))
            .options(joinedload(AssertionEvidence.source)).order_by(AssertionEvidence.id)
            .limit(max_evidence+1).execution_options(populate_existing=True)).all() if rows else []
        if len(proof_rows)>max_evidence:
            if raise_on_limit:raise ValueError("Слишком много свидетельств для полного сравнения.")
            return None
    if not rows:
        return ()
    assertions=[a for _,a,_ in rows]
    entities,events,relations=_references(db,assertions)
    if proof_rows is None:
        evidence=_evidence(db,assertions)
    else:
        from types import SimpleNamespace
        by_id=defaultdict(list)
        for proof in proof_rows:by_id[proof.assertion_id].append(proof)
        evidence=_evidence(db,[SimpleNamespace(id=a.id,evidence=by_id[a.id]) for a in assertions])
    groups={}
    for group,a,name in rows:
        proofs=evidence.get(a.id,[])
        if not proofs:
            continue
        # Подтверждённое и опровергнутое нельзя выдавать без открытого
        # свидетельства соответствующего характера.
        required={"confirmed":"supports","refuted":"refutes"}.get(a.status)
        if required and not any(character==required for character,_ in proofs):
            continue
        entity_kind=entity_slug=reference=None
        if a.value_kind=="entity":
            target=entities.get(a.value_entity_id)
            if target is None:
                continue
            reference,entity_kind,entity_slug=target
        elif a.value_kind=="event":
            reference=events.get(a.event_id)
            if reference is None:
                continue
        elif a.value_kind=="relation":
            reference=relations.get(a.relation_id)
            if reference is None:
                continue
        value={"value_kind":a.value_kind,"value_text":a.value_text,**{k:getattr(a,k) for k in _DATE_FIELDS}}
        sources=tuple(dict.fromkeys(item for _,item in proofs))
        item=PublicAssertion(format_value(value,reference),_STATUSES[a.status],a.is_primary,sources,
                             entity_kind,entity_slug,a.value_kind)
        if group.id not in groups:
            groups[group.id]=(_TYPES.get(group.assertion_type,"Исторические сведения"),name,[])
        groups[group.id][2].append(item)
    return tuple(PublicAssertionGroup(label,name,tuple(items)) for label,name,items in groups.values())


def get_public_article_assertions(db,article_id):
    """Также поддерживает старую статью без паспорта, если редактор привязал сущность."""
    published=select(Article.id).where(Article.id==article_id,Article.status=="published")
    profiles=select(ArticleProfile.entity_id).where(ArticleProfile.article_id.in_(published))
    return _projection(db,or_(HistoricalEntity.primary_article_id.in_(published),
                             HistoricalEntity.id.in_(profiles)))


def get_public_entity_assertions(db,entity_id,*,exclude_parish=False):
    """Публичный порог карточки сущности не расширяется.

    Только карточка храма использует специализированную ограниченную проекцию
    приходских групп; обычные научные проекции других страниц остаются прежними.
    """
    scope=(HistoricalEntity.id==entity_id)&public_entity_has_profile(HistoricalEntity.id)
    if exclude_parish:
        scope=scope & (HistoricalAssertionGroup.assertion_type!="parish_history")
    return _projection(db,scope)


def get_public_entity_article_assertions(db, entity_id):
    """Материал одной сущности для статей с открытым паспортом/первичной статьёй."""
    primary_published = HistoricalEntity.primary_article_id.in_(
        select(Article.id).where(Article.status == "published")
    )
    return _projection(db, (HistoricalEntity.id == entity_id) &
                       or_(primary_published, public_entity_has_profile(HistoricalEntity.id)))


def get_bounded_public_entity_assertions(db,entity_id,*,exclude_parish=False,max_assertions=300,max_evidence=4500):
    """Same scientific projection with explicit fail-closed output cap for consumers."""
    scope=(HistoricalEntity.id==entity_id)&public_entity_has_profile(HistoricalEntity.id)
    if exclude_parish:scope=scope & (HistoricalAssertionGroup.assertion_type!="parish_history")
    rows=_projection(db,scope,max_assertions=max_assertions,max_evidence=max_evidence)
    return ((),True) if rows is None else (rows,False)


def compare_public_entity_assertions(db, entity_id, *, exclude_parish=False):
    """Reuse the live scientific projection; all versions or an explicit limit."""
    scope=(HistoricalEntity.id==entity_id)&public_entity_has_profile(HistoricalEntity.id)
    if exclude_parish:
        scope=scope & (HistoricalAssertionGroup.assertion_type!="parish_history")
    return _projection(db,scope,max_assertions=100,max_evidence=300,raise_on_limit=True)
