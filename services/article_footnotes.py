"""Article-scoped citation markers; numbering belongs to presentation only."""
from bs4 import BeautifulSoup
from markupsafe import Markup
from urllib.parse import urlparse

from utils.html_sanitizer import sanitize_rich_html


def article_markers(html):
    return BeautifulSoup(html or "", "html.parser").select("sup[data-citation-key]")


def validate_markers(html, keys):
    if any(marker["data-citation-key"] not in keys for marker in article_markers(html)):
        raise ValueError("Сноска ссылается на отсутствующий источник. Сначала исправьте или удалите ссылку в тексте.")


def render_article_footnotes(article):
    soup = BeautifulSoup(sanitize_rich_html(article.content), "html.parser")
    markers = soup.select("sup[data-citation-key]")
    if not markers:
        return Markup(str(soup)), []
    citations = {citation.citation_key: citation for citation in article.citations}
    notes = {}
    for marker in markers:
        key = marker["data-citation-key"]
        citation = citations.get(key)
        if citation is None:
            marker.replace_with("[?]")
            continue
        if key not in notes:
            notes[key] = {"citation": citation, "number": len(notes) + 1, "refs": []}
        note = notes[key]
        number = note["number"]
        ref = f"footnote-ref-{number}-{len(note['refs']) + 1}"
        note["refs"].append(ref)
        marker.attrs = {"class": "article-footnote"}
        marker.clear()
        anchor = soup.new_tag("a", attrs={
            "id": ref, "href": f"#footnote-{number}",
            "aria-label": f"Сноска {number}", "aria-describedby": f"{ref}-preview",
        })
        anchor.string = f"[{number}]"
        marker.append(anchor)
        preview = soup.new_tag("span", attrs={"class": "article-footnote-preview"})
        description = soup.new_tag("span", id=f"{ref}-preview")
        source = citation.source
        description.string = " · ".join(filter(None, (
            source.title, source.publication, str(source.publication_year or ""),
            source.issue, source.archive_code, citation.pages, citation.quote, citation.note,
        )))
        preview.append(description)
        url = source.url
        try:
            parsed = urlparse(url) if url else None
        except ValueError:
            parsed = None
        if parsed and parsed.scheme in {"http", "https"} and parsed.netloc:
            link = soup.new_tag("a", href=url, rel="noopener noreferrer")
            link.string = "Цифровая копия"
            preview.append(link)
        jump = soup.new_tag("a", href=f"#footnote-{number}")
        jump.string = "К примечанию"
        preview.append(jump)
        marker.append(preview)
    return Markup(str(soup)), list(notes.values())


def article_bibliography(sources, footnotes):
    """Keep local details not represented in endnotes; list cited sources once."""
    if not footnotes:
        return sources

    def identity(source):
        return tuple(getattr(source, field) for field in
                     ("title", "publication", "publication_year", "issue", "archive_code", "url"))

    cited = {
        (*identity(note["citation"].source), note["citation"].pages, note["citation"].note)
        for note in footnotes
    }
    seen = set()
    result = []
    for source in sources:
        detail = (*identity(source), source.pages, source.note)
        record = (*detail[:-2], None, None) if detail in cited else detail
        if record not in seen:
            seen.add(record)
            result.append(source.model_copy(update={"pages": record[-2], "note": record[-1]}))
    return result
