"""Read-only, detached scientific export from published article data."""
from dataclasses import dataclass
from datetime import date, datetime
from hashlib import sha256
import json
import unicodedata

from services.article_footnotes import article_markers, citation_marker_numbers
from services.bibliographic_formatter import (
    SITE_NAME, AuthorName, article_bibliography, article_reference, author_name_parts, format_author_name,
    safe_reference_url, source_reference,
)
from utils.html_sanitizer import sanitize_rich_html


MAX_EXPORT_HTML_BYTES = 2 * 1024 * 1024
MAX_BIBLIOGRAPHIC_RECORDS = 2_000
MAX_BIBLIOGRAPHY_BYTES = 2 * 1024 * 1024


class ExportLimitError(ValueError):
    """The published material is larger than the export budget."""


@dataclass(frozen=True)
class ExportNote:
    citation_key: str
    number: int
    reference: str
    url: str | None
    pages: str
    quote: str
    note: str


@dataclass(frozen=True)
class ExportReference:
    reference: str
    url: str | None
    locators: tuple[tuple[str, str], ...]
    key: str = ""
    title: str = ""
    source_type: str | None = None
    publication: str | None = None
    publication_year: int | None = None
    issue: str | None = None
    archive_code: str | None = None


@dataclass(frozen=True)
class ExportArticle:
    id: int
    slug: str
    title: str
    author: str
    published_on: date | None
    generated_on: date
    canonical_url: str
    html: str
    notes: tuple[ExportNote, ...]
    bibliography: tuple[ExportReference, ...]
    article_reference: str
    cover_url: str | None = None
    machine_author: AuthorName | None = None


def _reference_key(group, article_id):
    # Reuse canonical IDs and the existing grouping identity for legacy data.
    key = group.identity_key
    if key[0] == "canonical":
        return f"vrn-source-{int(key[1])}"
    if key[0] == "row":
        return f"vrn-legacy-{int(article_id)}-{int(key[1])}"
    raw = json.dumps(key[1], ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return "vrn-legacy-" + sha256(raw).hexdigest()


def prepare_article_export(
    article, canonical_url, *, generated_on=None, cover_url=None, include_content=True, citation_pattern=None,
):
    """Consume only a detached public ArticleSchema, without queries or writes."""
    if article is None or article.status != "published":
        raise ValueError("Экспорт доступен только для опубликованной статьи.")
    content = (article.content or "") if include_content else ""
    if len(content) > MAX_EXPORT_HTML_BYTES or len(content.encode("utf-8")) > MAX_EXPORT_HTML_BYTES:
        raise ExportLimitError("Статья слишком велика для синхронного экспорта.")
    if len(article.sources) + len(article.citations) > MAX_BIBLIOGRAPHIC_RECORDS:
        raise ExportLimitError("В статье слишком много библиографических записей.")
    annotation_size = 0
    for row in (*article.sources, *article.citations):
        for value in (getattr(row, "note", None), getattr(row, "quote", None)):
            if value:
                if len(value) > MAX_BIBLIOGRAPHY_BYTES:
                    raise ExportLimitError("Научные примечания слишком велики для экспорта.")
                annotation_size += len(value.encode("utf-8"))
                if annotation_size > MAX_BIBLIOGRAPHY_BYTES:
                    raise ExportLimitError("Научные примечания слишком велики для экспорта.")
    generated = generated_on or date.today()
    url = safe_reference_url(canonical_url) or ""
    published = article.created_at.date() if isinstance(article.created_at, datetime) else article.created_at
    html = sanitize_rich_html(content, preserve_anchors=True) if include_content else ""
    citations = {citation.citation_key: citation for citation in article.citations}
    numbers = citation_marker_numbers(article_markers(html), citations) if include_content else {}
    notes = []
    for key, number in numbers.items():
        citation = citations[key]
        ref = source_reference(citation.source, pages=citation.pages)
        notes.append(ExportNote(key, number, ref.text, ref.url, citation.pages or "",
                                citation.quote or "", citation.note or ""))
    bibliography = []
    for group in article_bibliography(article.sources, article.citations):
        source = group.source
        bibliography.append(ExportReference(
            reference=group.reference.text, url=group.reference.url, locators=tuple(group.locators),
            key=_reference_key(group, article.id), title=source.title, source_type=getattr(source, "source_type", None),
            publication=source.publication, publication_year=source.publication_year,
            issue=source.issue, archive_code=source.archive_code,
        ))
    return ExportArticle(
        id=article.id, slug=article.slug, title=article.title,
        author=format_author_name(article.author), published_on=published, generated_on=generated,
        canonical_url=url, html=html, notes=tuple(notes), bibliography=tuple(bibliography),
        article_reference=article_reference(article, url, generated, pattern=citation_pattern).text,
        cover_url=cover_url,
        machine_author=author_name_parts(article.author),
    )


@dataclass(frozen=True)
class _Record:
    key: str
    category: str
    title: str
    author: AuthorName | None = None
    year: int | None = None
    publication: str | None = None
    issue: str | None = None
    url: str | None = None
    accessed_on: date | None = None
    published_on: date | None = None
    note: str | None = None


def _source_record(source):
    details = []
    if source.archive_code:
        details.append(f"Архивный шифр: {source.archive_code}")
    # The canonical source has no publication-wide pagination. Legacy
    # ArticleSource.pages and ArticleCitation.pages describe cited locations.
    for locator, note in source.locators:
        if locator:
            detail = " — ".join(filter(None, (locator, note)))
            details.append(f"Локатор цитирования: {detail}")
        elif note:
            details.append(f"Примечание к цитате: {note}")
    return _Record(
        key=source.key, category=source.source_type or "other", title=source.title, year=source.publication_year,
        publication=source.publication, issue=source.issue,
        url=safe_reference_url(source.url), note="; ".join(dict.fromkeys(details)) or None,
    )


def _one_line(value):
    """Prohibit field injection without losing readable multiline provenance."""
    return " ".join("".join(
        " " if ch.isspace() or unicodedata.category(ch) in {"Cc", "Cs"} else ch
        for ch in str(value)
    ).split())


_LATEX_LITERAL = {
    "\\": r"\textbackslash{}", "{": r"\textbraceleft{}", "}": r"\textbraceright{}",
    "&": r"\&", "%": r"\%", "$": r"\$", "#": r"\#", "_": r"\_",
    "~": r"\textasciitilde{}", "^": r"\textasciicircum{}", '"': r"\textquotedbl{}",
}


def _latex_literal(value):
    return "".join(_LATEX_LITERAL.get(ch, ch) for ch in _one_line(value))


def _bibtex_name_part(value):
    literal = _latex_literal(value)
    # Protect a single structured component rather than bracing the whole person.
    return "{" + literal + "}" if " " in literal or "," in literal or literal.casefold() == "and" else literal


def _bibtex_author(author):
    family = _bibtex_name_part(author.surname)
    given = " ".join(filter(None, map(_bibtex_name_part, author.given_names)))
    # A leading comma explicitly keeps the family part empty in BibTeX.
    return f"{family}, {given}" if given else family


def _ris_author(author):
    family = _one_line(author.surname)
    given = " ".join(filter(None, map(_one_line, author.given_names)))
    return f"{family}, {given}" if given else family


def _author_note(author):
    if author is None:
        return None
    details = []
    if author.monastic_name:
        details.append(f"Монашеское имя: {author.monastic_name}")
        if author.middle:
            details.append(f"Отчество по профилю: {author.middle}")
    if author.rank:
        details.append(f"Церковный сан: {author.rank}")
    return "; ".join(details) or None


def _bibtex(record):
    kind = "article" if record.category == "publication" and record.publication and record.issue else "misc"
    publisher_field = "journal" if kind == "article" else "howpublished"
    fields = (
        ("title", record.title), ("year", record.year),
        (publisher_field, record.publication), ("number", record.issue), ("url", record.url),
        ("urldate", record.accessed_on.isoformat() if record.accessed_on else None),
        ("note", record.note),
    )
    lines = [f"@{kind}{{{record.key},"]
    if record.author is not None and (author := _bibtex_author(record.author)):
        lines.append(f"  author = {{{author}}},")
    for field, value in fields:
        if value is not None and _one_line(value):
            lines.append(f"  {field} = {{{_latex_literal(value)}}},")
    return "\n".join([*lines, "}"])


def _ris(record):
    kind = {"article": "ELEC", "web": "ELEC", "archive": "GEN"}.get(record.category, "GEN")
    if record.category == "publication" and record.publication and record.issue:
        kind = "JOUR"
    lines = [f"TY  - {kind}", f"ID  - {record.key}"]
    fields = (
        ("TI", record.title), ("AU", _ris_author(record.author) if record.author else None), ("PY", record.year),
        ("JO" if kind == "JOUR" else "T2", record.publication),
        ("IS", record.issue), ("UR", record.url),
        ("DA", record.published_on.strftime("%Y/%m/%d") if record.published_on else None),
        ("Y2", record.accessed_on.strftime("%Y/%m/%d") if record.accessed_on else None),
    )
    lines.extend(f"{field}  - {_one_line(value)}" for field, value in fields if value is not None and _one_line(value))
    if record.note:
        lines.append(f"N1  - {_one_line(record.note)}")
    return "\n".join([*lines, "ER  -"])


def _serialize(records, format):
    render = {"bib": _bibtex, "bibtex": _bibtex, "ris": _ris}.get(format)
    if render is None:
        raise ValueError("Недопустимый формат библиографии.")
    chunks = []
    total = 0
    for record in records:
        chunk = (render(record) + "\n\n").encode("utf-8")
        total += len(chunk)
        if total > MAX_BIBLIOGRAPHY_BYTES:
            raise ExportLimitError("Файл библиографии превысил допустимый размер.")
        chunks.append(chunk)
    return b"".join(chunks)


def article_bibliography_export(export, format, *, sources=False):
    if sources:
        return _serialize((_source_record(source) for source in export.bibliography), format)
    return _serialize((_Record(
        key=f"vrn-article-{int(export.id)}", category="article", title=export.title, author=export.machine_author,
        note=_author_note(export.machine_author),
        year=export.published_on.year if export.published_on else None,
        publication=SITE_NAME, url=safe_reference_url(export.canonical_url),
        accessed_on=export.generated_on, published_on=export.published_on,
    ),), format)


def public_source_bibliography_export(source, format):
    """Only call with the compact source from get_public_source, never an ORM row."""
    ref = ExportReference(
        reference=source["reference"], url=safe_reference_url(source.get("url")), locators=(),
        key=f"vrn-source-{int(source['id'])}", title=source["title"],
        source_type=source.get("source_type"), publication=source.get("publication"),
        publication_year=source.get("publication_year"), issue=source.get("issue"),
        archive_code=source.get("archive_code"),
    )
    return _serialize((_source_record(ref),), format)
