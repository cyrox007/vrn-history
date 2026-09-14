"""Validation, persistence and public projection for the historical map."""
from dataclasses import dataclass

from sqlalchemy import or_, select
from sqlalchemy.orm import joinedload

from components.models.article import Article
from components.models.historical_entity import HistoricalEntity
from components.models.historical_event import HistoricalEvent
from components.models.historical_geography import (
    GEOGRAPHY_PRECISIONS,
    HistoricalEntityGeography,
)
from components.models.research import ArticleProfile
from services.historical_entities import public_path_for_entity


MAPPABLE_ENTITY_KINDS = ("church", "place")
GEOGRAPHY_PRECISION_CHOICES = (
    ("exact", "Точная точка"),
    ("approximate", "Приблизительно"),
    ("settlement", "В пределах населённого пункта"),
    ("region", "Только район / область"),
)


@dataclass(frozen=True)
class PublicMapPoint:
    entity: HistoricalEntity
    latitude: float
    longitude: float
    label: str | None
    precision: str
    event_count: int
    years: tuple[int, ...]

    @property
    def url(self):
        return public_path_for_entity(self.entity)


def _clean(value, max_length=None):
    value = str(value or "").strip()
    if max_length and len(value) > max_length:
        raise ValueError(f"Значение не должно превышать {max_length} символов.")
    return value or None


def _coordinate(value, label, minimum, maximum):
    raw = _clean(value)
    if raw is None:
        return None
    try:
        number = float(raw.replace(",", "."))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label}: укажите координату числом.") from exc
    if not minimum <= number <= maximum:
        raise ValueError(f"{label}: значение должно быть от {minimum} до {maximum}.")
    return number


def parse_geography_form(form):
    latitude = _coordinate(form.get("latitude"), "Широта", -90, 90)
    longitude = _coordinate(form.get("longitude"), "Долгота", -180, 180)
    if (latitude is None) != (longitude is None):
        raise ValueError("Широта и долгота должны быть указаны вместе.")

    precision = _clean(form.get("precision"), 24) or "approximate"
    if precision not in GEOGRAPHY_PRECISIONS:
        raise ValueError("Неизвестная точность координат.")

    return {
        "latitude": latitude,
        "longitude": longitude,
        "label": _clean(form.get("label"), 255),
        "precision": precision,
    }


def save_entity_geography(db_session, entity_id, payload):
    entity = db_session.get(HistoricalEntity, int(entity_id))
    if entity is None:
        raise ValueError("Историческая сущность не найдена.")
    if entity.kind not in MAPPABLE_ENTITY_KINDS:
        raise ValueError("Координаты доступны только для храмов и мест.")

    geography = entity.geography
    if payload["latitude"] is None and payload["longitude"] is None:
        if geography is not None:
            entity.geography = None
            db_session.flush()
        return None

    if geography is None:
        geography = HistoricalEntityGeography(entity=entity)
        db_session.add(geography)

    geography.latitude = payload["latitude"]
    geography.longitude = payload["longitude"]
    geography.label = payload["label"]
    geography.precision = payload["precision"]
    db_session.flush()
    return geography


def list_admin_map_entities(db_session):
    """Return map-capable entities, including drafts, for editorial management."""
    return (
        db_session.query(HistoricalEntity)
        .filter(HistoricalEntity.kind.in_(MAPPABLE_ENTITY_KINDS))
        .options(
            joinedload(HistoricalEntity.geography),
            joinedload(HistoricalEntity.primary_article),
            joinedload(HistoricalEntity.article_profiles).joinedload(ArticleProfile.article),
        )
        .order_by(HistoricalEntity.kind, HistoricalEntity.canonical_name, HistoricalEntity.id)
        .all()
    )


def _published_profiles(db_session, entity_ids):
    rows = (
        db_session.query(ArticleProfile)
        .join(Article, Article.id == ArticleProfile.article_id)
        .filter(
            ArticleProfile.entity_id.in_(entity_ids),
            Article.status == "published",
        )
        .options(
            joinedload(ArticleProfile.article),
            joinedload(ArticleProfile.entity),
        )
        .order_by(ArticleProfile.entity_id, ArticleProfile.article_id)
        .all()
    )
    result = {}
    for profile in rows:
        current = result.get(profile.entity_id)
        if current is None:
            result[profile.entity_id] = profile
            continue
        if profile.entity and profile.article_id == profile.entity.primary_article_id:
            result[profile.entity_id] = profile
    return result


def get_public_map_points(db_session):
    """Return only geocoded entities backed by at least one published article."""
    published_ids = (
        select(ArticleProfile.entity_id)
        .join(Article, Article.id == ArticleProfile.article_id)
        .where(
            ArticleProfile.entity_id.isnot(None),
            Article.status == "published",
        )
        .distinct()
    )

    entities = (
        db_session.query(HistoricalEntity)
        .join(HistoricalEntityGeography, HistoricalEntityGeography.entity_id == HistoricalEntity.id)
        .filter(
            HistoricalEntity.kind.in_(MAPPABLE_ENTITY_KINDS),
            HistoricalEntity.id.in_(published_ids),
        )
        .options(joinedload(HistoricalEntity.geography))
        .order_by(HistoricalEntity.canonical_name, HistoricalEntity.id)
        .all()
    )
    if not entities:
        return []

    entity_ids = [entity.id for entity in entities]
    profiles = _published_profiles(db_session, entity_ids)
    events = (
        db_session.query(HistoricalEvent)
        .outerjoin(Article, Article.id == HistoricalEvent.origin_article_id)
        .filter(
            HistoricalEvent.place_entity_id.in_(entity_ids),
            or_(
                HistoricalEvent.origin_article_id.is_(None),
                Article.status == "published",
            ),
        )
        .order_by(HistoricalEvent.place_entity_id, HistoricalEvent.start_year, HistoricalEvent.id)
        .all()
    )
    events_by_entity = {entity_id: [] for entity_id in entity_ids}
    for event in events:
        events_by_entity.setdefault(event.place_entity_id, []).append(event)

    points = []
    for entity in entities:
        geography = entity.geography
        years = set()
        profile = profiles.get(entity.id)
        if profile is not None:
            if profile.founded_year:
                years.add(int(profile.founded_year))
            if profile.closed_year:
                years.add(int(profile.closed_year))
        entity_events = events_by_entity.get(entity.id, [])
        for event in entity_events:
            if event.start_year:
                years.add(int(event.start_year))
            if event.end_year:
                years.add(int(event.end_year))

        points.append(
            PublicMapPoint(
                entity=entity,
                latitude=float(geography.latitude),
                longitude=float(geography.longitude),
                label=geography.label,
                precision=geography.precision,
                event_count=len(entity_events),
                years=tuple(sorted(years)),
            )
        )
    return points
