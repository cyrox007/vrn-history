"""Команды штатного редактора; бизнес-правила остаются в сервисе утверждений."""
from sqlalchemy import select,or_
from sqlalchemy.orm import joinedload
from components.models import (Article,HistoricalEntity,HistoricalEvent,HistoricalRelation,ResearchSource,
    ArticleCitation,EventCitation,HistoricalAssertion,HistoricalAssertionGroup,ResearchSuggestion)
from services.historical_access import article_visible,event_visible,entity_visible,relation_visible,scalar_data,HistoricalAccess
from services.historical_assertions import (_locked_group,create_group,create_assertion,add_evidence,review_assertion,
    link_alternatives,list_groups,list_links,ASSERTION_TYPES,STATUSES,CHARACTERS,LINK_KINDS)
from services.research_review import article_actor,ReviewConflict,serialize_questions,register_assertion_question
from services.research_locator import locate_fragment,fragment_locations
from services.historical_entities import _find_origin_entity,_unique_entity_slug
from services.bibliographic_formatter import source_reference
import json


def _article(db,actor_id,article_id,lock=False):
    a=db.get(Article,article_id,with_for_update=lock,populate_existing=True)
    if a is None:raise ValueError("Статья не найдена")
    return a,article_actor(db,actor_id,a)


def _editable_entity(actor):
    return HistoricalEntity.id.is_not(None) if actor.is_admin else HistoricalEntity.primary_article_id.in_(
        select(Article.id).where(Article.author_id==actor.id,Article.status!="deleted"))


def choices(db,actor_id,article_id,kind,q="",source_id=None):
    _,actor=_article(db,actor_id,article_id)
    q=str(q)[:100].strip()
    if kind in {"entity","editable_entity"}:
        model=HistoricalEntity;label=model.canonical_name
        pred=_editable_entity(actor) if kind=="editable_entity" else entity_visible(actor)
    elif kind=="event":
        model=HistoricalEvent;label=model.title;pred=event_visible(actor)
    elif kind=="source":
        model=ResearchSource;label=model.title
        pred=or_(model.id.in_(select(ArticleCitation.source_id).where(ArticleCitation.article.has(article_visible(actor)))),
                 model.id.in_(select(EventCitation.source_id).where(EventCitation.event.has(event_visible(actor)))))
        query=select(model)
        if not actor.is_admin:query=query.where(pred)
        if q:query=query.where(or_(*(getattr(model,k).ilike("%"+q+"%") for k in ("title","publication","issue","archive_code","url"))))
        result=[]
        for source in db.scalars(query.order_by(model.title,model.id).limit(30)):
            ref=source_reference(source)
            label=ref.text+(" · "+ref.url if ref.url and ref.url not in ref.text else "")
            result.append({"id":source.id,"label":label})
        return result
    elif kind=="relation":
        model=HistoricalRelation
        query=select(model).options(joinedload(model.source_entity),joinedload(model.target_entity))
        if not actor.is_admin:query=query.where(relation_visible(actor))
        if q:query=query.where(or_(model.source_entity.has(HistoricalEntity.canonical_name.ilike("%"+q+"%")),
                                  model.target_entity.has(HistoricalEntity.canonical_name.ilike("%"+q+"%"))))
        return [{"id":r.id,"label":f"{r.source_entity.canonical_name} — {r.relation_type} — {r.target_entity.canonical_name}"}
            for r in db.scalars(query.order_by(model.id).limit(30))]
    elif kind in {"article_citation","event_citation"}:
        model=ArticleCitation if kind=="article_citation" else EventCitation
        query=select(model).where(model.source_id==source_id)
        if not actor.is_admin:query=query.where(model.article.has(article_visible(actor)) if kind=="article_citation" else model.event.has(event_visible(actor)))
        return [{"id":r.id,"label":f"{r.article.title if kind=='article_citation' else r.event.title} · {r.pages or 'без страниц'}"}
                for r in db.scalars(query.options(joinedload(model.article if kind=="article_citation" else model.event)).order_by(model.id).limit(30))]
    else:raise ValueError("Неизвестный справочник")
    query=select(model.id,label)
    if not actor.is_admin or kind=="editable_entity":query=query.where(pred)
    if q:query=query.where(label.ilike("%"+q+"%"))
    return [{"id":i,"label":name} for i,name in db.execute(query.order_by(label,model.id).limit(30))]


def editor_state(db,actor_id,article_id,entity_id=None):
    article,actor=_article(db,actor_id,article_id)
    if entity_id is None:
        entity_id=db.scalar(select(HistoricalEntity.id).where(HistoricalEntity.primary_article_id==article.id).order_by(HistoricalEntity.id))
    groups=[]
    if entity_id is not None:
        for group in list_groups(db,actor.id,entity_id):
            data={k:getattr(group,k) for k in ("id","entity_id","assertion_type","fact_key","editor_version")}
            data["links"]=[{"id":r.id,"left_id":r.left_id,"right_id":r.right_id,"kind":r.kind,"note":r.note} for r in list_links(db,actor.id,group.id)]
            data["assertions"]=[]
            for row in group.assertions:
                option={k:getattr(row,k) for k in ("id","value_kind","value_text","date_qualifier","start_year","start_month","start_day",
                    "end_year","end_month","end_day","date_original","calendar_style","status","is_primary","is_public","provenance")}
                option["evidence"]=[{**{k:getattr(e,k) for k in ("id","character","locator","archive_code","quote","note","provenance")},
                    "source":e.source.title if e.source else None} for e in row.evidence]
                fields=("id","previous_status","new_status","previous_primary","new_primary","previous_public","new_public","argument",
                        "revision_reason","editor_name","created_at","evidence_snapshot","transition_context")
                option["decisions"]=[{k:getattr(d,k,None) for k in fields} for d in row.decisions]
                data["assertions"].append(option)
            groups.append(data)
    return {"entity_id":entity_id,"groups":groups,"types":sorted(ASSERTION_TYPES),"statuses":sorted(STATUSES),
            "characters":sorted(CHARACTERS),"link_kinds":sorted(LINK_KINDS)}


def command(db,actor_id,article_id,data):
    with db.begin_nested():
        article,actor=_article(db,actor_id,article_id,True)
        op=data.get("operation")
        if op=="entity":
            kind=data.get("kind");name=str(data.get("name") or "").strip()
            if kind not in {"person","church","place"} or not name or len(name)>255:raise ValueError("Укажите вид и имя сущности")
            entity=_find_origin_entity(db,article.id,kind)
            if entity is None:
                entity=HistoricalEntity(kind=kind,canonical_name=name,slug=_unique_entity_slug(db,article.slug,kind),primary_article_id=article.id)
                db.add(entity);db.flush()
            return editor_state(db,actor.id,article.id,entity.id)
        if op=="group":
            g=create_group(db,actor.id,data["entity_id"],data["assertion_type"],data["fact_key"])
        else:
            g,_=_locked_group(db,actor.id,data["group_id"])
            version=data.get("expected_version")
            if type(version) is not int or version!=g.editor_version:raise ReviewConflict("Группа изменена другим редактором")
            before=g.editor_version
            visible={a.id for item in list_groups(db,actor.id,g.entity_id) if item.id==g.id for a in item.assertions}
            def assertion(key):
                i=data[key]
                if i not in visible:raise PermissionError("Нет доступа к варианту")
                return i
            if op=="variant":
                value=dict(data["value"]);value["origin_article_id"]=article.id
                create_assertion(db,actor.id,g.id,**value)
            elif op=="evidence":add_evidence(db,actor.id,assertion("assertion_id"),**data["evidence"])
            elif op=="review":
                review_assertion(db,actor.id,assertion("assertion_id"),status=data.get("status"),primary=data.get("primary"),
                    public=data.get("public"),argument=data["reason"],evidence_ids=data.get("evidence_ids",[]))
            elif op=="link":link_alternatives(db,actor.id,assertion("left_id"),assertion("right_id"),data["kind"],note=data.get("note"))
            else:raise ValueError("Неизвестная команда")
            if g.editor_version==before:g.editor_version+=1
        db.flush()
        return editor_state(db,actor.id,article.id,g.entity_id)


def locate_question(db,actor_id,article_id,question_id,html):
    article,actor=_article(db,actor_id,article_id)
    row=db.get(ResearchSuggestion,question_id,populate_existing=True)
    if row is None or row.article_id!=article.id:raise PermissionError("Нет доступа к вопросу")
    view=serialize_questions(db,actor.id,[row])[0]
    fragment=view.get("evidence_text")
    if not fragment:raise PermissionError("Фрагмент недоступен")
    location=locate_fragment(html,fragment,locator=view.get("payload",{}).get("locator"))
    if location is None:raise ReviewConflict("Место изменилось или неоднозначно; проверьте текст вручную")
    return {"location":location,"fragment":fragment}


def refresh_question(db,actor_id,article_id,question_id):
    article,actor=_article(db,actor_id,article_id,True)
    row=db.get(ResearchSuggestion,question_id,populate_existing=True)
    if row is None or row.article_id!=article.id or row.suggestion_type!="assertion":raise PermissionError("Нет доступа к вопросу")
    payload=json.loads(row.payload_json)
    location=locate_fragment(article.content,row.evidence_text,locator=payload.get("locator"))
    if location is None:raise ReviewConflict("Контекст изменился")
    locations=fragment_locations(article.content,row.evidence_text)
    occurrence=next(i for i,item in enumerate(locations) if item["key"]==location["key"])
    result=register_assertion_question(db,actor.id,article_id=article.id,group_id=row.assertion_group_id,
                                     fragment=row.evidence_text,reason=payload.get("reason") or "Проверка",occurrence=occurrence)
    return serialize_questions(db,actor.id,[result])[0]
