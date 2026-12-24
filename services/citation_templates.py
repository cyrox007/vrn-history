"""Plain-text templates for the citation of the site article itself."""
import re

from sqlalchemy import func, select

from components.models.citation_template import CitationTemplateVersion


DEFAULT_NAME = "Исходный формат сайта"
NEW_VERSION_NAME = "Изменение шаблона"
EXAMPLE_PATTERN = (
    "[[{author} ]]{title} // {site}[[. {published_on}]]. URL: {url}"
    "[[ (дата обращения: {accessed_on})]]."
)
FIELDS = {
    "author": "Автор",
    "title": "Заголовок",
    "site": "Название сайта",
    "category": "Раздел",
    "published_on": "Дата публикации",
    "publication_year": "Год публикации",
    "url": "Адрес статьи",
    "accessed_on": "Дата обращения",
}
_FIELD = re.compile(r"\{([a-z_]+)\}")
_OPTIONAL = re.compile(r"\[\[(.*?)\]\]", re.DOTALL)


def _fields(text):
    names = set(_FIELD.findall(text))
    literal = _FIELD.sub("", text)
    if any(marker in literal for marker in ("{", "}", "[[", "]]")):
        raise ValueError("Проверьте скобки в шаблоне.")
    unknown = names - FIELDS.keys()
    if unknown:
        raise ValueError("Неизвестные поля: " + ", ".join(sorted(unknown)))
    return names


def validate_pattern(pattern):
    if not pattern.strip() or len(pattern) > 2000 or "\x00" in pattern:
        raise ValueError("Введите шаблон длиной до 2000 символов.")
    required = _fields(_OPTIONAL.sub("", pattern))
    if not {"title", "url"} <= required:
        raise ValueError("Включите {title} и {url} в обязательную часть шаблона.")
    for optional in _OPTIONAL.findall(pattern):
        if not _fields(optional):
            raise ValueError("В каждом необязательном фрагменте должно быть хотя бы одно поле.")


def render_pattern(pattern, values):
    def substitute(text):
        return _FIELD.sub(lambda match: values[match[1]], text)

    # Substitute each fragment once so braces in article metadata stay literal.
    parts = _OPTIONAL.split(pattern)
    rendered = [
        substitute(part) if index % 2 == 0 or all(values[name] for name in _FIELD.findall(part)) else ""
        for index, part in enumerate(parts)
    ]
    return " ".join("".join(rendered).split())


def active_version(db):
    return db.scalar(select(CitationTemplateVersion).order_by(CitationTemplateVersion.id.desc()).limit(1))


def active_pattern(db):
    return db.scalar(select(CitationTemplateVersion.pattern).order_by(CitationTemplateVersion.id.desc()).limit(1))


def publish_version(db, *, name, pattern, author, base_version, restored_from=None):
    if db.get_bind().dialect.name == "postgresql":
        db.execute(select(func.pg_advisory_xact_lock(func.hashtext("vrn:citation-template"))))
    current = active_version(db)
    if (current.id if current else 0) != base_version:
        raise ValueError("Шаблон уже изменён. Обновите страницу перед сохранением.")

    if restored_from is not None:
        previous = db.get(CitationTemplateVersion, restored_from) if restored_from else None
        if restored_from and previous is None:
            raise LookupError("Версия не найдена.")
        name, pattern = (previous.name, previous.pattern) if previous else (DEFAULT_NAME, None)
    else:
        # Номер и момент сохранения уже хранит и показывает история версий.
        # Явные имена старых клиентов остаются совместимыми.
        name = name or NEW_VERSION_NAME
        if not 1 <= len(name) <= 120 or "\x00" in name:
            raise ValueError("Введите название версии длиной до 120 символов.")
        validate_pattern(pattern)

    version = CitationTemplateVersion(
        name=name, pattern=pattern, author=author, restored_from=restored_from,
    )
    db.add(version)
    return version
