"""Актуальная пакетная авторизация вложенных снимков научного аппарата."""
from types import SimpleNamespace
from sqlalchemy import select, or_, func, false, true
from sqlalchemy.exc import OperationalError
from components.models import (Article, HistoricalEntity, HistoricalEvent, HistoricalRelation,
    HistoricalRelationEvidence, HistoricalAssertion, AssertionEvidence, ArticleCitation, EventCitation,
    HistoricalEventParticipant, ArticleProfile, ResearchSource, User)
from services.historical_entities import public_entity_has_profile, public_event_visibility


def article_manageable(actor, *, include_deleted=True):
    """Панель: администратор управляет всеми статьями, редактор только своими.

    Удалённая собственная статья доступна истории и восстановлению, но не
    научной очереди. Публичность статьи не даёт прав на её редактирование.
    """
    if actor is None or not actor.can_access_admin:
        return false()
    scope = true() if actor.is_admin else Article.author_id == actor.id
    return scope if include_deleted else scope & (Article.status != "deleted")


def article_visible(actor):
    """Ссылка для научного аппарата: опубликованные и собственные материалы."""
    if actor is None or not actor.can_access_admin:
        return false()
    scope = true() if actor.is_admin else or_(Article.status == "published", Article.author_id == actor.id)
    return (Article.status != "deleted") & scope


def managed_article(db, actor, article_id, *, include_deleted=True):
    return db.scalar(select(Article).where(
        Article.id == article_id, article_manageable(actor, include_deleted=include_deleted)
    ).execution_options(populate_existing=True))


def event_visible(actor):
    if actor is None or not actor.can_access_admin:
        return false()
    return or_(HistoricalEvent.origin_article.has((Article.author_id == actor.id) & (Article.status!="deleted")),
               public_event_visibility())


def entity_visible(actor):
    if actor is None or not actor.can_access_admin:
        return false()
    return or_(HistoricalEntity.primary_article_id.in_(select(Article.id).where(
        Article.author_id==actor.id,Article.status!="deleted")),public_entity_has_profile(HistoricalEntity.id))


def relation_visible(actor):
    entities=select(HistoricalEntity.id).where(entity_visible(actor))
    return (HistoricalRelation.source_entity_id.in_(entities) & HistoricalRelation.target_entity_id.in_(entities)
        & HistoricalRelation.evidence.any(HistoricalRelationEvidence.origin_article.has(article_visible(actor))))


def scalar_data(row):
    return {col.key:getattr(row,col.key) for col in row.__table__.columns}


def projection(row):
    return SimpleNamespace(**scalar_data(row)) if row is not None else None


def evidence_binding_valid(value, article_sources, event_sources, direct_sources):
    """Доступность источника не заменяет утраченную точную привязку."""
    source = value.get("source_id")
    article = value.get("article_citation_id")
    event = value.get("event_citation_id")
    scope = value.get("citation_scope")
    if source is None:
        return False
    if scope == "article":
        return article is not None and event is None and article_sources.get(article) == source
    if scope == "event":
        return event is not None and article is None and event_sources.get(event) == source
    return scope == "source" and article is None and event is None and source in direct_sources


def locked_rows(db, query, *, exclusive=False):
    """Не ждать чужую запись в обратном порядке блокировок статьи и группы."""
    try:
        return db.execute(query.with_for_update(read=not exclusive, nowait=True)).all()
    except OperationalError as exc:
        # SAVEPOINT вызывающей команды откатывает уже взятые блокировки.
        if (getattr(exc.orig, "pgcode", None) or getattr(exc.orig, "sqlstate", None)) == "55P03":
            from services.research_review import ReviewConflict
            raise ReviewConflict("Доказательство изменяется; обновите редактор") from exc
        raise


def lock_evidence_context(db, actor, values):
    """Удерживаем только строки, от которых зависит допуск выбранных доказательств.

    Точная цитата, её статья/событие, а для публичного события также
    участники, сущности и паспорта. FK-блокировки событий и сущностей
    исключают новые ссылки в проверяемом контексте до конца решения.
    Для прямого источника достаточно одной доступной ссылки каждого типа.
    """
    if not values:
        return None
    locked_rows(db, select(User.id).where(User.id == actor.id))
    db.refresh(actor)
    article_ids = {v["article_citation_id"] for v in values if v.get("article_citation_id") is not None}
    event_ids = {v["event_citation_id"] for v in values if v.get("event_citation_id") is not None}
    direct = {v["source_id"] for v in values if v.get("citation_scope") == "source"}
    if direct and not actor.is_admin:
        article_ids.update(db.scalars(select(func.min(ArticleCitation.id)).where(
            ArticleCitation.source_id.in_(direct), ArticleCitation.article.has(article_visible(actor)))
            .group_by(ArticleCitation.source_id)))
        event_ids.update(db.scalars(select(func.min(EventCitation.id)).where(
            EventCitation.source_id.in_(direct), EventCitation.event.has(event_visible(actor)))
            .group_by(EventCitation.source_id)))

    articles = {r.article_id for r in locked_rows(db, select(ArticleCitation.article_id)
        .where(ArticleCitation.id.in_(article_ids)).order_by(ArticleCitation.id))} if article_ids else set()
    events = {r.event_id for r in locked_rows(db, select(EventCitation.event_id)
        .where(EventCitation.id.in_(event_ids)).order_by(EventCitation.id))} if event_ids else set()
    if events:
        event_rows = locked_rows(db, select(HistoricalEvent.id, HistoricalEvent.origin_article_id,
            HistoricalEvent.place_entity_id).where(HistoricalEvent.id.in_(events)).order_by(HistoricalEvent.id),
            exclusive=True)
        articles.update(r.origin_article_id for r in event_rows if r.origin_article_id is not None)
        if not actor.is_admin:
            entities = {r.place_entity_id for r in event_rows if r.place_entity_id is not None}
            entities.update(r.entity_id for r in locked_rows(db, select(HistoricalEventParticipant.entity_id)
                .where(HistoricalEventParticipant.event_id.in_(events)).order_by(HistoricalEventParticipant.id)))
            if entities:
                locked_rows(db, select(HistoricalEntity.id).where(HistoricalEntity.id.in_(entities))
                            .order_by(HistoricalEntity.id), exclusive=True)
                articles.update(r.article_id for r in locked_rows(db, select(ArticleProfile.article_id)
                    .where(ArticleProfile.entity_id.in_(entities)).order_by(ArticleProfile.article_id)))
    if articles:
        locked_rows(db, select(Article.id).where(Article.id.in_(articles)).order_by(Article.id))
    return article_ids, event_ids


class HistoricalAccess:
    """Снимки не являются разрешениями. Проверяем актуальные связи одним пакетом по типу."""
    _article_keys={"article_id","origin_article_id"}
    _entity_keys={"entity_id","value_entity_id","target_entity_id","source_entity_id","place_entity_id"}
    _assertion_keys={"assertion_id","chosen_id","basis_assertion_id","previous_primary_id","new_primary_id"}
    _text_keys={"reason","argument","revision_reason","note","quote","evidence_text","provenance",
                "value_text","date_original","locator","archive_code","title","description","fragment","context"}
    _safe_strings={"action","status","previous","previous_status","new_status","value_kind","character",
                   "kind","citation_scope","date_qualifier","calendar_style","at","editor_name","actor_name","suggestion_type","basis_hash","fingerprint","extractor_version","target_key","transition_id","role"}
    def __init__(self,db,actor,values, *, inspect_evidence=False, locked_citations=None):
        self.admin=actor.is_admin
        self.ids={key:set() for key in ("article","entity","event","relation","source","article_citation","event_citation","assertion","evidence")}
        self.assertions={}
        self.evidence={}
        self.visible={}
        self.article_citations={}
        self.event_citations={}
        if self.admin and not inspect_evidence:
            return
        self._collect(values)
        if self.ids["evidence"]:
            rows=db.execute(select(AssertionEvidence.id,AssertionEvidence.assertion_id,AssertionEvidence.source_id,
                                   AssertionEvidence.article_citation_id,AssertionEvidence.event_citation_id,AssertionEvidence.citation_scope)
                .where(AssertionEvidence.id.in_(self.ids["evidence"]))).mappings()
            self.evidence={row["id"]:dict(row) for row in rows}
            self._collect(list(self.evidence.values()))
        if self.ids["assertion"] and not self.admin:
            rows=db.execute(select(HistoricalAssertion.id,HistoricalAssertion.origin_article_id,
                HistoricalAssertion.value_entity_id,HistoricalAssertion.event_id,HistoricalAssertion.relation_id)
                .where(HistoricalAssertion.id.in_(self.ids["assertion"]))).mappings()
            self.assertions={row["id"]:dict(row) for row in rows}
            self._collect(list(self.assertions.values()),skip_assertions=True)
        if not self.admin:
            for key,model,predicate in (("article",Article,article_visible(actor)),
                    ("entity",HistoricalEntity,entity_visible(actor)),
                    ("event",HistoricalEvent,event_visible(actor)),
                    ("relation",HistoricalRelation,relation_visible(actor))):
                self.visible[key]=set(db.scalars(select(model.id).where(model.id.in_(self.ids[key]),predicate))) if self.ids[key] else set()
        # Проверяем действующие, а при записи только заблокированные ссылки.
        for index,kind,model,parent,predicate in (
            (0,"article_citation",ArticleCitation,ArticleCitation.article,
                Article.status!="deleted" if self.admin else article_visible(actor)),
            (1,"event_citation",EventCitation,EventCitation.event,
                or_(HistoricalEvent.origin_article_id.is_(None),
                    HistoricalEvent.origin_article.has(Article.status!="deleted")) if self.admin else event_visible(actor))):
            if locked_citations is not None:
                ids=locked_citations[index]
                criterion=model.id.in_(ids)
                needed=bool(ids)
            else:
                ids=self.ids[kind]
                criterion=model.id.in_(ids) if self.admin else or_(model.source_id.in_(self.ids["source"]),model.id.in_(ids))
                needed=bool(ids or (self.ids["source"] and not self.admin))
            if needed:
                rows=db.execute(select(model.id,model.source_id).where(criterion,parent.has(predicate)))
                mapping={key:source for key,source in rows}
                if kind=="article_citation":self.article_citations=mapping
                else:self.event_citations=mapping
        self.visible["source"]=set(self.article_citations.values())|set(self.event_citations.values())
        if self.admin and self.ids["source"]:
            self.visible["source"]=set(db.scalars(select(ResearchSource.id).where(
                ResearchSource.id.in_(self.ids["source"]))))

    def evidence_admissible(self,value):
        current=self.evidence.get(value.get("id"),value) if value.get("id") is not None else value
        return evidence_binding_valid(current,self.article_citations,self.event_citations,self.visible.get("source",set()))

    def _collect(self,value,skip_assertions=False):
        if isinstance(value,list):
            for item in value:self._collect(item,skip_assertions)
        elif isinstance(value,dict):
            if "value_kind" in value and isinstance(value.get("id"),int) and not skip_assertions:
                self.ids["assertion"].add(value["id"])
            if {"source_id","character","article_citation_id","event_citation_id"}.issubset(value) and isinstance(value.get("id"),int):
                self.ids["evidence"].add(value["id"])
            for key,child in value.items():
                target=("article" if key in self._article_keys else "entity" if key in self._entity_keys
                    else "assertion" if key in self._assertion_keys else "event" if key=="event_id"
                    else "relation" if key=="relation_id" else "source" if key=="source_id"
                    else "article_citation" if key in {"article_citation_id","citation_id"}
                    else "event_citation" if key=="event_citation_id" else None)
                if target and isinstance(child,int) and not (target=="assertion" and skip_assertions):
                    self.ids[target].add(child)
                if key=="candidate_source_ids" and isinstance(child,list):
                    self.ids["source"].update(i for i in child if isinstance(i,int))
                if key in {"evidence_ids","basis_evidence_ids"} and isinstance(child,list):
                    self.ids["evidence"].update(i for i in child if isinstance(i,int))
                if key=="added_evidence_id" and isinstance(child,int):
                    self.ids["evidence"].add(child)
                self._collect(child,skip_assertions)

    def allows(self,kind,key):
        if self.admin or key is None:
            return True
        if kind=="assertion":
            return key in self.assertions and self.direct(self.assertions[key],check_assertion=False)
        if kind=="evidence":
            return key in self.evidence and self.direct(self.evidence[key])
        return key in self.visible.get(kind,set())

    def direct(self,value,check_assertion=True):
        if self.admin:return True
        if "citation_scope" in value or {"source_id","character","article_citation_id","event_citation_id"}.issubset(value):
            if not self.evidence_admissible(value):
                return False
        for keys,kind in ((self._article_keys,"article"),(self._entity_keys,"entity"),
                          ({"event_id"},"event"),({"relation_id"},"relation"),({"source_id"},"source")):
            if any(not self.allows(kind,value.get(key)) for key in keys):return False
        for keys,mapping in (({"article_citation_id","citation_id"},self.article_citations),
                             ({"event_citation_id"},self.event_citations)):
            for key in keys:
                citation=value.get(key)
                if citation is not None and (citation not in mapping or (
                    value.get("source_id") is not None and mapping[citation]!=value["source_id"])):
                    return False
        if check_assertion:
            if any(not self.allows("assertion",value.get(key)) for key in self._assertion_keys):return False
            if not self.allows("evidence",value.get("added_evidence_id")):return False
            if "value_kind" in value and not self.allows("assertion",value.get("id")):return False
        return True

    def sanitize(self,value):
        if self.admin:return value,False
        if isinstance(value,list):
            output=[]; denied=False
            for item in value:
                projected,hidden=self.sanitize(item)
                output.append(projected);denied |= hidden
            return output,denied
        if not isinstance(value,dict):return value,False
        if not self.direct(value):
            return {"restricted":True},True
        output={};denied=False
        for key,item in value.items():
            if key=="candidate_source_ids" and isinstance(item,list):
                output[key]=[i for i in item if self.allows("source",i)]
                denied |= len(output[key])!=len(item)
            elif key in {"evidence_ids","basis_evidence_ids"} and isinstance(item,list):
                output[key]=[i for i in item if self.allows("evidence",i)]
                denied |= len(output[key])!=len(item)
            else:
                output[key],hidden=self.sanitize(item);denied |= hidden
        if denied:
            for key,item in list(output.items()):
                if key in self._text_keys or (isinstance(item,str) and key not in self._safe_strings):
                    output[key]=None
        return output,denied
