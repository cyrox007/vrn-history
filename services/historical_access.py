"""Актуальная пакетная авторизация вложенных снимков научного аппарата."""
from types import SimpleNamespace
from sqlalchemy import select, or_
from components.models import (Article, HistoricalEntity, HistoricalEvent, HistoricalRelation,
    HistoricalRelationEvidence, HistoricalAssertion, AssertionEvidence, ArticleCitation, EventCitation)
from services.historical_entities import public_entity_has_profile, public_event_visibility


def article_visible(actor):
    return (Article.status != "deleted") & or_(Article.status == "published",Article.author_id == actor.id)


def event_visible(actor):
    return or_(HistoricalEvent.origin_article.has((Article.author_id == actor.id) & (Article.status!="deleted")),
               public_event_visibility())


def entity_visible(actor):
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


class HistoricalAccess:
    """Снимки не являются разрешениями. Проверяем актуальные связи одним пакетом по типу."""
    _article_keys={"article_id","origin_article_id"}
    _entity_keys={"entity_id","value_entity_id","target_entity_id","source_entity_id","place_entity_id"}
    _assertion_keys={"assertion_id","chosen_id","basis_assertion_id","previous_primary_id","new_primary_id"}
    _text_keys={"reason","argument","revision_reason","note","quote","evidence_text","provenance",
                "value_text","date_original","locator","archive_code","title","description","fragment","context"}
    _safe_strings={"action","status","previous","previous_status","new_status","value_kind","character",
                   "kind","citation_scope","date_qualifier","calendar_style","at","editor_name","actor_name","suggestion_type","basis_hash","fingerprint","extractor_version","target_key","transition_id","role"}
    def __init__(self,db,actor,values):
        self.admin=actor.is_admin
        self.ids={key:set() for key in ("article","entity","event","relation","source","article_citation","event_citation","assertion","evidence")}
        self.assertions={}
        self.evidence={}
        self.visible={}
        self.article_citations={}
        self.event_citations={}
        if self.admin:
            return
        self._collect(values)
        if self.ids["evidence"]:
            rows=db.execute(select(AssertionEvidence.id,AssertionEvidence.assertion_id,AssertionEvidence.source_id,
                                   AssertionEvidence.article_citation_id,AssertionEvidence.event_citation_id,AssertionEvidence.citation_scope)
                .where(AssertionEvidence.id.in_(self.ids["evidence"]))).mappings()
            self.evidence={row["id"]:dict(row) for row in rows}
            self._collect(list(self.evidence.values()))
        if self.ids["assertion"]:
            rows=db.execute(select(HistoricalAssertion.id,HistoricalAssertion.origin_article_id,
                HistoricalAssertion.value_entity_id,HistoricalAssertion.event_id,HistoricalAssertion.relation_id)
                .where(HistoricalAssertion.id.in_(self.ids["assertion"]))).mappings()
            self.assertions={row["id"]:dict(row) for row in rows}
            self._collect(list(self.assertions.values()),skip_assertions=True)
        for key,model,predicate in (("article",Article,article_visible(actor)),
                ("entity",HistoricalEntity,entity_visible(actor)),
                ("event",HistoricalEvent,event_visible(actor)),
                ("relation",HistoricalRelation,relation_visible(actor))):
            self.visible[key]=set(db.scalars(select(model.id).where(model.id.in_(self.ids[key]),predicate))) if self.ids[key] else set()
        # Разрешённость источника выводится из действующих разрешённых ссылок, а не снимка.
        if self.ids["source"] or self.ids["article_citation"]:
            rows=db.execute(select(ArticleCitation.id,ArticleCitation.source_id).where(
                or_(ArticleCitation.source_id.in_(self.ids["source"]),ArticleCitation.id.in_(self.ids["article_citation"])),
                ArticleCitation.article.has(article_visible(actor))))
            self.article_citations={key:source for key,source in rows}
        if self.ids["source"] or self.ids["event_citation"]:
            rows=db.execute(select(EventCitation.id,EventCitation.source_id).where(
                or_(EventCitation.source_id.in_(self.ids["source"]),EventCitation.id.in_(self.ids["event_citation"])),
                EventCitation.event.has(event_visible(actor))))
            self.event_citations={key:source for key,source in rows}
        self.visible["source"]=set(self.article_citations.values())|set(self.event_citations.values())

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
            current=self.evidence.get(value.get("id"),value)
            scope=current.get("citation_scope")
            if scope=="unknown" or (scope=="article" and current.get("article_citation_id") is None) or (
                    scope=="event" and current.get("event_citation_id") is None):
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
