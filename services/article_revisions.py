from __future__ import annotations

import difflib
import os
from copy import deepcopy
from datetime import date, datetime

from bs4 import BeautifulSoup

from components.models.article import Article
from components.models.article_revision import ArticleRevision
from components.models.category import Category
from components.models.tags import Tag
from services.research_data import sync_article_research
from setting import config
from utils.html_sanitizer import sanitize_rich_html


SNAPSHOT_SCHEMA = 1
CORE_FIELDS = (
    "title", "content", "slug", "category_id", "status", "preview_image",
    "commemoration_date", "commemoration_type",
)
PROFILE_FIELDS = (
    "kind", "alternate_names", "birth_date", "death_date", "church_rank",
    "secular_name", "location", "founded_year", "closed_year", "current_state",
    "entity_id",
)
FIELD_LABELS = {
    "title": "Заголовок",
    "slug": "Slug",
    "category_id": "Раздел",
    "status": "Статус",
    "preview_image": "Превью",
    "commemoration_date": "Дата поминовения",
    "commemoration_type": "Тип поминовения",
    "tags": "Теги",
    "profile": "Паспорт материала",
    "sources": "Источники",
    "relations": "Связи",
}
REASON_LABELS = {
    "baseline": "Исходное состояние",
    "create": "Создание",
    "update": "Сохранение",
    "delete": "Удаление",
    "pre_restore": "До восстановления",
    "restore": "Восстановление версии",
}


def _json_value(value):
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return value


def article_version(article):
    return article.updated_at.isoformat() if article and article.updated_at else None


def snapshot_article(article):
    if article is None:
        raise ValueError("Статья не найдена")

    core = {field: _json_value(getattr(article, field, None)) for field in CORE_FIELDS}
    profile = None
    if article.profile is not None:
        profile = {
            field: _json_value(getattr(article.profile, field, None))
            for field in PROFILE_FIELDS
        }

    normalized = {citation.position: citation for citation in article.citations}
    sources = [
        {
            **({"citation_key": normalized[source.position].citation_key,
                "quote": normalized[source.position].quote}
               if source.position in normalized else {}),
            "title": source.title,
            "publication": source.publication,
            "publication_year": source.publication_year,
            "issue": source.issue,
            "pages": source.pages,
            "archive_code": source.archive_code,
            "url": source.url,
            "note": source.note,
        }
        for source in sorted(article.sources, key=lambda item: (item.position, item.id or 0))
    ]
    relations = [
        {
            "related_article_id": relation.related_article_id,
            "relation_type": relation.relation_type,
            "note": relation.note,
        }
        for relation in sorted(
            article.outgoing_relations,
            key=lambda item: (item.relation_type, item.related_article_id, item.id or 0),
        )
    ]

    return {
        "schema": SNAPSHOT_SCHEMA,
        "core": core,
        "tags": sorted({tag.name for tag in article.tags}, key=str.casefold),
        "profile": profile,
        "sources": sources,
        "relations": relations,
    }


def _validate_snapshot(snapshot):
    if not isinstance(snapshot, dict) or snapshot.get("schema") != SNAPSHOT_SCHEMA:
        raise ValueError("Версия статьи имеет неподдерживаемый формат")
    if not isinstance(snapshot.get("core"), dict):
        raise ValueError("Версия статьи повреждена")
    for name in ("tags", "sources", "relations"):
        if not isinstance(snapshot.get(name, []), list):
            raise ValueError("Версия статьи повреждена")
    profile = snapshot.get("profile")
    if profile is not None and not isinstance(profile, dict):
        raise ValueError("Версия статьи повреждена")
    return snapshot


def record_revision(
    db_session,
    article,
    *,
    user_id=None,
    username="unknown",
    reason="update",
    snapshot=None,
    article_version_value=None,
    skip_if_unchanged=True,
):
    data = deepcopy(_validate_snapshot(snapshot)) if snapshot is not None else snapshot_article(article)
    if skip_if_unchanged:
        latest = (
            db_session.query(ArticleRevision)
            .filter(ArticleRevision.article_id == article.id)
            .order_by(ArticleRevision.id.desc())
            .first()
        )
        if latest is not None and latest.snapshot == data:
            return latest

    revision = ArticleRevision(
        article_id=article.id,
        user_id=user_id,
        username=(username or "unknown")[:80],
        reason=(reason or "update")[:32],
        article_version=article_version_value or article_version(article),
        snapshot=data,
        created_at=datetime.utcnow(),
    )
    db_session.add(revision)
    db_session.flush()
    return revision


def list_revisions(db_session, article_id, *, page=1, per_page=50):
    page = max(1, int(page))
    per_page = min(100, max(10, int(per_page)))
    query = db_session.query(ArticleRevision).filter(ArticleRevision.article_id == article_id)
    total = query.order_by(None).count()
    pages = max(1, (total + per_page - 1) // per_page)
    page = min(page, pages)
    rows = (
        query.order_by(ArticleRevision.created_at.desc(), ArticleRevision.id.desc())
        .offset((page - 1) * per_page)
        .limit(per_page)
        .all()
    )
    return rows, total, pages, page


def _parse_date(value, label):
    if not value:
        return None
    try:
        return date.fromisoformat(str(value))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Некорректная дата в версии: {label}") from exc


def restore_snapshot(db_session, article, snapshot, *, actor=None):
    data = _validate_snapshot(deepcopy(snapshot))
    core = data["core"]
    warnings = []

    title = str(core.get("title") or "").strip()
    slug = str(core.get("slug") or "").strip()
    if not title or not slug:
        raise ValueError("В версии отсутствует заголовок или slug")
    duplicate = (
        db_session.query(Article.id)
        .filter(Article.slug == slug, Article.id != article.id)
        .first()
    )
    if duplicate:
        raise ValueError("Нельзя восстановить версию: её slug уже занят другой статьёй")

    category_id = core.get("category_id")
    if category_id is not None and db_session.get(Category, int(category_id)) is None:
        raise ValueError("Нельзя восстановить версию: сохранённый раздел больше не существует")

    article.title = title
    article.content = sanitize_rich_html(str(core.get("content") or ""))
    article.slug = slug
    article.category_id = int(category_id) if category_id is not None else None
    article.status = str(core.get("status") or "draft")[:50]
    article.commemoration_date = _parse_date(core.get("commemoration_date"), "поминовение")
    article.commemoration_type = (str(core.get("commemoration_type") or "").strip() or None)

    preview = str(core.get("preview_image") or "").strip() or None
    if preview:
        preview_path = os.path.join(config.UPLOAD_FOLDER, preview)
        if os.path.isfile(preview_path):
            article.preview_image = preview
        else:
            article.preview_image = None
            warnings.append("Изображение из этой версии отсутствует на диске и не было восстановлено.")
    else:
        article.preview_image = None

    tags = [str(name).strip() for name in data.get("tags", []) if str(name).strip()]
    article.tags = Tag.resolve_many(db_session, ", ".join(tags))

    profile = data.get("profile") or {"kind": "article"}
    research_payload = {
        "profile": {
            "kind": profile.get("kind") or "article",
            "alternate_names": profile.get("alternate_names"),
            "birth_date": _parse_date(profile.get("birth_date"), "рождение"),
            "death_date": _parse_date(profile.get("death_date"), "смерть"),
            "church_rank": profile.get("church_rank"),
            "secular_name": profile.get("secular_name"),
            "location": profile.get("location"),
            "founded_year": profile.get("founded_year"),
            "closed_year": profile.get("closed_year"),
            "current_state": profile.get("current_state"),
        },
        "sources": deepcopy(data.get("sources", [])),
        "relations": deepcopy(data.get("relations", [])),
    }
    if "entity_id" in profile:
        research_payload["profile"]["entity_id"] = profile["entity_id"]
    sync_article_research(db_session, article, research_payload, actor=actor)
    return warnings


def _plain_text(html):
    return BeautifulSoup(html or "", "html.parser").get_text("\n", strip=True)


def _display(value):
    if value is None or value == "":
        return "—"
    if isinstance(value, (list, dict)):
        return value
    return str(value)


def diff_snapshots(left, right, *, max_content_lines=600):
    left = _validate_snapshot(deepcopy(left))
    right = _validate_snapshot(deepcopy(right))
    changes = []

    for field in CORE_FIELDS:
        if field == "content":
            continue
        before = left["core"].get(field)
        after = right["core"].get(field)
        if before != after:
            changes.append({
                "field": field,
                "label": FIELD_LABELS.get(field, field),
                "before": _display(before),
                "after": _display(after),
            })

    for field in ("tags", "profile", "sources", "relations"):
        before = left.get(field)
        after = right.get(field)
        if before != after:
            changes.append({
                "field": field,
                "label": FIELD_LABELS[field],
                "before": _display(before),
                "after": _display(after),
            })

    before_text = _plain_text(left["core"].get("content"))
    after_text = _plain_text(right["core"].get("content"))
    lines = []
    truncated = False
    if before_text != after_text:
        full = list(difflib.unified_diff(
            before_text.splitlines(),
            after_text.splitlines(),
            fromfile="выбранная версия",
            tofile="сравниваемая версия",
            lineterm="",
        ))
        if len(full) > max_content_lines:
            truncated = True
            full = full[:max_content_lines]
        lines = full

    return {
        "changes": changes,
        "content_changed": before_text != after_text,
        "content_diff": "\n".join(lines),
        "content_diff_truncated": truncated,
    }


def reason_label(reason):
    return REASON_LABELS.get(reason, reason or "Версия")

