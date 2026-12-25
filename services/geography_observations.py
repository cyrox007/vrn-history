"""A08.1 editorial observations. A point or line is never inferred from text."""
from datetime import datetime
import json
from sqlalchemy import select,or_
from sqlalchemy.orm import load_only
from components.models import ArchivePage, Article, ArticleCitation, HistoricalEntity, HistoricalGeographyObservation as Observation, ResearchSource
from components.models.historical_geography_observation import BOUNDARIES, KINDS, PRECISIONS
from services.admin_audit import stage_activity
from services.archive_pages import page_links, public_page_filter
from services.historical_access import locked_rows
from services.dictionary import _actor, _locked_source
from services.citation_binding import citation_token,citation_snapshot,binding_conditions
from services.historical_entities import public_entity_has_profile
from services.historical_map import _coordinate, MAPPABLE_ENTITY_KINDS
from services.research_review import ReviewConflict
from services.research_locator import digest, normalized

MAX_PUBLIC = 300
MAX_VERTICES = 120
PAGE_SIZE = 24


def parse_observation(form):
    kind,precision=form.get("kind"),form.get("precision")
    if kind not in KINDS or precision not in PRECISIONS:
        raise ValueError("Выберите вид свидетельства и его точность.")
    label=normalized(form.get("label",""))
    if not label or len(label)>255:raise ValueError("Укажите подтверждённое название или описание до 255 символов.")
    def year(name):
        raw=str(form.get(name,"")).strip()
        if not raw:return None
        try:value=int(raw)
        except ValueError:raise ValueError("Год должен быть целым числом.")
        if not 1<=value<=9999:raise ValueError("Год должен быть от 1 до 9999.")
        return value
    start,end=year("start_year"),year("end_year")
    if (start is None)!=(end is None) or (start is not None and end<start):
        raise ValueError("Укажите обе границы периода (для одного года повторите его) или оставьте обе неизвестными.")
    lat=_coordinate(form.get("latitude"),"Широта",-90,90)
    lon=_coordinate(form.get("longitude"),"Долгота",-180,180)
    raw_vertices=str(form.get("vertices") or "").strip()
    vertices=None
    if kind=="position":
        if lat is None or lon is None or precision=="unknown":
            raise ValueError("Для точки необходимы обе подтверждённые координаты и точность.")
    elif lat is not None or lon is not None:raise ValueError("Координаты точки допустимы только для местоположения.")
    if kind in BOUNDARIES:
        if precision not in ("exact","approximate"):raise ValueError("Для линии границы укажите точную или приблизительную привязку.")
        if len(raw_vertices)>12000:raise ValueError("Слишком длинная линия.")
        try:vertices=json.loads(raw_vertices)
        except (ValueError,TypeError):raise ValueError("Укажите массив пар [широта, долгота] из источника.")
        if not isinstance(vertices,list) or not 2<=len(vertices)<=MAX_VERTICES:raise ValueError("Линия требует от 2 до 120 вершин.")
        result=[]
        for pair in vertices:
            if not isinstance(pair,list) or len(pair)!=2 or any(type(v) not in (int,float) for v in pair):
                raise ValueError("Каждая вершина — пара чисел [широта, долгота].")
            point=[_coordinate(str(pair[0]),"Широта",-90,90),_coordinate(str(pair[1]),"Долгота",-180,180)]
            # No implicit antimeridian wrapping or duplicate segments.
            if result and (point==result[-1] or abs(point[1]-result[-1][1])>180):
                raise ValueError("Повторные вершины и переход через 180° не поддерживаются.")
            result.append(point)
        vertices=result
    elif raw_vertices:raise ValueError("Линия допустима только для границ.")
    return dict(kind=kind,label=label,start_year=start,end_year=end,precision=precision,latitude=lat,longitude=lon,vertices=vertices)


def _audit(db, actor, row, action):
    stage_activity(db_session=db,user_id=actor.id,username=actor.username,
        action="geography."+action,entity_type="historical_entity",entity_id=row.entity_id,
        description="Редакторское географическое свидетельство",
        changes={"observation_id":row.id,"version":row.version,"active":bool(row.active)})


def historical_map_page(db,citation):
    if not citation:return None
    page_id=page_links(db,[(citation.source_id,citation.pages)]).get((citation.source_id,citation.pages))
    if not page_id:return None
    return db.scalar(select(ArchivePage).where(ArchivePage.id==page_id,
        public_page_filter({citation.source_id})).execution_options(populate_existing=True))


def _map_basis(db,citation,form):
    page=historical_map_page(db,citation)
    if not page or form.get("map_page_id",type=int)!=page.id:raise ReviewConflict("Выберите цитату точной открытой страницы исторической карты.")
    locked_rows(db,select(ArchivePage.id).where(ArchivePage.id==page.id))
    current=historical_map_page(db,citation)
    if (not current or current.id!=page.id or form.get("map_page_revision",type=int)!=current.revision
            or form.get("map_page_sha256")!=current.sha256):
        raise ReviewConflict("Оригинал карты изменился или больше не доступен. Проверьте его заново.")
    return dict(map_page_id=current.id,map_page_revision=current.revision,map_page_sha256=current.sha256,map_page_locator=current.locator)


def _live_map_condition():
    # The archived original must still be the exact current public page,
    # before the 300+1 cap is evaluated. No BLOBs or Python postfilter.
    current=select(ArchivePage.id).where(
        ArchivePage.id==Observation.map_page_id,
        ArchivePage.source_id==Observation.source_id,
        ArchivePage.revision==Observation.map_page_revision,
        ArchivePage.sha256==Observation.map_page_sha256,
        ArchivePage.locator==Observation.map_page_locator,
        public_page_filter()).correlate(Observation).exists()
    return or_(Observation.kind!="historical_map",current)


def _complete_snapshot(row):
    return (row.citation_key is not None and row.source_title is not None
            and (row.kind!="historical_map" or row.map_page_locator is not None))


def save_observation(db,actor_id,entity_id,form,observation_id=None):
    data=parse_observation(form)
    citation_id=form.get("citation_id",type=int)
    version=form.get("expected_version",type=int)
    if not citation_id or version is None:raise ValueError("Выберите источник и версию.")
    with db.begin_nested():
        actor=_actor(db,actor_id,admin=True)
        entity=db.scalar(select(HistoricalEntity).where(HistoricalEntity.id==entity_id).with_for_update().execution_options(populate_existing=True))
        if not entity or entity.kind not in MAPPABLE_ENTITY_KINDS:raise ValueError("Выберите храм или место.")
        if data["kind"]=="disappearance" and entity.kind!="place":raise ValueError("Исчезновение поселения укажите для сущности «место».")
        row=db.get(Observation,observation_id,with_for_update=True,populate_existing=True) if observation_id else None
        if observation_id and (not row or row.entity_id!=entity_id):raise ValueError("Свидетельство не найдено.")
        citation,article,source=_locked_source(db,citation_id)
        token=citation_token(citation,article,source)
        if form.get("citation_token")!=token:raise ReviewConflict("Научная ссылка изменилась. Выберите её заново.")
        map_values=(_map_basis(db,citation,form) if data["kind"]=="historical_map"
                    else dict(map_page_id=None,map_page_revision=None,map_page_sha256=None,map_page_locator=None))
        # Preserve old fingerprints for proven unchanged citations and originals;
        # new exact snapshot fields do not cause duplicate rows on an idempotent retry.
        values=dict(data,entity_id=entity_id,citation_id=citation.id,source_article_id=article.id,source_id=source.id,citation_token=token)
        fingerprint=digest(dict(values,**{k:v for k,v in map_values.items() if k!="map_page_locator"})) if data["kind"]=="historical_map" else digest(values)
        values.update(citation_snapshot(citation,article,source));values.update(map_values)
        if row and row.fingerprint==fingerprint and row.active and _complete_snapshot(row):return row,False
        if version!=(row.version if row else 0):raise ReviewConflict("Свидетельство изменилось. Обновите страницу.")
        duplicate=db.scalar(select(Observation).where(Observation.fingerprint==fingerprint))
        if duplicate and duplicate.id!=(row.id if row else None):
            if row or not duplicate.active or not _complete_snapshot(duplicate):raise ReviewConflict("Такое свидетельство уже существует; откройте его для проверки.")
            return duplicate,False
        if row is None:
            row=Observation(**values,fingerprint=fingerprint,active=True,version=1,reviewed_by=actor.id,reviewed_at=datetime.utcnow());db.add(row)
        else:
            for k,v in values.items():setattr(row,k,v)
            row.fingerprint=fingerprint;row.active=True;row.version+=1;row.reviewed_by=actor.id;row.reviewed_at=datetime.utcnow()
        db.flush();_audit(db,actor,row,"confirm")
        return row,True


def withdraw_observation(db,actor_id,entity_id,observation_id,version):
    with db.begin_nested():
        actor=_actor(db,actor_id,admin=True)
        row=db.get(Observation,observation_id,with_for_update=True,populate_existing=True)
        if not row or row.entity_id!=entity_id or version!=row.version:raise ReviewConflict("Свидетельство изменилось.")
        if not row.active:return False
        row.active=False;row.version+=1;row.reviewed_by=actor.id;row.reviewed_at=datetime.utcnow()
        _audit(db,actor,row,"withdraw");return True


def _public_query():
    return (select(Observation,HistoricalEntity,ArticleCitation,Article,ResearchSource)
            .join(HistoricalEntity,HistoricalEntity.id==Observation.entity_id)
            .join(ArticleCitation,ArticleCitation.id==Observation.citation_id)
            .join(Article,Article.id==ArticleCitation.article_id)
            .join(ResearchSource,ResearchSource.id==ArticleCitation.source_id)
            .where(Observation.active.is_(True), Article.status=="published",
                   *binding_conditions(Observation),_live_map_condition(),public_entity_has_profile(HistoricalEntity.id))
            .options(load_only(Article.id,Article.title,Article.status,Article.slug,Article.category_id)))


def public_observations(db,start=None,end=None,entity_id=None,*,entity_ids=None,kinds=None):
    query=_public_query()
    if start is not None:query=query.where(Observation.end_year>=start)
    if end is not None:query=query.where(Observation.start_year<=end)
    if entity_id is not None:query=query.where(Observation.entity_id==entity_id)
    if entity_ids is not None:query=query.where(Observation.entity_id.in_(entity_ids))
    if kinds is not None:query=query.where(Observation.kind.in_(kinds))
    rows=db.execute(query.order_by(Observation.entity_id,Observation.start_year,Observation.id)
                    .limit(MAX_PUBLIC+1).execution_options(populate_existing=True)).all()
    # Do not silently truncate competing versions or disclose private data.
    if len(rows)>MAX_PUBLIC:return [],True
    return rows,False


def public_observation_ids(db,ids):
    """The admin page checks its own visible rows, not a possibly overflowing public map."""
    if not ids:return set()
    return set(db.scalars(_public_query().with_only_columns(Observation.id).where(Observation.id.in_(ids))))


def admin_observations(db,entity_id,after=0):
    rows=db.scalars(select(Observation).where(Observation.entity_id==entity_id,Observation.id>after)
                    .order_by(Observation.id).limit(PAGE_SIZE+1)).all()
    return rows[:PAGE_SIZE], rows[PAGE_SIZE-1].id if len(rows)>PAGE_SIZE else None
