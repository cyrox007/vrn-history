"""Isolated real Flask/PostgreSQL/Redis acceptance and R05 measurements."""
import json
import os
import resource
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from statistics import median
from threading import Thread
from time import perf_counter
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit
from urllib.request import urlopen
from urllib.error import HTTPError
from uuid import uuid4

import sqlalchemy as sa
from PIL import Image
from playwright.sync_api import sync_playwright
from werkzeug.serving import make_server

from app import create_app
from browser_quill_integration import check_quill_browser
from browser_scientific_integration import check_scientific_integration
from browser_parish_history import check_parish_history
from browser_public_historical_assertions import check_public_historical_assertions
from browser_genealogy import check_genealogy
from browser_admin_users import check_admin_users
from browser_citation_settings import check_citation_settings
from browser_article_copy import check_article_copy
from browser_article_export_ui import check_article_export_ui
from browser_archive_pages import check_archive_pages
from browser_dictionary import check_dictionary
from browser_historical_calendar import check_historical_calendar
from browser_public_api import check_public_api
from browser_geography_observations import check_geography_observations
from browser_service_routes import check_service_routes
from browser_map_calibration import check_map_calibration
from browser_a16_a17_remaining import check_remaining_workflows
from browser_article_audio import check_article_audio
from browser_research_workspace import check_research_workspace
from browser_offline_pwa import check_offline_pwa
from browser_research_search import check_research_search
from browser_entity_cards import check_entity_cards
from browser_preview_cards import check_preview_cards
from browser_home_research_start import check_home_research_start
from browser_approved_home import check_approved_home
from browser_sticky_surfaces import check_sticky_surfaces
from browser_system_mail import check_system_mail
from components.models import Article, ArticleCitation, ResearchSource
from components.models.historical_entity import HistoricalEntity
from components.models.historical_event import EventCitation, HistoricalEvent, HistoricalEventParticipant
from components.models.historical_relation import HistoricalRelation, HistoricalRelationEvidence
from components.models.research import ArticleProfile, ArticleSource
from components.models.user import User
from database import SessionFactory, engine
from services.research_sources import CANONICAL_SOURCE_FIELDS
from setting import config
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

        # У образца CI есть структурированное имя и смешанная историческая разметка.
        author = User(username="export-ci-editor", email="export-ci-editor@example.test",
                      hash_password="fixture-disabled", role="editor", user_data={
                          "firstname": "Александр", "middlename": "Иванович",
                          "surname": "Петров", "church_rank": "priest",
                          "is_monk": False,
                      })
        db.add(author)
        articles[126].author = author
        folder = Path(config.UPLOAD_FOLDER)
        folder.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (580, 280), color=(203, 181, 143)).save(folder / "export-ci-r01.png")
        articles[126].content += (
            '<p id="ref1">Рукописная помета: <a href="#note1">1</a>.</p>'
            '<table><tr><td colspan="2"><p>Первый абзац ячейки.</p>'
            '<p>До снимка <img src="/media/previews/export-ci-r01.png" alt="Архивная копия"> после снимка.</p>'
            '<ul><li>Сведения: ѣ, і, ѳ.</li></ul></td></tr></table>'
            '<p><a name="note1"></a>Старое примечание. <a href="#ref1">Возврат к тексту</a>.</p>'
        )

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


def check_downloads(page, cases, *, save_samples):
    pane = page.locator("#scientific-export")
    pane.locator("summary").focus()
    page.keyboard.press("Enter")
    assert pane.get_attribute("open") is not None
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    for label, ext, mime, signature, sample in cases:
        link = pane.get_by_role("link", name=label, exact=True)
        link.focus()
        with page.expect_download() as trigger:
            page.keyboard.press("Enter")
        download = trigger.value
        assert download.failure() is None
        assert download.suggested_filename.startswith("Приёмка-"), download.suggested_filename
        assert download.suggested_filename.endswith("." + ext), download.suggested_filename
        local = Path(download.path())
        assert local.read_bytes().startswith(signature), (ext, download.suggested_filename)
        # Separate HTTP client request for HTTP headers, as the browser
        # download protocol does not expose response headers on all engines.
        if save_samples:
            response = page.request.get(urljoin(page.url, link.get_attribute("href")))
            assert response.ok
            assert response.headers["content-type"].split(";")[0] == mime
            assert "attachment" in response.headers["content-disposition"].lower()
            assert "filename*=utf-8" in response.headers["content-disposition"].lower()
            assert "no-store" in response.headers["cache-control"].lower()
            download.save_as(OUT / sample)


SOURCE_DOWNLOADS = (
    ("Экспорт BibTeX", "bib", "application/x-bibtex", b"@", "source.bib"),
    ("Экспорт RIS", "ris", "application/x-research-info-systems", b"TY  -", "source.ris"),
)
ARTICLE_DOWNLOADS = (
    ("Скачать DOCX", "docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document", b"PK", "article.docx"),
    ("Скачать PDF", "pdf", "application/pdf", b"%PDF-", "article.pdf"),
    ("BibTeX: цитировать статью", "bib", "application/x-bibtex", b"@", "article.bib"),
    ("RIS: цитировать статью", "ris", "application/x-research-info-systems", b"TY  -", "article.ris"),
    ("BibTeX: источники статьи", "bib", "application/x-bibtex", b"@", "article-sources.bib"),
    ("RIS: источники статьи", "ris", "application/x-research-info-systems", b"TY  -", "article-sources.ris"),
)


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
                check_downloads(page, SOURCE_DOWNLOADS, save_samples=name == "chromium" and width == 390)
                page.screenshot(path=OUT / f"{name}-{width}-detail.png", full_page=True)
                page.locator("a[href='/article/source-ci-article-127#footnote-1']").click()
                page.wait_for_url(origin + "/article/source-ci-article-127#footnote-1")
                backlink = page.locator("#footnote-1").get_by_role("link", name="Карточка источника")
                try:
                    assert backlink.evaluate("""link => {
                        const header = document.querySelector('.sub_header');
                        const center = link.getBoundingClientRect().top + link.offsetHeight / 2;
                        return !header || center >= header.getBoundingClientRect().bottom;
                    }"""), "Sticky search covers the footnote link after loading its anchor"
                    backlink.click()
                except Exception:
                    page.screenshot(path=OUT / f"{name}-{width}-footnote-diagnostic.png")
                    raise
                page.wait_for_url(origin + f"/sources/{hot}/")
                page.locator("a[href='/article/source-ci-article-126#footnote-1']").click()
                page.wait_for_url(origin + "/article/source-ci-article-126#footnote-1")
                check_downloads(page, ARTICLE_DOWNLOADS, save_samples=name == "chromium" and width == 390)
                page.screenshot(path=OUT / f"{name}-{width}-article-export.png", full_page=True)
                print(f"{name} {width}px: keyboard, filters, pagination, event, article/citation, 8 downloads, no overflow PASS",
                      flush=True)
                page.close()
            browser.close()


def document_profiles(origin, hot):
    folder = Path(config.UPLOAD_FOLDER)
    folder.mkdir(parents=True, exist_ok=True)
    for i in range(8):
        Image.new("RGB", (580, 280), color=(209, 195, 110 + i)).save(folder / f"export-ci-{i}.png")
    text = "Историческое имя и рукопись: ѣ, і, ѳ. " * 7
    para = "<p>" + text + "</p>"
    table = "<table>" + "".join("<tr>" + "".join(
        f"<td>Запись {i}/{j}: {text[:80]}</td>" for j in range(6)) + "</tr>" for i in range(22)) + "</table>"
    pictures = "".join(f'<p><img src="/media/previews/export-ci-{i}.png" alt="Архивная иллюстрация {i}"></p>'
                       f'<p>Подпись к изображению {i}.</p>' for i in range(8))
    scenarios = {"small": para * 2, "medium": para * 22, "large": para * 85,
                 "images": para * 15 + pictures, "table": para * 8 + table, "notes100": para * 5}
    with SessionFactory() as db:
        source = db.get(ResearchSource, hot)
        for label, content in scenarios.items():
            article = Article(title=f"Профиль экспорта {label}", slug=f"export-ci-{label}",
                              status="published", content=content)
            db.add(article)
            if label == "notes100":
                for i in range(100):
                    key = str(uuid4())
                    db.add(ArticleCitation(article=article, source=source, citation_key=key,
                                           pages=str(i + 1), note=f"Научная сноска {i + 1}"))
                    article.content += f'<p>Текст примечания <sup data-citation-key="{key}">[]</sup></p>'
        db.commit()

    def request(label, ext):
        start = perf_counter()
        try:
            with urlopen(origin + f"/article/export-ci-{label}/export/{ext}", timeout=60) as response:
                data = response.read()
                result = {"status": response.status, "bytes": len(data)}
        except HTTPError as error:
            result = {"status": error.code, "bytes": 0}
        return result | {"http_ms": round((perf_counter() - start) * 1000, 3)}

    results = {label: {ext: request(label, ext) for ext in ("docx", "pdf")} for label in scenarios}
    for label, docs in results.items():
        assert all(data["status"] == 200 and data["bytes"] > 0 for data in docs.values()), (label, docs)
    with ThreadPoolExecutor(max_workers=4) as executor:
        concurrent = list(executor.map(lambda _: request("notes100", "pdf"), range(4)))
    assert all(result["status"] in (200, 503) for result in concurrent), concurrent
    assert any(result["status"] == 200 for result in concurrent), concurrent
    report = {"fixture": "PG16/Redis7 localhost; synthetic", "requests": results,
              "concurrent_4_100_notes_pdf": concurrent,
              "process_self_max_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}
    print("A01.4 profile:", json.dumps(report, ensure_ascii=False), flush=True)
    (OUT / "scientific-export-profile.json").write_text(json.dumps(report, ensure_ascii=False, indent=2),
                                                         encoding="utf-8")


def main():
    if os.environ.get("RUN_SOURCE_BROWSER_CI") != "1" or engine.url.get_backend_name() != "postgresql" or engine.url.database != "vrn_history_browser" or engine.url.host != "localhost":
        raise RuntimeError("Run only against the dedicated local CI PostgreSQL and Redis services.")
    assert redis_client.ping()
    OUT.mkdir(parents=True, exist_ok=True)
    app = create_app()
    prefix = "reverse-index-ci:" + uuid4().hex
    app.config.update(TESTING=True, CONTENT_CACHE_ENABLED=True, CACHE_KEY_PREFIX=prefix)
    hot = seed()
    server = make_server("127.0.0.1", 0, app, threaded=True)
    origin = f"http://127.0.0.1:{server.server_port}"
    app.config["PUBLIC_BASE_URL"] = origin
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        profile(app, origin, hot, prefix)
        app.config["CACHE_KEY_PREFIX"] = prefix + ":browser:"
        check_system_mail(app, origin, OUT)
        check_sticky_surfaces(app, origin, hot, OUT)
        browser_matrix(origin, hot)
        check_scientific_integration(origin, OUT)
        check_quill_browser(app, origin, OUT)
        check_public_historical_assertions(app, origin, OUT)
        check_admin_users(app, origin, OUT)
        check_archive_pages(app, origin, OUT)
        check_dictionary(app, origin, OUT)
        check_historical_calendar(app, origin, OUT)
        check_public_api(app, origin, OUT)
        check_geography_observations(app, origin, OUT)
        check_service_routes(app, origin, OUT)
        check_map_calibration(app, origin, OUT)
        check_remaining_workflows(app, origin, OUT)
        check_article_audio(app, origin, OUT)
        check_research_workspace(app, origin, OUT)
        check_research_workspace(app, origin, OUT, role="researcher")
        check_offline_pwa(app, origin, OUT)
        check_research_search(app, origin, OUT)
        check_entity_cards(app, origin, OUT)
        check_article_copy(app, origin, OUT)
        check_preview_cards(app, origin, OUT)
        check_genealogy(app, origin, OUT)
        document_profiles(origin, hot)
        check_citation_settings(app, origin, OUT)
        check_article_export_ui(origin, OUT, ARTICLE_DOWNLOADS)
        check_parish_history(app, origin, OUT)
        check_home_research_start(app, origin, OUT)
        check_approved_home(app, origin, OUT)
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    main()
