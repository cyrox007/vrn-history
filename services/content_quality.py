import re
from bs4 import BeautifulSoup


class ContentQualityService:
    """Сервис проверки качества контента."""

    @staticmethod
    def clean_text(html: str | None) -> str:
        """
        Преобразует HTML в обычный текст.

        <p><br></p>      -> ""
        <p>&nbsp;</p>    -> ""
        <h2>Заголовок</h2> -> "Заголовок"
        """

        if not html:
            return ""

        soup = BeautifulSoup(html, "html.parser")
        text = soup.get_text(" ")

        # HTML неразрывные пробелы
        text = text.replace("\xa0", " ")

        # Схлопываем любые пробелы
        text = re.sub(r"\s+", " ", text)

        return text.strip()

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