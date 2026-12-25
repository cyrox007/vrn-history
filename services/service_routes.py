"""Public A05 evidence of ministry places, not inferred travel trajectories."""
from collections import defaultdict
from sqlalchemy import select, func, distinct, and_, or_
from components.models import (HistoricalAssertion,HistoricalAssertionGroup,HistoricalEvent,HistoricalEventParticipant)
from services.historical_entities import public_parish_assertion_visibility,public_event_visibility
from services.parish_history import CLERGY_ROLES,CLERGY_TYPES,_bounded_rows,_project_entries
from services.geography_observations import public_observations
from services.bibliographic_formatter import source_reference
from components.models.historical_geography_observation import PRECISIONS

MAX_ROUTE_EVENTS=150


def _documented_period(event):
    if event.date_qualifier=="exact" and event.start_year is not None:
        return event.start_year,event.start_year
    if (event.event_type=="parish_service_period" and event.date_qualifier=="between"
            and event.start_year is not None and event.end_year is not None):
        return event.start_year,event.end_year
    return None


def _geographic_point(rows,period):
    """No map position if any competing evidence overlaps the period or coverage is unknown."""
    if period is None:return None,(),"Дата события не установлена точно"
    start,end=period
    overlaps=[r for r in rows if r[0].start_year is None or
              (r[0].start_year<=end and r[0].end_year>=start)]
    # Unknown-date or partially coincident alternate points are not a basis for choosing coordinates.
    if not overlaps:return None,(),"Нет датированного местоположения"
    coords={(r[0].latitude,r[0].longitude) for r in overlaps}
    covering=[r for r in overlaps if r[0].start_year is not None and r[0].start_year<=start and r[0].end_year>=end]
    if len(coords)!=1:return None,(),"Несовпадающие или неопределённые варианты местоположения"
    if not covering:return None,(),"Нет местоположения на весь засвидетельствованный период"
    rank={"exact":0,"approximate":1,"settlement":2,"region":3}
    precision=max((r[0].precision for r in overlaps),key=lambda p:rank.get(p,4))
    point=next(iter(coords))
    refs=tuple(dict.fromkeys((r[4].id,source_reference(r[4],pages=r[2].pages).text) for r in covering))
    return dict(latitude=point[0],longitude=point[1],precision=PRECISIONS[precision]),refs,None


def public_service_route(db,person,start=None,end=None):
    """Batch A05 projection; evaluate conflict before restricting person or years."""
    group,a,event,p=HistoricalAssertionGroup,HistoricalAssertion,HistoricalEvent,HistoricalEventParticipant
    base=(select(group,a,event).join(a,a.group_id==group.id).join(event,event.id==a.event_id)
        .where(public_parish_assertion_visibility(),event.event_type.in_(tuple(CLERGY_TYPES)),
               event.participants.any(and_(p.entity_id==group.entity_id,p.role=="parish")),public_event_visibility()))
    # Select only relevant candidate groups; alternatives in those groups are
    # then evaluated *without* restricting their person or date.
    query=base.where(a.status=="confirmed",
        event.participants.any(and_(p.entity_id==person.id,p.role.in_(tuple(CLERGY_ROLES)))))
    if start is not None or end is not None:
        exact=[event.date_qualifier=="exact",event.start_year.is_not(None)]
        period=[event.event_type=="parish_service_period",event.date_qualifier=="between",
                event.start_year.is_not(None),event.end_year.is_not(None)]
        if start is not None:exact.append(event.start_year>=start);period.append(event.end_year>=start)
        if end is not None:exact.append(event.start_year<=end);period.append(event.start_year<=end)
        query=query.where(or_(and_(*exact),and_(*period)))
    group_ids=db.scalars(query.with_only_columns(group.id).distinct().order_by(group.id).limit(MAX_ROUTE_EVENTS+1)).all()
    if len(group_ids)>MAX_ROUTE_EVENTS:return [],True
    if not group_ids:return [],False
    alternatives=select(group.id.label("gid"),event.id.label("eid")).select_from(group).join(a,a.group_id==group.id).join(event,event.id==a.event_id).where(
        group.id.in_(group_ids),public_parish_assertion_visibility(),a.status!="refuted",
        event.participants.any(and_(p.entity_id==group.entity_id,p.role=="parish")),public_event_visibility()).subquery()
    conflicts=select(alternatives.c.gid).group_by(alternatives.c.gid).having(func.count(distinct(alternatives.c.eid))>1)
    query=query.where(group.id.in_(group_ids),group.id.notin_(conflicts))
    rows,overflow=_bounded_rows(db,query,MAX_ROUTE_EVENTS)
    if overflow:return [],True
    projected=_project_entries(db,rows,set(),None)
    entries=[]
    ids=set()
    for g,assertion,e in rows:
        item=projected.get(assertion.id)
        if item is None:continue
        period=_documented_period(e)
        if start is not None or end is not None:
            if period is None or (start is not None and period[1]<start) or (end is not None and period[0]>end):continue
        parish=next((x.entity for x in e.participants if x.entity_id==g.entity_id and x.role=="parish"),None)
        if parish is None or parish.kind!="church":continue
        others=[(x.entity,x.role) for x in e.participants if x.role in ("transfer_from","transfer_to") and x.entity.kind=="church"]
        if e.event_type=="parish_transfer":
            # A05 defines explicitly whether the second church is source or destination.
            if len(others)!=1:continue
            other,role=others[0]
            stops=[(other,"Из храма"),(parish,"В храм")] if role=="transfer_from" else [(parish,"Из храма"),(other,"В храм")]
        else:stops=[(parish,item["label"])]
        ids.update(place.id for place,_ in stops)
        entries.append(dict(id=assertion.id,label=item["label"],title=item["title"],date=item["date"],period=period,
                            sources=tuple(dict.fromkeys((s.source_id,s.reference) for s in item["sources"])),stops=stops))
    geo,geo_overflow=public_observations(db,entity_ids=ids,kinds=("position",))
    by_entity=defaultdict(list)
    for r in geo:by_entity[r[0].entity_id].append(r)
    for entry in entries:
        stops=[]
        for place,role in entry["stops"]:
            point,refs,reason=(None,(),"Слишком много географических свидетельств") if geo_overflow else _geographic_point(by_entity[place.id],entry["period"])
            stops.append(dict(entity_id=place.id,name=place.canonical_name,slug=place.slug,role=role,point=point,geo_sources=refs,reason=reason))
        entry["stops"]=stops
    return entries,False
