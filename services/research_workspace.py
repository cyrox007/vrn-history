"""Owner-scoped records and evidence-bearing correction submission.

All access is live; private records never enter content cache or search indexes.
"""
import hashlib
import json
from sqlalchemy import select, func
from components.models import (User, Article, HistoricalEntity, ResearchSource, ResearchSuggestion,
    ResearchCollection, ResearchWorkspaceItem)
from services.historical_entities import public_entity_has_profile, public_endpoint_for_kind
from services.public_sources import public_catalog_source_query
from services.research_extraction import content_hash
from services.research_review import ReviewConflict
from services.bibliographic_formatter import source_reference
from services.structured_search import EVENT_TYPE_LABELS
from services.public_search import ENTITY_KIND_LABELS, validate_query
from utils.seo import article_public_path
from flask import url_for

KINDS = {'favorite':'Избранное','note':'Заметка','query':'Сохранённый запрос',
         'bibliography':'Библиография','subscription':'Подписка'}
MAX_ITEMS = 500
MAX_COLLECTIONS = 50
MAX_CORRECTIONS = 100


def clean_text(value, limit, required=False):
    if not isinstance(value, str):
        raise ValueError('Некорректное текстовое поле')
    value = value.strip()
    if len(value)>limit or (required and not value) or '\x00' in value:
        raise ValueError(f'Проверьте длину текста (до {limit} знаков)')
    return value


def integer(value, *, optional=False):
    if optional and value in (None, ''):
        return None
    if type(value) is int or (isinstance(value,str) and value.isascii() and value.isdecimal() and len(value)<=10):
        number=int(value)
        if 1<=number<=2147483647:
            return number
    raise ValueError('Некорректный идентификатор')


def _actor(db, actor_id, lock=False):
    stmt=select(User).where(User.id==actor_id).execution_options(populate_existing=True)
    actor=db.scalar(stmt.with_for_update() if lock else stmt)
    if actor is None or not actor.has_access:
        raise PermissionError('Войдите в личный кабинет')
    return actor


def _owned(db, model, actor_id, row_id, lock=False):
    stmt=select(model).where(model.owner_id==actor_id,model.id==integer(row_id)).execution_options(populate_existing=True)
    row=db.scalar(stmt.with_for_update() if lock else stmt)
    if row is None:
        raise LookupError('Запись не найдена')
    return row


def public_target(db, kind, target_id):
    """Never return stored public titles/links once visibility changes."""
    if kind=='article':
        row=db.scalar(select(Article).where(Article.id==target_id,Article.status=='published').execution_options(populate_existing=True))
        return {'title':row.title,'url':article_public_path(row)} if row else None
    if kind=='entity':
        row=db.scalar(select(HistoricalEntity).where(HistoricalEntity.id==target_id,
            public_entity_has_profile(HistoricalEntity.id)).execution_options(populate_existing=True))
        endpoint=public_endpoint_for_kind(row.kind) if row else None
        return {'title':row.canonical_name,'url':url_for(endpoint,entity_slug=row.slug)} if endpoint else None
    if kind=='source':
        row=db.scalar(select(ResearchSource).where(ResearchSource.id==target_id,
            ResearchSource.id.in_(public_catalog_source_query({target_id}))).execution_options(populate_existing=True))
        return {'title':source_reference(row).text,'url':url_for('public.source_detail',source_id=row.id)} if row else None
    return None


def search_filters(db, data, kind):
    if kind not in {'query','subscription'}:
        return None
    query,_=validate_query(data.get('q',''),required=kind=='subscription')
    entity_kind=clean_text(data.get('entity_kind',''),16)
    if entity_kind and entity_kind not in ENTITY_KIND_LABELS:
        raise ValueError('Неизвестный тип объекта')
    if kind=='subscription':
        if entity_kind not in ENTITY_KIND_LABELS:
            raise ValueError('Выберите фамилии, храмы или места')
        return {'q':query,'kind':entity_kind}
    event=clean_text(data.get('event_type',''),32)
    if event and event not in EVENT_TYPE_LABELS:
        raise ValueError('Неизвестный вид события')
    start,end=(integer(data.get(key),optional=True) for key in ('year_from','year_to'))
    if (start and start>2100) or (end and end>2100) or (start and end and start>end):
        raise ValueError('Проверьте годы поиска')
    place=integer(data.get('place'),optional=True)
    if place and not db.scalar(select(HistoricalEntity.id).where(HistoricalEntity.id==place,
            HistoricalEntity.kind.in_(('place','church')),public_entity_has_profile(HistoricalEntity.id))):
        raise ValueError('Место недоступно')
    values={'q':query,'kind':entity_kind,'event_type':event,'place':place,'year_from':start,'year_to':end}
    if not any(values.values()):raise ValueError('Укажите параметры поиска')
    return {k:v for k,v in values.items() if v}


def saved_query_error(item):
    """Do not truncate, delete, or execute historical invalid query records."""
    if item.kind not in {'query','subscription'}:
        return None
    if not isinstance(item.filters,dict):
        return 'Некорректные параметры поиска.'
    try:
        validate_query(item.filters.get('q',''),required=item.kind=='subscription')
    except ValueError as exc:
        return str(exc)
    return None


def _version(row, value):
    if integer(value)!=row.version:
        raise ReviewConflict('Запись уже изменена; обновите страницу')


def collection_command(db, actor_id, data):
    _actor(db,actor_id,True)
    action=data.get('action')
    if action=='create_collection':
        if db.scalar(select(func.count()).select_from(ResearchCollection).where(ResearchCollection.owner_id==actor_id))>=MAX_COLLECTIONS:
            raise ValueError('Достигнут предел коллекций')
        row=ResearchCollection(owner_id=actor_id,name=clean_text(data.get('name',''),120,True))
        db.add(row)
    else:
        row=_owned(db,ResearchCollection,actor_id,data.get('id'),True)
        _version(row,data.get('version'))
        if action=='rename_collection':
            row.name=clean_text(data.get('name',''),120,True);row.version+=1
        elif action=='delete_collection':
            # Never erase notes by deleting grouping. Move records to uncategorized.
            for item in db.scalars(select(ResearchWorkspaceItem).where(ResearchWorkspaceItem.owner_id==actor_id,
                    ResearchWorkspaceItem.collection_id==row.id).with_for_update()):
                item.collection_id=None;item.version+=1
            db.flush();db.delete(row)
        else:raise ValueError('Неизвестная команда')
    db.flush()


def item_command(db,actor_id,data):
    _actor(db,actor_id,True)
    action=data.get('action')
    if action=='delete_item':
        row=_owned(db,ResearchWorkspaceItem,actor_id,data.get('id'),True)
        _version(row,data.get('version'));db.delete(row);db.flush();return
    if action not in {'create_item','update_item'}:raise ValueError('Неизвестная команда')
    if action=='create_item':
        if db.scalar(select(func.count()).select_from(ResearchWorkspaceItem).where(ResearchWorkspaceItem.owner_id==actor_id))>=MAX_ITEMS:
            raise ValueError('Достигнут предел личных записей')
        kind=data.get('kind')
        if kind not in KINDS:raise ValueError('Неизвестный вид записи')
        target_kind=data.get('target_kind') or None
        target_id=integer(data.get('target_id'),optional=True)
        if bool(target_kind)!=bool(target_id):raise ValueError('Укажите объект')
        if target_kind and not public_target(db,target_kind,target_id):raise LookupError('Объект недоступен')
        if kind=='favorite' and not target_id:raise ValueError('Выберите объект')
        if kind=='bibliography' and target_kind!='source':raise ValueError('Выберите источник')
        if kind in {'query','subscription'} and target_id:raise ValueError('Для поиска укажите параметры, а не объект')
        row=ResearchWorkspaceItem(owner_id=actor_id,kind=kind,target_kind=target_kind,target_id=target_id)
    else:
        row=_owned(db,ResearchWorkspaceItem,actor_id,data.get('id'),True)
        _version(row,data.get('version'));row.version+=1
    collection=integer(data.get('collection_id'),optional=True)
    if collection:_owned(db,ResearchCollection,actor_id,collection,True)
    row.collection_id=collection
    row.title=clean_text(data.get('title',''),160,True)
    row.text=clean_text(data.get('text',''),4000,required=row.kind=='note')
    row.filters=search_filters(db,data,row.kind)
    if action=='create_item':db.add(row)
    db.flush()


def private_state(db,actor_id):
    _actor(db,actor_id)
    collections=db.scalars(select(ResearchCollection).where(ResearchCollection.owner_id==actor_id).order_by(ResearchCollection.name)).all()
    items=db.scalars(select(ResearchWorkspaceItem).where(ResearchWorkspaceItem.owner_id==actor_id).order_by(ResearchWorkspaceItem.id.desc()).limit(MAX_ITEMS)).all()
    # Bounded batch projection; do not make SQL queries per saved object.
    from sqlalchemy.orm import joinedload
    targets={}
    ids={kind:{r.target_id for r in items if r.target_kind==kind} for kind in ('article','entity','source')}
    if ids['article']:
        for row in db.scalars(select(Article).where(Article.id.in_(ids['article']),Article.status=='published').options(joinedload(Article.category))):
            targets[('article',row.id)]={'title':row.title,'url':article_public_path(row)}
    if ids['entity']:
        for row in db.scalars(select(HistoricalEntity).where(HistoricalEntity.id.in_(ids['entity']),public_entity_has_profile(HistoricalEntity.id))):
            endpoint=public_endpoint_for_kind(row.kind)
            if endpoint:targets[('entity',row.id)]={'title':row.canonical_name,'url':url_for(endpoint,entity_slug=row.slug)}
    if ids['source']:
        for row in db.scalars(select(ResearchSource).where(ResearchSource.id.in_(ids['source']),ResearchSource.id.in_(public_catalog_source_query(ids['source'])))):
            targets[('source',row.id)]={'title':source_reference(row).text,'url':url_for('public.source_detail',source_id=row.id)}
    corrections=db.scalars(select(ResearchSuggestion).where(ResearchSuggestion.submitted_by==actor_id,
        ResearchSuggestion.suggestion_type=='correction').order_by(ResearchSuggestion.id.desc()).limit(MAX_CORRECTIONS)).all()
    return collections,items,targets,corrections


def correction_source(db,source_id):
    return db.scalar(select(ResearchSource).where(ResearchSource.id==source_id,
        ResearchSource.id.in_(public_catalog_source_query({source_id}))).execution_options(populate_existing=True))


def source_snapshot(source):
    fields=('id','source_type','title','publication','publication_year','issue','archive_code','url','fingerprint')
    return hashlib.sha256(json.dumps([getattr(source,x) for x in fields],ensure_ascii=False).encode()).hexdigest()


def submit_correction(db,actor_id,data):
    _actor(db,actor_id,True)
    article_id=integer(data.get('article_id'))
    article=db.scalar(select(Article).where(Article.id==article_id,Article.status=='published').with_for_update().execution_options(populate_existing=True))
    if article is None:raise LookupError('Статья недоступна')
    source_id=integer(data.get('source_id'))
    source=correction_source(db,source_id)
    if source is None:raise LookupError('Источник недоступен')
    payload={'source_id':source.id,'source_fingerprint':source_snapshot(source),
        'locator':clean_text(data.get('locator',''),500,True),'quote':clean_text(data.get('quote',''),4000,True),
        'proposed_text':clean_text(data.get('proposed_text',''),4000,True)}
    evidence_text=clean_text(data.get('fragment',''),1000,True)
    serialized=json.dumps(payload,ensure_ascii=False,sort_keys=True)
    fingerprint=hashlib.sha256(json.dumps(['correction',actor_id,article_id,evidence_text,serialized],ensure_ascii=False).encode()).hexdigest()
    existing=db.scalar(select(ResearchSuggestion).where(ResearchSuggestion.article_id==article_id,ResearchSuggestion.fingerprint==fingerprint))
    if existing is not None:return existing
    if db.scalar(select(func.count()).select_from(ResearchSuggestion).where(ResearchSuggestion.submitted_by==actor_id,
            ResearchSuggestion.suggestion_type=='correction'))>=MAX_CORRECTIONS:
        raise ValueError('Достигнут предел предложений; обратитесь к редактору')
    row=ResearchSuggestion(article_id=article_id,submitted_by=actor_id,suggestion_type='correction',target_key='article_correction',
        payload_json=serialized,evidence_text=evidence_text,confidence=0,fingerprint=fingerprint,
        extractor_version='manual-correction-v1',content_hash=content_hash(article.content),status='pending',
        basis_hash=hashlib.sha256(serialized.encode()).hexdigest())
    db.add(row);db.flush();return row


def review_correction(db,article,actor,row,action):
    from services.historical_access import managed_article
    if actor is None or managed_article(db, actor, article.id, include_deleted=False) is None:
        raise PermissionError('Требуются полномочия редактора статьи')
    if row.submitted_by==actor.id:
        raise PermissionError('Собственное предложение должен рассмотреть другой редактор')
    if action not in {'accept','reject','defer','reopen'}:
        raise ValueError('Допустимо только решение о предложении')
    if action=='accept':
        payload=json.loads(row.payload_json)
        source=correction_source(db,payload['source_id'])
        if source is None or source_snapshot(source)!=payload['source_fingerprint'] or content_hash(article.content)!=row.content_hash or article.status!='published':
            raise ReviewConflict('Статья или источник изменились; требуется новое предложение')
        row.status='accepted'
