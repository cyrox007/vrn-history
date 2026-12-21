import re

import bleach
from bs4 import BeautifulSoup
from bleach.css_sanitizer import CSSSanitizer
from markupsafe import Markup

ALLOWED_TAGS = {
    "p", "br", "h2", "h3", "h4", "h5",
    "strong", "b", "em", "i", "u", "s",
    "blockquote", "ol", "ul", "li",
    "a", "img", "figure", "figcaption",
    "span", "div", "pre", "code", "sub", "sup",
    "table", "thead", "tbody", "tr", "th", "td",
}
ALLOWED_ATTRIBUTES = {
    "*": ["class", "style"],
    "a": ["href", "title", "target", "rel"],
    "img": ["src", "alt", "title", "width", "height"],
    "th": ["colspan", "rowspan"],
    "td": ["colspan", "rowspan"],
}
CITATION_KEY_RE = re.compile(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}")


EXPORT_ANCHOR_RE = re.compile(r"[\w:.-]{1,160}\Z", re.UNICODE)


def allowed_attribute(tag, name, value):
    if tag == "sup" and name == "data-citation-key":
        return CITATION_KEY_RE.fullmatch(value) is not None
    return name in ALLOWED_ATTRIBUTES.get(tag, ()) or name in ALLOWED_ATTRIBUTES["*"]


CSS_SANITIZER = CSSSanitizer(
    allowed_css_properties=[
        "color", "background-color", "text-align", "font-size",
        "font-weight", "font-style", "text-decoration",
    ]
)
def _make_cleaner(*, preserve_anchors=False):
    # Bleach parsers hold mutable state; never share them between requests.
    def export_attribute(tag, name, value):
        if (name == "id" and tag not in {"thead", "tbody", "tr"}) or (tag == "a" and name == "name"):
            return EXPORT_ANCHOR_RE.fullmatch(value) is not None
        return allowed_attribute(tag, name, value)

    return bleach.Cleaner(
        tags=ALLOWED_TAGS,
        attributes=export_attribute if preserve_anchors else allowed_attribute,
        protocols={"http", "https", "mailto"},
        css_sanitizer=CSS_SANITIZER,
        strip=True,
        strip_comments=True,
    )


def sanitize_rich_html(value: str | None, *, preserve_anchors: bool = False) -> str:
    # Preserve validated legacy destinations only in the detached document export.
    cleaned = _make_cleaner(preserve_anchors=preserve_anchors).clean(value or "")
    soup = BeautifulSoup(cleaned, "html.parser")
    for link in soup.find_all("a", target="_blank"):
        link["rel"] = "noopener noreferrer"
    return str(soup)


def safe_rich_html(value: str | None) -> Markup:
    return Markup(sanitize_rich_html(value))
