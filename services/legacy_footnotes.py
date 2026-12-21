"""Conservative, explicit backfill of pre-A01.1 citations; never rewrites prose."""
from collections import Counter, defaultdict
from html import unescape
from html.parser import HTMLParser
import json
import re

from sqlalchemy import select

from components.models import Article, ResearchSuggestion
from components.models.article_revision import ArticleRevision
from services.article_revisions import record_revision, snapshot_article
from services.research_extraction import content_hash
from utils.html_sanitizer import CITATION_KEY_RE

PERIODICAL = re.compile(r"\(\s*(?:ВорЕВ|ЦВ)\b[^()]{0,180}\)", re.I)
# У «ВорЕВ» есть отдельные приложения, страницы которых совпадают
# со страницами других частей того же выпуска. Часть не угадываем.
PART = r"(?:ч\.\s*(?P<part>неофиц|офиц)|(?P<supplement>приложение))"
ISSUE = r"(?P<issue>\d+(?:[-–/]\d+)?)"
PERIODICAL_NAME = r"\(\s*(?P<publication>ВорЕВ|ЦВ)"
PERIODICAL_LOCATOR = rf"\s*{PART}\.\s*с\.\s*(?P<pages>\d+(?:[-–]\d+)?)\s*\)"
PERIODICAL_DETAILS = re.compile(
    rf"{PERIODICAL_NAME},\s*(?P<year>\d{{4}})\.\s*№\s*{ISSUE}\.{PERIODICAL_LOCATOR}", re.I,
)
PERIODICAL_NUMBER_FIRST = re.compile(
    rf"{PERIODICAL_NAME}\s+№\s*{ISSUE},\s*(?P<year>\d{{4}})\.{PERIODICAL_LOCATOR}", re.I,
)
CATALOG_ISSUE = re.compile(rf"(?:№\s*)?{ISSUE}\s*[.,;]?\s*{PART}\.?")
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
        self.feed(html)
        self.close()

    def handle_starttag(self, name, attrs):
        if name not in VOID:
            line, col = self.getpos()
            self.stack.append((name, dict(attrs), self.lines[line - 1] + col, []))

    def handle_startendtag(self, name, attrs):
        pass

    def handle_endtag(self, name):
        for i in range(len(self.stack) - 1, -1, -1):
            tag, attrs, start, pieces = self.stack[i]
            if tag != name:
                continue
            if (tag == "sup" and not attrs.get("data-citation-key")) or (
                tag == "a" and (attrs.get("href") or "").startswith("#")
            ):
                label = unescape("".join(pieces)).strip()
                if re.fullmatch(r"\[?\d{1,4}\]?", label):
                    self.baseline.append((start, label, "superscript" if tag == "sup" else "anchor"))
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
    periodicals = {"ворев": "ворев", "воронежские епархиальные ведомости": "ворев",
                   "цв": "цв", "церковные ведомости": "цв"}
    publication = periodicals.get(_norm(source.publication) or _norm(source.title))
    issue = CATALOG_ISSUE.fullmatch(_norm(source.issue))
    pages = _norm(citation.pages)
    if publication and source.publication_year and issue and re.fullmatch(r"\d+(?:-\d+)?", pages):
        part = issue["part"] or issue["supplement"]
        yield ("periodical", publication, str(source.publication_year), issue["issue"], part, pages)


def _periodical_identity(details):
    return ("periodical", details["publication"], details["year"], details["issue"],
            details["part"] or details["supplement"], details["pages"])


def plan(article):
    html = article.content or ""
    scan = _Scan(html)
    index = defaultdict(set)
    for citation in article.citations:
        key = citation.citation_key
        if key and CITATION_KEY_RE.fullmatch(key):
            for identity in _identities(citation):
                index[identity].add(key)
    matches = []
    review = Counter()
    for _, label, kind in scan.baseline:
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
                tail = html[start + hit.end():]
                if tail.startswith('<sup data-citation-key='):
                    occupied.append(hit.span())
                    continue
                literal = _norm(label[1:-1])
                keys = set(index.get(("literal", literal), ()))
                normalized = _norm(label)
                details = (PERIODICAL_DETAILS.fullmatch(normalized)
                           or PERIODICAL_NUMBER_FIRST.fullmatch(normalized))
                if details:
                    keys.update(index.get(_periodical_identity(details), ()))
                if kind == "literal" and not keys:
                    # No guess based on an ordinary phrase in parentheses.
                    continue
                occupied.append(hit.span())
                if len(keys) == 1 and kind != "bracket":
                    matches.append((start + hit.end(), next(iter(keys))))
                else:
                    review["conflict" if len(keys) > 1 else kind, label] += 1

    new = html
    for offset, key in sorted(matches, reverse=True):
        new = new[:offset] + f'<sup data-citation-key="{key}">[]</sup>' + new[offset:]
    return new, len(matches), review


def _fingerprint(kind, label):
    return content_hash(f"{VERSION}\0{kind}\0{_norm(label)}")


def process_article(db, article, *, run_id=None):
    """Without run_id this is a read-only plan. Apply and audit in one transaction."""
    new, linked, review = plan(article)
    rows = db.scalars(select(ResearchSuggestion).where(
        ResearchSuggestion.article_id == article.id,
        ResearchSuggestion.suggestion_type == "citation",
    )).all()
    by_key = {row.fingerprint: row for row in rows}
    pending = {(kind, label): count for (kind, label), count in review.items()
               if not (by_key.get(_fingerprint(kind, label))
                       and by_key[_fingerprint(kind, label)].status in {"accepted", "rejected"})}
    if run_id is not None:
        username = f"legacy-footnotes:{run_id}"
        if linked:
            record_revision(db, article, username=username, reason=BEFORE, skip_if_unchanged=False)
            article.content = new
            db.flush()
            record_revision(db, article, username=username, reason=AFTER, skip_if_unchanged=False)
        current_hash = content_hash(article.content)
        seen = set()
        for (kind, label), count in pending.items():
            fingerprint = _fingerprint(kind, label)
            if fingerprint in seen or fingerprint in by_key:
                continue
            seen.add(fingerprint)
            db.add(ResearchSuggestion(
                article_id=article.id, suggestion_type="citation", target_key=kind,
                evidence_text=label, payload_json=json.dumps({"run": str(run_id), "occurrences": count}),
                confidence=0, fingerprint=fingerprint,
                extractor_version=VERSION, content_hash=current_hash, status="pending",
            ))
    formats = Counter()
    for (kind, _), count in pending.items():
        formats[kind] += count
    return {"article_id": article.id, "linked": linked, "review_cases": sum(formats.values()),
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
