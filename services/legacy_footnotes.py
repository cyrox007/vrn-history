"""Conservative, explicit backfill of pre-A01.1 citations; never rewrites prose."""
from collections import Counter, defaultdict
from uuid import uuid4
from urllib.parse import urlsplit
from html import unescape
from html.parser import HTMLParser
import json
import re

from sqlalchemy import select

from components.models import Article, ResearchSuggestion
from components.models.article_revision import ArticleRevision
from components.models.research import ArticleSource
from components.models.source import ArticleCitation, ResearchSource
from services.article_revisions import record_revision, snapshot_article
from services.research_extraction import content_hash
from services.research_sources import get_or_create_source
from utils.html_sanitizer import CITATION_KEY_RE

PUBLICATIONS = {
    "ворев": "Воронежские епархиальные ведомости",
    "цв": "Церковные ведомости",
}
PUBLICATION_ALIASES = {**{short: short for short in PUBLICATIONS},
                       **{name.casefold(): short for short, name in PUBLICATIONS.items()}}
PUBLICATION_PATTERN = "|".join(re.escape(name) for name in PUBLICATION_ALIASES)
PERIODICAL = re.compile(rf"\(\s*(?:{PUBLICATION_PATTERN})\b[^()]{{0,180}}\)", re.I)
# У «ВорЕВ» есть отдельные приложения, страницы которых совпадают
# со страницами других частей того же выпуска. Часть не угадываем.
PART = r"(?:ч\.\s*(?P<part>неофиц|офиц)|(?P<supplement>приложение))"
ISSUE = r"(?P<issue>\d+(?:[-–/]\d+)?)"
PERIODICAL_NAME = rf"\(\s*(?P<publication>{PUBLICATION_PATTERN})"
PERIODICAL_LOCATOR = rf"\s*{PART}\.\s*с\.\s*(?P<pages>\d+(?:[-–]\d+)?)\s*\)"
PERIODICAL_DETAILS = re.compile(
    rf"{PERIODICAL_NAME},\s*(?P<year>\d{{4}})\.\s*№\s*{ISSUE}\.{PERIODICAL_LOCATOR}", re.I,
)
PERIODICAL_NUMBER_FIRST = re.compile(
    rf"{PERIODICAL_NAME}\s+№\s*{ISSUE},\s*(?P<year>\d{{4}})\.{PERIODICAL_LOCATOR}", re.I,
)
CATALOG_ISSUE = re.compile(rf"(?:№\s*)?{ISSUE}\s*[.,;]?\s*{PART}\.?")
PART_LABELS = {"офиц": "Ч. офиц.", "неофиц": "Ч. неофиц.", "приложение": "Приложение"}
INLINE_BOUNDARY = re.compile(
    r"(?:\s|&(?:nbsp|#160|#x[aA]0|#8239|#x202[fF]);|"
    r"</?(?:b|strong|em|i|u|s|span)(?:\s[^<>]*)?>)*", re.I,
)
NUMBER = re.compile(r"\[\d{1,4}\]")
ARCHIVE = re.compile(r"\([^()]{0,100}\b(?:ГАВО|ГАРФ|РГИА|РГАДА)\b[^()]{0,160}\)", re.I)
EXACT = re.compile(r"\([^()]{4,220}\b[Сс]\.\s*\d+(?:[-–]\d+)?\s*\)")
VOID = frozenset("area base br col embed hr img input link meta param source track wbr".split())
SKIP = frozenset({"a", "pre", "code", "script", "style", "template", "textarea", "sup"})
VERSION = "legacy-footnotes-v1"
BEFORE, AFTER = "legacy_notes_before", "legacy_notes_after"


def _norm(s):
    return " ".join((s or "").casefold().replace("–", "-").split())


class _Scan(HTMLParser):
    def __init__(self, html):
        super().__init__(convert_charrefs=False)
        self.html = html
        self.lines = [0] + [m.end() for m in re.finditer("\n", html)]
        self.stack = []
        self.segments = []
        self.baseline = []
        self.linked_labels = []
        self.markers = {}
        self.feed(html)
        self.close()

    def handle_starttag(self, name, attrs):
        if name not in VOID:
            line, col = self.getpos()
            start = self.lines[line - 1] + col
            attrs = dict(attrs)
            if name == "sup" and attrs.get("data-citation-key"):
                self.markers[start] = attrs["data-citation-key"]
            self.stack.append((name, attrs, start, []))

    def handle_startendtag(self, name, attrs):
        pass

    def handle_endtag(self, name):
        for i in range(len(self.stack) - 1, -1, -1):
            tag, attrs, start, pieces = self.stack[i]
            if tag != name:
                continue
            if tag in {"a", "sup"} and not attrs.get("data-citation-key"):
                label = unescape("".join(pieces)).strip()
                line, col = self.getpos()
                end = self.html.index(">", self.lines[line - 1] + col) + 1
                href = attrs.get("href") or ""
                if (tag == "sup" or href.startswith("#")) and re.fullmatch(r"\[?\d{1,4}\]?", label):
                    self.baseline.append((start, end, label, "superscript" if tag == "sup" else "anchor"))
                elif tag == "a" and PERIODICAL.fullmatch(label):
                    self.linked_labels.append((end, label, href))
            del self.stack[i:]
            break

    def handle_data(self, data):
        blocked = False
        for tag, _, _, pieces in self.stack:
            if tag in SKIP:
                pieces.append(data)
                blocked = True
        if not blocked:
            line, col = self.getpos()
            offset = self.lines[line - 1] + col
            if self.segments and self.segments[-1][0] + len(self.segments[-1][1]) == offset:
                self.segments[-1] = (self.segments[-1][0], self.segments[-1][1] + data)
            else:
                self.segments.append((offset, data))

    def handle_entityref(self, name):
        self.handle_data("&" + name + ";")

    def handle_charref(self, name):
        self.handle_data("&#" + name + ";")


def _identities(citation):
    # Full literal caption as recorded, or independently structured bibliographic
    # identity. A volume without an explicit section is NOT enough.
    source = citation.source
    title = _norm(source.title).strip("()")
    if title:
        yield ("literal", title)
    identity = _catalog_identity(source)
    pages = _norm(citation.pages)
    if identity and re.fullmatch(r"\d+(?:-\d+)?", pages):
        yield ("periodical", *identity, pages)


def _catalog_identity(source):
    publication = PUBLICATION_ALIASES.get(_norm(source.publication) or _norm(source.title))
    issue = CATALOG_ISSUE.fullmatch(_norm(source.issue))
    if publication and source.publication_year and issue and not source.archive_code:
        return (publication, str(source.publication_year), issue["issue"],
                issue["part"] or issue["supplement"])


def _details(label):
    normalized = _norm(label)
    return (PERIODICAL_DETAILS.fullmatch(normalized)
            or PERIODICAL_NUMBER_FIRST.fullmatch(normalized))


def _safe_origin_url(href):
    if not href or len(href) > 500 or any(char.isspace() or ord(char) < 32 for char in href):
        return None
    try:
        parts = urlsplit(href)
        if parts.scheme in {"http", "https"} and parts.hostname and not parts.username and not parts.password:
            return href
    except ValueError:
        pass
    return None


def _periodical_identity(details):
    return ("periodical", PUBLICATION_ALIASES[details["publication"]], details["year"],
            details["issue"], details["part"] or details["supplement"], details["pages"])


def _catalog_candidates(db, identity, cache):
    _, year, _, _ = identity
    if year not in cache:
        rows = db.scalars(select(ResearchSource).where(
            ResearchSource.publication_year == int(year), ResearchSource.source_type == "publication",
        )).all()
        index = defaultdict(list)
        for row in rows:
            key = _catalog_identity(row)
            if key:
                index[key].append(row)
        cache[year] = index
    return cache[year].get(identity, [])


def _append_markers(html, matches):
    for offset, key in sorted(matches, reverse=True):
        html = html[:offset] + f'<sup data-citation-key="{key}">[]</sup>' + html[offset:]
    return html


def _scan_article(article, resolve=None, reviewed=frozenset(), *, only_review=False):
    html = article.content or ""
    scan = _Scan(html)
    index = defaultdict(set)
    valid_keys = {citation.citation_key for citation in article.citations}
    for citation in article.citations:
        key = citation.citation_key
        if key and CITATION_KEY_RE.fullmatch(key):
            for identity in _identities(citation):
                index[identity].add(key)

    def already_linked(offset):
        boundary = INLINE_BOUNDARY.match(html, offset).end()
        return scan.markers.get(boundary) in valid_keys
    matches = []
    candidates = []
    review = Counter()
    for _, end, label, kind in scan.baseline:
        if not already_linked(end):
            candidates.append((end, kind, label))
            review[kind, label] += 1
    for start, data in scan.segments:
        occupied = []
        # Character references for whitespace are common in legacy HTML. Keep
        # the source offsets so insertion does not reserialize the old article.
        scan_text = re.sub(r"&(?:nbsp|#160|#x[aA]0|#8239|#x202[fF]);",
                           lambda match: " " * len(match[0]), data, flags=re.I)
        for pattern, kind in ((PERIODICAL, "periodical"), (ARCHIVE, "archive"),
                              (EXACT, "literal"), (NUMBER, "bracket")):
            for hit in pattern.finditer(scan_text):
                if any(hit.start() < right and left < hit.end() for left, right in occupied):
                    continue
                label = unescape(data[hit.start():hit.end()])
                offset = start + hit.end()
                if already_linked(offset):
                    occupied.append(hit.span())
                    continue
                literal = _norm(label[1:-1])
                keys = set(index.get(("literal", literal), ()))
                details = _details(label)
                if details:
                    keys.update(index.get(_periodical_identity(details), ()))
                if kind == "literal" and not keys:
                    # No guess based on an ordinary phrase in parentheses.
                    continue
                occupied.append(hit.span())
                if len(keys) == 1 and kind != "bracket" and not only_review:
                    matches.append((offset, next(iter(keys))))
                    continue
                review_kind = "conflict" if len(keys) > 1 else kind
                if any(_fingerprint(k, label) in reviewed for k in {review_kind, kind, "conflict"}):
                    continue
                if not keys and details and resolve is not None:
                    key, ambiguous = resolve(_periodical_identity(details), label, None)
                    if key is not None:
                        matches.append((offset, key))
                        continue
                    if ambiguous:
                        review_kind = "conflict"
                candidates.append((offset, review_kind, label))
                review[review_kind, label] += 1
    for offset, label, href in scan.linked_labels:
        if already_linked(offset):
            continue
        details = _details(label)
        origin_url = _safe_origin_url(href)
        keys = set(index.get(("literal", _norm(label[1:-1])), ()))
        if details:
            keys.update(index.get(_periodical_identity(details), ()))
        kind = "conflict" if len(keys) > 1 else "periodical"
        if any(_fingerprint(k, label) in reviewed for k in {kind, "periodical", "conflict"}):
            continue
        if origin_url and len(keys) == 1 and not only_review:
            matches.append((offset, next(iter(keys))))
            continue
        if origin_url and not keys and details and resolve is not None:
            key, ambiguous = resolve(_periodical_identity(details), label, origin_url)
            if key is not None:
                matches.append((offset, key))
                continue
            if ambiguous:
                kind = "conflict"
        candidates.append((offset, kind, label))
        review[kind, label] += 1
    return matches, candidates, review


def plan(article):
    """Existing-article-only, non-writing analysis used by review and diagnostics."""
    matches, _, review = _scan_article(article)
    return _append_markers(article.content or "", matches), len(matches), review


def _fingerprint(kind, label):
    return content_hash(f"{VERSION}\0{kind}\0{_norm(label)}")


def _suggestions(db, article_id):
    return {row.fingerprint: row for row in db.scalars(select(ResearchSuggestion).where(
        ResearchSuggestion.article_id == article_id,
        ResearchSuggestion.suggestion_type == "citation",
        ResearchSuggestion.extractor_version == VERSION,
    ))}


def _update_suggestions(db, article, review, rows, *, run_id=None):
    current_hash = content_hash(article.content)
    grouped = {}
    for (kind, label), count in review.items():
        key = _fingerprint(kind, label)
        grouped[key] = (kind, label, grouped.get(key, (None, None, 0))[2] + count)
    active = set()
    for fingerprint, (kind, label, count) in grouped.items():
        row = rows.get(fingerprint)
        if row and row.status in {"accepted", "rejected"}:
            continue
        active.add(fingerprint)
        payload = {"occurrences": count}
        if row:
            previous = json.loads(row.payload_json)
            if "run" in previous:
                payload["run"] = previous["run"]
            row.evidence_text = label
            row.payload_json = json.dumps(payload)
            row.content_hash = current_hash
            row.status = "pending"
        else:
            if run_id is not None:
                payload["run"] = str(run_id)
            db.add(ResearchSuggestion(
                article_id=article.id, suggestion_type="citation", target_key=kind,
                evidence_text=label, payload_json=json.dumps(payload),
                confidence=0, fingerprint=fingerprint,
                extractor_version=VERSION, content_hash=current_hash, status="pending",
            ))
    for key, row in rows.items():
        if key not in active and row.status == "pending":
            row.status = "stale"


def refresh_article_citation_suggestions(db, article):
    """Refresh only unresolved hints; the editor GET never links or creates sources."""
    _, _, review = _scan_article(article, only_review=True)
    _update_suggestions(db, article, review, _suggestions(db, article.id))
    db.flush()


def process_article(db, article, *, run_id=None, catalog=None, source_stats=None):
    """Without run_id this is a read-only plan. Apply and audit in one transaction."""
    catalog = {} if catalog is None else catalog
    source_stats = {} if source_stats is None else source_stats
    rows = _suggestions(db, article.id)
    reviewed = {key for key, row in rows.items() if row.status in {"accepted", "rejected"}}
    planned = {}

    def resolve(identity, label, origin_url):
        _, publication, year, issue, part, pages = identity
        if not 1 <= int(year) <= 2100:
            return None, False
        if identity in planned:
            item = planned[identity]
            if origin_url and item["origin_url"] and item["origin_url"] != origin_url:
                return None, True
            return item["key"], False
        if len(article.sources) + len(planned) >= 200:
            return None, False
        existing = _catalog_candidates(db, identity[1:-1], catalog)
        if len(existing) > 1 and origin_url:
            existing = [source for source in existing if source.url == origin_url]
            if len(existing) != 1:
                return None, True
        elif len(existing) > 1:
            return None, True
        source = existing[0] if existing else None
        name = PUBLICATIONS[publication]
        fields = dict(title=name, publication=name, publication_year=int(year),
                      issue=f"{issue}. {PART_LABELS[part]}", archive_code=None, url=origin_url)
        provenance = f"Из исходной ссылки в статье: {label}"
        if origin_url:
            provenance += f" — {origin_url}"
        planned[identity] = dict(key=str(uuid4()), source=source, fields=fields, origin_url=origin_url,
                                 pages=pages, note=provenance)
        return planned[identity]["key"], False

    matches, _, review = _scan_article(article, resolve=resolve, reviewed=reviewed)
    used_keys = {key for _, key in matches}
    own_citations = {citation.citation_key: citation for citation in article.citations}
    for key in used_keys.intersection(own_citations):
        source_stats.setdefault(("source", own_citations[key].source_id), "reused")
    for identity, entry in planned.items():
        source = entry["source"]
        if source:
            source_stats.setdefault(("source", source.id), "reused")
        else:
            source_stats.setdefault(("planned", *identity[1:-1]), "created")
    pending = {(kind, label): count for (kind, label), count in review.items()
               if _fingerprint(kind, label) not in reviewed}
    if run_id is not None:
        username = f"legacy-footnotes:{run_id}"
        if matches:
            record_revision(db, article, username=username, reason=BEFORE, skip_if_unchanged=False)
            last_position = max((-1, *(item.position for item in article.sources),
                                 *(item.position for item in article.citations)))
            for position, (identity, entry) in enumerate(planned.items(), last_position + 1):
                source = entry["source"]
                if source is None:
                    source_identity = identity[1:-1]
                    existing = _catalog_candidates(db, source_identity, catalog)
                    source = existing[0] if existing else get_or_create_source(db, entry["fields"])
                    if not existing:
                        catalog[source_identity[1]][source_identity].append(source)
                    # Later article citations reuse the canonical source created in this run.
                    kind = source_stats.pop(("planned", *source_identity), "created")
                    source_stats.setdefault(("source", source.id), kind)
                fields = {name: getattr(source, name) for name in entry["fields"]}
                article.sources.append(ArticleSource(
                    position=position, pages=entry["pages"], note=entry["note"], **fields))
                article.citations.append(ArticleCitation(
                    source=source, position=position, pages=entry["pages"], note=entry["note"],
                    citation_key=entry["key"]))
            article.content = _append_markers(article.content or "", matches)
            db.flush()
            record_revision(db, article, username=username, reason=AFTER, skip_if_unchanged=False)
        _update_suggestions(db, article, pending, rows, run_id=run_id)
    formats = Counter()
    for (kind, _), count in pending.items():
        formats[kind] += count
    return {"article_id": article.id, "linked": len(matches), "review_cases": sum(formats.values()),
            "review_formats": dict(formats)}


def rollback_article(db, article: Article, run_id):
    """Restore raw HTML only if no subsequent article or source edit intervened."""
    username = f"legacy-footnotes:{run_id}"
    revisions = db.scalars(select(ArticleRevision).where(
        ArticleRevision.article_id == article.id, ArticleRevision.username == username,
        ArticleRevision.reason.in_((BEFORE, AFTER)),
    ).order_by(ArticleRevision.id)).all()
    if revisions:
        if len(revisions) != 2 or [r.reason for r in revisions] != [BEFORE, AFTER]:
            return "conflict"
        before, after = revisions
        current = snapshot_article(article)
        if current == after.snapshot:
            if (article.updated_at.isoformat() if article.updated_at else None) != after.article_version:
                return "conflict"
            record_revision(db, article, username=username, reason="legacy_notes_pre_undo")
            article.content = before.snapshot["core"]["content"]
            previous_keys = {row.get("citation_key") for row in before.snapshot["sources"]}
            added = [row for row in article.citations if row.citation_key not in previous_keys]
            positions = {row.position for row in added}
            for row in added:
                article.citations.remove(row)
            for row in list(article.sources):
                if row.position in positions:
                    article.sources.remove(row)
            db.flush()
            record_revision(db, article, username=username, reason="legacy_notes_undo",
                            skip_if_unchanged=False)
        elif current != before.snapshot:
            return "conflict"
    removed = 0
    for row in db.scalars(select(ResearchSuggestion).where(
        ResearchSuggestion.article_id == article.id,
        ResearchSuggestion.suggestion_type == "citation",
        ResearchSuggestion.extractor_version == VERSION,
        ResearchSuggestion.status.in_(("pending", "stale")),
    )):
        if json.loads(row.payload_json).get("run") == str(run_id):
            db.delete(row)
            removed += 1
    return "restored" if revisions else "review_only" if removed else "untouched"
