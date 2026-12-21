"""Loopback-only Flask acceptance fixture. Never use a production DB."""
import json
import os
from datetime import datetime
from components.models.research import ArticleSource
from pathlib import Path
from unittest.mock import patch

from flask import abort, jsonify, request
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app import create_app
from components.models import Article, Category, User
from components.models.user import default_user_data
from database import Base
from scripts.backfill_legacy_footnotes import run
from setting import config
from test_admin_collaboration import FakeRedis

work = Path(__file__).parent
port = int(os.getenv("FIXTURE_PORT", "48983"))
hosting = f"http://127.0.0.1:{port}"
postgres = os.getenv("ACCEPTANCE_POSTGRES") == "1"
if postgres:
    assert config.DB_NAME == "vrn_history_acceptance" and config.DB_HOST in {"localhost", "127.0.0.1"}
    from database import engine
    assert config.redis.ping()
else:
    config.redis = FakeRedis()
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
app = create_app()
app.config.update(
    TESTING=True, CONTENT_CACHE_ENABLED=False, SESSION_COOKIE_SECURE=False,
    CANONICAL_HOST_REDIRECT_ENABLED=False, PUBLIC_BASE_URL=hosting,
)

raw = (
    '<p><b>Исходное выделение</b> и <em>исходный курсив</em>. Ссылка '
    '(ВорЕВ, <span>1901</span>. <a href="https://archive.example.test/17"><i>№ 17</i></a>. '
    '<strong>Ч. офиц.</strong> С. 314)</p>'
    '<blockquote>Исходная цитата</blockquote>'
    '<ol><li>Первый пункт</li><li>Второй пункт</li></ol>'
    '<table><tbody><tr><td>Архив</td><td>Лист</td></tr><tr><td>Том 2</td><td>Лист 12</td></tr></tbody></table>'
    '<p>Завершающая строка.</p>'
)

db = Session(engine)
editor = User(username="fixture-editor", email="editor@example.test", hash_password="unused",
              user_data={**default_user_data(), "role": "admin", "firstname": "Алексий",
                         "surname": "Петров", "is_monk": True, "church_rank": "hieromonk"})
editor.set_password("isolated-fixture-editor")
category = Category(name="Испытания", slug="fixture")
articles = [
    Article(title=f"Стендовая статья {count}", slug=f"footnotes-{count}", content=raw,
            author=editor, category=category, status="published", created_at=datetime(2023, 5, 1))
    for count in range(1, 5)
]
db.add_all(articles)
db.commit()
ids = [a.id for a in articles]
author_id = editor.id
dry = run(db, emit=lambda _: None, batch_size=2)
rows = []
apply = run(db, apply=True, emit=rows.append, batch_size=2)
assert dry == apply
assert apply["total"]["articles"] == apply["total"]["links"] == 4
assert apply["sources"] == {"created": 1, "reused": 0}
enriched = {}
for article in articles:
    key = article.citations[0].citation_key
    marker = f'<sup data-citation-key="{key}">[]</sup>'
    assert article.content.count(marker) == 1
    assert article.content.replace(marker, "") == raw
    assert article.citations[0].source.url == "https://archive.example.test/17"
    assert article.citations[0].pages == "314"
    enriched[article.id] = dict(raw=raw, html=article.content, key=key)
legacy = Article(title="Старый материал без автора", slug="old-bibliography", category=category,
                 status="published", content="<p>Исходный текст без маркеров.</p>",
                 created_at=datetime(1998, 11, 5))
legacy.sources.extend([
    ArticleSource(title="Становая опись", archive_code="ГАВО. Ф. 1. Оп. 2. Д. 3.", pages="Л. 6 об.", position=0),
    ArticleSource(title="Книга епархии", publication_year=1899, pages="18–20", position=1),
    ArticleSource(title="Хроника <em>текст</em>", publication="ВорЕВ", publication_year=1901,
                  issue="17. Ч. офиц.", url="https://archive.example.test/Scan", position=2),
    ArticleSource(title="Хроника <em>текст</em>", publication="ВорЕВ", publication_year=1901,
                  issue="17. Приложение", url="https://archive.example.test/scan", position=3),
    ArticleSource(title="Неполная ссылка", note="Известная исходная подпись", position=4),
])
blank = Article(title="Публикация без источников", slug="no-bibliography", category=category,
                status="published", content="<p>Самостоятельный текст.</p>",
                created_at=datetime(1998, 11, 6))
author_profiles = [
    ("with-patronymic", {"firstname": "Александр", "middlename": "Иванович", "surname": "Петров",
                          "church_rank": "priest"}),
    ("without-patronymic", {"firstname": "Александр", "surname": "Петров"}),
    ("without-surname", {"firstname": "Александр", "middlename": "Иванович"}),
    ("monk-without-surname", {"firstname": "Иона", "is_monk": True, "church_rank": "monk"}),
    ("rank-without-name", {"church_rank": "priest"}),
]
for slug, profile in author_profiles:
    owner = User(username=slug, email=f"{slug}@example.test", hash_password="unused",
                 user_data={**default_user_data(), **profile})
    db.add(Article(title="Проверка имени автора", slug=slug, category=category, author=owner,
                   status="published", content="<p>Самостоятельный текст.</p>",
                   created_at=datetime(2000, 1, 1)))
db.add_all([legacy, blank])
db.commit()
(work / "batch-initial.json").write_text(json.dumps({
    "dry_run": dry, "apply": apply, "apply_run": json.loads(rows[0])["run_id"],
    "html_byte_exact_after_removing_marker": len(enriched),
    "db": "PostgreSQL" if postgres else "SQLite", "redis": "real" if postgres else "fixture",
}, indent=2, ensure_ascii=False))


@app.get("/__acceptance__/ready")
def ready():
    return jsonify({"article_ids": ids, "editor": author_id, "checks": enriched,
                    "db": "PostgreSQL" if postgres else "SQLite"})


@app.get("/__acceptance__/article/<int:article_id>")
def published(article_id):
    if article_id not in ids or request.remote_addr != "127.0.0.1":
        abort(404)
    db.expire_all()
    article = db.get(Article, article_id)
    return jsonify({
        "title": article.title, "html": article.content, "slug": article.slug, "status": article.status,
        "citations": [{"key": citation.citation_key, "pages": citation.pages,
                       "note": citation.note, "url": citation.source.url, "title": citation.source.title}
                      for citation in article.citations],
    })


@app.post("/__acceptance__/repeat/<int:article_id>")
def repeat(article_id):
    if article_id not in ids or request.remote_addr != "127.0.0.1":
        abort(404)
    db.expire_all()
    article = db.get(Article, article_id)
    before = (article.content, [(item.id, item.citation_key, item.source_id, item.note)
                               for item in article.citations])
    db.rollback()
    dry = run(db, article_id=article_id, emit=lambda _: None)
    apply = run(db, article_id=article_id, apply=True, emit=lambda _: None)
    after = (article.content, [(item.id, item.citation_key, item.source_id, item.note)
                              for item in article.citations])
    return jsonify({"dry": dry, "apply": apply, "same_html_and_citation_data": before == after})


# This controlled stand uses real login, CSRF, routes and database operations.
# Only outbound side effects are stubbed; no notifications or indexing leave it.
from contextlib import ExitStack
from views.dashboard.articles import views

with ExitStack() as patches:
    patches.enter_context(patch("components.decorators.db.db_session", db))
    patches.enter_context(patch("components.decorators.auth.db_session", db))
    patches.enter_context(patch.object(views, "add_article_to_index"))
    patches.enter_context(patch.object(views, "notify_indexnow"))
    # Disable CSRF only for the loopback proof endpoint, not for product forms.
    from setting import csrf
    csrf.exempt(repeat)
    app.run("127.0.0.1", port, threaded=False, use_reloader=False)
