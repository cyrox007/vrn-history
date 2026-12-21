"""Article-scoped citation markers; numbering belongs to presentation only."""
from bs4 import BeautifulSoup
from markupsafe import Markup
from services.bibliographic_formatter import source_reference

from utils.html_sanitizer import sanitize_rich_html


def article_markers(html):
    return BeautifulSoup(html or "", "html.parser").select("sup[data-citation-key]")


def citation_marker_numbers(markers, valid_keys):
    """Number each known citation once, in displayed marker order."""
    numbers = {}
    for marker in markers:
        key = marker["data-citation-key"]
        if key in valid_keys and key not in numbers:
            numbers[key] = len(numbers) + 1
    return numbers


def validate_markers(html, keys):
    if any(marker["data-citation-key"] not in keys for marker in article_markers(html)):
        raise ValueError("Сноска ссылается на отсутствующий источник. Сначала исправьте или удалите ссылку в тексте.")


def render_article_footnotes(article, *, source_href=None):
    soup = BeautifulSoup(sanitize_rich_html(article.content), "html.parser")
    markers = soup.select("sup[data-citation-key]")
    if not markers:
        return Markup(str(soup)), []
    citations = {citation.citation_key: citation for citation in article.citations}
    notes = {}
    numbers = citation_marker_numbers(markers, citations)
    for marker in markers:
        key = marker["data-citation-key"]
        citation = citations.get(key)
        if citation is None:
            marker.replace_with("[?]")
            continue
        if key not in notes:
            notes[key] = {
                "citation": citation, "number": numbers[key], "refs": [],
                "reference": source_reference(citation.source, pages=citation.pages),
                "short_reference": source_reference(citation.source, pages=citation.pages, short=True),
            }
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
        short = note["short_reference"]
        description.string = " · ".join(filter(None, (short.text, citation.quote, citation.note))) or "Примечание"
        preview.append(description)
        if short.url:
            link = soup.new_tag("a", href=short.url, rel="noopener noreferrer")
            link.string = "Цифровая копия"
            preview.append(link)
        if source_href:
            source_link = soup.new_tag("a", href=source_href(citation.source.id))
            source_link.string = "Карточка источника"
            preview.append(source_link)
        jump = soup.new_tag("a", href=f"#footnote-{number}")
        jump.string = "К примечанию"
        preview.append(jump)
        marker.append(preview)
    return Markup(str(soup)), list(notes.values())
