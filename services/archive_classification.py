"""Служебная классификация и отдельное разрешение публичности карточки."""
from sqlalchemy import select
from components.models import ArchiveClassification, ResearchSource
from components.models.archive_classification import DOCUMENT_KINDS, HIERARCHY_FIELDS
from services.admin_audit import stage_activity
from services.archive_pages import _actor

FIELDS = ("kind",) + HIERARCHY_FIELDS


def classification_values(values):
    kind = values.get("kind")
    if not isinstance(kind, str) or kind not in DOCUMENT_KINDS:
        raise ValueError("Выберите вид документа.")
    result = {"kind": kind}
    for key in HIERARCHY_FIELDS:
        value = values.get(key) or ""
        if not isinstance(value, str) or "\x00" in value:
            raise ValueError("Некорректное поле архивного описания.")
        value = " ".join(value.split())
        if len(value) > (120 if key == "repository" else 80):
            raise ValueError("Поле архивного описания слишком длинное.")
        result[key] = value or None
    return result


def save_classification(db, actor_id, source_id, values, *, expected_version):
    values = classification_values(values)
    if type(expected_version) is not int or expected_version < 0:
        raise ValueError("Некорректная версия описания.")
    actor = _actor(db, actor_id)
    if db.get(ResearchSource, source_id) is None:
        raise ValueError("Источник не найден.")
    row = db.scalar(select(ArchiveClassification).where(ArchiveClassification.source_id == source_id)
                    .with_for_update().execution_options(populate_existing=True))
    if (row.version if row else 0) != expected_version:
        raise ValueError("Описание изменилось. Обновите страницу.")
    if row and all(getattr(row, key) == value for key, value in values.items()):
        return False
    if row is None:
        row = ArchiveClassification(source_id=source_id, version=1, **values)
        db.add(row)
    else:
        for key, value in values.items():
            setattr(row, key, value)
        row.version += 1
    db.flush()
    stage_activity(db_session=db, user_id=actor.id, username=actor.username,
                   action="archive.source.classify", entity_type="research_source",
                   entity_id=source_id, description="Изменение классификации архивного документа",
                   changes={"version": row.version, "kind": row.kind})
    return True


def set_document_visibility(db, actor_id, source_id, *, public, expected_version):
    """Разрешение библиографической карточки независимо от научных утверждений."""
    if type(public) is not bool or type(expected_version) is not int:
        raise ValueError("Некорректная версия или состояние разрешения.")
    actor = _actor(db, actor_id)
    row = db.scalar(select(ArchiveClassification).where(ArchiveClassification.source_id == source_id)
                    .with_for_update().execution_options(populate_existing=True))
    if row is None or row.version != expected_version:
        raise ValueError("Подготовьте классификацию или обновите страницу.")
    if row.is_public == public:
        return False
    row.is_public = public
    row.version += 1
    stage_activity(db_session=db, user_id=actor.id, username=actor.username,
                   action="archive.source.publish" if public else "archive.source.withdraw",
                   entity_type="research_source", entity_id=source_id,
                   description="Изменение самостоятельной публичности архивного документа",
                   changes={"version": row.version, "is_public": public})
    return True
