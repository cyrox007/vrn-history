"""Сквозной контракт A01.5 на локальных PostgreSQL/Redis и реальном Flask."""
import json
from datetime import datetime
from io import BytesIO
from urllib.error import HTTPError
from urllib.parse import urljoin, urlsplit
from urllib.request import urlopen
from uuid import uuid4
from zipfile import ZipFile

from bs4 import BeautifulSoup
from PIL import Image

from components.models import Article
from components.models.research import ArticleSource
from components.models.user import User
from database import SessionFactory
from scripts.backfill_legacy_footnotes import run
from services.article_revisions import record_revision, restore_snapshot, snapshot_article
from services.research_data import sync_article_research
from setting import config


OLD = (
    '<p>Рукописная помета<sup>1</sup>. <a href="#legacy-note">Старое примечание</a></p>'
    '<p><img src="/media/previews/a015-ci.png" alt="Архивная копия"></p>'
    '<p><em>Подпись к архивной копии</em></p>'
    '<table><tbody><tr><td>Историческая ячейка ѣ</td></tr></tbody></table>'
    '<p id="legacy-note">Пояснение к старой ссылке. (ВорЕВ, 1901. № 17. Ч. офиц. С. 314)</p>'
)
ARCHIVE = dict(title="Дело о приходе", archive_code="ГАВО. Ф. 1. Оп. 2. Д. 765",
               pages="л. 4 об.", url="https://example.test/ci-delo")
INCOMPLETE = dict(title="Листок без даты")
REPLACEMENT = dict(title="Уточнённое дело", archive_code="ГАВО. Ф. 1. Оп. 2. Д. 766",
                   pages="л. 7", url="https://example.test/ci-other-delo")
FULL_AUTHOR = "Александр Иванович Петров"


def _http(origin, path, status=200):
    try:
        with urlopen(urljoin(origin, path), timeout=30) as response:
            assert response.status == status, (path, response.status, status)
            return response.read()
    except HTTPError as exc:
        # Используем публичные маршруты без редакторской сессии.
        with exc:
            body = exc.read()
        assert exc.code == status, (path, exc.code, status)
        return body


def _html(origin, path):
    return BeautifulSoup(_http(origin, path), "html.parser")


def _marker(key):
    return f'<sup data-citation-key="{key}">[]</sup>'


def _form(db, article, rows):
    sync_article_research(db, article, {"profile": {"kind": "article"},
                                        "sources": rows, "relations": []})


def _export_links(origin, path, soup, count=6):
    links = [a["href"] for a in soup.select("#scientific-export a[href]")]
    assert len(links) == count, (path, links)
    assert all(urlsplit(urljoin(origin, link)).netloc == urlsplit(origin).netloc for link in links), links
    return links


def _canonical_and_seo(soup, path):
    canonical = soup.select_one('link[rel=canonical]')
    assert canonical is not None and urlsplit(canonical["href"]).path == path, path
    assert FULL_AUTHOR in soup.get_text(" ", strip=True)
    names = [
        json.loads(script.string).get("author", {}).get("name")
        for script in soup.select('script[type="application/ld+json"]') if script.string
    ]
    assert FULL_AUTHOR in names, "Публичное ФИО и JSON-LD расходятся"


def check_scientific_integration(origin, out):
    out.mkdir(parents=True, exist_ok=True)
    image = "a015-ci.png"
    Image.new("RGB", (36, 24), color=(203, 181, 143)).save(f"{config.UPLOAD_FOLDER}/{image}")
    key_a, key_b = str(uuid4()), str(uuid4())
    date = datetime(2021, 2, 3)
    with SessionFactory() as db:
        author = User(username="a015-ci-editor", email="a015-ci-editor@example.test",
                      hash_password="fixture-disabled", user_data={
                          "firstname": "Александр", "middlename": "Иванович", "surname": "Петров",
                          "role": "editor",
                      })
        old = Article(title="Старая статья", slug="a015-old", status="published",
                      content=OLD, created_at=date, author=author)
        new = Article(title="Новая статья", slug="a015-new", status="published",
                      content=f"<p>Новое свидетельство {_marker(key_a)}.</p>", created_at=date, author=author)
        mixed = Article(title="Смешанная статья", slug="a015-mixed", status="published",
                        content=f"{OLD}<p>Новое {_marker(key_b)} и повторное {_marker(key_b)} упоминание.</p>",
                        created_at=date, author=author)
        db.add_all((old, new, mixed))
        _form(db, new, [ARCHIVE | {"citation_key": key_a}])
        _form(db, mixed, [ARCHIVE | {"citation_key": key_b}])
        # Неполная прежняя строка не требует редакторского пересохранения.
        mixed.sources.append(ArticleSource(position=1, **INCOMPLETE))
        old.sources.append(ArticleSource(position=0, **INCOMPLETE))
        db.commit()
        article_ids = {art.slug: art.id for art in (old, new, mixed)}
        source_id = new.citations[0].source_id
        author_id = author.id

    def snapshot_db():
        with SessionFactory() as db:
            articles = [db.get(Article, ident) for ident in article_ids.values()]
            return [(a.id, a.slug, a.author_id, a.created_at, a.updated_at, a.content,
                     tuple(s.id for s in a.sources),
                     tuple((c.id, c.citation_key, c.source_id) for c in a.citations))
                    for a in articles]

    before = snapshot_db()
    old_path, new_path, mixed_path = (f"/article/{slug}" for slug in article_ids)
    old_page = _html(origin, old_path)
    assert old_page.select_one(f'img[src="/media/previews/{image}"]')["alt"] == "Архивная копия"
    assert _http(origin, "/media/previews/a015-ci.png").startswith(b"\x89PNG")
    assert old_page.find("em", string="Подпись к архивной копии")
    assert old_page.find("td", string="Историческая ячейка ѣ")
    legacy_link = old_page.find("a", string="Старое примечание")
    assert legacy_link is not None
    target = legacy_link["href"]
    assert target.startswith("#article-legacy-anchor-") and old_page.select_one(target)
    assert not old_page.select_one("#footnote-1")
    assert "Листок без даты" in old_page.get_text(" ", strip=True)
    _canonical_and_seo(old_page, old_path)
    old_links = _export_links(origin, old_path, old_page)
    old_bib = next(link for link in old_links if urlsplit(link).path.endswith("/sources.bib"))
    assert "Листок без даты".encode() in _http(origin, old_bib)

    new_page, mixed_page = _html(origin, new_path), _html(origin, mixed_path)
    for path, soup in ((new_path, new_page), (mixed_path, mixed_page)):
        _canonical_and_seo(soup, path)
        assert soup.select_one("#footnote-1")
        assert "ГАВО. Ф. 1. Оп. 2. Д. 765" in soup.select_one("#footnote-1").get_text(" ", strip=True)
        assert "л. 4 об." in soup.select_one("#footnote-1").get_text(" ", strip=True)
    back = mixed_page.select('#footnote-1 a[aria-label^="Вернуться к сноске"]')
    assert len(back) == 2 and len({a["href"] for a in back}) == 2
    assert all(mixed_page.find(id=a["href"][1:]) for a in back)

    source_path = f"/sources/{source_id}/"
    def reverse_paths():
        return {a["href"] for a in _html(origin, source_path).select("a[href]")}

    assert {new_path + "#footnote-1", mixed_path + "#footnote-1"} <= reverse_paths()
    links = _export_links(origin, mixed_path, mixed_page)
    for link in links:
        data = _http(origin, link)
        route = urlsplit(link).path
        if route.endswith("/docx"):
            with ZipFile(BytesIO(data)) as archive:
                files = archive.namelist()
                assert any(f.startswith("word/media/") for f in files)
                body = BeautifulSoup(archive.read("word/document.xml"), "html.parser")
                assert "Историческая ячейка ѣ" in body.get_text()
        elif route.endswith("/pdf"):
            assert data.startswith(b"%PDF-")
        elif route.endswith((".bib", ".bibtex", ".ris")):
            assert data.startswith((b"@", b"TY  -")), link
            if "sources" in link:
                assert data.count(f"vrn-source-{source_id}".encode()) == 1, link

    reports = {}
    for slug, ident in article_ids.items():
        with SessionFactory() as db:
            reports[slug] = run(db, article_id=ident, emit=lambda _: None)
    assert snapshot_db() == before, "Публичное чтение или dry-run изменили исходные записи"

    with SessionFactory() as db:
        article = db.get(Article, article_ids["a015-new"])
        revision = record_revision(db, article, reason="baseline")
        rev_snapshot = revision.snapshot
        article.content = "<p>Новая редакция без связи</p>"
        _form(db, article, [])
        db.commit()
    assert not _html(origin, new_path).select_one("#footnote-1")
    assert new_path + "#footnote-1" not in reverse_paths()

    with SessionFactory() as db:
        article = db.get(Article, article_ids["a015-new"])
        article.content = f"<p>Уточнение {_marker(key_a)}</p>"
        _form(db, article, [REPLACEMENT | {"citation_key": key_a}])
        db.commit()
        replacement = article.citations[0].source_id
    replacement_path = f"/sources/{replacement}/"
    assert "Уточнённое дело" in _html(origin, new_path).select_one("#footnote-1").get_text(" ", strip=True)
    assert _html(origin, replacement_path).select_one(f'a[href="{new_path}#footnote-1"]')
    new_export_links = _export_links(origin, new_path, _html(origin, new_path))
    replacement_links = _export_links(origin, replacement_path, _html(origin, replacement_path), count=2)

    with SessionFactory() as db:
        article = db.get(Article, article_ids["a015-new"])
        article.status = "draft"
        db.commit()
    for path in [new_path, replacement_path, *new_export_links, *replacement_links]:
        _http(origin, path, status=404)
    assert mixed_path + "#footnote-1" in reverse_paths()

    with SessionFactory() as db:
        article = db.get(Article, article_ids["a015-new"])
        article.status = "published"
        db.commit()
    assert "Уточнённое дело" in _html(origin, new_path).get_text(" ", strip=True)
    republished_bib = next(link for link in new_export_links if urlsplit(link).path.endswith("/sources.bib"))
    assert "Уточнённое дело".encode() in _http(origin, republished_bib)
    assert _html(origin, replacement_path).select_one(f'a[href="{new_path}#footnote-1"]')

    with SessionFactory() as db:
        article = db.get(Article, article_ids["a015-new"])
        restore_snapshot(db, article, rev_snapshot)
        record_revision(db, article, reason="restore", skip_if_unchanged=False)
        db.commit()
        assert snapshot_article(article) == rev_snapshot
        assert article.author_id == author_id and article.created_at == date
        assert [(c.citation_key, c.source_id) for c in article.citations] == [(key_a, source_id)]
    assert "Дело о приходе" in _html(origin, new_path).select_one("#footnote-1").get_text(" ", strip=True)
    assert new_path + "#footnote-1" in reverse_paths()
    restored_bib = _http(origin, republished_bib)
    assert "Дело о приходе".encode() in restored_bib and "Уточнённое дело".encode() not in restored_bib
    for path in [replacement_path, *replacement_links]:
        _http(origin, path, status=404)

    report = {
        "fixture": "Синтетические материалы, Flask HTTP + PostgreSQL 16/Redis 7",
        "publications": len(article_ids),
        "dry_run_before_manual_edits": reports,
        "public_reads_preserve_original": True,
        "checks": ["old/new/mixed", "canonical+JSON-LD", "notes/unique-back-links", "DOCX/PDF/BibTeX/RIS",
                   "unlink", "source replacement", "unpublish+exports404", "republish", "revision restore"],
        "production_clone": "Не предоставлена; показатели рабочего массива не измерены.",
    }
    (out / "scientific-integration.json").write_text(json.dumps(report, ensure_ascii=False, indent=2),
                                                      encoding="utf-8")
    print("A01.5 integration:", json.dumps(report, ensure_ascii=False), flush=True)
