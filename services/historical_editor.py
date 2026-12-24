"""Команды штатного редактора; бизнес-правила остаются в сервисе утверждений."""
from sqlalchemy import select,or_,cast,String
from sqlalchemy.orm import joinedload
from components.models import (Article,HistoricalEntity,HistoricalEvent,HistoricalRelation,ResearchSource,User,
    ArticleCitation,EventCitation,HistoricalAssertion,HistoricalAssertionGroup,ResearchSuggestion,AssertionLink)
from services.historical_access import article_manageable,article_visible,event_visible,entity_visible,relation_visible,scalar_data,HistoricalAccess,locked_rows
from services.historical_assertions import (_locked_group,create_group,create_assertion,add_evidence,review_assertion,
    link_alternatives,list_groups,ASSERTION_TYPES,STATUSES,CHARACTERS,LINK_KINDS,_authorize)
from services.research_review import article_actor,ReviewConflict,serialize_questions,register_assertion_question
from services.research_locator import locate_fragment,fragment_locations
from services.historical_entities import _find_origin_entity,_unique_entity_slug
from services.bibliographic_formatter import source_reference
from services.historical_format import labels_for_values,relation_label
from components.models.historical_relation import GENEALOGY_TYPES, GENEALOGY_SYMMETRIC_TYPES
from services.historical_relations import add_relation_evidence, relation_label as direction_label
import json


def _article(db,actor_id,article_id,lock=False):
    a=db.get(Article,article_id,with_for_update=lock,populate_existing=True)
    if a is None:raise ValueError("Статья не найдена")
    return a,article_actor(db,actor_id,a)


def _editable_entity(actor):
    return HistoricalEntity.id.is_not(None) if actor.is_admin else HistoricalEntity.primary_article_id.in_(
        select(Article.id).where(article_manageable(actor, include_deleted=False)))


def choices(db,actor_id,article_id,kind,q="",source_id=None,page=1,selected_id=None):
    """Порция справочника и отдельно авторизованное выбранное значение."""
    _,actor=_article(db,actor_id,article_id)
    q=str(q)[:100].strip()
    if not 1<=page<=100000:raise ValueError("Недопустимая страница")
    sort=None
    if kind in {"entity","editable_entity","person","church"}:
        model=HistoricalEntity;sort=model.canonical_name
        query=select(model)
        if not actor.is_admin or kind=="editable_entity":
            query=query.where(_editable_entity(actor) if kind=="editable_entity" else entity_visible(actor))
        if kind in {"person","church"}:query=query.where(model.kind==kind)
        filters=[sort]
        label=lambda r:r.canonical_name
    elif kind=="event":
        model=HistoricalEvent;sort=model.title;query=select(model)
        if not actor.is_admin:query=query.where(event_visible(actor))
        filters=[sort];label=lambda r:r.title
    elif kind=="source":
        model=ResearchSource;sort=model.title;query=select(model)
        if not actor.is_admin:query=query.where(or_(
            model.id.in_(select(ArticleCitation.source_id).where(ArticleCitation.article.has(article_visible(actor)))),
            model.id.in_(select(EventCitation.source_id).where(EventCitation.event.has(event_visible(actor))))))
        filters=[model.title,model.publication,model.issue,model.archive_code,model.url,cast(model.publication_year,String)]
        def label(r):
            ref=source_reference(r)
            return ref.text+(" · "+ref.url if ref.url and ref.url not in ref.text else "")
    elif kind=="relation":
        model=HistoricalRelation;query=select(model).options(joinedload(model.source_entity),joinedload(model.target_entity))
        if not actor.is_admin:query=query.where(relation_visible(actor))
        filters=[]
        label=relation_label
    elif kind in {"article_citation","event_citation"}:
        model=ArticleCitation if kind=="article_citation" else EventCitation
        parent=model.article if kind=="article_citation" else model.event
        parent_model=Article if kind=="article_citation" else HistoricalEvent
        query=select(model).where(model.source_id==source_id).options(joinedload(parent),joinedload(model.source))
        if not actor.is_admin:query=query.where(parent.has(article_visible(actor) if kind=="article_citation" else event_visible(actor)))
        filters=[model.pages,model.quote,model.note]
        def label(r):
            ref=source_reference(r.source)
            return f"{(r.article if kind=='article_citation' else r.event).title} · {r.pages or 'без страниц'} · {ref.text}"
    else:raise ValueError("Неизвестный справочник")
    selected=db.scalar(query.where(model.id==selected_id)) if selected_id else None
    if q:
        pattern="%"+q+"%"
        terms=[column.ilike(pattern) for column in filters]
        if kind=="relation":
            terms.extend([model.source_entity.has(HistoricalEntity.canonical_name.ilike(pattern)),
                          model.target_entity.has(HistoricalEntity.canonical_name.ilike(pattern))])
        if kind in {"article_citation","event_citation"}:
            terms.append(parent.has(parent_model.title.ilike(pattern)))
            terms.append(model.source.has(or_(*(getattr(ResearchSource,k).ilike(pattern)
                for k in ("title","publication","issue","archive_code","url")),cast(ResearchSource.publication_year,String).ilike(pattern))))
        query=query.where(or_(*terms))
    rows=list(db.scalars(query.order_by(*([sort] if sort is not None else []),model.id).offset((page-1)*30).limit(31)))
    def item(r):return {"id":r.id,"label":label(r)}
    return {"choices":[item(r) for r in rows[:30]],"next_page":page+1 if len(rows)>30 else None,
            "selected":item(selected) if selected else None}


def editor_state(db,actor_id,article_id,entity_id=None):
    article,actor=_article(db,actor_id,article_id)
    if entity_id is None:
        entity_id=db.scalar(select(HistoricalEntity.id).where(HistoricalEntity.primary_article_id==article.id).order_by(HistoricalEntity.id))
    groups=[]
    if entity_id is not None:
        visible_groups=list_groups(db,actor.id,entity_id)
        group_ids=[g.id for g in visible_groups]
        visible_ids={a.id for g in visible_groups for a in g.assertions}
        grouped_links={i:[] for i in group_ids}
        for link in db.scalars(select(AssertionLink).where(AssertionLink.group_id.in_(group_ids)).order_by(AssertionLink.id)):
            if link.left_id in visible_ids and link.right_id in visible_ids:grouped_links[link.group_id].append(link)
        for group in visible_groups:
            data={k:getattr(group,k) for k in ("id","entity_id","assertion_type","fact_key","editor_version")}
            data["links"]=[{"id":r.id,"left_id":r.left_id,"right_id":r.right_id,"kind":r.kind,"note":r.note} for r in grouped_links[group.id]]
            data["assertions"]=[]
            for row in group.assertions:
                option={k:getattr(row,k) for k in ("id","value_kind","value_text","value_entity_id","event_id","relation_id","date_qualifier","start_year","start_month","start_day",
                    "end_year","end_month","end_day","date_original","calendar_style","status","is_primary","is_public","provenance")}
                option["evidence"]=[{**{k:getattr(e,k) for k in ("id","character","locator","archive_code","quote","note","provenance")},
                    "source":source_reference(e.source).text if e.source else None, "admissible":e.admissible} for e in row.evidence]
                fields=("id","previous_status","new_status","previous_primary","new_primary","previous_public","new_public","argument",
                        "revision_reason","editor_name","created_at","evidence_snapshot","transition_context")
                option["decisions"]=[{k:getattr(d,k,None) for k in fields} for d in row.decisions]
                data["assertions"].append(option)
            groups.append(data)
    labels_for_values(db,[a for g in groups for a in g["assertions"]],actor)
    kind=db.scalar(select(HistoricalEntity.kind).where(HistoricalEntity.id==entity_id)) if entity_id is not None else None
    return {"entity_id":entity_id,"entity_kind":kind,"groups":groups,"types":sorted(ASSERTION_TYPES),"statuses":sorted(STATUSES),
            "characters":sorted(CHARACTERS),"link_kinds":sorted(LINK_KINDS)}


def _genealogy_variant(db, article, actor, data):
    """Создать только закрытый неоценённый вариант существующего А02."""
    subject_id, other_id = data.get("entity_id"), data.get("target_id")
    relation_type, direction = data.get("relation_type"), data.get("direction")
    if (type(subject_id) is not int or type(other_id) is not int or subject_id == other_id
            or relation_type not in GENEALOGY_TYPES or direction not in {"outgoing", "incoming"}):
        raise ValueError("Выберите двух разных персон и направление родственной связи")
    subject = db.get(HistoricalEntity, subject_id, populate_existing=True)
    if subject is None or subject.kind != "person":
        raise ValueError("Выберите историческую персону")
    locked_rows(db, select(User.id).where(User.id==actor.id))
    actor=_authorize(db, actor.id, subject)
    # Исходная публикация должна относиться к выбранной персоне; создание
    # не предоставляет разрешения на изменение профиля второй персоны.
    if subject.primary_article_id != article.id and (
            article.profile is None or article.profile.entity_id != subject.id):
        raise PermissionError("Выберите персону этой статьи")
    query=select(HistoricalEntity.id).where(HistoricalEntity.id==other_id, HistoricalEntity.kind=="person")
    if not actor.is_admin:
        query=query.where(entity_visible(actor))
    if db.scalar(query) is None:
        raise PermissionError("Связанная персона недоступна")
    # Адресные блокировки также сериализуют повторное добавление того же
    # отношения и варианта из другой вкладки, включая обратный порядок ID.
    locked_rows(db, select(HistoricalEntity.id).where(
        HistoricalEntity.id.in_((subject_id,other_id))).order_by(HistoricalEntity.id), exclusive=True)
    _authorize(db, actor.id, subject)
    if db.scalar(query) is None:
        raise PermissionError("Связанная персона недоступна")
    source_id,target_id=(subject_id,other_id) if direction=="outgoing" else (other_id,subject_id)
    relation,_=add_relation_evidence(db,source_entity_id=source_id,target_entity_id=target_id,
                                     relation_type=relation_type,origin_article_id=article.id)
    if relation_type in GENEALOGY_SYMMETRIC_TYPES:
        direction="outgoing"
    fact=direction_label(relation_type,direction)
    assertion_type="marriage" if relation_type=="spouse_of" else "kinship"
    group=db.scalar(select(HistoricalAssertionGroup).filter_by(
        entity_id=subject_id, assertion_type=assertion_type, fact_key=fact)
        .with_for_update().execution_options(populate_existing=True))
    if group is None:
        group=create_group(db,actor.id,subject_id,assertion_type,fact)
    existing=db.scalar(select(HistoricalAssertion.id).where(
        HistoricalAssertion.group_id==group.id, HistoricalAssertion.relation_id==relation.id,
        HistoricalAssertion.origin_article_id==article.id))
    if existing is None:
        create_assertion(db,actor.id,group.id,value_kind="relation",value_text="Родственная связь",
                         reference_id=relation.id,origin_article_id=article.id)
        group.editor_version+=1
    return group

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
        if op=="genealogy":
            g=_genealogy_variant(db,article,actor,data)
        elif op=="group":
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
            if op=="parish_variant":
                from services.parish_history import add_parish_variant
                add_parish_variant(db, actor, article, g, data["event"])
            elif op=="variant":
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
