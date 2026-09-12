import re
from typing import Set

from flask import render_template
from flask.views import MethodView

from components.decorators.db import get_session

from services.public_content import (
    get_public_article_directory,
    get_public_category_tree,
)

IGNORED_WORDS: Set[str] = {
    # Титулы священнослужителей
    'митрополит', 'архиепископ', 'епископ', 'протоиерей', 'иерей',
    'диакон', 'иподиакон', 'псаломщик', 'архимандрит', 'игумен',
    'игуменья', 'монахиня', 'иеромонах', 'протодиакон',
    # Сокращённые титулы (встречаются в данных)
    'б', 'иер', 'прот', 'диак', 'псал', 'архим', 'игум', 'мон', 'еп', 'иером',
    # Типы церковных зданий и учреждений
    'церковь', 'собор', 'монастырь', 'храм', 'часовня', 'скит',
    # Предлоги и служебные слова
    'в', 'во', 'на', 'при', 'у', 'за', 'из', 'от', 'до', 'по', 'с', 'к', 'о',
    'об', 'под', 'над', 'перед', 'через', 'без', 'для', 'ради',
    # Части служебных фраз («в честь», «во имя», «именем»)
    'честь', 'имя', 'именем',
    # Сокращения святых и мучеников
    'св', 'мч', 'ап', 'прор', 'мц', 'блж',
}

def get_alphabetical_key(title: str) -> str:
    """
    Возвращает первую значимую букву названия статьи для алфавитного указателя.

    Алгоритм:
      1. Приводит строку к нижнему регистру и извлекает все слова (учитывая дефисы).
      2. Пропускает слова, входящие в множество IGNORED_WORDS.
      3. Первое непропущенное слово считается значимым; возвращается его первая буква (заглавная).
      4. Если значимых слов нет – возвращает пустую строку.
    """
    if not title or not title.strip():
        return ''

    # Извлекаем слова, сохраняя оригинальное написание для первой буквы.
    # Слова могут содержать дефисы (например, "Христорождественская").
    words = re.findall(r'[A-Za-zА-Яа-яёЁ-]+', title.strip())
    if not words:
        return ''

    for word in words:
        lower_word = word.lower()
        # Если слово не в игнорируемом списке – оно значимое
        if lower_word not in IGNORED_WORDS:
            return word[0].upper()

    # Если все слова были проигнорированы
    return ''

class AlphabeticalListPage(MethodView):
    @get_session
    def get(self, db_session):

        articles_with_letters = [
            {
                'title': article.title,
                'slug': article.slug,
                'category_slug': article.category_slug,
                'letter': get_alphabetical_key(article.title),
            }
            for article in get_public_article_directory(db_session).items
        ]

        context = {
            'articles': articles_with_letters,
            'nav_categories': get_public_category_tree(db_session),
        }

        return render_template(
            'public/alphabetical_list/index.html',
            **context
        )
