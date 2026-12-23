"""Read-only, plain-text bibliographic formatting shared by article views."""
from dataclasses import dataclass, field
import re

from services.citation_templates import render_pattern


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


# An intentionally conservative HTTP(S) URL policy; exactly the same expression
# is used in Python and PostgreSQL. Trim only outer ASCII spaces on both paths.
_URI_OCTET = r"(?:25[0-5]|2[0-4][0-9]|1[0-9]{2}|[1-9]?[0-9])"
_URI_IPV4 = rf"(?:{_URI_OCTET}\.){{3}}{_URI_OCTET}"
_URI_HEXTET = r"[0-9A-Fa-f]{1,4}"


def _ipv6_forms():
    """Enumerate RFC 4291 full, compressed, and IPv4-embedded forms."""
    group = lambda n: ":".join([_URI_HEXTET] * n)
    yield group(8)
    yield group(6) + ":" + _URI_IPV4
    for left in range(8):
        for right in range(8 - left):
            yield group(left) + "::" + group(right)
    for left in range(6):
        for right in range(6 - left):
            yield group(left) + "::" + (group(right) + ":" if right else "") + _URI_IPV4


_URI_IPV6 = r"\[(?:" + "|".join(_ipv6_forms()) + r")\]"
_URI_LETTER = r"[A-Za-z0-9À-ÖØ-öø-ÿĀ-ɏΑ-ωЀ-ӿ一-鿿]"
_URI_LABEL = rf"{_URI_LETTER}(?:(?:{_URI_LETTER}|-){{0,61}}{_URI_LETTER})?"
# A malformed all-numeric IPv4 lookalike is not treated as a DNS hostname.
_URI_DNS = rf"(?!(?:[0-9]+\.){{3}}[0-9]+(?=[:/?#]|$)){_URI_LABEL}(?:\.{_URI_LABEL})*\.?"
_URI_PORT = r"(?:[0-9]{1,4}|[0-5][0-9]{4}|6[0-4][0-9]{3}|65[0-4][0-9]{2}|655[0-2][0-9]|6553[0-5])"
_URI_SUFFIX = r"(?:[/?#][^\x01-\x20\x7f-\x9f\\   -​ -  ⁠　﻿]*)?"
DIGITAL_COPY_PATTERN = rf"\A[Hh][Tt][Tt][Pp][Ss]?://(?:{_URI_IPV6}|{_URI_IPV4}|{_URI_DNS})(?::{_URI_PORT})?{_URI_SUFFIX}\Z"
_DIGITAL_COPY = re.compile(DIGITAL_COPY_PATTERN)


def safe_reference_url(value):
    url = str(value).strip(" ") if value is not None else ""
    if not url or "\x00" in url:
        return None
    return url if _DIGITAL_COPY.fullmatch(url) else None


@dataclass(frozen=True)
class AuthorName:
    first: str
    middle: str
    surname: str
    rank: str
    is_monk: bool

    @property
    def monastic_name(self) -> str:
        if not self.is_monk or not self.first:
            return ""
        return f"{self.first} ({self.surname})" if self.surname else self.first

    @property
    def given_names(self) -> tuple[str, ...]:
        if self.monastic_name:
            return (self.first,)
        return tuple(filter(None, (self.first, self.middle)))


def author_name_parts(author) -> AuthorName | None:
    data = getattr(author, "user_data", None) or {}
    first, middle, last = (_text(data.get(k)) for k in ("firstname", "middlename", "surname"))
    if not any((first, middle, last)):
        return None
    rank = _text(data.get("church_rank"))
    return AuthorName(first, middle, last, RANKS.get(rank, rank), bool(data.get("is_monk")))


def format_author_name(author, *, bibliographic=False):
    parts = author_name_parts(author)
    if parts is None:
        return ""
    if parts.monastic_name:
        name = parts.monastic_name
    elif bibliographic and parts.surname:
        name = " ".join([parts.surname, *(f"{part[0]}." for part in parts.given_names)])
    else:
        name = " ".join(filter(None, (parts.first, parts.middle, parts.surname)))
    return f"{name}, {parts.rank}" if parts.rank else name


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


def article_reference(article, url, access_date, *, pattern=None):
    if pattern is not None:
        author = format_author_name(article.author, bibliographic=True)
        published = article.created_at
        safe_url = safe_reference_url(url)
        values = {
            "author": author,
            "title": _text(article.title),
            "site": SITE_NAME,
            "category": _text(getattr(getattr(article, "category", None), "name", None)),
            "published_on": f"{published:%d.%m.%Y}" if published else "",
            "publication_year": str(published.year) if published else "",
            "url": safe_url or "",
            "accessed_on": f"{access_date:%d.%m.%Y}" if access_date else "",
        }
        return Reference(render_pattern(pattern, values), safe_url)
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
    identity_key: tuple | None = None
    source: object | None = None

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
        group = candidates.setdefault(key, BibliographyEntry(source_reference(source), source_id=source.id, identity_key=key, source=source))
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
            group = ordered.get(key) or BibliographyEntry(
                source_reference(source), source_id=(legacy_source_ids or {}).get(source.id),
                identity_key=key, source=source,
            )
        group.add(source.pages, source.note)
        ordered.setdefault(key, group)
    for key, group in candidates.items():
        ordered.setdefault(key, group)
    return list(ordered.values())
