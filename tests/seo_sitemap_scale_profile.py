"""Локальный профиль sitemap на отдельной пустой PostgreSQL/Redis БД.

Запускать на синтетической базе vrn_seo_profile после alembic upgrade head:
PYTHONPATH=tests python tests/seo_sitemap_scale_profile.py
"""
import json
import time
import tracemalloc
from uuid import uuid4
from xml.etree import ElementTree

import sqlalchemy as sa
from sqlalchemy.orm import Session

from app import create_app
from components.models import Article, ArticleCitation, ArticleProfile, ArticleSource, HistoricalEntity, ResearchSource, User, DictionaryEntry
from database import engine
from setting import config
from services.citation_binding import citation_snapshot
from services.research_locator import digest


def seed(start, end):
    with Session(engine) as db:
        author = db.scalar(sa.select(User).where(User.username == "seo-fixture"))
        if author is None:
            author = User(username="seo-fixture", email="seo@example.test",
                          hash_password="fixture-disabled", role="admin", user_data={})
            db.add(author)
            db.flush()
            hidden = Article(title="Скрытая статья", slug="seo-draft", status="draft",
                             content="<p>Синтетический черновик</p>", author=author)
            source = ResearchSource(title="Непубличный источник", fingerprint=uuid4().hex)
            db.add(ArticleCitation(article=hidden, source=source))
        articles = [Article(title=f"Синтетическая статья {i:05d}", slug=f"seo-{i}",
                            status="published", content="<p>Синтетический архив</p>", author=author)
                    for i in range(start, end)]
        db.add_all(articles)
        db.flush()
        # 10% публикаций имеют отдельную персону, точную цитату и активную
        # карточку словаря с подтверждённым снимком; ещё 5%
        # содержат старую плоскую библиографию с однозначным совпадением.
        # Остальные — старые HTML, без искусственной генерации оценок.
        dictionary_citations = []
        for i, article in zip(range(start, end), articles):
            if i % 10 == 0:
                entity = HistoricalEntity(kind="person", canonical_name=f"Персона {i}",
                                          slug=f"seo-person-{i}", primary_article_id=article.id)
                source = ResearchSource(title=f"Источник {i}", source_type="archive",
                                        archive_code=f"Ф. {i}", fingerprint=uuid4().hex)
                citation = ArticleCitation(article=article, source=source, pages="1")
                db.add_all([ArticleProfile(article=article, entity=entity, kind="person"), citation])
                dictionary_citations.append((i, citation, article, source))
            elif i % 20 == 5:
                title = f"Старый источник {i}"
                code = f"Ф. {i}"
                db.add_all([ResearchSource(title=title, source_type="archive", archive_code=code,
                                           fingerprint=uuid4().hex),
                            ArticleSource(article=article, title=title, archive_code=code, pages="2")])
        db.flush()
        for i, citation, article, source in dictionary_citations:
            values = dict(term=f"Синтетический термин {i}", kind="term", definition="Синтетическое значение",
                          **citation_snapshot(citation, article, source))
            db.add(DictionaryEntry(**values, fingerprint=digest(values), active=True, version=1, reviewed_by=author.id))
        db.commit()


def measure(app, size, phase):
    statements = []
    def trace(conn, cursor, statement, params, context, many):
        statements.append(statement.lstrip().split(None, 1)[0].upper())
    sa.event.listen(engine, "before_cursor_execute", trace)
    tracemalloc.start()
    start = time.perf_counter()
    try:
        response = app.test_client().get("/sitemap.xml", base_url=app.config["PUBLIC_BASE_URL"])
        duration = time.perf_counter() - start
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
        sa.event.remove(engine, "before_cursor_execute", trace)
    assert response.status_code == 200
    root = ElementTree.fromstring(response.data)
    links = [node.text for node in root.findall(".//{*}loc")]
    assert len(links) == len(set(links)) == size + (size // 10) * 3 + size // 20 + 6
    assert not any("seo-draft" in link for link in links)
    assert not root.findall(".//{*}lastmod")
    assert set(statements) <= {"SELECT", "SAVEPOINT", "RELEASE"}, statements
    return dict(articles=size, phase=phase, urls=len(links), queries=statements.count("SELECT"), sql_total=len(statements),
                bytes=len(response.data), seconds=round(duration, 4), peak_kib=round(peak/1024, 1))


def main():
    if config.DB_NAME != "vrn_seo_profile" or engine.dialect.name != "postgresql":
        raise RuntimeError("Требуется отдельная синтетическая PostgreSQL база vrn_seo_profile")
    with Session(engine) as db:
        if db.scalar(sa.select(sa.func.count(Article.id))) or db.scalar(sa.select(sa.func.count(User.id))):
            raise RuntimeError("Перед профилированием база должна быть пустой")
    app = create_app()
    app.config.update(TESTING=True, CONTENT_CACHE_ENABLED=True,
                      CACHE_KEY_PREFIX=f"seo-profile-{uuid4().hex}:")
    results = []
    for start, end in ((0, 1500), (1500, 5000)):
        seed(start, end)
        results.extend(measure(app, end, phase) for phase in ("cold", "warm"))
    for phase in ("cold", "warm"):
        small, large = (r for r in results if r["phase"] == phase)
        assert large["queries"] <= small["queries"] + 1, results
    # Настоящий прогретый Redis: исчезновение последнего свидетельства без
    # пересохранения статьи или изменения её дат и HTML.
    with Session(engine) as db:
        citation = db.scalar(sa.select(ArticleCitation).join(Article).where(Article.slug == "seo-0"))
        article_id, source_id = citation.article_id, citation.source_id
        article = db.get(Article, article_id)
        entry_id = db.scalar(sa.select(DictionaryEntry.id).where(DictionaryEntry.citation_id == citation.id))
        before = (article.content, article.created_at, article.updated_at)
        with app.test_request_context("/"):
            from flask import url_for
            path = url_for("public.source_detail", source_id=source_id)
            dictionary_path = url_for("public.dictionary_detail", entry_id=entry_id)
        client = app.test_client()
        origin = app.config["PUBLIC_BASE_URL"]
        for _ in range(2):
            assert client.get(path, base_url=origin).status_code == 200
            assert client.get(dictionary_path, base_url=origin).status_code == 200
        assert origin + path in client.get("/sitemap.xml", base_url=origin).get_data(as_text=True)
        assert origin + dictionary_path in client.get("/sitemap.xml", base_url=origin).get_data(as_text=True)
        db.delete(citation)
        db.commit()
        assert client.get(path, base_url=origin).status_code == 404
        assert client.get(dictionary_path, base_url=origin).status_code == 404
        assert origin + dictionary_path not in client.get("/sitemap.xml", base_url=origin).get_data(as_text=True)
        assert origin + path not in client.get("/sitemap.xml", base_url=origin).get_data(as_text=True)
        db.refresh(article)
        assert before == (article.content, article.created_at, article.updated_at)
    print(json.dumps({"measurements": results, "warm_redis_source_and_dictionary_revocation": "PASS"}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
