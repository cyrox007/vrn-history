"""Единая календарная проекция существующих научных утверждений и поминовений."""
from collections import defaultdict
from dataclasses import dataclass
from datetime import date

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import joinedload

from components.models import (Article, ArticleCitation, AssertionEvidence, EventCitation,
    HistoricalAssertion as A, HistoricalAssertionGroup as G, HistoricalEntity, HistoricalEvent as E)
from services.calendar_dates import to_gregorian, to_julian, iso_parts
from services.historical_entities import public_entity_has_profile, public_event_visibility
from services.public_historical_assertions import _evidence, _TYPES
from services.public_sources import public_research_source_query

TYPES = ("birth_date", "death_date", "ordination", "appointment", "transfer", "retirement",
         "construction", "consecration", "closure", "destruction", "jubilee", "church_feast")
ACTIVE = ("confirmed", "tentative", "disputed")
MAX_GROUPS = 300
MAX_VARIANTS = 1500
MAX_EVIDENCE = 4500


@dataclass(frozen=True)
class CalendarRecord:
    title: str
    label: str
    entity_name: str
    entity_kind: str
    entity_slug: str
    original: str
    new_style: str | None
    old_style: str | None
    anniversary: int | None
    source_date_only: bool
    feast: bool
    sources: tuple


@dataclass(frozen=True)
class CalendarDay:
    selected: date
    old_style: str | None
    entries: tuple
    literal_dates: tuple
    incomplete: bool = False


def _live_binding():
    e=AssertionEvidence
    binding = or_(
        and_(e.citation_scope=="article", e.event_citation_id.is_(None),
             e.article_citation.has(and_(ArticleCitation.source_id==e.source_id,
                                         ArticleCitation.article.has(Article.status=="published")))),
        and_(e.citation_scope=="event", e.article_citation_id.is_(None),
             e.event_citation.has(and_(EventCitation.source_id==e.source_id,
                EventCitation.event.has(public_event_visibility() & E.participants.any())))),
        and_(e.citation_scope=="source", e.article_citation_id.is_(None), e.event_citation_id.is_(None),
             e.source_id.in_(public_research_source_query())),
    )
    return binding


def _live_proof(character=None):
    binding=_live_binding()
    return A.evidence.any(and_(binding, AssertionEvidence.character==character)) if character else A.evidence.any(binding)


def _complete(row):
    return and_(row.date_qualifier=="exact", row.start_year.between(1,9999),
                row.start_month.is_not(None), row.start_day.is_not(None), row.end_year.is_(None))


def _event_public():
    return and_(A.value_kind=="event", A.event.has(public_event_visibility() & E.participants.any()))


def _julian_anniversary_match(selected):
    """Integer JDN comparison for the source year +/- 1. In years 1–9999
    the old/new style difference is less than a year, including boundaries.
    Match the exact civil date *before* applying the SQL row cap.
    """
    a=(14-A.start_month)//12
    y=A.start_year+4800-a
    m=A.start_month+12*a-3
    source_jdn=A.start_day+(153*m+2)//5+365*y+y//4-32083
    target_a=(14-selected.month)//12
    target_m=selected.month+12*target_a-3
    conditions=[]
    for delta in (-1,0,1):
        year=A.start_year+delta
        target_y=year+4800-target_a
        target_jdn=selected.day+(153*target_m+2)//5+365*target_y+target_y//4-target_y//100+target_y//400-32045
        valid=[year.between(1,selected.year),source_jdn==target_jdn]
        if (selected.month,selected.day)==(2,29):
            valid.append(and_(year%4==0,or_(year%100!=0,year%400==0)))
        conditions.append(and_(*valid))
    return or_(*conditions)


def _date_candidates(selected):
    pair=(selected.month,selected.day)
    old=to_julian(selected)
    anniversary_match=_julian_anniversary_match(selected)
    literal=and_(A.start_month==pair[0],A.start_day==pair[1])
    return and_(A.value_kind=="date", _complete(A), or_(
        and_(A.calendar_style=="gregorian", literal, A.start_year<=selected.year),
        and_(A.calendar_style=="julian", G.assertion_type!="church_feast",
             anniversary_match),
        and_(A.calendar_style=="julian", G.assertion_type=="church_feast",
             A.start_month==(old[1] if old else None),A.start_day==(old[2] if old else None),
             A.start_year<=(old[0] if old else 0)),
        and_(or_(A.calendar_style.is_(None),A.calendar_style=="unknown"),literal,A.start_year<=selected.year)))


def _record(selected, group, claim, entity, proofs):
    # A05 event references do not store calendar style. Do not infer it from
    # year/place. Their complete literal dates are listed separately, never
    # as a converted event or proved anniversary.
    event=claim.event if claim.value_kind=="event" else None
    row=event or claim
    if row.date_qualifier!="exact" or row.end_year is not None or any(
            x is None for x in (row.start_year,row.start_month,row.start_day)):
        return None
    parts=(row.start_year,row.start_month,row.start_day)
    style=None if event else claim.calendar_style
    title=event.title if event else entity.canonical_name
    label=_TYPES.get(group.assertion_type,"Историческое событие")
    if event:
        from components.models.historical_event import PARISH_EVENT_LABELS
        label=PARISH_EVENT_LABELS.get(event.event_type,{
            "ordination":"Рукоположение","appointment":"Назначение","consecrated":"Освящение",
            "birth":"Рождение","death":"Смерть","founded":"Основание","other":"Событие"
        }.get(event.event_type,"Историческое событие"))
    original=iso_parts(parts)
    args=(title,label,entity.canonical_name,entity.kind,entity.slug,original)
    sources=tuple(dict.fromkeys(item for character,item in proofs if character=="supports"))
    feast=group.assertion_type=="church_feast"
    if style not in ("gregorian","julian"):
        # Validate that the recorded literal date exists in at least one of
        # the two calendars; do not imply which one.
        try:
            to_gregorian(*parts,"gregorian")
        except ValueError:
            try:
                to_gregorian(*parts,"julian")
            except ValueError:
                return None
        if parts[1:]!=(selected.month,selected.day) or parts[0]>selected.year:
            return None
        return CalendarRecord(*args,None,None,None,True,False,sources)
    try:
        civil=to_gregorian(*parts,style)
    except ValueError:
        return None
    if feast:
        chosen=to_julian(selected) if style=="julian" else (selected.year,selected.month,selected.day)
        if selected<civil or not chosen or chosen[1:]!=parts[1:]:
            return None
        anniversary=None
    else:
        if civil>selected or (civil.month,civil.day)!=(selected.month,selected.day):
            return None
        anniversary=selected.year-civil.year
    return CalendarRecord(*args,civil.isoformat(),iso_parts(to_julian(civil)),anniversary,False,feast,sources)


def calendar_day(db, selected):
    """Use public permissions and live evidence as of each request, never cached.
    Contradictory alternatives are checked before selecting the displayed date.
    If bounded scientific data would be truncated, fail closed with a notice.
    """
    old=iso_parts(to_julian(selected))
    base=(A.is_public.is_(True), A.status.in_(ACTIVE),
          A.origin_article.has(Article.status=="published"),
          G.entity.has(and_(HistoricalEntity.kind.in_(("person","church","place")),
                            public_entity_has_profile(HistoricalEntity.id))))
    candidate=or_(and_(G.assertion_type.in_(TYPES),_date_candidates(selected)),
        and_(G.assertion_type.in_((*TYPES,"parish_history","other")), _event_public(),
             A.event.has(and_(_complete(E),E.start_month==selected.month,E.start_day==selected.day,E.start_year<=selected.year))))
    groups=db.scalars(select(G.id).join(A,A.group_id==G.id).where(
        *base,A.status=="confirmed",_live_proof("supports"),candidate)
        .distinct().order_by(G.id).limit(MAX_GROUPS+1)).all()
    if not groups:
        return CalendarDay(selected,old,(),())
    if len(groups)>MAX_GROUPS:
        return CalendarDay(selected,old,(),(),True)
    rows=db.execute(select(G,A,HistoricalEntity).join(A,A.group_id==G.id)
        .join(HistoricalEntity,HistoricalEntity.id==G.entity_id).where(
            G.id.in_(groups),*base,_live_proof(),
            or_(A.value_kind!="event",_event_public()))
        .options(joinedload(A.event)).order_by(G.id,A.id).limit(MAX_VARIANTS+1)
        .execution_options(populate_existing=True)).all()
    if len(rows)>MAX_VARIANTS:
        return CalendarDay(selected,old,(),(),True)
    # Bound evidence independently instead of arbitrarily discarding variants.
    ids=[claim.id for _,claim,_ in rows]
    if not ids:
        return CalendarDay(selected,old,(),())
    evidence=db.scalars(select(AssertionEvidence).where(AssertionEvidence.assertion_id.in_(ids),_live_binding())
        .options(joinedload(AssertionEvidence.source)).order_by(AssertionEvidence.id)
        .limit(MAX_EVIDENCE+1).execution_options(populate_existing=True)).all()
    if len(evidence)>MAX_EVIDENCE:
        return CalendarDay(selected,old,(),(),True)
    from types import SimpleNamespace
    by_id=defaultdict(list)
    for proof in evidence:
        by_id[proof.assertion_id].append(proof)
    live=_evidence(db,[SimpleNamespace(id=claim.id,evidence=by_id[claim.id]) for _,claim,_ in rows])
    variants=defaultdict(list)
    for group,claim,entity in rows:
        proofs=live.get(claim.id,[])
        if proofs and (claim.status!="confirmed" or any(c=="supports" for c,_ in proofs)):
            variants[group.id].append((group,claim,entity,proofs))
    entries, literal=[],[]
    seen_events=set()
    for items in variants.values():
        if len(items)!=1 or items[0][1].status!="confirmed":
            continue
        group,claim,entity,proofs=items[0]
        if claim.value_kind not in ("date","event"):
            continue
        record=_record(selected,group,claim,entity,proofs)
        if record:
            # One event can be linked from several scientific groups.
            if claim.event_id is not None:
                if claim.event_id in seen_events:
                    continue
                seen_events.add(claim.event_id)
            (literal if record.source_date_only else entries).append(record)
    return CalendarDay(selected,old,tuple(sorted(entries,key=lambda r:(r.new_style or "",r.title,r.label))),
                       tuple(sorted(literal,key=lambda r:(r.original,r.title,r.label))))
