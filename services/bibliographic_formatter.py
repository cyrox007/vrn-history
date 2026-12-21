"""Read-only, plain-text bibliographic formatting shared by article views."""
from dataclasses import dataclass, field
import re
from urllib.parse import urlsplit


SITE_NAME = "Церковная генеалогия"
RANKS = {
    "reader": "чт.", "subdeacon": "ипод.", "deacon": "диак.", "protodeacon": "протод.",
    "priest": "иер.", "protopriest": "прот.", "monk": "монах", "hierodeacon": "иерод.",
    "archdeacon": "архид.", "hieromonk": "иером.", "abbot": "игум.", "archimandrite": "архим.",
    "bishop": "еп.", "archbishop": "архиеп.", "metropolitan": "митр.",
}
_PAGE_RANGE = re.compile(r"[0-9]+(?:\s*[-–—]\s*[0-9]+)?(?:\s*,\s*[0-9]+(?:\s*[-–—]\s*[0-9]+)?)*")
_ISSUE_NUMBER = re.compile(r"^[0-9]+(?=\s|[./–-]|$)")
_ID_FIELDS = ("title", "publication", "publication_year", "issue", "archive_code", "url")


def _text(value):
    return " ".join(str(value).split()) if value is not None else ""


def _sentences(*values):
    result = ""
    for value in filter(None, values):
        if result:
            result += " " if result.endswith((".", "!", "?", "…")) else ". "
        result += value
    return result


def safe_reference_url(value):
    url = _text(value)
    if not url or any(c.isspace() or ord(c) < 32 or c == "\\" for c in url):
        return None
    try:
        split = urlsplit(url)
        if split.scheme in {"http", "https"} and split.hostname and split.username is None and split.password is None:
            return url
    except ValueError:
        pass
    return None


def format_author_name(author, *, bibliographic=False):
    data = getattr(author, "user_data", None) or {}
    first, middle, last = (_text(data.get(k)) for k in ("firstname", "middlename", "surname"))
    if data.get("is_monk") and first:
        name = f"{first} ({last})" if last else first
    elif bibliographic and last:
        name = " ".join([last, *(f"{part[0]}." for part in (first, middle) if part)])
    else:
        name = " ".join(filter(None, (first, middle, last)))
    if not name:
        return ""
    rank = _text(data.get("church_rank"))
    return f"{name}, {RANKS.get(rank, rank)}" if rank else name


def locator_text(value):
    text = _text(value)
    # Do not reinterpret a folio, an archival shelfmark or a damaged locator.
    return f"С. {text}" if _PAGE_RANGE.fullmatch(text) else text


@dataclass(frozen=True)
class Reference:
    text: str
    url: str | None


def format_reference(
    *, title=None, author=None, publication=None, year=None, issue=None, archive_code=None,
    pages=None, url=None, publication_date=None, access_date=None, short=False,
):
    title, author, container, issue, archive = map(_text, (title, author, publication, issue, archive_code))
    if container.casefold() == title.casefold():
        container = ""
    number = f"№ {issue}" if _ISSUE_NUMBER.match(issue) else issue
    # In archive records, preserve the supplied identifier as one block.
    # A missing repository, city, publisher, part or date is never inferred.
    heading = _sentences(author, title)
    if container:
        heading = f"{heading} // {container}" if heading else container
    if archive:
        # A legacy record may store the archive name in both the title and
        # shelfmark. Keep the more informative supplied form, not both.
        shelfmark = archive.casefold()
        if title and not container and (shelfmark == title.casefold() or shelfmark.startswith(title.casefold() + ".")):
            heading = _sentences(author, archive)
        else:
            heading = f"{heading} // {archive}" if heading and not container else _sentences(heading, archive)
    when = publication_date.strftime("%d.%m.%Y") if publication_date else _text(year)
    text = _sentences(heading, when, number, locator_text(pages))
    safe_url = safe_reference_url(url)
    if safe_url and not short:
        electronic = f"URL: {safe_url}"
        if access_date:
            electronic += f" (дата обращения: {access_date:%d.%m.%Y})"
        text = _sentences(text, electronic)
    if text and not text.endswith((".", "!", "?", "…")):
        text += "."
    return Reference(text, safe_url)


def source_reference(source, *, pages=None, short=False):
    return format_reference(
        title=source.title, publication=source.publication, year=source.publication_year,
        issue=source.issue, archive_code=source.archive_code, pages=pages, url=source.url, short=short,
    )


def article_reference(article, url, access_date):
    return format_reference(
        title=article.title, author=format_author_name(article.author, bibliographic=True),
        publication=SITE_NAME, publication_date=article.created_at, url=url, access_date=access_date,
    )


def _identity(source):
    return tuple(_text(getattr(source, key, None)) for key in _ID_FIELDS)


def _identifiable(source):
    return bool(safe_reference_url(source.url) or _text(source.archive_code)
                or (source.publication and source.publication_year and source.issue))


@dataclass
class BibliographyEntry:
    reference: Reference
    locators: dict[tuple[str, str], None] = field(default_factory=dict)
    source_id: int | None = None

    def add(self, pages, note):
        detail = (locator_text(pages), (note or "").strip())
        if any(detail):
            self.locators.setdefault(detail, None)


def article_bibliography(sources, citations, *, legacy_source_ids=None):
    """Deduplicate by canonical ID, preserving legacy rows unless reliably paired."""
    known = {}
    candidates = {}
    for citation in citations:
        source = citation.source
        key = ("canonical", source.id)
        identity = _identity(source)
        known.setdefault(identity, set()).add(key)
        group = candidates.setdefault(key, BibliographyEntry(source_reference(source), source_id=source.id))
        group.add(citation.pages, citation.note)

    ordered = {}
    for source in sources:
        identity = _identity(source)
        matching = known.get(identity, ())
        detail = (locator_text(source.pages), (source.note or "").strip())
        if len(matching) == 1 and (_identifiable(source) or detail in candidates[next(iter(matching))].locators):
            key = next(iter(matching))
            group = candidates[key]
        else:
            key = ("legacy", identity) if _identifiable(source) and not matching else ("row", source.id)
            group = ordered.get(key) or BibliographyEntry(source_reference(source), source_id=(legacy_source_ids or {}).get(source.id))
        group.add(source.pages, source.note)
        ordered.setdefault(key, group)
    for key, group in candidates.items():
        ordered.setdefault(key, group)
    return list(ordered.values())
