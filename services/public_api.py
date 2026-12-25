"""A11 external, read-only projections of the same published research services.

Only lists of publication metadata are generation-cached. Scientific evidence
and archived scans are deliberately rechecked each time; public cache generations
currently do not include every research assertion/decision table.
"""
from datetime import date
from sqlalchemy import select, case, extract, func
from components.models import (Article, ArticleProfile, Category, HistoricalEntity, HistoricalAssertion,
    HistoricalAssertionGroup, AssertionEvidence, ArchivePage)
from services.historical_entities import public_entity_has_profile, public_endpoint_for_kind, public_parish_assertion_visibility
from services.public_historical_assertions import get_bounded_public_entity_assertions
from services.parish_history import public_parish_history
from services.historical_calendar import calendar_day
from services.archive_pages import public_page_filter
from services.research_extraction import html_to_text
from schemas.content import CacheSchema
from utils.content_cache import get_cached_schema
from utils.seo import article_public_url, public_url_for

MAX_LIST=50
MAX_SCIENTIFIC=300
MAX_PROOFS=4500


class EntityRef(CacheSchema):
    id:int
    slug:str
    kind:str
    name:str
    url:str


class PublicationRef(CacheSchema):
    id:int
    slug:str
    title:str
    url:str
    created_at:str|None=None


class EntityPage(CacheSchema):
    items:tuple[EntityRef,...]
    next_after_id:int|None=None


class PublicationPage(CacheSchema):
    items:tuple[PublicationRef,...]
    next_after_id:int|None=None


def _profile_title():
    # The canonical name can have been edited in the unpublished primary
    # article. Select a currently published passport's title instead of
    # leaking a draft-derived name through the new external interface.
    base=select(Article.title).join(ArticleProfile,ArticleProfile.article_id==Article.id).where(
        ArticleProfile.entity_id==HistoricalEntity.id,Article.status=='published').correlate(HistoricalEntity)
    # Correlation in ORDER BY is not supported by older SQLite (including
    # Ubuntu CI). Two scalar subqueries with correlation only in WHERE work
    # identically in PostgreSQL and SQLite without exposing hidden titles.
    primary=base.where(Article.id==HistoricalEntity.primary_article_id).limit(1).scalar_subquery()
    fallback=base.order_by(Article.created_at,Article.id).limit(1).scalar_subquery()
    return func.coalesce(primary,fallback)



def _entity_columns():
    return select(HistoricalEntity.id,HistoricalEntity.slug,HistoricalEntity.kind,_profile_title().label('name')).where(public_entity_has_profile(HistoricalEntity.id))


def _entity_ref(row):
    return EntityRef(id=row.id,slug=row.slug,kind=row.kind,name=row.name,
        url=public_url_for(public_endpoint_for_kind(row.kind),entity_slug=row.slug))


def _refs(db, ids=(), slugs=()):
    if not ids and not slugs:return {}
    q=_entity_columns().where(HistoricalEntity.id.in_(ids) if ids else HistoricalEntity.slug.in_(slugs))
    return {row.id:_entity_ref(row).model_dump() for row in db.execute(q) if row.name}


def entity_ref(db,kind,slug):
    row=db.execute(_entity_columns().where(HistoricalEntity.kind==kind,HistoricalEntity.slug==slug)).one_or_none()
    return _entity_ref(row).model_dump() if row and row.name else None


def entity_page(db,kind,q,after,limit):
    def load():
        query=_entity_columns().where(HistoricalEntity.kind==kind,HistoricalEntity.id>after)
        if q:query=query.where(_profile_title().icontains(q,autoescape=True))
        rows=db.execute(query.order_by(HistoricalEntity.id).limit(limit+1)).all()
        return EntityPage(items=tuple(_entity_ref(row) for row in rows[:limit]),next_after_id=rows[limit-1].id if len(rows)>limit else None)
    result=get_cached_schema(db,f'api-v1:entity:{kind}:{after}:{limit}',EntityPage,load) if not q and not after and limit==20 else load()
    return result.model_dump()


def _publication_columns():
    return select(Article.id,Article.title,Article.slug,Article.created_at,Category.slug.label('category_slug')).outerjoin(Category,Category.id==Article.category_id).where(Article.status=='published')


def _publication_ref(row):
    return PublicationRef(id=row.id,slug=row.slug,title=row.title,url=article_public_url(row),created_at=row.created_at.isoformat() if row.created_at else None)


def publication_page(db,q,after,limit,entity_id=None):
    def load():
        query=_publication_columns().where(Article.id>after)
        if entity_id is not None:query=query.join(ArticleProfile,ArticleProfile.article_id==Article.id).where(ArticleProfile.entity_id==entity_id)
        if q:query=query.where(Article.title.icontains(q,autoescape=True))
        rows=db.execute(query.order_by(Article.id).limit(limit+1)).all()
        return PublicationPage(items=tuple(_publication_ref(row) for row in rows[:limit]),next_after_id=rows[limit-1].id if len(rows)>limit else None)
    result=get_cached_schema(db,'api-v1:publications:first',PublicationPage,load) if not q and not after and limit==20 and entity_id is None else load()
    return result.model_dump()


def publication_detail(db,slug):
    row=db.execute(_publication_columns().add_columns(func.substr(Article.content,1,16000).label('text')).where(Article.slug==slug)).one_or_none()
    if not row:return None
    return {'publication':_publication_ref(row).model_dump(),'summary':html_to_text(row.text or '')[:600]}


def _sources(items):
    # No raw quote, private note, editorial reasoning or external href.
    return [{'id':p.source_id,'reference':p.reference,'character':p.character,
        'archive_code':p.archive_code,'url':public_url_for('public.source_detail',source_id=p.source_id)} for p in items]


def entity_detail(db,kind,slug):
    entity=entity_ref(db,kind,slug)
    if entity is None:return None
    row=db.execute(_publication_columns().join(ArticleProfile,ArticleProfile.article_id==Article.id)
        .add_columns(func.substr(Article.content,1,16000).label('text'),ArticleProfile)
        .where(ArticleProfile.entity_id==entity['id']).order_by(
            case((Article.id==select(HistoricalEntity.primary_article_id).where(HistoricalEntity.id==entity['id']).scalar_subquery(),0),else_=1),Article.created_at,Article.id).limit(1)).one_or_none()
    if row is None:return None
    profile=row.ArticleProfile
    # Legacy passport fields are editorial values, not reviewed assertions.
    fields=('alternate_names','birth_date','death_date','church_rank','secular_name') if kind=='person' else ('location','founded_year','closed_year','current_state')
    editorial={key:(value.isoformat() if isinstance(value,date) else value[:500] if isinstance(value,str) else value) for key in fields if (value:=getattr(profile,key)) is not None}
    groups,incomplete=get_bounded_public_entity_assertions(db,entity['id'],exclude_parish=kind=='church')
    refs={v['slug']:v for v in _refs(db,slugs={a.entity_slug for group in groups for a in group.alternatives if a.entity_slug}).values()}
    values=[]
    for group in groups:
        alternatives=[]
        for a in group.alternatives:
            # Relation labels in the old projection can contain a draft-derived
            # display name. Do not expose them; use the linked public card.
            if a.value_kind=='relation':continue
            target=refs.get(a.entity_slug) if a.entity_slug else None
            if a.entity_slug and target is None:continue
            alternatives.append({'value':target['name'] if target else a.value,'status':a.status,
                'primary':a.primary,'sources':_sources(a.sources),'entity':target})
        if alternatives:values.append({'label':group.label,'alternatives':alternatives})
    return {'entity':entity,'primary_publication':_publication_ref(row).model_dump(),
        'editorial_profile':editorial,'summary':html_to_text(row.text or '')[:600],
        'assertions':values,'assertions_incomplete':incomplete}


def _parish_bounded(db,entity_id,year):
    # Existing parish projection caps events and roster independently; also
    # bound the evidence/selectinload for this external surface. No arbitrary
    # partial scientific set is represented as a complete result.
    ids=db.scalars(select(HistoricalAssertion.id).join(HistoricalAssertionGroup,
        HistoricalAssertionGroup.id==HistoricalAssertion.group_id).where(HistoricalAssertionGroup.entity_id==entity_id,
        public_parish_assertion_visibility()).order_by(HistoricalAssertion.id).limit(MAX_SCIENTIFIC+1)).all()
    if len(ids)>MAX_SCIENTIFIC:return None
    proofs=db.scalars(select(AssertionEvidence.id).where(AssertionEvidence.assertion_id.in_(ids)).limit(MAX_PROOFS+1)).all() if ids else []
    if len(proofs)>MAX_PROOFS:return None
    return public_parish_history(db,entity_id,year)


def parish_api(db,slug,resource,year):
    entity=entity_ref(db,'church',slug)
    if entity is None:return None
    data=_parish_bounded(db,entity['id'],year)
    if data is None:return {'entity':entity,'year':year,'items':[],'incomplete':True}
    entries=data['entries']
    ids={person.id for row in entries for person,_ in (*row['members'],*row['other'])}
    ids.update(member['person'].id for member in data['roster'])
    refs=_refs(db,ids=ids)
    def entry(row):
        return {'id':row['id'],'label':row['label'],'title':row['title'],'description':row['description'],
            'date':row['date'],'status':row['status'],'conflict':row['conflict'],'date_relation':row['relation'],
            'members':[{'person':refs[person.id],'role':role} for person,role in row['members'] if person.id in refs],
            'other':[{'entity':refs[other.id],'role':role} for other,role in row['other'] if other.id in refs],
            'sources':_sources(row['sources'])}
    if resource=='rectors':
        # Only the existing evidence-backed roster (not inference from an
        # appointment or an uncertain date). A requested year is mandatory.
        items=[{'person':refs[member['person'].id],'role':member['role'],'evidence':[entry(row) for row in member['entries']]}
            for member in data['roster'] if member['role']=='Настоятель' and member['person'].id in refs]
        return {'entity':entity,'year':year,'items':items,'incomplete':data['roster_truncated']}
    if resource=='photos':
        # Exact publicly linked photo scan only, never an illustrative cover.
        pairs={(source,page) for row in entries if row['status']=='Подтверждено' and not row['conflict'] for source,page in row['photos']}
        scan_ids={page for _,page in pairs}
        scans={(p.source_id,p.id):p for p in db.execute(select(ArchivePage.source_id,ArchivePage.id,ArchivePage.revision,ArchivePage.sha256)
             .where(ArchivePage.id.in_(scan_ids),public_page_filter({source for source,_ in pairs})))} if pairs else {}
        items=[]
        for row in entries:
            if row['status']!='Подтверждено' or row['conflict']:continue
            for source,page in row['photos']:
                scan=scans.get((source,page))
                if scan is None:continue
                params=dict(source_id=source,page_id=page,revision=scan.revision,sha=scan.sha256)
                items.append({'title':row['title'],'date':row['date'],'source_id':source,'page_id':page,
                    'revision':scan.revision,'image_url':public_url_for('public.archive_page_image',**params),
                    'url':public_url_for('public.archive_page_detail',**params),'sources':[p for p in _sources(row['sources']) if p['id']==source]})
        return {'entity':entity,'year':year,'items':items,'incomplete':data['truncated']}
    return {'entity':entity,'year':year,'items':[entry(row) for row in entries],'incomplete':data['truncated']}


def calendar_api(db,selected):
    day=calendar_day(db,selected)
    rows=[*day.entries,*day.literal_dates]
    refs={v['slug']:v for v in _refs(db,slugs={r.entity_slug for r in rows}).values()}
    def record(row):
        target=refs.get(row.entity_slug)
        if target is None:return None
        return {'title':target['name'] if row.title==row.entity_name else row.title,'label':row.label,
            'entity':target,'original_date':row.original,'new_style':row.new_style,'old_style':row.old_style,
            'anniversary':row.anniversary,'source_date_only':row.source_date_only,'feast':row.feast,'sources':_sources(row.sources)}
    # The legacy month/day editorial section is deliberately distinguished
    # from reviewed historical dates and bounded on its own.
    query=_publication_columns().add_columns(Article.commemoration_date,Article.commemoration_type).where(
        extract('month',Article.commemoration_date)==selected.month,extract('day',Article.commemoration_date)==selected.day)
    editor_rows=db.execute(query.order_by(Article.title,Article.id).limit(MAX_SCIENTIFIC+1)).all()
    editorial=[{'publication':_publication_ref(r).model_dump(),'date':r.commemoration_date.isoformat(),'kind':r.commemoration_type} for r in editor_rows[:MAX_SCIENTIFIC]]
    return {'date':selected.isoformat(),'old_style':day.old_style,'entries':[r for row in day.entries if (r:=record(row))],
        'literal_dates':[r for row in day.literal_dates if (r:=record(row))],
        'editorial_commemorations':editorial,'incomplete':day.incomplete or len(editor_rows)>MAX_SCIENTIFIC}
