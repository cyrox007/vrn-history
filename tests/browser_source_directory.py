"""Isolated real Flask/PostgreSQL/Redis acceptance and R05 measurements."""
import json
import os
from pathlib import Path
from statistics import median
from threading import Thread
from time import perf_counter
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import urlopen
from uuid import uuid4

import sqlalchemy as sa
from playwright.sync_api import sync_playwright
from werkzeug.serving import make_server

from app import create_app
from components.models import Article, ArticleCitation, ResearchSource
from components.models.historical_entity import HistoricalEntity
from components.models.historical_event import EventCitation, HistoricalEvent, HistoricalEventParticipant
from components.models.historical_relation import HistoricalRelation, HistoricalRelationEvidence
from components.models.research import ArticleProfile, ArticleSource
from database import SessionFactory, engine
from services.research_sources import CANONICAL_SOURCE_FIELDS
from utils.content_cache import redis_client


OUT = Path("artifacts/source-directory")
ARTICLES = 240
SOURCES = 72


def seed():
    with SessionFactory() as db:
        all_sources = [ResearchSource(
            title=f"Приёмка: источник {i:03d}", source_type="archive" if i % 2 == 0 else "publication",
            publication="Приёмка", publication_year=1901 if i % 2 == 0 else 1902,
            issue=str(i + 1), archive_code=f"АРХ-ПРИЁМКА-{i:03d}",
            url=f"https://example.test/scan/{i}" if i % 3 != 1 else None,
            fingerprint=uuid4().hex,
        ) for i in range(SOURCES)]
        articles = [Article(title=f"Приёмка: статья {i:03d}", slug=f"source-ci-article-{i:03d}",
                            status="published", content="<p>Исходный исторический текст.</p>")
                    for i in range(ARTICLES)]
        db.add_all(all_sources + articles)
        hot = all_sources[0]

        def cite(article, source, pages, marker=False):
            key = str(uuid4())
            db.add(ArticleCitation(article=article, source=source, citation_key=key, pages=pages))
            if marker:
                article.content += f'<p>Ссылка <sup data-citation-key="{key}">[]</sup></p>'

        for i, article in enumerate(articles):
            cite(article, all_sources[1 + i % (SOURCES - 1)], str(i + 5), marker=False)
            if i < 128:
                cite(article, hot, str(i + 314), marker=i in (126, 127))
            old = all_sources[1 + (i + 11) % (SOURCES - 1)]
            db.add(ArticleSource(article=article, pages=f"л. {i+1}",
                                 **{key: getattr(old, key) for key in CANONICAL_SOURCE_FIELDS}))
        db.add(ArticleSource(article=articles[-1], pages="л. 200",
                             **{key: getattr(hot, key) for key in CANONICAL_SOURCE_FIELDS}))
        # A published origin and public cards are both present. A relation with
        # only an origin/evidence note has no explicit citation to this source.
        entity = HistoricalEntity(kind="person", canonical_name="Персона приёмки", slug="source-ci-person")
        related = HistoricalEntity(kind="person", canonical_name="Вторая персона", slug="source-ci-other-person")
        db.add_all([ArticleProfile(article=articles[127], entity=entity, kind="person"),
                    ArticleProfile(article=articles[126], entity=related, kind="person")])
        history = HistoricalEvent(event_type="service", title="Непубличный заголовок", origin_article=articles[127], start_year=1901)
        history.participants.append(HistoricalEventParticipant(entity=entity))
        history.citations.append(EventCitation(source=hot, pages="314", note="Непубличная помета"))
        relation = HistoricalRelation(source_entity=entity, target_entity=related, relation_type="associated_with")
        relation.evidence.append(HistoricalRelationEvidence(origin_article=articles[127], note="Приватное доказательство"))
        db.add_all([history, relation])
        db.commit()
        return hot.id


def profile(app, origin, hot, prefix):
    path = f"/sources/{hot}/"
    routes = {
        "catalog": "/sources/",
        "title": "/sources/?" + urlencode({"q": "Приёмка: источник 050"}),
        "archive": "/sources/?" + urlencode({"q": "АРХ-ПРИЁМКА-000"}),
        "combined": "/sources/?" + urlencode({"q": "Приёмка", "type": "archive", "year": 1901, "digital": "yes"}),
        "page_two": "/sources/?page=2",
        "detail_129_uses_event_legacy": path,
        "detail_page_two": path + "?page=2",
        "legacy_only_article": "/article/source-ci-article-239",
    }
    plans, results = {}, {}
    samples, statements = [], []

    def before(conn, cursor, statement, params, context, executemany):
        context.source_profile_started = perf_counter()
        if statement.lstrip().upper().startswith(("SELECT", "WITH")):
            statements.append((statement, params))

    def after(conn, cursor, statement, params, context, executemany):
        samples.append((perf_counter() - context.source_profile_started) * 1000)

    def visit(suffix):
        samples.clear()
        statements.clear()
        start = perf_counter()
        with urlopen(origin + suffix, timeout=30) as response:
            assert response.status == 200 and response.read()
        return {"sql_count": len(samples), "sql_ms": round(sum(samples), 3),
                "http_ms": round((perf_counter() - start) * 1000, 3)}

    for scenario, suffix in routes.items():
        cold, warm = [], []
        for attempt in range(3):
            # Fresh isolated Redis namespace, not cache deletion or DB restart.
            app.config["CACHE_KEY_PREFIX"] = f"{prefix}:{scenario}:{attempt}:"
            sa.event.listen(engine, "before_cursor_execute", before)
            sa.event.listen(engine, "after_cursor_execute", after)
            try:
                cold.append(visit(suffix))
                cold_statements = list(statements)
                assert any(redis_client.scan_iter(match=app.config["CACHE_KEY_PREFIX"] + "public-data:*")), scenario
                warm.append(visit(suffix))
            finally:
                sa.event.remove(engine, "before_cursor_execute", before)
                sa.event.remove(engine, "after_cursor_execute", after)
            if attempt == 0:
                with engine.connect() as conn:
                    plans[scenario] = []
                    for statement, params in cold_statements:
                        if not any(table in statement for table in ("research_sources", "article_citations",
                                                                    "article_sources", "historical_events")):
                            continue
                        plan = conn.exec_driver_sql(
                            "EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + statement, params).scalar_one()
                        plans[scenario].append({"sql": statement, "plan": plan})
        assert plans[scenario], scenario
        assert max(x["sql_count"] for x in cold) <= 32, (scenario, cold)
        if scenario != "legacy_only_article":
            assert max(x["sql_count"] for x in warm) < min(x["sql_count"] for x in cold), (scenario, cold, warm)
        results[scenario] = {label: {"samples": values, "median": {
            name: median(row[name] for row in values) for name in values[0]}}
            for label, values in (("cold", cold), ("warm", warm))}
    print("R05 metrics:", json.dumps(results, ensure_ascii=False), flush=True)
    (OUT / "postgresql-metrics.json").write_text(json.dumps({
        "fixture": {"articles": ARTICLES, "sources": SOURCES, "legacy_rows": ARTICLES + 1,
                    "normalized_citations": ARTICLES + 128, "hot_uses": 129,
                    "postgresql": "16 CI", "redis": "7 CI"},
        "results": results}, ensure_ascii=False, indent=2), encoding="utf-8")
    (OUT / "postgresql-explain-analyze.json").write_text(json.dumps(plans, ensure_ascii=False, indent=2),
                                                         encoding="utf-8")


def browser_matrix(origin, hot):
    with sync_playwright() as runtime:
        for name in ("chromium", "firefox"):
            browser = getattr(runtime, name).launch(headless=True)
            for width in (320, 390, 1440):
                page = browser.new_page(viewport={"width": width, "height": 900}, java_script_enabled=False)
                # Network conditions and third-party assets must not control the benchmark.
                page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(origin + "/") else route.abort())
                page.goto(origin + "/sources/", wait_until="domcontentloaded")
                assert page.get_by_role("heading", name="Исторические источники", exact=True).is_visible()
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                next_link = page.get_by_role("link", name="Следующая", exact=True)
                next_link.focus()
                page.keyboard.press("Enter")
                page.wait_for_url(lambda url: urlsplit(url).query == "page=2")
                filters = page.get_by_role("search", name="Поиск источников")
                filters.get_by_role("searchbox", name="Поиск", exact=True).fill("АРХ-ПРИЁМКА-000")
                filters.locator("[name=type]").select_option("archive")
                filters.locator("[name=year]").fill("1901")
                filters.locator("[name=digital]").select_option("yes")
                filters.get_by_role("button", name="Найти", exact=True).focus()
                page.keyboard.press("Enter")
                page.wait_for_url(lambda url: parse_qs(urlsplit(url).query).get("q") == ["АРХ-ПРИЁМКА-000"])
                source = page.locator(f".source-results a[href='/sources/{hot}/']")
                source.wait_for(state="visible")
                assert source.count() == 1
                page.screenshot(path=OUT / f"{name}-{width}-catalog.png", full_page=True)
                source.focus()
                page.keyboard.press("Enter")
                page.wait_for_url(origin + f"/sources/{hot}/")
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                assert page.locator("h2#publications-heading").is_visible()
                assert page.locator("#source-events").is_visible()
                assert page.get_by_text("Непубличная помета", exact=True).count() == 0
                assert page.get_by_text("Приватное доказательство", exact=True).count() == 0
                assert page.locator("#source-relations").count() == 0  # no explicit source relation
                page.screenshot(path=OUT / f"{name}-{width}-detail.png", full_page=True)
                page.locator("a[href='/article/source-ci-article-127#footnote-1']").click()
                page.wait_for_url(origin + "/article/source-ci-article-127#footnote-1")
                page.locator("#footnote-1").get_by_role("link", name="Карточка источника").click()
                page.wait_for_url(origin + f"/sources/{hot}/")
                page.locator("a[href='/article/source-ci-article-126#footnote-1']").click()
                page.wait_for_url(origin + "/article/source-ci-article-126#footnote-1")
                print(f"{name} {width}px: keyboard, filters, pagination, event, article/citation, no overflow PASS",
                      flush=True)
                page.close()
            browser.close()


def main():
    if os.environ.get("RUN_SOURCE_BROWSER_CI") != "1" or engine.url.get_backend_name() != "postgresql" or engine.url.database != "vrn_history_browser" or engine.url.host != "localhost":
        raise RuntimeError("Run only against the dedicated local CI PostgreSQL and Redis services.")
    assert redis_client.ping()
    OUT.mkdir(parents=True, exist_ok=True)
    app = create_app()
    prefix = "reverse-index-ci:" + uuid4().hex
    app.config.update(TESTING=True, CONTENT_CACHE_ENABLED=True, CACHE_KEY_PREFIX=prefix)
    hot = seed()
    server = make_server("127.0.0.1", 0, app)
    origin = f"http://127.0.0.1:{server.server_port}"
    app.config["PUBLIC_BASE_URL"] = origin
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        profile(app, origin, hot, prefix)
        app.config["CACHE_KEY_PREFIX"] = prefix + ":browser:"
        browser_matrix(origin, hot)
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    main()
