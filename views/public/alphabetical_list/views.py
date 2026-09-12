import re
from collections import defaultdict
from typing import Iterable, Set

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
    'митрополита', 'архиепископа', 'епископа', 'протоиерея', 'иерея',
    'диакона', 'иподиакона', 'псаломщика', 'архимандрита', 'игумена',
    'игуменьи', 'монахини', 'иеромонаха', 'протодиакона',
    # Сокращённые титулы (встречаются в данных)
    'б', 'иер', 'прот', 'диак', 'псал', 'архим', 'игум', 'мон', 'еп', 'иером',
    # Типы церковных зданий и их частые падежные формы
    'церковь', 'церкви', 'собор', 'собора', 'монастырь', 'монастыря',
    'храм', 'храма', 'часовня', 'часовни', 'скит', 'скита',
    # Предлоги и служебные слова
    'в', 'во', 'на', 'при', 'у', 'за', 'из', 'от', 'до', 'по', 'с', 'к', 'о',
    'об', 'под', 'над', 'перед', 'через', 'без', 'для', 'ради',
    # Части служебных фраз («в честь», «во имя», «в память»)
    'честь', 'имя', 'именем', 'память',
    # Обозначения святых, мучеников и апостолов
    'св', 'свт', 'святой', 'святого', 'святителя', 'мч', 'сщмч',
    'мученика', 'ап', 'апостола', 'прор', 'пророка', 'мц', 'мученицы',
    'блж', 'блаженного', 'прп', 'преподобного',
}

RUSSIAN_ALPHABET = tuple('АБВГДЕЁЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯ')
LATIN_ALPHABET = tuple('ABCDEFGHIJKLMNOPQRSTUVWXYZ')
OTHER_GROUP = '#'
ALPHABET_ORDER = {
    letter: index
    for index, letter in enumerate(RUSSIAN_ALPHABET + LATIN_ALPHABET)
}


def get_alphabetical_key(title: str) -> str:
    """Return the first meaningful title letter or the «Прочее» group."""
    if not title or not title.strip():
        return OTHER_GROUP

    words = re.findall(r'[A-Za-zА-Яа-яёЁ-]+', title.strip())
    for word in words:
        if word.lower() not in IGNORED_WORDS:
            return word[0].upper()
    return OTHER_GROUP


def _letter_sort_key(letter: str):
    return ALPHABET_ORDER.get(letter, len(ALPHABET_ORDER)), letter


def build_alphabetical_groups(articles: Iterable) -> list[dict]:
    """Prepare stable groups once instead of sorting and grouping in Jinja."""
    grouped = defaultdict(list)
    for article in articles:
        grouped[get_alphabetical_key(article.title)].append({
            'title': article.title,
            'slug': article.slug,
            'category_slug': article.category_slug,
            'category_name': article.category_name,
        })

    groups = []
    for letter in sorted(grouped, key=_letter_sort_key):
        items = sorted(
            grouped[letter],
            key=lambda article: article['title'].casefold().replace('ё', 'е'),
        )
        groups.append({
            'letter': letter,
            'label': 'Прочее' if letter == OTHER_GROUP else letter,
            'anchor_id': 'other' if letter == OTHER_GROUP else letter.lower(),
            'articles': items,
            'count': len(items),
        })
    return groups


class AlphabeticalListPage(MethodView):
    @get_session
    def get(self, db_session):
        articles = get_public_article_directory(db_session).items
        groups = build_alphabetical_groups(articles)

        return render_template(
            'public/alphabetical_list/index.html',
            articles=articles,
            groups=groups,
            letter_navigation=[
                {
                    'letter': group['letter'],
                    'label': group['label'],
                    'anchor_id': group['anchor_id'],
                    'count': group['count'],
                }
                for group in groups
            ],
            articles_count=len(articles),
            nav_categories=get_public_category_tree(db_session),
        )
