import re
from bs4 import BeautifulSoup


# Normal HTML block/line boundaries separate words; inline formatting does not.
# Use the actual DOM text for inline nodes (letters, digits, punctuation, etc.).
_TEXT_BOUNDARIES = {
    "address", "article", "aside", "blockquote", "br", "caption", "dd", "details",
    "div", "dl", "dt", "fieldset", "figcaption", "figure", "footer", "form",
    "h1", "h2", "h3", "h4", "h5", "h6", "header", "hgroup", "hr", "li", "main",
    "menu", "nav", "ol", "p", "pre", "section", "summary", "table", "tbody",
    "td", "tfoot", "th", "thead", "tr", "ul",
}


class ContentQualityService:
    """Сервис проверки качества контента."""

    @staticmethod
    def clean_text(html: str | None, *, visible_only: bool = False) -> str:
        """
        Преобразует HTML в обычный текст.

        <p><br></p>      -> ""
        <p>&nbsp;</p>    -> ""
        <h2>Заголовок</h2> -> "Заголовок"
        """

        if not html:
            return ""

        soup = BeautifulSoup(html, "html.parser")
        if visible_only:
            # Metadata/excerpts must not turn hidden or executable markup into
            # a public search snippet. Historical quality checks use the old default.
            for node in soup.select('script,style,noscript,template,iframe,object,embed,form,svg,[hidden],[aria-hidden="true"]'):
                if node.parent is not None:node.decompose()
            for node in soup.find_all(style=True):
                if node.parent is not None and re.search(r'display\s*:\s*none|visibility\s*:\s*hidden',node.get('style',''),re.I):
                    node.decompose()
            # Separating every text node breaks words and punctuation across
            # inline markup. Insert whitespace only at structural boundaries,
            # then collapse actual whitespace once.
            for node in soup.find_all(_TEXT_BOUNDARIES):
                node.insert_before(" ")
                node.insert_after(" ")
            return ContentQualityService.normalize_text(soup.get_text())
        return ContentQualityService.normalize_text(soup.get_text(" "))

    @staticmethod
    def normalize_text(text: str | None) -> str:
        """Normalize already-plain text without interpreting literal markup."""
        return re.sub(r"\s+", " ", (text or "").replace("\xa0", " ")).strip()

    @classmethod
    def is_empty(cls, html: str | None) -> bool:
        return cls.clean_text(html) == ""

    @classmethod
    def text_length(cls, html: str | None) -> int:
        return len(cls.clean_text(html))

    @classmethod
    def generate_description(cls, article) -> str:
        text = cls.clean_text(article.content)

        if text:
            if len(text) > 160:
                return text[:160].rsplit(" ", 1)[0] + "..."
            return text

        return article.title
    
    @classmethod
    def check_article(cls, article) -> dict:
        text = cls.clean_text(article.content)

        return {
            "empty": text == "",
            "short": len(text) < 300,
            "has_preview": bool(article.preview_image),
            "has_category": bool(article.category_id),
            "has_description": bool(text),
            "length": len(text),
        }