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
CSS_SANITIZER = CSSSanitizer(
    allowed_css_properties=[
        "color", "background-color", "text-align", "font-size",
        "font-weight", "font-style", "text-decoration",
    ]
)
CLEANER = bleach.Cleaner(
    tags=ALLOWED_TAGS,
    attributes=ALLOWED_ATTRIBUTES,
    protocols={"http", "https", "mailto"},
    css_sanitizer=CSS_SANITIZER,
    strip=True,
    strip_comments=True,
)


def sanitize_rich_html(value: str | None) -> str:
    cleaned = CLEANER.clean(value or "")
    soup = BeautifulSoup(cleaned, "html.parser")
    for link in soup.find_all("a", target="_blank"):
        link["rel"] = "noopener noreferrer"
    return str(soup)


def safe_rich_html(value: str | None) -> Markup:
    return Markup(sanitize_rich_html(value))
