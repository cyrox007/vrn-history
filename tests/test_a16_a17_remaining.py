"""A16/A17 HTTP/ORM tests: no external provider, no automatic publication."""
import unittest
from datetime import datetime,timedelta
from uuid import uuid4
from unittest.mock import patch
from components.models import (Article, ArticleComment, ArticleProfile, HistoricalEntity, User,
    ResearchWorkspaceItem, ThematicEmailPreference as Preference,ThematicEmailDelivery as Delivery,Tag)
from services.thematic_notifications import configure,prepare_batch,dispatch_one
from services.telegram_thematic import issue_link_code,confirm_link_from_verified_adapter,configure_telegram
from services.article_discussion import comment_binding
from tasks.thematic_notifications import prepare_thematic_telegram
from utils.recommendations import get_article_recommendations
import test_admin_runtime_routes as fixtures

class RemainingWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.fx=fixtures.AdminRuntimeRouteTests();self.fx.setUpClass();self.fx.setUp()
        self.db=self.fx.db;self.app=self.fx.app;self.client=self.fx.client
        self.reader=User.create_user(self.db,"researcher-a17","r-a17@example.test","test-password",role="researcher")
        self.reader_id=self.reader.id
        self.db.commit()
        self.app.config.update(ARTICLE_COMMENTS_ENABLED=True,THEMATIC_TELEGRAM_ENABLED=True)
        self.article=self.fx.article
        self.fx.category.slug="a17-category"
        self.db.commit()
        self.aid=self.article.id
        self.workspace=self.fx._url("researcher.workspace")
        self.comments=self.fx._url("admin.article_comments",article_id=self.aid)
        self.public=self.fx._url("public.article_detail_with_category",category_slug=self.fx.category.slug,article_slug=self.article.slug)
    def tearDown(self):
        self.app.config.update(ARTICLE_COMMENTS_ENABLED=False,THEMATIC_TELEGRAM_ENABLED=False)
        self.fx.tearDown()
    def login(self,uid):
        version=self.db.get(User,uid).session_version
        with self.client.session_transaction() as sess:
            sess.clear();sess["user_id"]=uid;sess["session_version"]=version
    def submit(self,**kwargs):
        self.login(self.reader_id)
        with self.app.app_context():binding=comment_binding(self.db,self.aid)
        return self.client.post(self.workspace,json=dict({"action":"submit_comment","article_id":self.aid,"body":"Проверенный читателем текст <b>HTML</b>","display_name":"Читатель","binding":binding},**kwargs))
    def create_article(self,title="Петров",status="published"):
        a=Article(title=title,slug=uuid4().hex,status=status,content="<p>Учебный текст</p>",updated_at=datetime.utcnow(),author_id=self.fx.admin_id)
        e=HistoricalEntity(kind="person",slug=uuid4().hex,canonical_name="Не публичное имя",primary_article=a)
        a.profile=ArticleProfile(entity=e,kind="person")
        self.db.add(a);self.db.commit();return a
    def subscribe(self,owner=None,q="Петров"):
        self.db.add(ResearchWorkspaceItem(owner_id=owner or self.reader_id,kind="subscription",title="Тема",text="",filters={"q":q,"kind":"person"},created_at=datetime.utcnow()-timedelta(days=1)))
        self.db.commit()
    def test_feature_off_and_no_unauthenticated_submit(self):
        self.app.config["ARTICLE_COMMENTS_ENABLED"]=False
        self.assertEqual(self.submit().status_code,403)
        self.assertEqual(0,self.db.query(ArticleComment).count())
        self.app.config["ARTICLE_COMMENTS_ENABLED"]=True
        with self.client.session_transaction() as s:s.clear()
        self.assertEqual(302,self.client.post(self.workspace,json={"action":"submit_comment"}).status_code)
        self.app.config["THEMATIC_TELEGRAM_ENABLED"]=False
        self.login(self.reader_id)
        self.assertEqual(403,self.client.post(self.workspace,json={"action":"issue_telegram_code"}).status_code)
        self.assertEqual(0,self.db.query(Preference).count())
        with patch.dict("os.environ",{"THEMATIC_TELEGRAM_ENABLED":"false","THEMATIC_TELEGRAM_PREPARE_ENABLED":"true"}):
            self.assertEqual({"state":"disabled","created":0},prepare_thematic_telegram.apply().get())
    def test_comment_review_public_visibility_revoke_and_binding(self):
        self.assertEqual(200,self.submit().status_code)
        self.assertEqual(200,self.submit().status_code)
        row=self.db.query(ArticleComment).one();rid=row.id;binding=row.binding
        self.assertNotIn("Проверенный читателем текст",self.client.get(self.public).get_data(as_text=True))
        self.assertIn("Проверенный читателем текст",self.client.get(self.workspace).get_data(as_text=True))
        fields=dict(id=rid,version=1,decision="approve",binding=binding)
        self.assertEqual(403,self.client.post(self.comments,data=fields).status_code)
        self.login(self.fx.editor_id)
        self.assertEqual(404,self.client.post(self.comments,data=fields).status_code)
        self.login(self.fx.admin_id)
        self.assertIn("Проверенный читателем текст",self.client.get(self.comments).get_data(as_text=True))
        self.assertEqual(303,self.client.post(self.comments,data=fields).status_code)
        self.assertEqual(303,self.client.post(self.comments,data=fields).status_code)
        response=self.client.get(self.public);body=response.get_data(as_text=True)
        self.assertEqual(200,response.status_code,response.location)
        self.assertEqual("no-store",response.headers["Cache-Control"])
        self.assertIn("Проверенный читателем текст &lt;b&gt;HTML&lt;/b&gt;",body)
        self.assertNotIn("r-a17@example.test",body)
        self.assertNotIn("Проверенный читателем текст <b>HTML</b>",body)
        self.db.get(User,self.reader_id).is_blocked=True;self.db.commit()
        self.assertNotIn("Проверенный читателем текст",self.client.get(self.public).get_data(as_text=True))
        self.db.get(User,self.reader_id).is_blocked=False;self.db.commit()
        self.db.get(Article,self.aid).content="<p>Изменённая версия</p>";self.db.commit()
        self.assertNotIn("Проверенный читателем текст",self.client.get(self.public).get_data(as_text=True))
        self.assertEqual(409,self.submit(binding=binding,body="Старая форма").status_code)
        self.assertEqual(200,self.submit(body="Следующий текст").status_code)
        r2=self.db.query(ArticleComment).filter_by(body="Следующий текст").one()
        r2id=r2.id
        fields2=dict(id=r2id,version=1,decision="approve",binding=r2.binding)
        self.login(self.fx.admin_id);self.db.get(Article,self.aid).status="draft";self.db.commit()
        self.assertEqual(303,self.client.post(self.comments,data=fields2).status_code)
        self.assertEqual("pending",self.db.get(ArticleComment,r2id,populate_existing=True).status)
        self.assertEqual(404,self.client.get(self.public).status_code)
        self.db.get(Article,self.aid).status="published";self.db.commit()
        self.login(self.reader_id)
        self.assertEqual(200,self.client.post(self.workspace,json={"action":"withdraw_comment","id":rid,"version":2}).status_code)
        self.assertEqual("withdrawn",self.db.get(ArticleComment,rid,populate_existing=True).status)
    def test_editor_own_article_moderation_and_admin_explicit(self):
        self.db.get(Article,self.aid).author_id=self.fx.editor_id;self.db.commit()
        self.assertEqual(200,self.submit(body="Читательский комментарий").status_code)
        row=self.db.query(ArticleComment).one();rid=row.id;binding=row.binding
        self.login(self.fx.editor_id)
        queue=self.fx._url("admin.article_comments")
        self.assertIn("Читательский комментарий",self.client.get(queue).get_data(as_text=True))
        self.assertEqual(303,self.client.post(self.comments,data=dict(id=rid,version=1,decision="approve",binding=binding)).status_code)
        self.assertIn("Читательский комментарий",self.client.get(self.public).get_data(as_text=True))
        self.assertEqual(303,self.client.post(self.comments,data=dict(id=rid,version=2,decision="revoke",binding=binding)).status_code)
        self.assertNotIn("Читательский комментарий",self.client.get(self.public).get_data(as_text=True))
        self.login(self.fx.editor_id)
        with self.app.app_context():new_binding=comment_binding(self.db,self.aid)
        self.assertEqual(200,self.client.post(self.workspace,json=dict(action="submit_comment",article_id=self.aid,binding=new_binding,body="Собственный комментарий",display_name="Редактор")).status_code)
        own=self.db.query(ArticleComment).filter_by(owner_id=self.fx.editor_id).one();fields=dict(id=own.id,version=1,decision="approve",binding=own.binding)
        self.assertEqual(403,self.client.post(self.comments,data=fields).status_code)
        self.login(self.fx.admin_id)
        self.assertEqual(303,self.client.post(self.comments,data=fields).status_code)
        self.assertIn("Собственный комментарий",self.client.get(self.public).get_data(as_text=True))

    def test_comment_throttle_private_and_no_links(self):
        self.assertEqual(400,self.submit(body="https://spam.example.test").status_code)
        self.assertEqual(400,self.submit(display_name="bad@example.test").status_code)
        for i in range(5):self.assertEqual(200,self.submit(body=f"Комментарий номер {i}").status_code)
        self.assertEqual(400,self.submit(body="Следующий комментарий").status_code)
        self.login(self.fx.editor_id)
        self.assertNotIn("Комментарий номер 0",self.client.get(self.workspace).get_data(as_text=True))
        self.assertEqual(404,self.client.post(self.workspace,json={"action":"withdraw_comment","id":self.db.query(ArticleComment).first().id,"version":1}).status_code)
    def test_telegram_binding_independent_delivery_and_no_replay(self):
        self.subscribe()
        self.login(self.reader_id)
        self.assertEqual(400,self.client.post(self.workspace,json={"action":"enable_thematic_telegram","chat_id":"999"}).status_code)
        result=self.client.post(self.workspace,json={"action":"issue_telegram_code","owner_id":self.fx.admin_id})
        self.assertEqual(200,result.status_code)
        code=result.json["one_time_code"]
        pref=self.db.get(Preference,self.reader_id,populate_existing=True)
        self.assertNotEqual(pref.telegram_challenge,code);self.assertIsNone(self.db.get(Preference,self.fx.admin_id))
        self.assertIn("no-store",result.headers["Cache-Control"])
        self.assertNotIn(code,self.client.get(self.workspace).get_data(as_text=True))
        with self.assertRaises(ValueError):confirm_link_from_verified_adapter(self.db,code,"123")
        self.assertEqual(self.reader_id,confirm_link_from_verified_adapter(self.db,code,"a"*64));self.db.commit()
        self.assertFalse(self.db.get(Preference,self.reader_id).telegram_enabled)
        with self.assertRaises(ValueError):confirm_link_from_verified_adapter(self.db,code,"b"*64)
        configure(self.db,self.reader_id,True);configure_telegram(self.db,self.reader_id,True);self.db.commit()
        a=self.create_article();aid=a.id
        self.assertEqual(1,prepare_batch(self.db));self.db.commit()
        self.assertEqual(1,prepare_batch(self.db,"telegram"));self.db.commit()
        self.assertEqual(0,prepare_batch(self.db,"telegram"));self.db.commit()
        self.assertEqual({"email","telegram"},{r.channel for r in self.db.query(Delivery).filter_by(article_id=aid)})
        seen=[]
        self.assertEqual("sent",dispatch_one(self.db,lambda **message:(seen.append(message) or True),"telegram"))
        self.assertEqual("a"*64,seen[0]["recipient"])
        self.assertEqual("sent",dispatch_one(self.db,lambda **message:(seen.append(message) or True)))
        self.assertEqual("r-a17@example.test",seen[1]["recipient"])
        second=self.create_article();sid=second.id
        self.assertEqual(1,prepare_batch(self.db,"telegram"));self.db.commit()
        self.assertEqual(1,prepare_batch(self.db));self.db.commit()
        configure_telegram(self.db,self.reader_id,False,unlink=True);self.db.commit()
        self.assertEqual("suppressed",self.db.query(Delivery).filter_by(channel="telegram",article_id=sid).one().status)
        self.assertEqual("pending",self.db.query(Delivery).filter_by(channel="email",article_id=sid).one().status)
        self.assertIsNone(dispatch_one(self.db,lambda **_:self.fail("opt-out"),"telegram"))
    def test_telegram_expired_and_duplicate_recipient(self):
        code=issue_link_code(self.db,self.reader_id)
        self.db.get(Preference,self.reader_id).telegram_challenge_expires=datetime.utcnow()-timedelta(seconds=1)
        self.db.commit()
        with self.assertRaises(ValueError):confirm_link_from_verified_adapter(self.db,code,"a"*64)
        code=issue_link_code(self.db,self.reader_id);confirm_link_from_verified_adapter(self.db,code,"a"*64)
        second=issue_link_code(self.db,self.fx.editor_id)
        with self.assertRaises(ValueError):confirm_link_from_verified_adapter(self.db,second,"a"*64)
        self.db.commit()
    def test_private_recommendations_live_and_explicit(self):
        self.subscribe()
        a=self.create_article("Петров опубликованный");self.create_article("Петров черновик",status="draft")
        self.create_article("Иванов не по теме")
        self.login(self.reader_id)
        body=self.client.get(self.workspace).get_data(as_text=True)
        self.assertIn("По вашим темам",body);self.assertIn(a.title,body);self.assertNotIn("Петров черновик",body)
        self.login(self.fx.editor_id)
        self.assertNotIn("Петров опубликованный",self.client.get(self.workspace).get_data(as_text=True))
        self.login(self.reader_id)
        self.db.get(Article,a.id).status="draft";self.db.commit()
        self.assertNotIn("Петров опубликованный",self.client.get(self.workspace).get_data(as_text=True))

if __name__=="__main__":unittest.main()
