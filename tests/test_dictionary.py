"""A07 synthetic historical dictionary and exact, explicit article links."""
import unittest
from uuid import uuid4
from bs4 import BeautifulSoup
from sqlalchemy import select
from components.models import (Article, ArticleCitation, ResearchSource, DictionaryEntry, DictionaryLink, UserActivity)
from services.dictionary import (save_entry,citation_token,public_entry,public_page,occurrence_choices,confirm_link,withdraw_entry,
                                 withdraw_link,_locate,soup_for_article)
from services.research_review import ReviewConflict
import test_admin_runtime_routes as fixtures


class DictionaryTests(unittest.TestCase):
    def setUp(self):
        self.fx=fixtures.AdminRuntimeRouteTests();self.fx.setUpClass();self.fx.setUp()
        self.db=self.fx.db;self.client=self.fx.client
        self.admin=self.fx.admin_id;self.editor=self.fx.editor_id;self.article=self.fx.article_id
        existing=self.db.get(Article,self.article);existing.author_id=self.editor;existing.category.slug='dictionary-fixture'
        self.original='<p>Дьяконъ и дьяконъ. <strong>Служитель</strong>.</p><p><a href="/existing">дьяконъ</a> и недьяконъ.</p>'
        existing.content=self.original
        self.source_article=Article(title='Проверенная справочная статья',slug='fixture-definition',status='published',content='<p>Синтетическое определение.</p>',author_id=self.admin)
        self.source=ResearchSource(title='Синтетическая ведомость',source_type='archive',fingerprint=uuid4().hex)
        self.citation=ArticleCitation(article=self.source_article,source=self.source,pages='21')
        self.db.add(self.citation);self.db.commit();self.citation_id=self.citation.id;self.evidence_id=self.source_article.id
        self.url=self.fx._url('admin.article_dictionary',article_id=self.article)
        self.public=self.fx._url('public.article_detail',article_slug=existing.slug)
    def tearDown(self):self.fx.tearDown()

    def entry(self,definition='Синтетическое историческое значение',term='Дьяконъ',kind='term',**kw):
        c=self.db.get(ArticleCitation,self.citation_id,populate_existing=True)
        row,created=save_entry(self.db,self.admin,term=term,kind=kind,definition=definition,citation_id=self.citation_id,expected_citation_token=citation_token(c,c.article,c.source),**kw)
        self.db.commit();return row,created

    def locations(self,surface='дьяконъ',actor=None):
        from components.models import User
        return occurrence_choices(self.db,self.db.get(User,actor or self.editor),self.article,surface)

    def link(self,entry,surface='дьяконъ',location=None,actor=None):
        loc=location or self.locations(surface)[0]
        row,created=confirm_link(self.db,actor or self.editor,self.article,entry_id=entry.id,entry_version=entry.version,
                                  surface=surface,locator_key=loc['key'],expected_version=loc['link_version'])
        self.db.commit();return row,created

    def soup(self):
        response=self.client.get(self.public,follow_redirects=True)
        self.assertEqual(200,response.status_code)
        return BeautifulSoup(response.data,'html.parser')

    def test_sitemap_dictionary_matches_confirmed_anonymous_pages_and_revocation(self):
        from xml.etree import ElementTree
        origin=self.fx.app.config["PUBLIC_BASE_URL"]
        valid,_=self.entry(term="Действующая карточка")
        hidden,_=self.entry(term="Отозванная карточка")
        vid,hid=valid.id,hidden.id
        self.assertTrue(withdraw_entry(self.db,self.admin,hid,hidden.version));self.db.commit()
        catalog=self.fx._url("public.dictionary_catalog")
        detail=self.fx._url("public.dictionary_detail",entry_id=vid)
        revoked=self.fx._url("public.dictionary_detail",entry_id=hid)
        sitemap=self.fx._url("public.sitemap")
        def urls():
            nodes=ElementTree.fromstring(self.client.get(sitemap,base_url=origin).data)
            entries=[r.text for r in nodes.findall(".//{*}loc")]
            self.assertEqual(len(entries),len(set(entries)))
            self.assertFalse(nodes.findall(".//{*}lastmod"))
            return entries
        with self.client.session_transaction() as session:session.clear()
        before=urls()
        self.assertIn(origin+catalog,before)
        self.assertIn(origin+detail,before)
        self.assertNotIn(origin+revoked,before)
        for path in (catalog,detail):
            response=self.client.get(path,base_url=origin)
            self.assertEqual(200,response.status_code)
            doc=BeautifulSoup(response.data,"html.parser")
            self.assertEqual(origin+path,doc.select_one('link[rel=canonical]')["href"])
            self.assertIn("index, follow",doc.select_one('meta[name=robots]')["content"])
        self.assertEqual(404,self.client.get(revoked,base_url=origin).status_code)
        # Repeated request has a warm application cache; no new snapshot or
        # cached ID may keep a withdrawn scientific dictionary entry public.
        self.assertIn(origin+detail,urls())
        citation=self.db.get(ArticleCitation,self.citation_id)
        citation.note="Изменённое основание";self.db.commit()
        self.assertNotIn(origin+detail,urls())
        self.assertEqual(404,self.client.get(detail,base_url=origin).status_code)
        self.entry(term="Действующая карточка",entry_id=vid,expected_version=1)
        self.assertIn(origin+detail,urls())
        self.db.get(Article,self.evidence_id).status="draft";self.db.commit()
        self.assertNotIn(origin+detail,urls())
        self.assertEqual(404,self.client.get(detail,base_url=origin).status_code)

    def test_public_pagination_uses_clean_links_and_truthful_schema(self):
        import json
        origin=self.fx.app.config["PUBLIC_BASE_URL"]
        for n in range(25):self.entry(term=f"Синтетический термин {n:02}")
        path=self.fx._url("public.dictionary_catalog")
        def get(suffix=""):
            return self.client.get(path+suffix,base_url=origin)
        def doc(response):
            self.assertEqual(200,response.status_code)
            return BeautifulSoup(response.data,"html.parser")
        def schema(page):
            return json.loads(page.select_one('script[type="application/ld+json"]').string)
        with self.client.session_transaction() as session:session.clear()
        first=doc(get());second=doc(get("?page=2"))
        self.assertEqual(path+"?page=2",first.select_one("a[rel=next]")["href"])
        self.assertEqual(path,second.select_one("a[rel=prev]")["href"])
        self.assertEqual(origin+path+"?page=2",second.select_one("link[rel=canonical]")["href"])
        self.assertNotEqual(first.title.text,second.title.text)
        self.assertEqual(301,get("?page=1").status_code)
        self.assertTrue(get("?page=1").location.endswith(path))
        filtered=get("?q=Синтетический&page=1")
        self.assertEqual(301,filtered.status_code)
        self.assertIn("q=",filtered.location)
        self.assertNotIn("page=",filtered.location)
        filtered_doc=doc(get("?q=Синтетический"))
        self.assertIn("noindex",filtered_doc.select_one("meta[name=robots]")["content"])
        self.assertEqual(origin+path,filtered_doc.select_one("link[rel=canonical]")["href"])
        self.assertIsNone(filtered_doc.select_one('script[type="application/ld+json"]'))
        self.assertEqual(404,get("?page=3").status_code)
        for number,page in ((1,first),(2,second)):
            data=schema(page)
            self.assertEqual("CollectionPage",data["@type"])
            items=data["mainEntity"]["itemListElement"]
            actual=page.select(".source-results li a")
            self.assertEqual([origin+r["href"] for r in actual],[r["url"] for r in items])
            self.assertEqual(list(range((number-1)*24+1,(number-1)*24+1+len(items))),[r["position"] for r in items])
        entry=second.select_one(".source-results li a")
        page=doc(self.client.get(entry["href"],base_url=origin))
        data=schema(page)
        self.assertEqual("WebPage",data["@type"])
        self.assertEqual("DefinedTerm",data["mainEntity"]["@type"])
        self.assertEqual(entry.text,data["mainEntity"]["name"])
        self.assertEqual(page.select_one(".article-reference").text,data["mainEntity"]["description"])
        self.assertEqual(origin+entry["href"],data["mainEntity"]["url"])
        self.assertNotIn("note",data)

    def test_explicit_ambiguous_term_and_old_article_preserved(self):
        term,_=self.entry();other,_=self.entry('Второе синтетическое значение')
        self.assertNotEqual(term.id,other.id)
        self.assertEqual(2,len(public_page(self.db,q='Дьяконъ')[0]))
        before=self.soup();self.assertEqual([],before.select('.article-dictionary-link'))
        self.assertEqual(1,len(self.locations())) # only lower-case standalone unlinked occurrence
        self.assertEqual(1,len(self.locations('Дьяконъ')))
        self.assertEqual([],self.locations('дьякон')) # substring in word
        self.assertEqual(1,len(self.locations('Служитель')))
        self.fx._login_as(self.editor)
        page=self.client.get(self.url,query_string={'surface':'дьяконъ','q':'Дьяконъ'})
        self.assertEqual(200,page.status_code);self.assertIn('Выберите именно нужное место'.encode(),page.data)
        loc=self.locations()[0]
        selected=self.client.get(self.url,query_string={'surface':'дьяконъ','q':'Дьяконъ','locator_key':loc['key']})
        self.assertIn('Второе синтетическое значение'.encode(),selected.data)
        data=dict(action='confirm',entry_id=term.id,entry_version=term.version,surface='дьяконъ',locator_key=loc['key'],expected_version=0)
        self.assertEqual(302,self.client.post(self.url,data=data).status_code)
        self.assertEqual(302,self.client.post(self.url,data=data).status_code)
        self.assertEqual(1,self.db.query(DictionaryLink).count())
        self.assertEqual(1,self.db.query(UserActivity).filter_by(action='dictionary.link.confirm').count())
        self.db.expire_all();self.assertEqual(self.original,self.db.get(Article,self.article).content)
        after=self.soup();links=after.select('.article-dictionary-link')
        self.assertEqual(1,len(links));self.assertEqual('дьяконъ',links[0].text)
        self.assertEqual(self.fx._url('public.dictionary_detail',entry_id=term.id),links[0]['href'])
        self.assertEqual(1,len(after.select('a[href="/existing"]')))
        self.assertEqual(before.select_one('[data-article-copy-body]').get_text(),after.select_one('[data-article-copy-body]').get_text())
        self.assertNotIn(term.definition,after.select_one('[data-article-copy-body]').get_text())
        self.assertEqual(term.definition,after.find(id=links[0]['aria-describedby']).text)
        stale=self.client.post(self.url,data={**data,'entry_id':other.id,'entry_version':other.version})
        self.assertEqual(409,stale.status_code)
        self.assertEqual(term.id,self.db.query(DictionaryLink).one().entry_id)

    def test_source_revoke_entry_update_and_stale_context(self):
        term,_=self.entry();row,_=self.link(term);rid=row.id;tid=term.id
        self.assertEqual(1,len(self.soup().select('.article-dictionary-link')))
        self.db.get(Article,self.evidence_id).status='draft';self.db.commit()
        self.assertIsNone(public_entry(self.db,tid))
        self.assertEqual(404,self.client.get(self.fx._url('public.dictionary_detail',entry_id=tid)).status_code)
        self.assertEqual([],self.soup().select('.article-dictionary-link'))
        self.db.get(Article,self.evidence_id).status='published';self.db.commit()
        self.db.get(ArticleCitation,self.citation_id).pages='22';self.db.commit()
        self.assertIsNone(public_entry(self.db,tid))
        term,_=self.entry(entry_id=tid,expected_version=1)
        self.assertEqual(2,term.version);self.assertEqual([],self.soup().select('.article-dictionary-link'))
        row,_=self.link(term);self.assertEqual(rid,row.id)
        self.assertEqual(1,len(self.soup().select('.article-dictionary-link')))
        self.db.get(Article,self.article).content='<p>Изменённый контекст: дьяконъ.</p>';self.db.commit()
        self.assertEqual([],self.soup().select('.article-dictionary-link'))
        self.assertTrue(withdraw_entry(self.db,self.admin,tid,2));self.db.commit()
        self.assertIsNone(public_entry(self.db,tid))
        self.assertEqual(0,len(public_page(self.db)[0]))
        self.assertTrue(withdraw_link(self.db,self.editor,self.article,rid,row.version));self.db.commit()
        self.assertEqual(0,len(self.soup().select('.article-dictionary-link')))

    def test_quote_note_binding_revokes_all_public_paths_and_reconfirmation(self):
        c=self.db.get(ArticleCitation,self.citation_id);c.quote='Исходная цитата';c.note=None;self.db.commit()
        term,_=self.entry();row,_=self.link(term);tid=term.id
        self.assertEqual(1,len(self.soup().select('.article-dictionary-link')))
        c=self.db.get(ArticleCitation,self.citation_id)
        self.assertEqual(citation_token(c,c.article,c.source),term.citation_token)
        old_token=term.citation_token
        c.quote='Изменённая цитата';self.db.commit()
        self.assertEqual([],public_page(self.db)[0]);self.assertIsNone(public_entry(self.db,tid))
        self.assertEqual(404,self.client.get(self.fx._url('public.dictionary_detail',entry_id=tid)).status_code)
        self.assertEqual([],self.soup().select('.article-dictionary-link'))
        with self.assertRaises(ReviewConflict):
            save_entry(self.db,self.admin,entry_id=tid,expected_version=1,term=term.term,kind=term.kind,
                definition=term.definition,citation_id=self.citation_id,expected_citation_token=old_token)
        self.db.rollback()
        term,_=self.entry(entry_id=tid,expected_version=1)
        self.assertEqual(2,term.version);self.assertEqual([],self.soup().select('.article-dictionary-link'))
        self.link(term);self.assertEqual(1,len(self.soup().select('.article-dictionary-link')))
        c=self.db.get(ArticleCitation,self.citation_id);c.note='Новое примечание';self.db.commit()
        self.assertEqual([],public_page(self.db)[0]);self.assertIsNone(public_entry(self.db,tid))
        self.assertEqual([],self.soup().select('.article-dictionary-link'))
        self.fx._login_as(self.admin)
        admin=self.client.get(self.fx._url('admin.dictionary_entry',entry_id=tid))
        self.assertIn('Новое примечание'.encode(),admin.data)
        self.assertEqual(self.original,self.db.get(Article,self.article).content)
        # No confirmed snapshot on older cards: cannot auto-trust even if other fields match.
        self.db.get(DictionaryEntry,tid).citation_token=None;self.db.commit()
        self.assertIsNone(public_entry(self.db,tid))
        self.assertEqual([],self.soup().select('.article-dictionary-link'))

    def test_acl_and_public_source_choices(self):
        term,_=self.entry()
        admin_url=self.fx._url('admin.dictionary_entry')
        self.fx._login_as(self.editor)
        self.assertNotEqual(200,self.client.get(admin_url).status_code)
        self.assertNotEqual(200,self.client.post(admin_url,data={'action':'confirm','term':'Запрещено'}).status_code)
        self.assertEqual(1,self.db.query(DictionaryEntry).count())
        inaccessible=self.fx._url('admin.article_dictionary',article_id=self.evidence_id)
        self.assertEqual(404,self.client.get(inaccessible).status_code)
        self.assertEqual(404,self.client.post(inaccessible,data={}).status_code)
        self.assertEqual(0,self.db.query(DictionaryLink).count())
        self.fx._login_as(self.admin)
        self.db.get(Article,self.evidence_id).status='draft';self.db.commit()
        with self.assertRaises(ReviewConflict):self.entry('Не публикуется')
        self.db.rollback()
        response=self.client.get(admin_url,query_string={'citation_id':self.citation_id})
        self.assertNotIn('Выбрана:'.encode(),response.data)
        self.assertEqual('private, no-store',response.headers['Cache-Control'])

    def test_repeated_blocks_and_inline_split_not_linked_automatically(self):
        # Ambiguous repeated blocks fail closed; explicit one-node exact context only.
        soup=soup_for_article('<p>слово</p><p>слово</p><p>слово</p><p>слово</p>')
        self.assertLess(len(_locate(soup,'слово')),4)
        self.assertEqual({},_locate(soup_for_article('<p>дья<strong>кон</strong></p>'),'дьякон'))
        self.assertEqual({},_locate(soup_for_article('<p>недьякон, дьяконъ</p>'),'дьякон'))
        self.assertEqual({},_locate(soup_for_article('<p><a href="/existing">дьякон</a></p>'),'дьякон'))

    def test_stale_evidence_form_and_overlapping_selection(self):
        c=self.db.get(ArticleCitation,self.citation_id)
        token=citation_token(c,c.article,c.source)
        c.pages='23';self.db.commit()
        with self.assertRaises(ReviewConflict):
            save_entry(self.db,self.admin,term='Термин',kind='term',definition='Синтетика',
                       citation_id=self.citation_id,expected_citation_token=token)
        self.db.rollback()
        term,_=self.entry()
        self.db.get(Article,self.article).content='<p>Исторический дьяконъ и священник.</p>';self.db.commit()
        self.link(term)
        with self.assertRaises(ReviewConflict):self.link(term,surface='Исторический дьяконъ')
        self.db.rollback()
        self.assertEqual(1,self.db.query(DictionaryLink).count())

    def test_all_categories_and_plain_definition_escape(self):
        for kind in ('term','position','institution','unit','document'):
            self.entry(term='Синтетика '+kind,kind=kind,definition='<script>alert(1)</script>')
        rows,_=public_page(self.db,kind='document');self.assertEqual(1,len(rows))
        response=self.client.get(self.fx._url('public.dictionary_detail',entry_id=rows[0][0].id))
        self.assertEqual(200,response.status_code);self.assertIn(b'&lt;script&gt;',response.data)
        self.assertNotIn(b'<script>alert(1)</script>',response.data)
