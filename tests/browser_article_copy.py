"""Публичное копирование: настоящий Ctrl+C / Ctrl+V и данные события paste."""
import json
from datetime import datetime
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright

from components.models import Article, User
from components.models.citation_template import CitationTemplateVersion
from database import SessionFactory
from services.citation_templates import active_version, publish_version


def check_article_copy(app, origin, out, profiles=(("chromium", 390), ("firefox", 1440))):
    unique = uuid4().hex[:12]
    body = ('<p>Исторический текст: <strong>первое <em>выделение</em></strong>.</p>'
            '<p>Второй абзац с <a href="https://example.test/source">ссылкой</a>.</p>'
            '<p>Третий абзац.</p>')
    with SessionFactory() as db:
        author = User(username="article-copy-" + unique, email=unique + "@example.test",
                      hash_password="fixture-disabled", user_data={"firstname": "Иван", "surname": "Петров",
                      "middlename": "Иванович", "role": "editor"})
        article = Article(title="Учебная статья & <пример>", slug="article-copy-" + unique,
                          status="published", content=body, author=author, created_at=datetime(2026, 1, 1))
        draft = Article(title="Закрытая статья", slug="article-copy-draft-" + unique,
                        status="draft", content="<p>Закрытый тестовый текст.</p>")
        db.add_all([author, article, draft])
        db.commit()
        path = "/article/" + article.slug
        draft_path = "/article/" + draft.slug
        current = active_version(db)
        version = publish_version(db, name="Копирование: испытательный шаблон",
                                  pattern="{title} — {author}. {url} ({accessed_on}).",
                                  author="CI", base_version=current.id if current else 0)
        db.commit()
        version_id = version.id

    def select(page, start, end=None, contents=True):
        return page.evaluate("""({start,end,contents})=>{
            document.activeElement?.blur();
            const first=document.querySelector(start),last=end?document.querySelector(end):first;
            const range=document.createRange(),selection=window.getSelection();
            if(first===last && contents) range.selectNodeContents(first);
            else {range.setStart(first,0); range.setEnd(last,last.childNodes.length);}
            selection.removeAllRanges();selection.addRange(range);
            return selection.toString();
        }""", dict(start=start, end=end, contents=contents))

    def pasted(page):
        # Буфер проверяется обычной вставкой в независимое поле испытателя.
        # Прикладной скрипт буфер не читает и поле на сайте не создаёт.
        page.evaluate("""()=>{
            let sink=document.getElementById('ci-paste-sink');
            if(!sink){sink=document.createElement('textarea');sink.id='ci-paste-sink';
                document.body.append(sink);sink.addEventListener('paste',event=>{
                    window.ciPaste={text:event.clipboardData.getData('text/plain'),
                        html:event.clipboardData.getData('text/html')};event.preventDefault();
                });}
            window.ciPaste=null;sink.focus();
        }""")
        page.keyboard.press("Control+v")
        page.wait_for_function("window.ciPaste !== null")
        return page.evaluate("window.ciPaste")

    def copied(page, expected, *, rich=None):
        page.keyboard.press("Control+c")
        result = pasted(page)
        assert result["text"] == expected, (result, expected)
        if rich:
            assert rich in result["html"], result
        return result

    results = []
    try:
        with sync_playwright() as pw:
            for engine_name, width in profiles:
                browser = getattr(pw, engine_name).launch()
                try:
                    context = browser.new_context(viewport={"width": width, "height": 900},
                                                  service_workers="block")
                    # Лабораторный профиль не отправляет трафик аналитике и другим внешним сайтам.
                    context.route("**/*", lambda route: route.continue_() if
                                  route.request.url.startswith(origin + "/") else route.abort())
                    if engine_name == "chromium":
                        context.grant_permissions(["clipboard-read", "clipboard-write"], origin=origin)
                    page = context.new_page()
                    assert page.goto(origin + path, wait_until="networkidle").ok
                    citation = page.locator("#article-citation-text").inner_text()
                    assert citation.startswith("Учебная статья & <пример> — Петров И. И."), citation
                    assert "&lt;пример&gt;" in page.locator("#article-citation-text").inner_html()
                    button = page.locator("[data-citation-copy]")
                    expect(button).to_be_visible()
                    requests = []
                    page.on("request", lambda request: requests.append(request.url))
                    text = select(page, ".article__content strong em")
                    assert text == "выделение", text
                    single = copied(page, text + "\n\n" + citation, rich="<em>выделение</em>")
                    assert "&lt;пример&gt;" in single["html"] and "<пример>" not in single["html"]
                    text = select(page, ".article__content p:nth-child(1)", ".article__content p:nth-child(2)")
                    assert "первое выделение" in text and "Второй абзац" in text
                    multi = copied(page, text + "\n\n" + citation, rich="<strong>первое <em>выделение</em></strong>")
                    assert 'href="https://example.test/source"' in multi["html"], multi
                    assert not requests, requests
                    page.evaluate("""text=>{const sink=document.getElementById('ci-paste-sink');
                        sink.value=text;sink.rows=8;sink.style.width='min(95%, 60rem)';
                        sink.setAttribute('aria-label','Проверочный результат вставки');
                        sink.scrollIntoView({block:'center'});}""", multi["text"])
                    if engine_name == "chromium":
                        page.locator("#ci-paste-sink").screenshot(path=out / f"article-copy-{width}.png")
                    # Заголовок и сама библиографическая запись остаются нативными.
                    for selector in (".article__title", "#article-citation-text"):
                        text = select(page, selector)
                        copied(page, text)
                    # Специальная кнопка передаёт только готовое описание; при отказе
                    # Clipboard API существующий fallback выделяет ровно его для Ctrl+C.
                    button.click()
                    status = page.locator("[data-citation-status]")
                    expect(status).not_to_have_text("")
                    if "выделена" in status.inner_text():
                        page.keyboard.press("Control+c")
                    assert pasted(page)["text"] == citation
                    # Уже присутствующее описание, выделение за границей, пустой Range,
                    # отключённый clipboardData и предварительно отменённое событие.
                    checks = page.evaluate("""reference=>{
                        const body=document.querySelector('[data-article-copy-body]'),
                              description=document.querySelector('#article-citation-text'),
                              selection=window.getSelection();
                        document.activeElement?.blur();
                        const run=(start,end,collapsed=false,data=true,cancel=false)=>{
                            const range=document.createRange();range.setStart(start,0);
                            range.setEnd(end,end.childNodes.length);if(collapsed)range.collapse(true);
                            selection.removeAllRanges();selection.addRange(range);
                            const clipboardData=data?new DataTransfer():null;
                            const event=data?new ClipboardEvent('copy',{bubbles:true,cancelable:true,clipboardData}):
                                new Event('copy',{bubbles:true,cancelable:true});
                            if(cancel)event.preventDefault();body.dispatchEvent(event);
                            return {canceled:event.defaultPrevented,text:clipboardData?.getData('text/plain')||''};
                        };
                        const p=document.createElement('p');p.textContent=reference;body.append(p);
                        const result={duplicate:run(p,p),outside:run(body.firstElementChild,description),
                            empty:run(body.firstElementChild,body.firstElementChild,true),
                            unavailable:run(body.firstElementChild,body.firstElementChild,false,false),
                            previouslyCanceled:run(body.firstElementChild,body.firstElementChild,false,true,true)};
                        p.remove();selection.removeAllRanges();return result;
                    }""", citation)
                    assert all(not checks[key]["canceled"] and checks[key]["text"] == ""
                               for key in ("duplicate", "outside", "empty", "unavailable")), checks
                    assert checks["previouslyCanceled"] == {"canceled": True, "text": ""}, checks
                    if engine_name == "firefox":
                        assert page.evaluate("""()=>{
                            const body=document.querySelector('[data-article-copy-body]'),
                                selection=window.getSelection();selection.removeAllRanges();
                            for(const p of [body.firstElementChild,body.lastElementChild]){
                                const range=document.createRange();range.selectNodeContents(p);selection.addRange(range);
                            }
                            const clipboardData=new DataTransfer(),event=new ClipboardEvent('copy',
                                {bubbles:true,cancelable:true,clipboardData});
                            body.dispatchEvent(event);const result=selection.rangeCount>1&&!event.defaultPrevented&&
                                !clipboardData.getData('text/plain');selection.removeAllRanges();return result;
                        }""")
                    # Частично выбранная скрытая подсказка никогда не добавляется к HTML.
                    page.evaluate("""()=>{const p=document.querySelector('.article__content p');
                        const hidden=document.createElement('span');hidden.hidden=true;
                        hidden.textContent='CI-HIDDEN-MARKER';p.insertBefore(hidden,p.firstChild);}""")
                    text = select(page, ".article__content p:first-child")
                    hidden = copied(page, text + "\n\n" + citation)
                    assert "CI-HIDDEN-MARKER" not in hidden["text"] + hidden["html"]
                    # Публичное представление черновика и другие страницы не получают обработчик.
                    assert page.goto(origin + draft_path).status == 404
                    expect(page.locator("[data-article-copy-body]")).to_have_count(0)
                    assert page.goto(origin + "/").ok
                    expect(page.locator("[data-article-copy-body]")).to_have_count(0)
                    results.append(dict(engine=engine_name, width=width, single=single["text"],
                                        multi=multi["text"], rich=True, untouched=True,
                                        active_template=True, hidden=False))
                finally:
                    browser.close()
    finally:
        with SessionFactory() as db:
            # Удаляем исключительно синтетическую версию из отдельной тестовой БД.
            db.delete(db.get(CitationTemplateVersion, version_id))
            db.commit()
    print("Публичное копирование:", json.dumps(results, ensure_ascii=False), flush=True)
    (out / "article-copy-attribution.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
