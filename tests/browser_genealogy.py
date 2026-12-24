"""Штатный редактор А02 и публичное дерево, без имитации HTTP."""
import json
from uuid import uuid4
from flask import url_for
from playwright.sync_api import sync_playwright, expect
from database import SessionFactory
from components.models import HistoricalAssertion
from test_genealogy_postgres import seed_genealogy


def _extend_family(db, ids):
    """Дополнительный синтетический профиль для схемы двух поколений."""
    from components.models import Article, ArticleProfile, HistoricalEntity
    from services.historical_editor import command
    from services.historical_assertions import add_evidence, review_assertion
    def new_person(name):
        article=Article(title=name,slug=uuid4().hex,status="published",content="<p>Учебная статья.</p>",author_id=ids["actor"])
        entity=HistoricalEntity(kind="person",canonical_name=name,slug=article.slug,primary_article=article)
        article.profile=ArticleProfile(kind="person",entity=entity)
        db.add(entity);db.flush()
        return entity
    pairs=(
        (ids["target"],ids["target_article"],new_person("Учебный дед"),"parent_of","incoming","confirmed"),
        (ids["root"],ids["root_article"],new_person("Учебная дочь"),"parent_of","outgoing","confirmed"),
        (ids["root"],ids["root_article"],new_person("Учебная супруга"),"spouse_of","outgoing","confirmed"),
        (ids["root"],ids["root_article"],new_person("Учебный восприемник"),"godparent_of","incoming","confirmed"),
        (ids["root"],ids["root_article"],new_person("Предполагаемая сестра"),"sibling_of","outgoing","tentative"),
    )
    for entity_id,article_id,other,kind,direction,status in pairs:
        state=command(db,ids["actor"],article_id,{"operation":"genealogy","entity_id":entity_id,
            "target_id":other.id,"relation_type":kind,"direction":direction})
        claim=next(a for g in state["groups"] for a in g["assertions"]
                   if a["status"]=="unreviewed")
        proof=add_evidence(db,ids["actor"],claim["id"],source_id=ids["source"],
            article_citation_id=ids["citation"],character="supports" if status=="confirmed" else "indirect")
        review_assertion(db,ids["actor"],claim["id"],status=status,public=True,
                         argument="Лабораторный пример",evidence_ids=[proof.id])
    db.commit()


def check_genealogy(app, origin, out, *, profiles=(("chromium",390),("firefox",1440)), quill_assets=None):
    results=[]
    with sync_playwright() as pw:
        for engine,width in profiles:
            with SessionFactory() as db:
                ids=seed_genealogy(db,uuid4().hex[:8])
                db.commit()
            with app.test_request_context("/"):
                edit=url_for("admin.articles_edit",article_id=ids["root_article"])
                card=url_for("public.person_detail",entity_slug=ids["root_slug"])
            cookie=app.session_interface.get_signing_serializer(app).dumps({
                "user_id":ids["actor"],"username":ids["username"],"session_version":0})
            browser=getattr(pw,engine).launch()
            ctx=browser.new_context(viewport={"width":width,"height":900},accept_downloads=True)
            ctx.add_cookies([{"name":app.config["SESSION_COOKIE_NAME"],"value":cookie,"url":origin}])
            try:
                page=ctx.new_page()
                if quill_assets is not None:
                    # Локальный стенд может использовать вручную скачанные
                    # неизменённые артефакты той же версии Quill 2.0.3.
                    for filename in ("quill.min.js", "quill.snow.css"):
                        page.route("https://cdn.jsdelivr.net/npm/quill@2.0.3/dist/"+filename,
                                   lambda route, _request, path=quill_assets/filename: route.fulfill(path=path))
                assert page.goto(origin+edit).ok
                page.locator('[data-article-tab="research"]').click()
                box=page.locator("details[data-draft-key^='genealogy:']")
                expect(box).to_be_attached(timeout=20000)
                box.locator("summary").click()
                expect(box.get_by_label("Степень родства")).to_be_visible()
                box.get_by_label("Степень родства").select_option("father_of:incoming")
                box.get_by_label("Связанная персона (поиск)").fill(ids["target_name"])
                with page.expect_response(lambda r:r.request.method=="GET" and "kind=person" in r.url and r.status==200):
                    box.get_by_role("button",name="Найти",exact=True).click()
                selector=box.get_by_label("Связанная персона",exact=True)
                expect(selector.locator(f'option[value="{ids["target"]}"]')).to_be_attached(timeout=10000)
                selector.select_option(str(ids["target"]))
                with page.expect_response(lambda r:r.request.method=="POST" and r.url.endswith("/research-suggestions") and r.status==200 and r.request.post_data_json.get("operation")=="genealogy"):
                    box.get_by_role("button",name="Создать вариант связи").click()
                with SessionFactory() as db:
                    claim=db.query(HistoricalAssertion).filter_by(origin_article_id=ids["root_article"],value_kind="relation").one()
                    claim_id=claim.id
                    assert claim.status=="unreviewed" and not claim.is_public
                group=page.locator("details[data-group-key]").filter(has=page.locator("summary",has_text="Отец")).first
                expect(group).to_be_attached(timeout=10000)
                group.locator(":scope > summary").click()
                review=page.locator(f'details[data-draft-key="review:{claim_id}"]')
                review.locator(":scope > summary").click()
                evidence=review.locator(f'details[data-draft-key="evidence:{claim_id}"]')
                evidence.locator(":scope > summary").click()
                evidence.get_by_label("Источник (поиск)",exact=True).fill(ids["source_name"])
                with page.expect_response(lambda r:r.request.method=="GET" and "kind=source" in r.url and r.status==200):
                    evidence.get_by_role("button",name="Найти",exact=True).click()
                source_select=evidence.get_by_label("Источник",exact=True)
                expect(source_select.locator(f'option[value="{ids["source"]}"]')).to_be_attached()
                source_select.select_option(str(ids["source"]))
                evidence.get_by_label("Точная ссылка").select_option("article_citation")
                cite=evidence.get_by_role("combobox",name="Цитата",exact=True)
                expect(cite.locator(f'option[value="{ids["citation"]}"]')).to_be_attached()
                cite.select_option(str(ids["citation"]))
                evidence.get_by_label("Характер").select_option("supports")
                evidence.get_by_label("Страница / лист").fill("27")
                with page.expect_response(lambda r:r.request.method=="POST" and r.url.endswith("/research-suggestions") and r.status==200 and r.request.post_data_json.get("operation")=="evidence"):
                    evidence.get_by_role("button",name="Добавить доказательство").click()
                with SessionFactory() as db:
                    item=db.get(HistoricalAssertion,claim_id)
                    proof_id=item.evidence[0].id
                check=review.locator(f'input[data-draft-field="evidence:{proof_id}"]')
                expect(check).to_be_attached(timeout=10000)
                # Перерисовка группы может закрыть вложенное details.
                if not review.evaluate("el => el.open"):
                    review.locator(":scope > summary").click()
                review.get_by_label("Научный статус").select_option("confirmed")
                review.get_by_label("Разрешить публичное отображение").check()
                review.get_by_label("Аргументация").fill("Подтверждённое синтетическое свидетельство")
                check.check()
                with page.expect_response(lambda r:r.request.method=="POST" and r.url.endswith("/research-suggestions") and r.status==200 and r.request.post_data_json.get("operation")=="review"):
                    review.get_by_role("button",name="Сохранить оценку").click()
                with SessionFactory() as db:
                    claim=db.get(HistoricalAssertion,claim_id)
                    assert claim.status=="confirmed" and claim.is_public
                assert page.goto(origin+card).ok
                page.get_by_role("link",name="Открыть древо и поиск родства").click()
                board=page.locator(".genealogy__board")
                expect(board.get_by_text(ids["target_name"],exact=True)).to_be_visible()
                expect(page.locator(".genealogy__chart svg .genealogy__line")).to_have_count(1)
                expect(page.locator(".genealogy__chart svg .genealogy__chart-node")).to_have_count(2)
                expect(page.locator(".genealogy__edge[data-relation-status='confirmed']")).to_have_count(1)
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth+1")
                page.screenshot(path=out/f"genealogy-{engine}-{width}.png")
                page.get_by_label("Имя второй персоны").fill(ids["target_name"])
                page.locator(".genealogy__search").get_by_role("button",name="Найти").click()
                page.locator(".genealogy__search").get_by_role("link",name=ids["target_name"]).click()
                expect(page.locator(".genealogy__path")).to_contain_text(ids["target_name"])
                with page.expect_download() as downloaded:
                    page.get_by_role("link",name="Скачать GEDCOM").click()
                content=downloaded.value.path().read_bytes().decode("utf-8-sig")
                assert ids["target_name"] in content and "2 VERS 7.0" in content and "1 CHIL" in content
                page.emulate_media(media="print")
                expect(page.locator(".genealogy__actions")).to_be_hidden()
                expect(board).to_be_visible()
                expect(page.locator(".genealogy__chart svg")).to_be_visible()
                page.emulate_media(media="screen")
                page.evaluate("() => {window.printCount=0;window.print=()=>window.printCount++;}")
                page.get_by_role("button",name="Печать").click()
                assert page.evaluate("window.printCount")==1
                with SessionFactory() as db:
                    _extend_family(db,ids)
                assert page.goto(origin+card).ok
                page.get_by_role("link",name="Открыть древо и поиск родства").click()
                expect(page.locator(".genealogy__chart svg .genealogy__line")).to_have_count(3)
                expect(page.locator(".genealogy__edge[data-relation-status='tentative']")).to_have_count(1)
                expect(page.locator(".genealogy__board")).to_contain_text("Учебный дед")
                expect(page.locator(".genealogy__board")).to_contain_text("Учебная дочь")
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth+1")
                page.screenshot(path=out/f"genealogy-family-{engine}-{width}.png",full_page=True)
                results.append(dict(engine=engine,width=width,editor=True,source=True,tree=True,
                                    search=True,gedcom=True,print=True,overflow=False))
            finally:
                ctx.close()
                browser.close()
    print("A04 genealogy browser:",json.dumps(results,ensure_ascii=False),flush=True)
