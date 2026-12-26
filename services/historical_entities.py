"""Historical entity identity and compatibility helpers.

The current editor still writes article-level passports. This service gives those
passports a stable person/church identity without forcing a destructive data
migration. Events and citations can reference the stable ID while public cards
remain limited to facts backed by published material.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import and_, or_, select, case
from sqlalchemy.orm import joinedload, selectinload, load_only

from components.models.article import Article
from components.models.historical_entity import HistoricalEntity, PROFILE_TO_ENTITY_KIND
from components.models.historical_event import (
    EventCitation, HistoricalEvent, HistoricalEventParticipant, PARISH_EVENT_LABELS,
)
from components.models.research import ArticleProfile


PUBLIC_ENTITY_ENDPOINTS = {
    "person": "public.person_detail",
    "church": "public.church_detail",
    "place": "public.place_detail",
}
PUBLIC_ENTITY_PATHS = {
    "person": "people",
    "church": "churches",
    "place": "places",
}


@dataclass(frozen=True)
class PublicEntityBundle:
    entity: HistoricalEntity
    primary_profile: ArticleProfile
    profiles: tuple[ArticleProfile, ...]
    events: tuple[HistoricalEvent, ...] = ()
    profiles_truncated: bool = False

    @property
    def articles(self):
        return tuple(profile.article for profile in self.profiles)


def public_endpoint_for_kind(kind: str) -> str | None:
    return PUBLIC_ENTITY_ENDPOINTS.get(kind)


def profile_entity_kind(profile_kind: str | None) -> str | None:
    return PROFILE_TO_ENTITY_KIND.get(profile_kind or "")


def _unique_entity_slug(db_session, base_slug: str, kind: str) -> str:
    """Return a stable unique slug without changing an existing entity URL."""
    base = (base_slug or kind or "entity").strip("-") or "entity"
    candidate = base
    if db_session.query(HistoricalEntity.id).filter(
        HistoricalEntity.slug == candidate
    ).first() is None:
        return candidate

    candidate = f"{base}-{kind}"
    if db_session.query(HistoricalEntity.id).filter(
        HistoricalEntity.slug == candidate
    ).first() is None:
        return candidate

    counter = 2
    while True:
        candidate = f"{base}-{kind}-{counter}"
        if db_session.query(HistoricalEntity.id).filter(
            HistoricalEntity.slug == candidate
        ).first() is None:
            return candidate
        counter += 1


def _find_origin_entity(db_session, article_id: int, kind: str):
    """Reuse the identity originally created by this publication and kind."""
    return (
        db_session.query(HistoricalEntity)
        .filter(
            HistoricalEntity.primary_article_id == article_id,
            HistoricalEntity.kind == kind,
        )
        .order_by(HistoricalEntity.id.asc())
        .first()
    )


def sync_profile_entity(db_session, article: Article, profile: ArticleProfile):
    """Ensure a person/temple passport owns a stable historical identity.

    Ordinary articles intentionally have no automatic entity. Changing a
    passport kind unlinks the profile but deliberately keeps the old entity and
    its origin article. If the editor later switches back (or restores an old
    revision), the same stable identity is reused instead of creating a duplicate.
    """
    expected_kind = profile_entity_kind(profile.kind)
    current = profile.entity

    if expected_kind is None:
        profile.entity = None
        return None

    if current is not None and current.kind != expected_kind:
        profile.entity = None
        current = None

    if current is None:
        current = _find_origin_entity(db_session, article.id, expected_kind)
        if current is None:
            current = HistoricalEntity(
                kind=expected_kind,
                canonical_name=article.title,
                slug=_unique_entity_slug(db_session, article.slug, expected_kind),
                primary_article=article,
            )
            db_session.add(current)
        profile.entity = current
        db_session.flush()

    # Only the origin publication may update the canonical display name. A
    # secondary article linked to this entity must not rename it accidentally.
    if current.primary_article_id == article.id:
        current.canonical_name = article.title
        current.updated_at = datetime.utcnow()

    return current


def _date_part(year, month=None, day=None) -> str | None:
    if year is None:
        return None
    if month is None:
        return str(year)
    if day is None:
        return f"{month:02d}.{year:04d}"
    return f"{day:02d}.{month:02d}.{year:04d}"


def format_historical_event_date(event: HistoricalEvent) -> str:
    """Human-readable partial date without inventing missing month/day values."""
    start = _date_part(event.start_year, event.start_month, event.start_day)
    end = _date_part(event.end_year, event.end_month, event.end_day)
    qualifier = event.date_qualifier or "unknown"

    if qualifier == "between" and start and end:
        return f"{start}–{end}"
    if not start:
        return "Дата не установлена"
    if qualifier == "circa":
        return f"ок. {start}"
    if qualifier == "before":
        return f"до {start}"
    if qualifier == "after":
        return f"после {start}"
    return start


def public_entity_has_profile(entity_id):
    """The same published profile threshold as the public entity route."""
    return (
        select(ArticleProfile.article_id)
        .join(Article, Article.id == ArticleProfile.article_id)
        .where(ArticleProfile.entity_id == entity_id, Article.status == "published")
        .correlate_except(ArticleProfile, Article)
        .exists()
    )


def public_parish_assertion_visibility():
    """Точная действующая ссылка обязательна для каждого приходского варианта."""
    from components.models import HistoricalAssertion, HistoricalAssertionGroup, AssertionEvidence, ArticleCitation
    return and_(
        HistoricalAssertion.group.has(HistoricalAssertionGroup.assertion_type == "parish_history"),
        HistoricalAssertion.is_public.is_(True),
        HistoricalAssertion.status.in_(("confirmed", "tentative", "disputed", "refuted")),
        HistoricalAssertion.origin_article.has(Article.status == "published"),
        HistoricalAssertion.evidence.any(and_(
            AssertionEvidence.citation_scope == "article",
            AssertionEvidence.article_citation.has(and_(
                ArticleCitation.source_id == AssertionEvidence.source_id,
                ArticleCitation.article.has(Article.status == "published"),
            )),
            or_(HistoricalAssertion.status.notin_(("confirmed", "refuted")),
                and_(HistoricalAssertion.status == "confirmed", AssertionEvidence.character == "supports"),
                and_(HistoricalAssertion.status == "refuted", AssertionEvidence.character == "refutes")),
        )),
    )


def public_event_visibility():
    """Only publish proven events; an absent/deleted origin is not permission."""
    from components.models import HistoricalAssertion
    public_entity = and_(
        HistoricalEntity.kind.in_(tuple(PUBLIC_ENTITY_ENDPOINTS)),
        public_entity_has_profile(HistoricalEntity.id),
    )
    reviewed_parish = select(HistoricalAssertion.id).where(
        HistoricalAssertion.event_id == HistoricalEvent.id,
        public_parish_assertion_visibility(),
    ).correlate(HistoricalEvent).exists()
    return and_(
        or_(HistoricalEvent.event_type.notin_(tuple(PARISH_EVENT_LABELS)), reviewed_parish),
        HistoricalEvent.origin_article.has(Article.status == "published"),
        ~HistoricalEvent.participants.any(~HistoricalEventParticipant.entity.has(public_entity)),
        or_(HistoricalEvent.place_entity_id.is_(None), HistoricalEvent.place_entity.has(public_entity)),
    )


def _public_events(db_session, entity_id: int) -> tuple[HistoricalEvent, ...]:
    """Return canonical events, excluding facts whose only origin is a draft."""
    events = (
        db_session.query(HistoricalEvent)
        .join(
            HistoricalEventParticipant,
            HistoricalEventParticipant.event_id == HistoricalEvent.id,
        )
        .options(
            selectinload(HistoricalEvent.citations).joinedload(EventCitation.source),
        )
        .filter(
            HistoricalEventParticipant.entity_id == entity_id,
            HistoricalEvent.event_type.notin_(tuple(PARISH_EVENT_LABELS)),
            public_event_visibility(),
        )
        .distinct()
        .all()
    )
    events.sort(
        key=lambda event: (
            event.start_year is None,
            event.start_year if event.start_year is not None else 9999,
            event.start_month or 0,
            event.start_day or 0,
            event.id,
        )
    )
    return tuple(events)


def get_public_entity(db_session, kind: str, slug: str, *, include_events=True, max_profiles=None) -> PublicEntityBundle | None:
    """Return an entity only when at least one linked publication is public."""
    entity = (
        db_session.query(HistoricalEntity)
        .filter(HistoricalEntity.kind == kind, HistoricalEntity.slug == slug)
        .one_or_none()
    )
    if entity is None:
        return None

    query = (db_session.query(ArticleProfile)
        .join(Article, Article.id == ArticleProfile.article_id)
        .filter(ArticleProfile.entity_id == entity.id, Article.status == "published"))
    if max_profiles is None:
        query=query.options(
            joinedload(ArticleProfile.article).joinedload(Article.category),
            joinedload(ArticleProfile.article).selectinload(Article.tags),
            joinedload(ArticleProfile.article).selectinload(Article.sources),
        ).order_by(Article.created_at.asc(),Article.id.asc())
    else:
        # Keep the actual published primary passport even beyond the display cap.
        # Card does not require full article bodies, tags or unbounded bibliography.
        query=query.options(joinedload(ArticleProfile.article).load_only(
            Article.id,Article.title,Article.slug,Article.status,Article.preview_image,
            Article.category_id,Article.created_at).joinedload(Article.category)
        ).order_by(case((Article.id==entity.primary_article_id,0),else_=1),
                   Article.created_at.asc(),Article.id.asc()).limit(max_profiles+1)
    profiles=query.all()
    truncated=max_profiles is not None and len(profiles)>max_profiles
    if truncated:
        profiles=profiles[:max_profiles]
    if not profiles:
        return None

    primary_profile = next(
        (
            profile for profile in profiles
            if profile.article_id == entity.primary_article_id
        ),
        profiles[0],
    )
    ordered = [primary_profile]
    ordered.extend(profile for profile in profiles if profile is not primary_profile)
    return PublicEntityBundle(
        entity=entity,
        primary_profile=primary_profile,
        profiles=tuple(ordered),
        events=_public_events(db_session, entity.id) if include_events else (),
        profiles_truncated=truncated,
    )


class TimelineLimit(ValueError):
    """The full public selection cannot fit within the requested bound."""


@dataclass(frozen=True)
class PublicTimelineEntry:
    event: HistoricalEvent
    citations: tuple[EventCitation, ...]
    uncertain: bool


def public_entity_event_query(db, entity_id):
    """Single public threshold for card timeline and research comparison."""
    return db.query(HistoricalEvent).filter(
        public_event_visibility(),
        HistoricalEvent.event_type.notin_(tuple(PARISH_EVENT_LABELS)),
        or_(HistoricalEvent.place_entity_id == entity_id,
            HistoricalEvent.participants.any(HistoricalEventParticipant.entity_id == entity_id)),
    )


def public_entity_timeline(db, entity_id, *, start=None, end=None, event_type=None,
                           max_events=100, max_citations=300):
    """Filter by recorded dates, never infer continuous service or a missing date.

    Exact/closed ranges are selected by overlap. Circa/before/after are only
    shown as uncertain, if compatible with the specified limits. Unknown
    dates are included only in the unfiltered timeline.
    """
    e=HistoricalEvent
    query=public_entity_event_query(db,entity_id)
    if event_type:
        query=query.filter(e.event_type==event_type)
    if start is not None or end is not None:
        exact=[e.date_qualifier=="exact",e.start_year.is_not(None)]
        between=[e.date_qualifier=="between",e.start_year.is_not(None),e.end_year.is_not(None)]
        before=[e.date_qualifier=="before",e.start_year.is_not(None)]
        after=[e.date_qualifier=="after",e.start_year.is_not(None)]
        circa=[e.date_qualifier=="circa",e.start_year.is_not(None)]
        if start is not None:
            exact.append(e.start_year>=start);between.append(e.end_year>=start)
            before.append(e.start_year>=start);circa.append(e.start_year>=start)
        if end is not None:
            exact.append(e.start_year<=end);between.append(e.start_year<=end)
            after.append(e.start_year<=end);circa.append(e.start_year<=end)
        query=query.filter(or_(and_(*exact),and_(*between),and_(*before),and_(*after),and_(*circa)))
    events=query.options(joinedload(e.origin_article).load_only(Article.id,Article.title,
        Article.slug,Article.status,Article.category_id).joinedload(Article.category),
        joinedload(e.place_entity)).order_by(e.start_year.asc().nulls_last(),
        e.start_month.asc().nulls_first(),e.start_day.asc().nulls_first(),e.id
        ).limit(max_events+1).execution_options(populate_existing=True).all()
    if len(events)>max_events:
        raise TimelineLimit("Слишком много событий для полного сопоставления. Уточните период или вид события.")
    ids=[event.id for event in events]
    # The actual proof fetch is bounded, not a count followed by unbounded eagerload.
    proofs=db.query(EventCitation).filter(EventCitation.event_id.in_(ids),
        EventCitation.event.has(public_event_visibility())).options(joinedload(EventCitation.source)
        ).order_by(EventCitation.event_id,EventCitation.position,EventCitation.id
        ).limit(max_citations+1).execution_options(populate_existing=True).all()
    if len(proofs)>max_citations:
        raise TimelineLimit("Слишком много прямых цитат; уточните выборку.")
    by_id={}
    for proof in proofs:
        by_id.setdefault(proof.event_id,[]).append(proof)
    # Recheck visibility for a publication withdrawn during this request.
    live=set(db.scalars(select(e.id).where(e.id.in_(ids),public_event_visibility())))
    return tuple(PublicTimelineEntry(event,tuple(by_id.get(event.id,())),
        event.date_qualifier!="exact" or event.start_year is None)
        for event in events if event.id in live)
