"""Conservative, explicit backfill of pre-A01.1 citations; never rewrites prose."""
from bisect import bisect_left
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
from types import SimpleNamespace
from uuid import NAMESPACE_URL, uuid4, uuid5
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
from services.bibliographic_formatter import safe_reference_url
from services.article_revisions import record_revision, snapshot_article
from services.research_extraction import content_hash, review_snapshot, review_outcome
from services.research_sources import CANONICAL_SOURCE_FIELDS, canonical_source_data, get_or_create_source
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
    r"</?(?:b|strong|em|i|u|s|span|small|mark)(?:\s[^<>]*)?>)*", re.I,
)
NUMBER = re.compile(r"\[\d{1,4}\]")
ARCHIVE = re.compile(r"\([^()]{0,100}\b(?:ГАВО|ГАРФ|РГИА|РГАДА)\b[^()]{0,160}\)", re.I)
EXACT = re.compile(r"\([^()]{4,220}\b[Сс]\.\s*\d+(?:[-–]\d+)?\s*\)")
INLINE = frozenset({"a", "b", "strong", "em", "i", "u", "s", "span", "small", "mark"})
VOID = frozenset("area base br col embed hr img input link meta param source track wbr".split())
SKIP = frozenset({"pre", "code", "script", "style", "template", "textarea", "sup"})
VERSION = "legacy-footnotes-v1"
BEFORE, AFTER = "legacy_notes_before", "legacy_notes_after"


def _norm(s):
    return " ".join((s or "").casefold().replace("–", "-").split())


class _Scan(HTMLParser):
    """Project inline text with character-to-source offsets; never serialize legacy HTML."""

    def __init__(self, html):
        super().__init__(convert_charrefs=False)
        self.html = html
        self.lines = [0] + [m.end() for m in re.finditer("\n", html)]
        self.stack = []
        self.segments = []
        self.pieces = []
        self.runs = []
        self.text_length = 0
        self.baseline = []
        self.links = []
        self.markers = {}
        self.feed(html)
        self.close()
        self._break()
        self.links.extend((start, len(html), "") for tag, _, start, _ in self.stack if tag == "a")

    def _offset(self):
        line, col = self.getpos()
        return self.lines[line - 1] + col

    def _break(self):
        if self.pieces:
            self.segments.append(("".join(self.pieces), self.runs))
            self.pieces, self.runs = [], []
            self.text_length = 0

    def handle_starttag(self, name, attrs):
        if name not in INLINE:
            self._break()
        if name not in VOID:
            start = self._offset()
            attrs = dict(attrs)
            if name == "sup" and attrs.get("data-citation-key"):
                self.markers[start] = attrs["data-citation-key"]
            self.stack.append((name, attrs, start, []))

    def handle_startendtag(self, name, attrs):
        if name not in INLINE:
            self._break()

    def handle_endtag(self, name):
        if name not in INLINE:
            self._break()
        for i in range(len(self.stack) - 1, -1, -1):
            tag, attrs, start, pieces = self.stack[i]
            if tag != name:
                continue
            if tag in {"a", "sup"} and not attrs.get("data-citation-key"):
                label = "".join(pieces).strip()
                end = self.html.index(">", self._offset()) + 1
                href = attrs.get("href") or ""
                if (tag == "sup" or href.startswith("#")) and re.fullmatch(r"\[?\d{1,4}\]?", label):
                    self.baseline.append((end, label, "superscript" if tag == "sup" else "anchor"))
                if tag == "a":
                    self.links.append((start, end, href))
            del self.stack[i:]
            break

    def handle_comment(self, data):
        self._break()

    def handle_data(self, data):
        self._text(data, decoded=data)

    def _text(self, data, *, decoded):
        blocked = False
        for tag, _, _, pieces in self.stack:
            if tag in SKIP or tag == "a":
                pieces.append(decoded)
            blocked = blocked or tag in SKIP
        if not blocked:
            offset = self._offset()
            if decoded:
                self.text_length += len(decoded)
                self.pieces.append(decoded)
                self.runs.append((self.text_length, offset, offset + len(data), decoded == data))

    def handle_entityref(self, name):
        self._entity("&" + name)

    def handle_charref(self, name):
        self._entity("&#" + name)

    def _entity(self, entity):
        raw = entity + ";" if self.html.startswith(entity + ";", self._offset()) else entity
        self._text(raw, decoded=unescape(raw))


def _source_offset(runs, index, *, after=False):
    run = bisect_left(runs, (index + 1,))
    _, start, end, unchanged = runs[run]
    if not unchanged:
        return end if after else start
    previous = runs[run - 1][0] if run else 0
    return start + index - previous + int(after)


def _identities(citation):
    # Full literal caption as recorded, or independently structured bibliographic
    # identity. A volume without an explicit section is NOT enough.
    source = citation.source
    title = _norm(source.title).strip("()")
    if title:
        yield ("literal", title)
    identity = _catalog_identity(source)
    pages = re.sub(r"^[сc]\.\s*", "", _norm(citation.pages))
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
        if parts.scheme in {"http", "https"} and parts.hostname and parts.username is None and parts.password is None:
            return href
    except ValueError:
        pass
    return None


def _periodical_identity(details):
    return ("periodical", PUBLICATION_ALIASES[details["publication"]], details["year"],
            details["issue"], details["part"] or details["supplement"], details["pages"])


@dataclass
class _CatalogEntry:
    fields: dict
    stat_key: tuple
    source_id: int | None = None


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
                fields = {name: getattr(row, name) for name in CANONICAL_SOURCE_FIELDS}
                index[key].append(_CatalogEntry(fields, ("source", row.id), row.id))
        cache[year] = index
    return cache[year][identity]


def _pick_catalog_source(candidates, url):
    if url is None:
        return (candidates[0], False) if len(candidates) == 1 else (None, len(candidates) > 1)
    exact = [entry for entry in candidates if entry.fields["url"] == url]
    if len(exact) == 1:
        return exact[0], False
    # A URL-less catalogue entry is not evidence that a different explicit URL
    # is equivalent. Keep existing catalogue rows untouched.
    return None, bool(exact or any(entry.fields["url"] for entry in candidates))


def _append_markers(html, matches):
    for offset, key in sorted(matches, reverse=True):
        html = html[:offset] + f'<sup data-citation-key="{key}">[]</sup>' + html[offset:]
    return html


def _scan_article(article, resolve=None, reviewed=frozenset(), *, only_review=False, structured=()):
    html = article.content or ""
    scan = _Scan(html)
    index = defaultdict(set)
    own = {citation.citation_key: citation for citation in article.citations}
    for row, source, key in structured:
        own[key] = SimpleNamespace(source=SimpleNamespace(**source.fields), pages=row.pages)
    for key, citation in own.items():
        if key and CITATION_KEY_RE.fullmatch(key):
            for identity in _identities(citation):
                index[identity].add(key)

    def already_linked(offset):
        boundary = INLINE_BOUNDARY.match(html, offset).end()
        return scan.markers.get(boundary) in own

    matches, origins = [], defaultdict(set)
    review = Counter()
    refs = [(end, label, kind, ()) for end, label, kind in scan.baseline]
    for data, runs in scan.segments:
        occupied = []
        searchable = re.sub(r"\s", " ", data)
        for pattern, kind in ((PERIODICAL, "periodical"), (ARCHIVE, "archive"),
                              (EXACT, "literal"), (NUMBER, "bracket")):
            for hit in pattern.finditer(searchable):
                if any(hit.start() < right and left < hit.end() for left, right in occupied):
                    continue
                label = data[hit.start():hit.end()]
                if kind == "literal" and not index.get(("literal", _norm(label[1:-1]))):
                    continue  # Do not interpret ordinary parenthesized prose as a reference.
                offset = _source_offset(runs, hit.end() - 1, after=True)
                start = _source_offset(runs, hit.start())
                anchors = [(end, href) for left, end, href in scan.links if left < offset and start < end]
                if kind == "bracket" and anchors:
                    continue  # Numeric anchor hints were already collected above.
                # Move a marker which would be inside a link behind that
                # element; published render then never nests interactive links.
                offset = max((offset, *(end for end, _ in anchors)))
                refs.append((offset, label, kind, tuple(href for _, href in anchors)))
                occupied.append(hit.span())

    known_urls = defaultdict(set)
    parsed = []
    for offset, label, kind, hrefs in sorted(refs, key=lambda ref: ref[0]):
        details = _details(label) if kind == "periodical" else None
        identity = _periodical_identity(details) if details else None
        urls = {_safe_origin_url(href) for href in hrefs}
        invalid_url = None in urls
        urls.discard(None)
        if identity:
            known_urls[identity[1:-1]].update(urls)
        parsed.append((offset, label, kind, invalid_url, urls, identity))

    for offset, label, kind, invalid_url, urls, identity in parsed:
        if already_linked(offset):
            continue
        compatible_urls = known_urls.get(identity[1:-1], set()) if identity else set()
        effective_url = next(iter(compatible_urls), None) if len(compatible_urls) == 1 else None
        keys = set(index.get(("literal", _norm(label[1:-1])), ())) if kind != "bracket" else set()
        if identity:
            keys.update(index.get(identity, ()))
        if effective_url:
            keys = {key for key in keys if own[key].source.url == effective_url}
        conflict = len(keys) > 1 or len(compatible_urls) > 1 or len(urls) > 1
        decision_kind = "conflict" if conflict else kind
        if any(_fingerprint(k, label) in reviewed for k in {decision_kind, kind, "conflict"}):
            continue
        if not conflict and not invalid_url:
            if len(keys) == 1 and not only_review:
                matches.append((offset, next(iter(keys))))
                continue
            if not keys and identity and resolve is not None:
                key, conflict = resolve(identity, label, effective_url, next(iter(urls), None))
                if key is not None:
                    matches.append((offset, key))
                    continue
        decision_kind = "conflict" if conflict else kind
        review[decision_kind, label] += 1
        origins[decision_kind, label].update(urls)
    return matches, origins, review


def plan(article):
    """Existing-article-only, non-writing analysis used by review and diagnostics."""
    matches, _, review = _scan_article(article)
    return _append_markers(article.content or "", matches), len(matches), review


def _fingerprint(kind, label):
    return content_hash(f"legacy-footnotes-v1\0{kind}\0{_norm(label)}")


def _suggestions(db, article_id):
    return {row.fingerprint: row for row in db.scalars(select(ResearchSuggestion).where(
        ResearchSuggestion.article_id == article_id,
        ResearchSuggestion.suggestion_type == "citation",
    ))}


def _update_suggestions(db, article, review, rows, *, run_id=None, origins=None, include_structured=False, dry_run=False, outcomes=None):
    original = {key: review_snapshot(row) for key, row in rows.items()}
    if dry_run:
        rows = {key: ResearchSuggestion(**value) for key, value in original.items()}
    current_hash = content_hash(article.content)
    grouped = {}
    for (kind, label), count in review.items():
        key = _fingerprint(kind, label)
        grouped[key] = (kind, label, grouped.get(key, (None, None, 0))[2] + count)
    origin_groups = defaultdict(set)
    for (kind, label), urls in (origins or {}).items():
        origin_groups[_fingerprint(kind, label)].update(urls)
    active = set()
    catalog = {}
    for fingerprint, (kind, label, count) in grouped.items():
        detected_fingerprint = fingerprint
        row = rows.get(fingerprint)
        if row is None:
            row = next((candidate for candidate in rows.values()
                if _norm(candidate.evidence_text)==_norm(label)),None)
        if row is not None:
            fingerprint = row.fingerprint
        active.add(fingerprint)
        payload = {"occurrences": count}
        candidates = _candidate_source_ids(db,article,label,catalog)
        if candidates:
            payload["candidate_source_ids"] = candidates
        if origin_groups[detected_fingerprint]:
            payload["origin_urls"] = sorted(origin_groups[detected_fingerprint])
        material = {key:value for key,value in payload.items() if key != "occurrences"}
        basis_hash = content_hash(json.dumps(material,sort_keys=True))
        if row and row.status in {"accepted","rejected"}:
            # До А02 прежние решения не имели отпечатка материала; не возвращаем их автоматически.
            if row.basis_hash is None or row.basis_hash == basis_hash:
                if outcomes is not None:
                    outcomes[("citation", "unchanged")] += 1
                continue
            row.decision_history = [*(row.decision_history or []), {
                "action":"new_evidence","previous":row.status,"status":"pending",
                "actor_id":None,"actor_name":"Система","at":datetime.utcnow().isoformat(),
                "reason":"Изменились доступные варианты или URL исходной ссылки",
                "previous_basis":row.basis_hash,"basis_hash":basis_hash,
                "previous_payload":json.loads(row.payload_json),"basis_payload":payload,
            }]
            row.status = "pending"
        if row:
            previous = json.loads(row.payload_json)
            if "run" in previous:
                payload["run"] = previous["run"]
            row.evidence_text = label
            row.target_key = kind
            row.payload_json = json.dumps(payload)
            row.content_hash = current_hash
            if row.status != "deferred":
                row.status = "pending"
            if row.basis_hash != basis_hash:
                row.version += 1
                row.basis_hash = basis_hash
        else:
            if run_id is not None:
                payload["run"] = str(run_id)
            new = ResearchSuggestion(
                article_id=article.id, suggestion_type="citation", target_key=kind,
                evidence_text=label, payload_json=json.dumps(payload),
                confidence=0, fingerprint=fingerprint,
                extractor_version=VERSION, content_hash=current_hash, status="pending",basis_hash=basis_hash,
            )
            if not dry_run:
                db.add(new)
            if outcomes is not None:
                outcomes[("citation", "created")] += 1
    if outcomes is not None:
        outcomes[("citation", "candidates")] += len(grouped)
        for key in active:
            if key in rows and not (original[key]["status"] in {"accepted", "rejected"} and rows[key].status == original[key]["status"]):
                outcomes[("citation", review_outcome(original[key], rows[key]))] += 1
    for key, row in rows.items():
        if key not in active and row.status == "pending" and (
            run_id is not None or include_structured or not row.target_key.startswith("structured-")
        ):
            row.status = "stale"
            if outcomes is not None:
                outcomes[("citation", "stale")] += 1
        elif key not in active and outcomes is not None:
            outcomes[("citation", "deferred" if row.status == "deferred" else "skipped")] += 1


def current_citation_question(db, article, row):
    """Проверить фрагмент и текущие варианты, независимо от правки других абзацев."""
    catalog = {}
    if row.target_key.startswith("structured-"):
        _, review, origins = _structured_plan(db,article,catalog,{})
    else:
        def inspect_source(identity, _label, effective_url, _origin_url):
            candidates = _catalog_candidates(db,identity[1:-1],catalog)
            _, ambiguous = _pick_catalog_source(candidates,effective_url)
            return None, ambiguous
        _, origins, review = _scan_article(article,resolve=inspect_source,only_review=True)
    for kind,label in review:
        if _norm(label) != _norm(row.evidence_text):
            continue
        material = {}
        candidates = _candidate_source_ids(db,article,label,catalog)
        if candidates:
            material["candidate_source_ids"] = candidates
        if origins.get((kind,label)):
            material["origin_urls"] = sorted(origins[(kind,label)])
        return row.basis_hash is None or row.basis_hash == content_hash(json.dumps(material,sort_keys=True))
    return False


def _candidate_source_ids(db, article, label, catalog):
    details = _details(label)
    if details:
        return sorted({entry.source_id for entry in _catalog_candidates(
            db,_periodical_identity(details)[1:-1],catalog) if entry.source_id is not None})
    structured = re.match(r"Структурированный источник №(\d+):",label)
    if structured:
        legacy = next((r for r in article.sources if r.id == int(structured[1])),None)
        if legacy:
            fields = canonical_source_data({name:getattr(legacy,name) for name in CANONICAL_SOURCE_FIELDS})
            return sorted({entry.source_id for entry in _structured_candidates(db,fields,catalog)
                           if entry.source_id is not None})
    return sorted({row.source_id for row in article.citations if
                   ("literal", _norm(label[1:-1])) in _identities(row)})


def plan_article_citation_suggestions(db, article, *, include_structured=False):
    """Только план вопросов: не меняет HTML, источники и цитаты."""
    catalog = {}

    def inspect_source(identity, _label, effective_url, _origin_url):
        candidates = _catalog_candidates(db, identity[1:-1], catalog)
        _, ambiguous = _pick_catalog_source(candidates, effective_url)
        return None, ambiguous

    _, origins, review = _scan_article(article, resolve=inspect_source, only_review=True)
    if include_structured:
        _, structured_review, structured_origins = _structured_plan(db, article, catalog, {})
        review.update(structured_review)
        for key, urls in structured_origins.items():
            origins.setdefault(key, set()).update(urls)
    return review, origins


def refresh_article_citation_suggestions(db, article, *, include_structured=False, dry_run=False, outcomes=None):
    """Обновить вопросы; не связывать и не создавать источники."""
    review, origins = plan_article_citation_suggestions(db, article, include_structured=include_structured)
    _update_suggestions(db, article, review, _suggestions(db, article.id), origins=origins,
                        include_structured=include_structured, dry_run=dry_run, outcomes=outcomes)
    if not dry_run:
        db.flush()
    return len(review)


def _structured_candidates(db, fields, catalog):
    lookup = ("structured", *(fields[name] for name in CANONICAL_SOURCE_FIELDS[:-1]))
    if lookup not in catalog:
        stmt = select(ResearchSource).where(*(
            getattr(ResearchSource, name).is_not_distinct_from(fields[name])
            for name in CANONICAL_SOURCE_FIELDS[:-1]
        ))
        catalog[lookup] = [
            _CatalogEntry({name: getattr(item, name) for name in CANONICAL_SOURCE_FIELDS},
                          ("source", item.id), item.id)
            for item in db.scalars(stmt)
        ]
    return catalog[lookup]


def _remember_planned_source(db, source, catalog):
    """Both planners must see the same unflushed source, including in dry-run."""
    _structured_candidates(db, source.fields, catalog).append(source)
    periodical = _catalog_identity(SimpleNamespace(**source.fields))
    if periodical is not None:
        _catalog_candidates(db, periodical, catalog).append(source)


def _structured_plan(db, article, catalog, source_stats):
    planned, review, origins = [], Counter(), defaultdict(set)
    own = {citation.citation_key for citation in article.citations}
    own_rows = {
        (tuple(getattr(citation.source, key) for key in CANONICAL_SOURCE_FIELDS),
         citation.pages, citation.note)
        for citation in article.citations
    }
    positions = Counter(row.position for row in article.sources)
    occupied = {citation.position for citation in article.citations}
    for row in article.sources:
        raw = {name: getattr(row, name) for name in CANONICAL_SOURCE_FIELDS}
        fields = canonical_source_data(raw)
        fields.pop("source_type")
        key = str(uuid5(NAMESPACE_URL, f"vrn-history:legacy-article-source:{article.id}:{row.id}"))
        identity = tuple(fields[name] for name in CANONICAL_SOURCE_FIELDS)
        evidence = (identity, row.pages, row.note)
        if key in own or evidence in own_rows:
            continue
        sufficient = raw["title"] and (
            fields["archive_code"] or (
                fields["publication"] and fields["publication_year"] and fields["issue"]
            ) or safe_reference_url(fields["url"])
        )
        candidates = []
        position_conflict = positions[row.position] != 1 or row.position in occupied
        if sufficient and not position_conflict and (not fields["url"] or safe_reference_url(fields["url"])):
            candidates = _structured_candidates(db, fields, catalog)
            source, ambiguous = _pick_catalog_source(candidates, fields["url"])
            if not ambiguous:
                if source is None:
                    source = _CatalogEntry(fields, ("structured-new", *identity))
                    _remember_planned_source(db, source, catalog)
                    source_stats.setdefault(source.stat_key, "created")
                else:
                    source_stats.setdefault(source.stat_key, "reused")
                planned.append((row, source, key))
                own_rows.add(evidence)
                continue
        label = f"Структурированный источник №{row.id}: {row.title}"
        reason = "structured-ambiguous" if candidates or position_conflict else "structured-incomplete"
        review[reason, label] += 1
        if safe_reference_url(row.url):
            origins[reason, label].add(row.url)
    return planned, review, origins


def process_article(db, article, *, run_id=None, catalog=None, source_stats=None):
    """Without run_id this is a read-only plan. Apply and audit in one transaction."""
    catalog = {} if catalog is None else catalog
    source_stats = {} if source_stats is None else source_stats
    rows = _suggestions(db, article.id)
    reviewed = {key for key, row in rows.items() if row.status in {"accepted", "rejected"}}
    planned = {}

    def resolve(identity, label, effective_url, origin_url):
        _, publication, year, issue, part, pages = identity
        if not 1 <= int(year) <= 2100:
            return None, False
        key = (identity, effective_url)
        if key in planned:
            entry = planned[key]
            entry["origins"].add((label, origin_url or ""))
            return entry["key"], False
        if len(article.sources) + len(planned) >= 200:
            return None, False
        source_identity = identity[1:-1]
        candidates = _catalog_candidates(db, source_identity, catalog)
        source, ambiguous = _pick_catalog_source(candidates, effective_url)
        if ambiguous:
            return None, True
        if source is None:
            name = PUBLICATIONS[publication]
            fields = dict(title=name, publication=name, publication_year=int(year),
                          issue=f"{issue}. {PART_LABELS[part]}", archive_code=None, url=effective_url)
            source = _CatalogEntry(fields, ("planned", *source_identity, effective_url))
            # Both dry-run and apply see the same planned catalogue for later
            # articles; only apply persists its entries.
            _remember_planned_source(db, source, catalog)
            source_stats.setdefault(source.stat_key, "created")
        else:
            source_stats.setdefault(source.stat_key, "reused")
        planned[key] = dict(key=str(uuid4()), source=source,
                            pages=pages, origins={(label, origin_url or "")})
        return planned[key]["key"], False

    structured, structured_review, structured_origins = _structured_plan(db, article, catalog, source_stats)
    matches, origins, review = _scan_article(article, resolve=resolve, reviewed=reviewed, structured=structured)
    review.update(structured_review)
    for key, urls in structured_origins.items():
        origins.setdefault(key, set()).update(urls)
    used_keys = {key for _, key in matches}
    own_citations = {citation.citation_key: citation for citation in article.citations}
    for key in used_keys.intersection(own_citations):
        source_stats.setdefault(("source", own_citations[key].source_id), "reused")
    pending = {(kind, label): count for (kind, label), count in review.items()
               if _fingerprint(kind, label) not in reviewed}
    if run_id is not None:
        username = f"legacy-footnotes:{run_id}"
        if matches or structured:
            record_revision(db, article, username=username, reason=BEFORE,
                            snapshot=_backfill_snapshot(article), skip_if_unchanged=False)
            last_position = max((-1, *(item.position for item in article.sources),
                                 *(item.position for item in article.citations)))
            for position, entry in enumerate(planned.values(), last_position + 1):
                source = entry["source"]
                if source.source_id is None:
                    source.source_id = get_or_create_source(db, source.fields, legacy_backfill_only=True).id
                provenance = "\n".join(f"{label} — {url}" if url else label
                                       for label, url in sorted(entry["origins"]))
                note = f"Из исходных ссылок статьи:\n{provenance}"
                article.sources.append(ArticleSource(
                    position=position, pages=entry["pages"], note=note, **source.fields))
                article.citations.append(ArticleCitation(
                    source_id=source.source_id, position=position, pages=entry["pages"], note=note,
                    citation_key=entry["key"]))
            for row, source, key in structured:
                if source.source_id is None:
                    source.source_id = get_or_create_source(db, source.fields, legacy_backfill_only=True).id
                article.citations.append(ArticleCitation(
                    source_id=source.source_id, position=row.position,
                    pages=row.pages, note=row.note, citation_key=key,
                ))
            if matches:
                article.content = _append_markers(article.content or "", matches)
            db.flush()
            record_revision(db, article, username=username, reason=AFTER,
                            snapshot=_backfill_snapshot(article), skip_if_unchanged=False)
        _update_suggestions(db, article, pending, rows, run_id=run_id, origins=origins)
    formats = Counter()
    for (kind, _), count in pending.items():
        formats[kind] += count
    return {"article_id": article.id, "linked": len(matches) + len(structured),
            "structured_sources": len(article.sources) - (len(planned) if run_id is not None and matches else 0),
            "structured_links": len(structured), "review_cases": sum(formats.values()),
            "review_formats": dict(formats)}


def _backfill_snapshot(article):
    snapshot = snapshot_article(article)
    # The editor snapshot mirrors flat ArticleSource fields. Audit actual
    # normalized citations too, so a later independent edit is not erased.
    snapshot["legacy_citation_state"] = [
        [row.citation_key, row.source_id, row.position, row.pages, row.quote, row.note]
        for row in sorted(article.citations, key=lambda row: row.citation_key)
    ]
    return snapshot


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
        current = (_backfill_snapshot(article) if "legacy_citation_state" in after.snapshot
                   else snapshot_article(article))
        if current == after.snapshot:
            if (article.updated_at.isoformat() if article.updated_at else None) != after.article_version:
                return "conflict"
            record_revision(db, article, username=username, reason="legacy_notes_pre_undo")
            article.content = before.snapshot["core"]["content"]
            previous_keys = {row.get("citation_key") for row in before.snapshot["sources"]}
            recorded_keys = {row.get("citation_key") for row in after.snapshot["sources"]}
            added = [row for row in article.citations
                     if row.citation_key in recorded_keys - previous_keys]
            positions = {row.position for row in added}
            for row in added:
                article.citations.remove(row)
            ordered_sources = sorted(article.sources, key=lambda row: (row.position, row.id or 0))
            for row in ordered_sources[len(before.snapshot['sources']):]:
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
        if not row.decision_history and json.loads(row.payload_json).get("run") == str(run_id):
            db.delete(row)
            removed += 1
    return "restored" if revisions else "review_only" if removed else "untouched"
