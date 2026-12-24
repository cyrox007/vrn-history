"""Проверка настоящего редактора Quill и Redis-черновика через Flask."""
import json
from urllib.parse import parse_qs, urljoin, urlsplit
from uuid import uuid4

from bs4 import BeautifulSoup
from flask import url_for
from playwright.sync_api import expect, sync_playwright

from components.models import Article, ResearchSuggestion
from components.models.user import User
from database import SessionFactory
from scripts.backfill_legacy_footnotes import run
from services.legacy_footnotes import refresh_article_citation_suggestions
from utils.seo import article_public_path
from browser_admin_fields import assert_admin_fields


ORIGINAL = (
    '<p><strong>Архивный</strong> <em>текст</em> '
    '<a href="https://example.test/scan">архив</a>. '
    '(ВорЕВ, 1901. № 17. Ч. офиц. С. 314)</p>'
)
NEW_SOURCE = 'Рукописный реестр прихода'


def _fixture(app):
    suffix = uuid4().hex[:12]
    with SessionFactory() as db:
        user = User(username=f"quill-ci-{suffix}", email=f"quill-ci-{suffix}@example.test",
                    hash_password="fixture-disabled", user_data={"role": "admin"})
        article = Article(slug=f"quill-ci-{suffix}", title="Редактор научных сносок",
                          content=ORIGINAL, status="published", author=user)
        db.add(article)
        db.commit()
        article_id, user_id, username = article.id, user.id, user.username
        with app.test_request_context():
            public_path = article_public_path(article)
        scope = {"article_id": article_id, "emit": lambda _: None}
        dry = run(db, **scope)
        assert dry["total"]["links"] == 1
        assert run(db, apply=True, **scope) == dry
        article = db.get(Article, article_id)
        original_key, locator = [(item.citation_key, item.pages) for item in article.citations][0]
        assert locator == "314"

    with app.test_request_context():
        edit_path = url_for("admin.articles_edit", article_id=article_id)
        autosave_path = url_for("admin.article_autosave")
    # Только подпись тестовой сессии. Права редактора, CSRF, POST, Redis,
    # запись статьи и выдача материала проходят через штатное приложение.
    cookie = app.session_interface.get_signing_serializer(app).dumps({
        "user_id": user_id, "username": username,
    })
    return article_id, cookie, edit_path, autosave_path, public_path, original_key


def _check_case(app, browser, origin, width, engine, out):
    article_id, cookie, edit_path, autosave_path, public_path, original_key = _fixture(app)
    context = browser.new_context(viewport={"width": width, "height": 900})
    try:
        context.add_cookies([{"name": app.config["SESSION_COOKIE_NAME"],
                              "value": cookie, "url": origin}])
        page = context.new_page()
        def is_autosave(response):
            return urlsplit(response.url).path == autosave_path
        with page.expect_response(lambda r: is_autosave(r) and r.request.method == "GET") as draft_load:
            assert page.goto(origin + edit_path).ok
        assert draft_load.value.ok
        editor = page.locator("#article-editor-form .ql-editor")
        markers = editor.locator("sup.ql-article-footnote")
        expect(markers).to_have_count(1)
        expect(markers.first).to_have_attribute("data-citation-key", str(original_key))
        # Выбираем первое слово; сама вставка идёт через кнопку и настоящий диалог.
        editor.evaluate("(el) => Quill.find(el.parentElement).setSelection(0, 8, 'user')")
        page.get_by_role("button", name="Вставить сноску").click()
        dialog = page.locator("#article-footnote-dialog")
        expect(dialog).to_be_visible()
        assert_admin_fields(dialog)
        dialog.locator('[data-footnote-field="title"]').fill(NEW_SOURCE)
        dialog.locator('[data-footnote-field="pages"]').fill("22")
        dialog.locator('[data-footnote-field="note"]').fill("Помета на обороте")
        dialog.locator("[data-footnote-save]").click()
        expect(dialog).not_to_be_visible()
        expect(markers).to_have_count(2)
        new_key = markers.first.get_attribute("data-citation-key")
        assert new_key and new_key != str(original_key)
        new_rows = page.locator('#source-rows input[name="source_title"]')

        def source_row_count():
            return new_rows.evaluate_all("(els, title) => els.filter(el => el.value === title).length", NEW_SOURCE)

        assert source_row_count() == 1
        editor.evaluate("(el) => Quill.find(el.parentElement).focus()")
        page.keyboard.press("Control+z")
        expect(markers).to_have_count(1)
        assert source_row_count() == 0
        with page.expect_response(lambda r: is_autosave(r) and r.request.method == "POST", timeout=25000) as autosaved:
            page.keyboard.press("Control+Shift+z")
            expect(markers).to_have_count(2)
            expect(markers.first).to_have_attribute("data-citation-key", new_key)
        assert autosaved.value.ok and autosaved.value.json()["saved"]
        assert source_row_count() == 1

        # Независимый HTTP GET подтверждает содержимое Redis-черновика,
        # а не только отправку запроса или надпись об успехе.
        params = dict(page.locator("#article-editor-form").evaluate(
            """(form) => ['draft_token', 'editor_user_id'].map(n => [n, form.elements[n].value])"""
        ), article_id=str(article_id))
        draft = page.request.get(origin + autosave_path, params=params).json()["draft"]["fields"]
        assert set(draft["source_citation_key"]) == {str(original_key), new_key}
        assert NEW_SOURCE in draft["source_title"] and "22" in draft["source_pages"]
        assert BeautifulSoup(draft["content"][0], "html.parser").select_one(
            f'sup[data-citation-key="{new_key}"]'
        )
        page.screenshot(path=out / f"{engine}-{width}-quill-redo.png", full_page=True)

        with page.expect_response(
            lambda r: urlsplit(r.url).path == edit_path and r.request.method == "POST",
            timeout=15000,
        ) as publication:
            page.locator("#save-btn").click()
        assert publication.value.status == 302, publication.value.status
        # Ответ 302 приходит до навигации. Ждём именно страницу назначения,
        # чтобы переход к публикации не конкурировал с редиректом формы.
        redirect_url = urljoin(publication.value.url, publication.value.headers["location"])
        page.wait_for_url(redirect_url, wait_until="domcontentloaded")
        assert page.goto(origin + public_path).ok
        expect(page.locator("#footnote-1")).to_contain_text(NEW_SOURCE)
        expect(page.locator("#footnote-1")).to_contain_text("22")
        expect(page.locator("#footnote-2")).to_contain_text("314")
        expect(page.get_by_text("Архивный", exact=True)).to_be_visible()
        with SessionFactory() as db:
            article = db.get(Article, article_id)
            soup = BeautifulSoup(article.content, "html.parser")
            assert soup.find("strong", string="Архивный")
            assert soup.find("em", string="текст")
            assert soup.find("a", href="https://example.test/scan").get_text() == "архив"
            normalized = {str(item.citation_key): item.pages for item in article.citations}
            assert normalized == {new_key: "22", str(original_key): "314"}
            assert run(db, apply=True, article_id=article_id,
                       emit=lambda _: None)["total"]["links"] == 0
        return {"browser": engine, "width": width, "undo": True, "redo": True,
                "redis_draft": True, "publication": True, "reapply_links": 0}
    finally:
        context.close()


def _queue_case(app,browser,origin,width,engine,out):
    suffix=uuid4().hex[:12]
    with SessionFactory() as db:
        user=User(username=f"queue-ci-{suffix}",email=f"queue-ci-{suffix}@example.test",
                  hash_password="fixture-disabled",user_data={"role":"editor"})
        article=Article(slug=f"queue-ci-{suffix}",title="Очередь старых ссылок",
                        content="<p>"+" ".join(f"[{i}]" for i in range(1,206))+"</p>",
                        status="published",author=user)
        db.add(article);db.flush()
        refresh_article_citation_suggestions(db,article)
        rows=db.query(ResearchSuggestion).filter_by(article_id=article.id).order_by(ResearchSuggestion.id).all()
        assert len(rows)==205,len(rows)
        rows[0].status="deferred"
        db.commit()
        article_id,user_id,username=article.id,user.id,user.username
    with app.test_request_context():
        path=url_for("admin.articles_edit",article_id=article_id)
    cookie=app.session_interface.get_signing_serializer(app).dumps({"user_id":user_id,"username":username})
    context=browser.new_context(viewport={"width":width,"height":900})
    try:
        context.add_cookies([{"name":app.config["SESSION_COOKIE_NAME"],"value":cookie,"url":origin}])
        page=context.new_page()
        assert page.goto(origin+path).ok
        panel=page.locator(".research-suggestions")
        expect(panel).to_be_attached(timeout=15000)
        page.locator('[data-article-tab="research"]').click()
        count=panel.get_by_text("В архиве:",exact=False)
        expect(count).to_contain_text("205; показано: 100",timeout=15000)
        more=panel.get_by_role("button",name="Показать ещё")
        # Другой редактор завершил запись первой страницы после её загрузки.
        with SessionFactory() as db:
            changed=db.query(ResearchSuggestion).filter_by(article_id=article_id,status="pending").order_by(ResearchSuggestion.id).first()
            changed.status="rejected";changed.version+=1;db.commit()
        more.click()
        expect(count).to_contain_text("204; показано: 100")
        more.click()
        expect(count).to_contain_text("204; показано: 200")
        more.click()
        expect(count).to_contain_text("204; показано: 204")
        expect(more).not_to_be_visible()
        cards=panel.locator(".research-suggestion")
        expect(cards).to_have_count(204)
        # 204 карточки на мобильном экране превышают максимальный размер bitmap.
        # Нужны два читаемых снимка реального viewport, не гигантское полотно страницы.
        cards.first.scroll_into_view_if_needed()
        page.screenshot(path=out/f"{engine}-{width}-r06-queue-top.png")
        count.scroll_into_view_if_needed()
        page.screenshot(path=out/f"{engine}-{width}-r06-queue-controls.png")
        cards.last.get_by_role("button",name="Не использовать").click()
        expect(count).to_contain_text("203; показано: 203")
        panel.get_by_role("combobox",name="Состояние вопросов").select_option("deferred")
        expect(count).to_contain_text("1; показано: 1")
        panel.get_by_role("button",name="Вернуть к рассмотрению").click()
        expect(count).to_contain_text("0; показано: 0")
        with SessionFactory() as db:
            assert db.query(ResearchSuggestion).filter_by(article_id=article_id,status="pending").count()==203
        return {"browser":engine,"width":width,"questions":205,"resolved":1,"other_editor_resolved":1,"deferred_reopened":1}
    finally:
        context.close()


def _historical_case(app,browser,origin,width,engine,out):
    from components.models import HistoricalEntity,ResearchSource,ArticleCitation,HistoricalAssertion
    from services.historical_assertions import create_group,create_assertion,add_evidence,link_alternatives
    suffix=uuid4().hex[:12]
    html="<p>Первое место: дата 1862</p><p>Второе место: дата 1862 [12]</p>"
    with SessionFactory() as db:
        user=User(username=f"history-{suffix}",email=f"history-{suffix}@example.test",
                  hash_password="fixture-disabled",user_data={"role":"editor"})
        article=Article(slug=f"history-{suffix}",title="Историческое исследование",status="published",content=html,author=user)
        db.add(article);db.flush()
        entity=HistoricalEntity(kind="person",canonical_name="Исследователь",slug=f"entity-{suffix}",primary_article_id=article.id)
        source=ResearchSource(title="Метрическая книга с длинным названием",source_type="archive",fingerprint=uuid4().hex*2)
        db.add_all([entity,source]);db.flush()
        db.add(ArticleCitation(article_id=article.id,source_id=source.id,pages="2"));db.flush()
        for page_no in range(35):db.add(ArticleCitation(article_id=article.id,source_id=source.id,pages=f"Л. {page_no+30}"))
        other_sources=[ResearchSource(title=f"Архивный источник {n:02}",source_type="archive",fingerprint=uuid4().hex*2) for n in range(32)]
        db.add_all(other_sources);db.flush()
        db.add_all([ArticleCitation(article_id=article.id,source_id=r.id,pages='1') for r in other_sources]);db.flush()
        group=create_group(db,user.id,entity.id,"birth_date","Рождение")
        a=create_assertion(db,user.id,group.id,value_kind="date",date={"date_qualifier":"exact","start_year":1862})
        b=create_assertion(db,user.id,group.id,value_kind="date",date={"date_qualifier":"exact","start_year":1863})
        add_evidence(db,user.id,a.id,source_id=source.id,character="supports",quote="Архивная запись")
        link_alternatives(db,user.id,a.id,b.id,"contradiction")
        from services.research_review import register_assertion_question
        register_assertion_question(db,user.id,article_id=article.id,group_id=group.id,
                                    fragment="дата 1862",reason="Противоречие",occurrence=1)
        refresh_article_citation_suggestions(db,article)
        db.commit();article_id,user_id,username,aid,source_id,entity_id=article.id,user.id,user.username,a.id,source.id,entity.id
    with app.test_request_context():
        path=url_for("admin.articles_edit",article_id=article_id,research=1)
        dashboard=url_for("admin.dashboard")
    cookie=app.session_interface.get_signing_serializer(app).dumps({"user_id":user_id,"username":username})
    context=browser.new_context(viewport={"width":width,"height":900})
    try:
        context.add_cookies([{"name":app.config["SESSION_COOKIE_NAME"],"value":cookie,"url":origin}])
        page=context.new_page();assert page.goto(origin+dashboard).ok
        card=page.get_by_role("button",name="Требуется научная проверка",exact=False)
        expect(card).to_be_visible();page.screenshot(path=out/f"{engine}-{width}-a022-dashboard.png")
        card.click();expect(page.get_by_role("link",name="Научная проверка").first).to_be_visible()
        assert_admin_fields(page.locator("form.quality-modal-intro"))
        page.screenshot(path=out/f"{engine}-{width}-a022-queue.png")
        assert page.goto(origin+path).ok
        panel=page.locator(".research-suggestions")
        target=panel.locator(".research-suggestion").filter(has_text="Историческое утверждение:").first
        expect(target).to_be_visible(timeout=20000)
        assertions = page.locator("section.history-form")
        expect(assertions.get_by_role("heading", name="Исторические утверждения")).to_be_visible()
        assertions.get_by_text("Создать сущность для статьи", exact=True).click()
        kind = assertions.get_by_label("Вид", exact=True)
        name = assertions.get_by_label("Историческое имя", exact=True)
        expect(name).to_be_visible()
        assert_admin_fields(assertions)
        assert_admin_fields(page.locator(".research-suggestions__queue"))
        assert_admin_fields(page.locator(".research-panel").first)
        k, n = kind.bounding_box(), name.bounding_box()
        if width >= 1101:
            assert abs(k["y"] - n["y"]) <= 2 and n["x"] > k["x"] + k["width"], (width, k, n)
            find = assertions.get_by_role("button", name="Найти", exact=True).bounding_box()
            opened = assertions.get_by_role("button", name="Открыть сущность", exact=True).bounding_box()
            assert abs(find["y"] - opened["y"]) <= 2, (width, find, opened)
        elif width <= 760:
            assert n["y"] > k["y"] + k["height"], (width, k, n)
        assert assertions.evaluate("(e)=>e.scrollWidth<=e.clientWidth+2"), "Переполнение исторической панели"
        page.screenshot(path=out/f"{engine}-{width}-history-fields.png")
        assertions.get_by_text("Создать сущность для статьи", exact=True).click()
        expect(name).not_to_be_visible()
        chooser = assertions.get_by_label("Историческая сущность", exact=True)
        query = assertions.get_by_label("Историческая сущность (поиск)", exact=True)
        query.fill("Исследователь")
        with page.expect_response(lambda r:r.request.method=="GET" and "kind=editable_entity" in r.url and r.status==200):
            query.press("Enter")
        expect(chooser.locator(f'option[value="{entity_id}"]')).to_be_attached()
        chooser.select_option(str(entity_id))
        with page.expect_response(lambda r:r.request.method=="GET" and "mode=historical" in r.url and r.status==200):
            assertions.get_by_role("button", name="Открыть сущность", exact=True).click()
        expect(assertions.get_by_text("Рождение", exact=True)).to_be_visible()
        # Ответ локатора вычисляется по старому снимку; изменение Quill до ответа запрещает выделение.
        def stale_location(route):
            if route.request.method=="POST" and route.request.post_data_json.get("mode")=="locate":
                response=route.fetch()
                page.evaluate("() => Quill.find(document.getElementById('article-content-editor')).insertText(0,'Сдвиг ')")
                route.fulfill(response=response)
            else:route.continue_()
        page.route("**/research-suggestions",stale_location)
        target.get_by_role("button",name="Показать в тексте").click()
        expect(page.get_by_text("Текст изменился; повторите поиск фрагмента",exact=True)).to_be_visible()
        page.unroute("**/research-suggestions",stale_location)
        page.evaluate("() => Quill.find(document.getElementById('article-content-editor')).deleteText(0,6)")
        target.get_by_role("button",name="Показать в тексте").click()
        page.wait_for_function("""() => {const e=document.getElementById('article-content-editor'),q=Quill.find(e),r=q.getSelection();return r&&r.index>q.getText().indexOf('дата 1862')&&q.getText(r.index,r.length)==='дата 1862';}""")
        page.locator('[data-article-tab="research"]').click()
        target.get_by_text("Разрешить вопрос",exact=True).click()
        expect(target.get_by_text("Метрическая книга",exact=False)).to_be_visible()
        target.get_by_label("Решение").select_option("custom")
        page.screenshot(path=out/f"{engine}-{width}-a022-custom.png")
        target.get_by_label("Вид значения").select_option("date")
        target.get_by_label("Точность даты").select_option("circa")
        target.get_by_label("Год",exact=True).fill("1864")
        target.get_by_label("Календарь").select_option("julian")
        target.get_by_label("Исходная запись даты").fill("Около 1864")
        target.get_by_label("Происхождение утверждения").fill("Архивная выписка")
        assert_admin_fields(target)
        target.get_by_label("Аргументация").fill("Собственное решение")
        with SessionFactory() as db:
            question=db.query(ResearchSuggestion).filter_by(article_id=article_id,suggestion_type="assertion").one()
            question.version+=1;db.commit()
        with page.expect_response(lambda r:r.request.method=="POST" and r.status==409):
            target.get_by_role("button",name="Сохранить решение").click()
        expect(page.get_by_text("Вопрос изменён другим редактором.",exact=False)).to_be_visible()
        expect(target.get_by_label("Решение")).to_have_value("custom")
        expect(target.get_by_label("Год",exact=True)).to_have_value("1864")
        expect(target.get_by_label("Календарь")).to_have_value("julian")
        expect(target.get_by_label("Исходная запись даты")).to_have_value("Около 1864")
        expect(target.get_by_label("Происхождение утверждения")).to_have_value("Архивная выписка")
        expect(target.get_by_label("Аргументация")).to_have_value("Собственное решение")

        target.get_by_label("Решение").select_option("add_evidence")
        page.screenshot(path=out/f"{engine}-{width}-a022-evidence.png")
        target.get_by_label("Решение").select_option("accept")
        target.get_by_label("Аргументация").fill("Сверено по записи")
        page.screenshot(path=out/f"{engine}-{width}-a022-question.png")
        target.get_by_role("button",name="Сохранить решение").click()
        expect(panel.get_by_text("В архиве:",exact=False)).to_contain_text("1; показано: 1")
        citation=panel.locator(".research-suggestion").filter(has_text="Старая ссылка:").first
        citation.get_by_text("Разрешить вопрос",exact=True).click()
        selector=citation.get_by_label("Источник",exact=True)
        # Старый запрос остаётся незавершённым, более новый выбор обязан победить.
        delayed=[]
        def hold_search(route):
            q=parse_qs(urlsplit(route.request.url).query).get("q")
            if q==["Задержанный поиск"]:delayed.append(route)
            else:route.continue_()
        page.route("**/research-suggestions?**",hold_search)
        citation.get_by_label("Источник (поиск)",exact=True).fill("Задержанный поиск")
        with page.expect_request(lambda r:"kind=source" in r.url and parse_qs(urlsplit(r.url).query).get("q")==["Задержанный поиск"]):
            citation.get_by_role("button",name="Найти",exact=True).click()
        citation.get_by_label("Источник (поиск)",exact=True).fill("Метрическая книга с длинным названием")
        with page.expect_response(lambda r:r.request.method=="GET" and "mode=choices" in r.url and "kind=source" in r.url and parse_qs(urlsplit(r.url).query).get("q")==["Метрическая книга с длинным названием"]) as catalog_response:
            citation.get_by_role("button",name="Найти",exact=True).click()
        assert any(row["id"]==source_id for row in catalog_response.value.json()["choices"])
        # Отменённый старый HTTP-запрос не может перезаписать новые результаты.
        assert delayed,"Не перехвачен отложенный поисковый запрос"
        for route in delayed:
            try:route.fulfill(status=200,content_type="application/json",body='{"choices":[],"next_page":null,"selected":null}')
            except Exception:pass  # Chromium/Firefox могут уже закрыть отменённый запрос.
        page.unroute("**/research-suggestions?**",hold_search)
        expect(selector.locator(f'option[value="{source_id}"]')).to_be_attached(timeout=10000)
        selector.select_option(value=str(source_id))
        citation.get_by_label("Источник (поиск)",exact=True).fill("Нет такого источника")
        with page.expect_response(lambda r:r.request.method=="GET" and parse_qs(urlsplit(r.url).query).get("q")==["Нет такого источника"]):
            citation.get_by_role("button",name="Найти",exact=True).click()
        expect(selector).to_have_value(str(source_id))
        citation.get_by_label("Источник (поиск)",exact=True).fill("Метрическая книга с длинным названием")
        # Повторный фоновый анализ не закрывает вопрос, не теряет выбор и не сбрасывает поиск.
        selected_source=selector.input_value()
        with page.expect_response(lambda r:r.request.method=="POST" and r.url.endswith("/research-suggestions") and r.status==200):
            page.locator("#profile-kind").dispatch_event("change")
        page.wait_for_function("""() => document.querySelector('.research-suggestions__head .research-suggestions__state').textContent!=='Анализируем…'""")
        expect(selector).to_have_value(selected_source)
        expect(citation.get_by_label("Источник (поиск)",exact=True)).to_have_value("Метрическая книга с длинным названием")
        citation.get_by_label("Страницы / листы",exact=True).fill("27")
        citation.get_by_label("Аргументация").fill("Сопоставлено по каталогу")
        page.screenshot(path=out/f"{engine}-{width}-a022-citation.png")
        previous_group=page.locator("summary").filter(has_text="Рождение").first.element_handle()
        with page.expect_response(lambda r:r.request.method=="GET" and "mode=historical" in r.url and r.status==200):
            citation.get_by_role("button",name="Сохранить решение").click()
        page.wait_for_function("(old) => !old.isConnected",arg=previous_group)
        expect(panel.get_by_text("В архиве:",exact=False)).to_contain_text("0; показано: 0")
        expect(page.get_by_text("Исторические утверждения",exact=True)).to_be_visible()
        page.locator("summary").filter(has_text="Рождение").first.click()
        page.screenshot(path=out/f"{engine}-{width}-a022-groups.png")
        with SessionFactory() as db:
            assert db.get(HistoricalAssertion,aid).is_primary
            assert db.get(HistoricalAssertion,aid).status=="unreviewed"
            assert db.get(Article,article_id).content==html
            assert any(c.pages=="27" for c in db.get(Article,article_id).citations)
        primary_panel=page.locator("details").filter(has=page.locator("summary",has_text="1862 год · Не оценено · основной")).last
        primary_panel.locator("summary").first.click()
        primary_panel.get_by_label("Аргументация").fill("Сохранённое основание")
        primary_panel.get_by_label("Научный статус").select_option("tentative")
        with SessionFactory() as db:
            from components.models import HistoricalAssertionGroup
            current=db.get(HistoricalAssertion,aid)
            db.get(HistoricalAssertionGroup,current.group_id).editor_version+=1; db.commit()
        with page.expect_response(lambda r:r.request.method=="POST" and r.status==409):
            primary_panel.get_by_role("button",name="Сохранить оценку").click()
        # Конфликт сообщает об изменении и сохраняет всю форму, включая выбор статуса.
        expect(page.get_by_text("Другой редактор изменил группу.",exact=False)).to_be_visible()
        primary_panel=page.locator("details").filter(has=page.locator("summary",has_text="1862 год · Не оценено · основной")).last
        expect(primary_panel.get_by_label("Научный статус")).to_have_value("tentative")
        expect(primary_panel.get_by_label("Аргументация")).to_have_value("Сохранённое основание")
        primary_panel.get_by_text("История решений",exact=True).click()
        page.screenshot(path=out/f"{engine}-{width}-a022-history.png")
        page.screenshot(path=out/f"{engine}-{width}-a022-conflict.png")
        with page.expect_response(lambda r:r.request.method=="POST" and r.status==200 and "research-suggestions" in r.url):
            primary_panel.get_by_role("button",name="Сохранить оценку").click()
        with SessionFactory() as db:
            assert db.get(HistoricalAssertion,aid).status=="tentative"
            assert db.get(HistoricalAssertion,aid).is_primary
            assert db.get(Article,article_id).content==html
        # Дождаться новой панели после сохранения оценки, а не нажимать старую.
        expect(page.locator("summary",has_text="1862 год · Предположительно · основной")).to_be_visible(timeout=10000)
        # Полностью заполненный вариант переживает конфликт на актуальном стенде.
        group=page.locator("details").filter(has=page.locator("summary",has_text="Рождение")).first
        if not group.evaluate("(e)=>e.open"):group.locator("summary").first.click()
        variant=group.locator("details").filter(has=page.locator("summary",has_text="Добавить вариант")).last
        variant.locator("summary").click()
        variant.get_by_label("Вид значения").select_option("date")
        variant.get_by_label("Точность даты").select_option("between")
        variant.get_by_label("Год",exact=True).fill("1864")
        variant.get_by_label("Месяц",exact=True).fill("3")
        variant.get_by_label("День",exact=True).fill("15")
        variant.get_by_label("Конец: год").fill("1865")
        variant.get_by_label("Календарь").select_option("julian")
        variant.get_by_label("Исходная запись даты").fill("В марте 1864 — 1865")
        variant.get_by_label("Происхождение утверждения").fill("Метрическая книга")
        with SessionFactory() as db:
            current=db.get(HistoricalAssertion,aid)
            db.get(HistoricalAssertionGroup,current.group_id).editor_version+=1;db.commit()
        with page.expect_response(lambda r:r.request.method=="POST" and r.status==409):
            variant.get_by_role("button",name="Добавить вариант").click()
        expect(page.get_by_text("Другой редактор изменил группу.",exact=False)).to_be_visible()
        expect(variant.get_by_label("Год",exact=True)).to_have_value("1864")
        expect(variant.get_by_label("День",exact=True)).to_have_value("15")
        expect(variant.get_by_label("Конец: год")).to_have_value("1865")
        expect(variant.get_by_label("Календарь")).to_have_value("julian")
        expect(variant.get_by_label("Исходная запись даты")).to_have_value("В марте 1864 — 1865")
        expect(variant.get_by_label("Происхождение утверждения")).to_have_value("Метрическая книга")
        # Явный повтор — только после проверки новой версии: сетевой отказ сохраняет черновик.
        def abort_once(route):
            if route.request.method=="POST" and route.request.post_data_json.get("operation")=="variant":
                route.abort("failed")
            else:route.continue_()
        page.route("**/research-suggestions",abort_once)
        variant.get_by_role("button",name="Добавить вариант").click()
        expect(page.locator(".history-form > [data-history-notice]")).to_be_visible()
        page.unroute("**/research-suggestions",abort_once)
        expect(variant.get_by_label("Год",exact=True)).to_have_value("1864")
        with page.expect_response(lambda r:r.request.method=="POST" and r.status==200 and "research-suggestions" in r.url):
            variant.get_by_role("button",name="Добавить вариант").click()
        # После успешной команды дождаться обновлённого варианта в панели.
        expect(page.locator("summary",has_text="Между")).to_be_visible(timeout=10000)
        group=page.locator("details").filter(has=page.locator("summary",has_text="Рождение")).first
        expect(group.locator("summary").first).to_be_visible()
        if not group.evaluate("(e)=>e.open"):group.locator("summary").first.click()
        expect(group.locator("summary",has_text="Между")).to_be_visible()
        # Источник и конкретная цитата за пределами первой порции.
        group=page.locator("details").filter(has=page.locator("summary",has_text="Рождение")).first
        if not group.evaluate("(e)=>e.open"):group.locator("summary").first.click()
        primary_panel=page.locator("details").filter(has=page.locator("summary",has_text="1862 год · Предположительно · основной")).last
        if not primary_panel.evaluate("(e)=>e.open"):primary_panel.locator("summary").first.click()
        evidence=primary_panel.locator("details").filter(has=page.locator("summary",has_text="Добавить доказательство")).last
        evidence.locator("summary").click()
        source_select=evidence.get_by_label("Источник",exact=True)
        evidence.get_by_label("Источник (поиск)").fill("Метрическая книга с длинным названием")
        evidence.get_by_role("button",name="Найти",exact=True).first.click()
        expect(source_select.locator(f'option[value="{source_id}"]')).to_be_attached()
        source_select.select_option(value=str(source_id))
        evidence.get_by_label("Точная ссылка").select_option("article_citation")
        cite=evidence.get_by_label("Цитата",exact=True).filter(has=page.locator("option"))
        expect(evidence.get_by_role("button",name="Следующие результаты").last).to_be_visible()
        evidence.get_by_role("button",name="Следующие результаты").last.click()
        expect(cite.locator("option").filter(has_text="Л. 64")).to_be_attached()
        cite_value=cite.locator("option").filter(has_text="Л. 64").first.get_attribute("value")
        cite.select_option(value=cite_value)
        evidence.get_by_label("Страница / лист").fill("Л. 64")
        evidence.get_by_label("Архивный шифр").fill("Ф. 1. Оп. 2")
        evidence.locator("textarea").first.fill("Дословная выписка")
        evidence.get_by_label("Пояснение").fill("Сверено")
        evidence.get_by_label("Происхождение").fill("Копия архива")
        with SessionFactory() as db:
            current=db.get(HistoricalAssertion,aid)
            db.get(HistoricalAssertionGroup,current.group_id).editor_version+=1;db.commit()
        with page.expect_response(lambda r:r.request.method=="POST" and r.status==409):
            evidence.get_by_role("button",name="Добавить доказательство").click()
        expect(page.get_by_text("Другой редактор изменил группу.",exact=False)).to_be_visible()
        expect(evidence.get_by_label("Страница / лист")).to_have_value("Л. 64")
        expect(evidence.get_by_label("Архивный шифр")).to_have_value("Ф. 1. Оп. 2")
        expect(cite).to_have_value(cite_value)
        expect(evidence.locator("textarea").first).to_have_value("Дословная выписка")
        expect(evidence.get_by_label("Пояснение")).to_have_value("Сверено")
        expect(evidence.get_by_label("Происхождение")).to_have_value("Копия архива")
        page.screenshot(path=out/f"{engine}-{width}-a022-evidence-conflict.png")
        assert evidence.evaluate("(e)=>e.scrollWidth<=e.clientWidth+2"),"Переполнение формы доказательства"
        assert_admin_fields(evidence)
        return {"browser":engine,"width":width,"resolved":True,"html_unchanged":True,"conflict_draft_preserved":True}
    finally:context.close()


def _archive_acceptance_case(app,browser,origin,width,engine,out):
    """А02.5: пакет -> штатная панель -> два решения -> повтор."""
    from components.models import HistoricalEntity,ResearchSource,ArticleCitation
    from services.historical_assertions import create_group,create_assertion,add_evidence,link_alternatives
    from scripts.backfill_research_suggestions import run as archive_run
    suffix=uuid4().hex[:12]
    title=f"Приёмка старой статьи {suffix}"
    html='<p><strong>Дата 1862</strong> — спорное место.</p><p><em>Место А</em> — второй фрагмент.</p>'
    with SessionFactory() as db:
        admin=User(username="a025-admin-"+suffix,email="admin-"+suffix+"@example.test",
            hash_password="fixture-disabled",user_data={"role":"admin"})
        editor=User(username="a025-editor-"+suffix,email="editor-"+suffix+"@example.test",
            hash_password="fixture-disabled",user_data={"role":"editor"})
        stranger=User(username="a025-stranger-"+suffix,email="stranger-"+suffix+"@example.test",
            hash_password="fixture-disabled",user_data={"role":"editor"})
        article=Article(slug="a025-archive-"+suffix,title=title,content=html,status="published",author=editor)
        db.add_all([admin,editor,stranger,article]);db.flush()
        entity=HistoricalEntity(kind="person",canonical_name="Лабораторная персона",slug="a025-entity-"+suffix,
            primary_article_id=article.id)
        source=ResearchSource(title="Источник для приёмки",source_type="archive",fingerprint=uuid4().hex*2)
        db.add_all([entity,source]);db.flush()
        for idx,fragment in enumerate(("Дата 1862","Место А")):
            citation=ArticleCitation(article=article,source=source,quote=fragment,pages=str(idx+1))
            db.add(citation);db.flush()
            group=create_group(db,admin.id,entity.id,"other",f"Спорное место {idx+1}")
            a=create_assertion(db,admin.id,group.id,value_kind="text",value_text="Версия А",origin_article_id=article.id)
            b=create_assertion(db,admin.id,group.id,value_kind="text",value_text="Версия Б",origin_article_id=article.id)
            add_evidence(db,admin.id,a.id,source_id=source.id,article_citation_id=citation.id,
                character="supports",quote=fragment)
            link_alternatives(db,admin.id,a.id,b.id,"contradiction")
        db.commit()
        article_id,admin_id,editor_id,stranger_id=article.id,admin.id,editor.id,stranger.id
        editor_name,stranger_name=editor.username,stranger.username
        snapshot=(article.content,article.updated_at,article.created_at,article.author_id,article.slug,article.title)
        citation_snapshot=sorted((r.id,r.citation_key,r.source_id,r.pages,r.quote) for r in article.citations)
        preview_count=Article.content_quality_stats(db,editor_id)["no_preview"]
        preview_ids=[r.id for r in Article.get_problematic_articles(db,editor_id)["no_preview"]]
        assert len(preview_ids)==preview_count and article_id in preview_ids
        expected_preview_page=preview_ids.index(article_id)//25+1
        preview_pages=max(1,(preview_count+24)//25)
    with app.test_request_context():
        public_path=url_for("public.article_detail",article_slug="a025-archive-"+suffix)
    def seo_snapshot():
        anonymous=browser.new_context()
        try:
            response=anonymous.request.get(origin+public_path)
            assert response.status==200
            page=BeautifulSoup(response.text(),"html.parser")
            canonical=page.select_one("link[rel=canonical]")
            description=page.select_one("meta[name=description]")
            meta=(page.title.get_text() if page.title else None,canonical.get("href") if canonical else None,
                  description.get("content") if description else None)
            data=[json.loads(tag.string or tag.get_text()) for tag in page.select("script[type=\"application/ld+json\"]")]
            assert not page.select_one("section[aria-labelledby=historical-assertions-heading]")
            return response.url,meta,data
        finally:anonymous.close()
    public_before=seo_snapshot()
    messages=[]
    archive_run(actor_id=admin_id,article_id=article_id,emit=messages.append)
    planned=json.loads(messages[-1])["outcomes"]
    assert planned["assertion"]["created"]==2
    messages=[]
    archive_run(actor_id=admin_id,article_id=article_id,dry_run=False,emit=messages.append)
    assert json.loads(messages[-1])["outcomes"]==planned
    with app.test_request_context():
        path=url_for("admin.articles_edit",article_id=article_id,research=1)
        dashboard=url_for("admin.dashboard")
        api=url_for("admin.article_research_suggestions",article_id=article_id)
    def context_for(user_id,name):
        context=browser.new_context(viewport={"width":width,"height":900})
        cookie=app.session_interface.get_signing_serializer(app).dumps({"user_id":user_id,"username":name})
        context.add_cookies([{"name":app.config["SESSION_COOKIE_NAME"],"value":cookie,"url":origin}])
        return context
    stranger_context=context_for(stranger_id,stranger_name)
    try:
        assert stranger_context.request.get(origin+api).status==403
    finally:
        stranger_context.close()
    context=context_for(editor_id,editor_name)
    try:
        page=context.new_page()
        def counts(articles,questions,stage):
            assert page.goto(origin+dashboard).ok
            research=page.get_by_role("button",name="Требуется научная проверка",exact=False)
            expect(research.locator(".value")).to_have_text(str(articles))
            expect(research.locator(".quality-card__action")).to_have_text(f"{questions} вопросов · 0 отложено")
            preview=page.get_by_role("button",name="Без изображения",exact=False)
            expect(preview.locator(".value")).to_have_text(str(preview_count))
            assert research.evaluate("(e)=>e.scrollWidth<=e.clientWidth+2")
            page.screenshot(path=out/f"{engine}-{width}-a025-{stage}.png")
        counts(1,2,"before")
        page.get_by_role("button",name="Требуется научная проверка",exact=False).click()
        row=page.get_by_role("row").filter(has_text=title).filter(has=page.get_by_role("link",name="Научная проверка"))
        expect(row).to_have_count(1)
        expect(row).to_be_visible()
        expect(page.get_by_role("link",name="Научная проверка")).to_have_count(1)
        page.get_by_role("link",name="Научная проверка").click()
        for remaining in (1,0):
            if remaining==0:
                assert page.goto(origin+path).ok
            panel=page.locator(".research-suggestions")
            target=panel.locator(".research-suggestion").filter(has_text="Историческое утверждение:").first
            expect(target).to_be_visible(timeout=20000)
            target.get_by_text("Разрешить вопрос",exact=True).click()
            target.get_by_label("Решение").select_option("reject")
            target.get_by_label("Аргументация").fill("Проверено в лабораторном архиве")
            page.screenshot(path=out/f"{engine}-{width}-a025-resolve-{remaining}.png")
            with page.expect_response(lambda r:r.request.method=="POST" and r.status==200 and "research-suggestions" in r.url):
                target.get_by_role("button",name="Сохранить решение").click()
            expect(panel.get_by_text("В архиве:",exact=False)).to_contain_text(f"{remaining}; показано: {remaining}")
            counts(1 if remaining else 0,remaining,f"after-{remaining}")
        messages=[]
        archive_run(actor_id=admin_id,article_id=article_id,dry_run=False,emit=messages.append)
        repeat=json.loads(messages[-1])["outcomes"]
        assert repeat["assertion"]["created"]==repeat["assertion"]["reopened"]==0
        assert repeat["assertion"]["unchanged"]==2
        counts(0,0,"repeat")
        page.get_by_role("button",name="Без изображения",exact=False).click()
        modal=page.locator("#quality-no_preview")
        def verify_preview_page(number):
            expect(modal).to_have_attribute("aria-hidden","false")
            expect(modal.get_by_text(f"Статей: {preview_count} · Страница {number} из {preview_pages}",exact=True)).to_be_visible()
        verify_preview_page(1)
        if expected_preview_page==preview_pages and preview_pages>1:
            last=modal.get_by_role("link",name="Последняя",exact=True)
            expect(last).to_be_visible()
            last.click()
            verify_preview_page(expected_preview_page)
        else:
            for number in range(2,expected_preview_page+1):
                next_page=modal.get_by_role("link",name="Далее",exact=True)
                expect(next_page).to_be_visible()
                next_page.click()
                verify_preview_page(number)
        expect(modal.get_by_role("row").filter(has_text=title)).to_have_count(1)
        expect(modal.get_by_role("row").filter(has_text=title)).to_be_visible()
        page.screenshot(path=out/f"{engine}-{width}-a025-remaining-quality.png")
        with SessionFactory() as db:
            article=db.get(Article,article_id)
            assert (article.content,article.updated_at,article.created_at,article.author_id,article.slug,article.title)==snapshot
            assert sorted((r.id,r.citation_key,r.source_id,r.pages,r.quote) for r in article.citations)==citation_snapshot
            rows=db.query(ResearchSuggestion).filter_by(article_id=article_id).all()
            assert len(rows)==2 and all(r.status=="rejected" and len(r.decision_history)==1 for r in rows)
            final_preview_ids=[r.id for r in Article.get_problematic_articles(db,editor_id)["no_preview"]]
            assert final_preview_ids==preview_ids
        assert seo_snapshot()==public_before
        return {"engine":engine,"width":width,"articles":[1,1,0],"questions":[2,1,0],
            "other_attention":True,"repeat_no_duplicates":True,"acl":403,"html_unchanged":True,"seo_jsonld_unchanged":True}
    finally:
        context.close()


def check_quill_browser(app, origin, out):
    checks = []
    queues = []
    histories=[]
    archives=[]
    with sync_playwright() as pw:
        for engine in ("chromium", "firefox"):
            browser = getattr(pw, engine).launch()
            try:
                for width in (390, 1440):
                    checks.append(_check_case(app, browser, origin, width, engine, out))
                    queues.append(_queue_case(app,browser,origin,width,engine,out))
                    archives.append(_archive_acceptance_case(app,browser,origin,width,engine,out))
                for width in (320,390,768,1440,1920):histories.append(_historical_case(app,browser,origin,width,engine,out))
            finally:
                browser.close()
    (out / "quill-browser.json").write_text(json.dumps(checks, indent=2), encoding="utf-8")
    (out / "r06-queue-browser.json").write_text(json.dumps(queues,indent=2),encoding="utf-8")
    (out / "a022-browser.json").write_text(json.dumps(histories,indent=2),encoding="utf-8")
    (out / "a025-archive-browser.json").write_text(json.dumps(archives,indent=2),encoding="utf-8")
    print("A02.5 archive acceptance browser:",json.dumps(archives,ensure_ascii=False),flush=True)
