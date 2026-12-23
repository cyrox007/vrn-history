"""Validation and persistence for structured article research data."""
from datetime import datetime
from sqlalchemy import select
from urllib.parse import urlparse

from components.models.article import Article
from components.models.historical_entity import HistoricalEntity
from components.models.research import (
    ARTICLE_KINDS, RELATION_TYPES, ArticleProfile, ArticleRelation, ArticleSource,
)
from services.historical_entities import profile_entity_kind, sync_profile_entity
from services.research_sources import sync_article_citations


KIND_CHOICES = (
    ("article", "Обычная статья"),
    ("person", "Персона"),
    ("temple", "Храм"),
)
RELATION_CHOICES = (
    ("served_at", "Служил в"),
    ("associated_with", "Связан с"),
    ("relative", "Родственник"),
    ("mentioned_with", "Упоминается вместе"),
    ("dedicated_to", "Посвящён"),
    ("located_in", "Находится в"),
)
PROFILE_FIELDS = (
    "kind", "alternate_names", "birth_date", "death_date", "church_rank",
    "secular_name", "location", "founded_year", "closed_year", "current_state",
)
SOURCE_FIELDS = (
    "source_title", "source_publication", "source_year", "source_issue",
    "source_pages", "source_archive_code", "source_url", "source_note",
    "source_citation_key", "source_quote",
)
RELATION_FIELDS = ("relation_target_id", "relation_type", "relation_note")
_ENTITY_ID_UNSET = object()


def _clean(value, max_length=None):
    value = (value or "").strip()
    if max_length and len(value) > max_length:
        raise ValueError(f"Значение не должно превышать {max_length} символов.")
    return value or None


def _date(value, label):
    value = _clean(value)
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError as exc:
        raise ValueError(f"{label}: используйте формат ГГГГ-ММ-ДД.") from exc


def _year(value, label):
    value = _clean(value)
    if not value:
        return None
    try:
        year = int(value)
    except ValueError as exc:
        raise ValueError(f"{label}: укажите год числом.") from exc
    if year < 1 or year > 2100:
        raise ValueError(f"{label}: год должен быть от 1 до 2100.")
    return year


def _rows(form, fields, limit=50):
    columns = [form.getlist(field) for field in fields]
    count = max((len(column) for column in columns), default=0)
    if limit is not None and count > limit:
        raise ValueError(f"Допускается не более {limit} источников или связей.")
    return [
        {
            field: columns[index][row] if row < len(columns[index]) else ""
            for index, field in enumerate(fields)
        }
        for row in range(count)
    ]


def parse_research_form(form):
    kind = _clean(form.get("profile_kind"), 24) or "article"
    if kind not in ARTICLE_KINDS:
        raise ValueError("Неизвестный тип паспорта.")

    profile = {
        "kind": kind,
        "alternate_names": _clean(form.get("alternate_names")),
        "birth_date": _date(form.get("birth_date"), "Дата рождения"),
        "death_date": _date(form.get("death_date"), "Дата смерти"),
        "church_rank": _clean(form.get("church_rank"), 120),
        "secular_name": _clean(form.get("secular_name"), 255),
        "location": _clean(form.get("location"), 255),
        "founded_year": _year(form.get("founded_year"), "Год основания"),
        "closed_year": _year(form.get("closed_year"), "Год закрытия"),
        "current_state": _clean(form.get("current_state"), 120),
    }
    if profile["birth_date"] and profile["death_date"] and profile["death_date"] < profile["birth_date"]:
        raise ValueError("Дата смерти не может быть раньше даты рождения.")
    if profile["founded_year"] and profile["closed_year"] and profile["closed_year"] < profile["founded_year"]:
        raise ValueError("Год закрытия не может быть раньше года основания.")

    sources = []
    for row in _rows(form, SOURCE_FIELDS, limit=200):
        if not any(_clean(value) for name, value in row.items() if name != "source_citation_key"):
            continue
        url = _clean(row["source_url"], 500)
        parsed_url = urlparse(url) if url else None
        if parsed_url and (parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc):
            raise ValueError("Ссылка источника должна начинаться с http:// или https://.")
        sources.append({
            "citation_key": _clean(row["source_citation_key"], 36),
            "quote": _clean(row["source_quote"], 4000),
            "title": (
                _clean(row["source_title"], 255)
                or _clean(row["source_publication"], 255)
                or _clean(row["source_archive_code"], 160)
                or "Источник"
            ),
            "publication": _clean(row["source_publication"], 255),
            "publication_year": _year(row["source_year"], "Год публикации"),
            "issue": _clean(row["source_issue"], 80),
            "pages": _clean(row["source_pages"], 80),
            "archive_code": _clean(row["source_archive_code"], 160),
            "url": url,
            "note": _clean(row["source_note"]),
        })

    relations = []
    seen = set()
    for row in _rows(form, RELATION_FIELDS):
        target = _clean(row["relation_target_id"])
        relation_type = _clean(row["relation_type"], 40)
        if not target and not relation_type and not _clean(row["relation_note"]):
            continue
        try:
            target_id = int(target)
        except (TypeError, ValueError) as exc:
            raise ValueError("Для связи выберите существующую статью.") from exc
        if relation_type not in RELATION_TYPES:
            raise ValueError("Для связи выберите корректный тип.")
        key = (target_id, relation_type)
        if key in seen:
            continue
        seen.add(key)
        relations.append({
            "related_article_id": target_id,
            "relation_type": relation_type,
            "note": _clean(row["relation_note"], 255),
        })
    return {"profile": profile, "sources": sources, "relations": relations}


def _apply_requested_entity(db_session, profile, requested_entity_id, *, actor=None):
    """Used by revision restore/future merge UI, not by the legacy form itself."""
    if requested_entity_id in (None, ""):
        profile.entity = None
        return
    try:
        entity_id = int(requested_entity_id)
    except (TypeError, ValueError) as exc:
        raise ValueError("Некорректная историческая сущность в версии статьи.") from exc
    entity = db_session.get(HistoricalEntity, entity_id)
    if actor is not None and not actor.is_admin and profile.entity_id != entity_id:
        from services.historical_access import entity_visible
        entity = db_session.scalar(select(HistoricalEntity).where(
            HistoricalEntity.id == entity_id, entity_visible(actor)))
    if entity is None:
        raise ValueError("Историческая сущность из версии статьи больше не существует.")
    expected_kind = profile_entity_kind(profile.kind)
    if expected_kind != entity.kind:
        raise ValueError("Тип исторической сущности не соответствует паспорту статьи.")
    profile.entity = entity


def sync_article_research(db_session, article, payload, *, actor=None):
    from services.historical_access import article_visible

    # До изменения связей проверяем доступность всех новых целей одним запросом.
    # Уже записанная связь может стать закрытой без изменения самой статьи:
    # разрешаем сохранить её неизменной, но не создавать/менять закрытую связь.
    target_ids = {row["related_article_id"] for row in payload["relations"]}
    existing = {(r.related_article_id, r.relation_type, _clean(r.note)): r
                for r in article.outgoing_relations}
    preserved = set()
    scope = article_visible(actor) if actor is not None else Article.status != "deleted"
    valid_ids = set(db_session.scalars(
        select(Article.id).where(Article.id.in_(target_ids), scope)
    )) if target_ids else set()
    for relation in payload["relations"]:
        if relation["related_article_id"] == article.id:
            raise ValueError("Статья не может быть связана сама с собой.")
        if relation["related_article_id"] not in valid_ids:
            key = (relation["related_article_id"], relation["relation_type"], _clean(relation.get("note")))
            original = existing.get(key)
            if actor is None or actor.is_admin or original is None:
                raise ValueError("Связанная статья не найдена или недоступна.")
            preserved.add(original)
    if article.profile is None:
        article.profile = ArticleProfile()

    profile_data = dict(payload["profile"])
    requested_entity_id = profile_data.pop("entity_id", _ENTITY_ID_UNSET)
    for field, value in profile_data.items():
        setattr(article.profile, field, value)

    if requested_entity_id is not _ENTITY_ID_UNSET:
        _apply_requested_entity(db_session, article.profile, requested_entity_id, actor=actor)

    # Person/temple passports automatically receive a stable research identity.
    # Ordinary articles remain unlinked. This happens before the transaction is
    # committed, so an entity cannot be created without its article save.
    sync_profile_entity(db_session, article, article.profile)

    article.sources.clear()
    article.sources.extend(
        ArticleSource(position=position, **{
            key: value for key, value in source.items() if key not in {"citation_key", "quote"}
        })
        for position, source in enumerate(payload["sources"])
    )
    # Keep the legacy article_sources projection for current templates while the
    # normalized layer becomes authoritative for reuse and future fact-level refs.
    sync_article_citations(db_session, article, payload["sources"])

    # Закрытая неизменившаяся связь сохраняется именно прежней записью:
    # не переписываем даже историческое форматирование комментария.
    for original in list(article.outgoing_relations):
        if original not in preserved:
            article.outgoing_relations.remove(original)
    db_session.flush()
    for relation in payload["relations"]:
        if relation["related_article_id"] in valid_ids:
            article.outgoing_relations.append(ArticleRelation(**relation))


def build_research_form_context(db_session, article=None, form=None, *, actor=None):
    stored = article.profile if article else None
    if form is not None:
        profile = {
            "kind": form.get("profile_kind", "article"),
            **{
                field: form.get(field, "")
                for field in PROFILE_FIELDS if field != "kind"
            },
        }
        sources = _rows(form, SOURCE_FIELDS, limit=None) or [{}]
        relations = _rows(form, RELATION_FIELDS, limit=None) or [{}]
    else:
        profile = {
            "kind": stored.kind if stored else "article",
            **{
                field: (
                    getattr(stored, field).isoformat()
                    if (
                        stored
                        and field in {"birth_date", "death_date"}
                        and getattr(stored, field)
                    )
                    else getattr(stored, field, "") or ""
                )
                for field in PROFILE_FIELDS if field != "kind"
            },
        }
        normalized = {citation.position: citation for citation in article.citations} if article else {}
        sources = [
            {
                "source_citation_key": normalized[source.position].citation_key if source.position in normalized else "",
                "source_quote": (normalized[source.position].quote or "") if source.position in normalized else "",
                "source_title": source.title or "",
                "source_publication": source.publication or "",
                "source_year": source.publication_year or "",
                "source_issue": source.issue or "",
                "source_pages": source.pages or "",
                "source_archive_code": source.archive_code or "",
                "source_url": source.url or "",
                "source_note": source.note or "",
            }
            for source in (article.sources if article else ())
        ] or [{}]
        relations = [
            {
                "relation_target_id": relation.related_article_id,
                "relation_type": relation.relation_type,
                "relation_note": relation.note or "",
            }
            for relation in (article.outgoing_relations if article else ())
        ] or [{}]

    # Select2 загружает варианты по запросу. В HTML нужны только уже выбранные
    # статьи, чтобы форма не тащила в браузер весь каталог из тысяч записей.
    selected_ids = set()
    for relation in relations:
        try:
            selected_ids.add(int(relation.get("relation_target_id") or 0))
        except (TypeError, ValueError):
            continue
    selected_ids.discard(0)
    selected_titles = {}
    if selected_ids:
        from services.historical_access import article_visible
        scope = article_visible(actor) if actor is not None else Article.status != "deleted"
        selected_titles = dict(
            db_session.query(Article.id, Article.title)
            .filter(Article.id.in_(selected_ids), scope)
            .all()
        )
    for relation in relations:
        try:
            target_id = int(relation.get("relation_target_id") or 0)
        except (TypeError, ValueError):
            target_id = 0
        relation["relation_target_title"] = selected_titles.get(target_id, "")
        if actor is not None and not actor.is_admin and target_id and not relation["relation_target_title"]:
            # Сохраняем существующую ссылку без раскрытия названия закрытой статьи.
            relation["relation_target_title"] = "Недоступная связанная статья"

    entity = stored.entity if stored else None
    return {
        "research": {
            "profile": profile,
            "entity": (
                {
                    "id": entity.id,
                    "kind": entity.kind,
                    "name": entity.canonical_name,
                    "slug": entity.slug,
                }
                if entity is not None else None
            ),
            "sources": sources,
            "relations": relations,
            "kind_choices": KIND_CHOICES,
            "relation_choices": RELATION_CHOICES,
        }
    }

