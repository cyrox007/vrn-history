import os
import re
import hashlib
import json
from threading import Lock

from bs4 import BeautifulSoup
from pymorphy3 import MorphAnalyzer
from sqlalchemy.orm import joinedload
from whoosh.analysis import NgramWordAnalyzer, StandardAnalyzer
from whoosh.fields import DATETIME, ID, TEXT, Schema
from whoosh.index import EmptyIndexError, create_in, exists_in, open_dir
from whoosh.qparser import MultifieldParser, OrGroup

from setting import config


morph = MorphAnalyzer()
INDEX_DIR = os.getenv("SEARCH_INDEX_DIR", os.path.join(config.BASE_DIR, "search", "index"))
_index_lock = Lock()


schema = Schema(
    id=ID(stored=True, unique=True),
    fingerprint=ID(stored=True),
    slug=ID(stored=True),
    category_slug=ID(stored=True),
    title=TEXT(stored=True, analyzer=NgramWordAnalyzer(minsize=2, maxsize=4)),
    content=TEXT(stored=False, analyzer=NgramWordAnalyzer(minsize=3, maxsize=5)),
    normalized_title=TEXT(stored=False, analyzer=StandardAnalyzer()),
    normalized_content=TEXT(stored=False, analyzer=StandardAnalyzer()),
    author=TEXT(stored=True, analyzer=StandardAnalyzer()),
    category=TEXT(stored=True, analyzer=StandardAnalyzer()),
    created_at=DATETIME(stored=True),
)


def normalize_text(value):
    """Remove HTML and convert Russian words to their dictionary forms."""
    if not value:
        return ""
    plain_text = BeautifulSoup(value, "html.parser").get_text(" ")
    words = re.findall(r"[A-Za-zА-Яа-яЁё0-9-]+", plain_text.lower())
    return " ".join(morph.parse(word)[0].normal_form for word in words)


def normalize_query(query):
    return normalize_text(query)


def get_index():
    os.makedirs(INDEX_DIR, exist_ok=True)
    try:
        idx = open_dir(INDEX_DIR) if exists_in(INDEX_DIR) else create_in(INDEX_DIR, schema)
    except EmptyIndexError:
        idx = create_in(INDEX_DIR, schema)

    return idx


def _author_name(article):
    if not article.author:
        return ""
    user_data = article.author.user_data or {}
    full_name = f"{user_data.get('surname', '')} {user_data.get('firstname', '')}".strip()
    return full_name or article.author.username


def _article_fields(article):
    return dict(
        id=str(article.id),
        slug=article.slug or "",
        category_slug=article.category.slug if article.category else "",
        title=article.title or "",
        content=article.content or "",
        author=_author_name(article),
        category=article.category.name if article.category else "",
        created_at=article.created_at,
    )


def _fingerprint(fields):
    return hashlib.sha256(json.dumps(fields, sort_keys=True, default=str,
                                    ensure_ascii=False).encode("utf-8")).hexdigest()


def _upgrade_writer_schema(writer):
    # Add fields transactionally; do not remove the live index on a read.
    for name in schema.names():
        if name not in writer.schema.names():
            writer.add_field(name, schema[name])


def _write_article(writer, article):
    fields = _article_fields(article)
    writer.update_document(
        **fields,
        fingerprint=_fingerprint(fields),
        normalized_title=normalize_text(article.title),
        normalized_content=normalize_text(article.content),
    )


def add_article_to_index(article):
    """Synchronize one article; non-public states always remove its document."""
    with _index_lock:
        writer = get_index().writer()
        try:
            _upgrade_writer_schema(writer)
            if article.status == "published":
                _write_article(writer, article)
            else:
                writer.delete_by_term("id", str(article.id))
            writer.commit()
        except Exception:
            writer.cancel()
            raise


def _reconcile_index(db_session, Article, *, force=False):
    """Repair missing, stale and extra documents in one Whoosh transaction."""
    with _index_lock:
        idx = get_index()
        writer = idx.writer()
        try:
            _upgrade_writer_schema(writer)
            with idx.searcher() as searcher:
                stored = {doc["id"]: doc.get("fingerprint")
                          for doc in searcher.all_stored_fields()}
            articles = (
                db_session.query(Article)
                .options(joinedload(Article.author), joinedload(Article.category))
                .filter(Article.status == "published")
                .yield_per(200)
            )
            count = 0
            for article in articles:
                key = str(article.id)
                previous = stored.pop(key, None)
                if force or previous != _fingerprint(_article_fields(article)):
                    _write_article(writer, article)
                count += 1
            for key in stored:
                writer.delete_by_term("id", key)
            writer.commit()
        except Exception:
            writer.cancel()
            raise
    return count


def ensure_index(db_session, Article):
    """Background reconciliation, including equal-count drift."""
    return _reconcile_index(db_session, Article)


def search_articles(query, limit=50, db_session=None, Article=None):
    """Read the current index; never rebuild it in a public request."""
    if limit <= 0:
        return []
    idx = get_index()
    normalized_query = normalize_query(query)
    if not normalized_query:
        return []

    with idx.searcher() as searcher:
        parser = MultifieldParser(
            [name for name in ("normalized_title", "normalized_content", "title", "content")
             if name in idx.schema.names()],
            schema=idx.schema,
            group=OrGroup,
        )
        results = searcher.search(parser.parse(normalized_query), limit=None)
        if db_session is None or Article is None:
            return [dict(hit) for hit in results[:limit]]
        visible = []
        for offset in range(0, len(results), 50):
            batch = [dict(hit) for hit in results[offset:offset + 50]]
            ids = [int(hit["id"]) for hit in batch if hit.get("id", "").isdigit()]
            articles = {
                str(article.id): article
                for article in db_session.query(Article)
                .options(joinedload(Article.author), joinedload(Article.category))
                .filter(Article.id.in_(ids), Article.status == "published").all()
            }
            for hit in batch:
                article = articles.get(hit.get("id"))
                if article is not None and hit.get("fingerprint") == _fingerprint(_article_fields(article)):
                    visible.append(hit)
                    if len(visible) == limit:
                        return visible
        return visible


def rebuild_index(db_session, Article):
    return _reconcile_index(db_session, Article, force=True)


def delete_article_from_index(article_id):
    with _index_lock:
        writer = get_index().writer()
        try:
            writer.delete_by_term("id", str(article_id))
            writer.commit()
        except Exception:
            writer.cancel()
            raise


def bulk_index_articles(articles):
    with _index_lock:
        idx = get_index()
        writer = idx.writer()
        try:
            _upgrade_writer_schema(writer)
            for article in articles:
                if article.status == "published":
                    _write_article(writer, article)
                else:
                    writer.delete_by_term("id", str(article.id))
            writer.commit(optimize=True)
        except Exception:
            writer.cancel()
            raise

