"""А02.3: реальные публичные страницы Flask/PostgreSQL с текущими разрешениями."""
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from uuid import uuid4

from flask import url_for
from playwright.sync_api import expect,sync_playwright

from components.models import Article,ArticleCitation,ArticleProfile,HistoricalEntity,ResearchSource,User,HistoricalAssertion
from database import SessionFactory
from services.historical_assertions import create_group,create_assertion,add_evidence,review_assertion


def _seed(app):
    suffix=uuid4().hex[:12]
    body="<p>Исторический текст без пересохранения, ѣ и і.</p>"
    with SessionFactory() as db:
        admin=User(username="public-history-"+suffix,email=suffix+"@example.test",
                   hash_password="fixture-disabled",user_data={"role":"admin"})
        article=Article(title="Историческое исследование",slug="a023-"+suffix,status="published",content=body,author=admin)
        hidden=Article(title="Черновик",slug="a023-draft-"+suffix,status="draft",content="<p>Закрытый текст</p>")
        db.add_all([article,hidden]);db.flush()
        entity=HistoricalEntity(kind="person",canonical_name="Исследовательская персона",slug="a023-entity-"+suffix,
                                primary_article_id=article.id)
        source=ResearchSource(title="Метрическая книга с развёрнутым названием исторического прихода",
                              source_type="archive",archive_code="Ф. 1. Оп. 2",fingerprint=uuid4().hex*2,
                              url="https://example.test/scan/a023")
        private=ResearchSource(title="ЗАКРЫТЫЙ-ИСТОЧНИК-А023",source_type="archive",fingerprint=uuid4().hex*2)
        db.add_all([entity,source,private]);db.flush()
        db.add(ArticleProfile(article=article,entity=entity,kind="person"))
        cite=ArticleCitation(article=article,source=source,pages="27")
        closed=ArticleCitation(article=hidden,source=private,pages="99")
        db.add_all([cite,closed]);db.flush()
        group=create_group(db,admin.id,entity.id,"birth_date","СЛУЖЕБНЫЙ-КЛЮЧ-А023")
        def add(year,qualifier,status,public,primary,citation):
            row=create_assertion(db,admin.id,group.id,value_kind="date",
                date={"date_qualifier":qualifier,"start_year":year,"calendar_style":"julian"},
                origin_article_id=article.id,provenance="СЛУЖЕБНОЕ-ПРОИСХОЖДЕНИЕ-А023")
            e=add_evidence(db,admin.id,row.id,source_id=citation.source_id,article_citation_id=citation.id,
                character="supports",locator="л. 27",note="СЛУЖЕБНОЕ-ПРИМЕЧАНИЕ-А023")
            review_assertion(db,admin.id,row.id,status=status,public=public,primary=primary,
                argument="СЛУЖЕБНОЕ-ОСНОВАНИЕ-А023",evidence_ids=[e.id])
            return row.id
        confirmed=add(1862,"exact","confirmed",True,False,cite)
        add(1863,"circa","tentative",True,True,cite)
        add(2991,"exact","confirmed",False,False,cite)
        add(2992,"exact","unreviewed",True,False,cite)
        add(2993,"exact","confirmed",True,False,closed)
        db.commit()
        article_id,admin_id,source_id,slug,entity_slug=article.id,admin.id,source.id,article.slug,entity.slug
    with app.test_request_context():
        paths=(url_for("public.article_detail",article_slug=slug),
               url_for("public.person_detail",entity_slug=entity_slug),
               url_for("public.source_detail",source_id=source_id))
    return paths,article_id,admin_id,confirmed,body


def check_public_historical_assertions(app,origin,out):
    paths,article_id,admin_id,confirmed,body=_seed(app)
    results=[]
    with sync_playwright() as pw:
        for engine in ("chromium","firefox"):
            browser=getattr(pw,engine).launch()
            try:
                for width in (320,390,768,1440,1920):
                    context=browser.new_context(viewport={"width":width,"height":900})
                    try:
                        page=context.new_page()
                        for kind,path in zip(("article","entity"),paths[:2]):
                            assert page.goto(origin+path).ok
                            section=page.locator('section[aria-labelledby="historical-assertions-heading"]')
                            expect(section).to_be_visible()
                            expect(section.get_by_text("1862 год",exact=False)).to_be_visible()
                            expect(section.get_by_text("Около 1863 года",exact=False)).to_be_visible()
                            expect(section.get_by_text("Предположительно",exact=False)).to_be_visible()
                            expect(section.get_by_text("Подтверждено",exact=False)).to_be_visible()
                            assert not any(word in section.inner_text() for word in
                                ("2991","2992","2993","СЛУЖЕБН","ЗАКРЫТЫЙ-ИСТОЧНИК"))
                            assert "2993 год" not in page.content()
                            for summary in section.locator("summary").all():
                                summary.focus();summary.press("Enter")
                            expect(section.get_by_text("Метрическая книга с развёрнутым названием",exact=False).first).to_be_visible()
                            assert section.evaluate("(e)=>e.scrollWidth<=e.clientWidth+2"),f"Переполнение {engine} {width} {kind}"
                            section.scroll_into_view_if_needed()
                            page.screenshot(path=out/f"{engine}-{width}-a023-{kind}.png")
                            if kind=="article":
                                expect(page.get_by_text("Исторический текст без пересохранения, ѣ и і.",exact=True)).to_be_visible()
                            link=section.get_by_role("link",name="Карточка источника").first
                            expect(link).to_have_attribute("href",paths[2])
                            link.click()
                            expect(page).to_have_url(origin+paths[2])
                            page.go_back()
                            expect(page).to_have_url(origin+path)
                        results.append({"engine":engine,"width":width,"article":True,"entity":True,"source":True,"overflow":False})
                    finally:context.close()
            finally:browser.close()
        # Уже прогретая публичная статья, независимые PG-транзакции:
        # HTTP видит только зафиксированное состояние до и после отзыва.
        ready,release=Event(),Event()
        def revoke_publicity():
            with SessionFactory() as db:
                review_assertion(db,admin_id,confirmed,public=False,argument="Проверка отзыва публикации")
                ready.set()
                if not release.wait(20):
                    raise RuntimeError("Не получено подтверждение публичного чтения")
                db.commit()
                assert db.get(Article,article_id).content==body
        browser=pw.chromium.launch()
        try:
            page=browser.new_page(viewport={"width":390,"height":900})
            with ThreadPoolExecutor(max_workers=1) as pool:
                future=pool.submit(revoke_publicity)
                try:
                    assert ready.wait(20)
                    for path in paths[:2]:
                        assert page.goto(origin+path).ok
                        section=page.locator('section[aria-labelledby="historical-assertions-heading"]')
                        expect(section.get_by_text("1862 год",exact=False)).to_be_visible()
                finally:
                    release.set()
                future.result(timeout=30)
            for path in paths[:2]:
                assert page.goto(origin+path).ok
                section=page.locator('section[aria-labelledby="historical-assertions-heading"]')
                expect(section).to_be_visible()
                expect(section.get_by_text("1862 год",exact=False)).to_have_count(0)
                expect(section.get_by_text("Около 1863 года",exact=False)).to_be_visible()
            page.screenshot(path=out/"chromium-390-a023-revoked.png")
            # При переназначении цитаты запросы до COMMIT не смешивают
            # источник и новую связь; после COMMIT прежнее свидетельство скрыто.
            ready,release=Event(),Event()
            def retarget():
                with SessionFactory() as db:
                    article=db.get(Article,article_id)
                    citation=article.citations[0]
                    replaced=ResearchSource(title="Другой источник",source_type="archive",fingerprint=uuid4().hex*2)
                    db.add(replaced);db.flush()
                    original_source_id=citation.source_id
                    citation.source_id=replaced.id;db.flush()
                    ready.set()
                    if not release.wait(20):
                        raise RuntimeError("Не получено подтверждение HTTP чтения")
                    id=citation.id
                    db.commit()
                    return id,original_source_id
            with ThreadPoolExecutor(max_workers=1) as pool:
                future=pool.submit(retarget)
                try:
                    assert ready.wait(20)
                    assert page.goto(origin+paths[0]).ok
                    expect(page.get_by_text("Около 1863 года",exact=False)).to_be_visible()
                finally:
                    release.set()
                citation_id,original_source_id=future.result(timeout=30)
            for path in paths[:2]:
                assert page.goto(origin+path).ok
                expect(page.get_by_text("Около 1863 года",exact=False)).to_have_count(0)
            with SessionFactory() as db:
                db.get(ArticleCitation,citation_id).source_id=original_source_id
                db.commit()
            # Удаляем точную цитату после прогрева; тот же источник всё ещё
            # публичен через другой опубликованный материал. Прямое
            # свидетельство остаётся, утраченное точное не возрождается.
            with SessionFactory() as db:
                article=db.get(Article,article_id)
                exact=article.citations[0]
                source_id=exact.source_id
                other=Article(title="Другой открытый материал",slug="a025-other-"+uuid4().hex,
                    status="published",content="<p>Другая ссылка</p>")
                db.add(other);db.flush()
                db.add(ArticleCitation(article=other,source_id=source_id,pages="99"))
                group_id=db.get(HistoricalAssertion,confirmed).group_id
                direct=create_assertion(db,admin_id,group_id,value_kind="text",value_text="Прямое свидетельство",
                    origin_article_id=article.id)
                evidence=add_evidence(db,admin_id,direct.id,source_id=source_id,character="supports")
                review_assertion(db,admin_id,direct.id,status="confirmed",public=True,
                    argument="Явно прямое свидетельство",evidence_ids=[evidence.id])
                db.delete(exact);db.commit()
                assert db.get(Article,article_id).content==body
            for path in paths[:2]:
                assert page.goto(origin+path).ok
                section=page.locator('section[aria-labelledby="historical-assertions-heading"]')
                expect(section.get_by_text("Около 1863 года",exact=False)).to_have_count(0)
                expect(section.get_by_text("1862 год",exact=False)).to_have_count(0)
                expect(section.get_by_text("Прямое свидетельство",exact=True)).to_be_visible()
            assert page.goto(origin+paths[2]).ok
            page.screenshot(path=out/"chromium-390-a025-citation-deleted.png")
            results.append({"engine":"chromium","width":390,"deleted_exact_hidden":True,
                "direct_evidence_visible":True,"public_source_preserved":True,"concurrent_revoke":True,"concurrent_retarget":True})
        finally:browser.close()
    (out/"public-historical-assertions.json").write_text(json.dumps(results,ensure_ascii=False,indent=2),encoding="utf-8")
    print("A02.3 public historical assertion browser checks: ",json.dumps(results,ensure_ascii=False),flush=True)
