"""Admin ACL, CSRF, optimistic revision, audit and controlled SMTP tests."""
import unittest
from contextlib import ExitStack
from unittest.mock import patch

from bs4 import BeautifulSoup
from flask import url_for
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import create_app
from components.models import SystemMailSettings, User, UserActivity
from components.models.user import default_user_data
from database import Base
from services.thematic_smtp import SMTPOutcome
from test_system_mail_transport import system_env


class SystemMailSettingsTests(unittest.TestCase):
    def setUp(self):
        self.app=create_app(); self.app.config.update(TESTING=True, CONTENT_CACHE_ENABLED=False, CANONICAL_HOST_REDIRECT_ENABLED=False)
        self.engine=create_engine('sqlite://',connect_args={'check_same_thread':False},poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db=sessionmaker(bind=self.engine,expire_on_commit=False)(); self.ids={}
        for role in ('admin','editor','researcher'):
            user=User(username=role,email=f'{role}@example.test',hash_password='unused',role=role,user_data=default_user_data())
            user.set_password('synthetic-password');self.db.add(user);self.db.flush();self.ids[role]=user.id
        self.db.commit()
        self.stack=ExitStack();self.stack.enter_context(patch('components.decorators.db.db_session',self.db));self.stack.enter_context(patch('components.decorators.auth.db_session',self.db))
        self.client=self.app.test_client()
        with self.app.test_request_context('/'):
            self.path=url_for('admin.system_mail')

    def tearDown(self):
        self.stack.close();self.db.close();self.engine.dispose()

    def login(self,role):
        with self.client.session_transaction() as session:session['user_id']=self.ids[role];session['session_version']=0

    def form(self):
        response=self.client.get(self.path);self.assertEqual(response.status_code,200)
        self.assertEqual(response.headers['Cache-Control'],'private, no-store');self.assertIn('noindex',response.headers['X-Robots-Tag'])
        return BeautifulSoup(response.data,'html.parser')

    def submit(self,doc,**changes):
        data=dict(csrf_token=doc.select_one('input[name=csrf_token]')['value'],action='save',revision=doc.select_one('input[name=revision]')['value'],
                  host='smtp.example.test',port='465',security='ssl',sender='sender@example.test',enabled='1')
        data.update(changes);return self.client.post(self.path,data=data)

    def row(self):return self.db.get(SystemMailSettings,1,populate_existing=True)
    def events(self):return self.db.scalars(select(UserActivity).where(UserActivity.action.like('settings.system_mail.%')).order_by(UserActivity.id)).all()

    def test_save_no_secret_noop_and_stale(self):
        self.login('admin')
        with patch.dict('os.environ',system_env()),patch('services.system_mail.socket.getaddrinfo',side_effect=AssertionError('save connected')):
            doc=self.form();self.assertEqual(doc.h1.get_text(strip=True),'Системная почта')
            self.assertIsNone(doc.select_one('input[type=password]'));self.assertNotIn('synthetic-mail-password',str(doc));self.assertNotIn('synthetic-mail-user',str(doc))
            self.assertFalse(self.row().enabled);self.assertEqual(self.row().revision,0)
            self.assertEqual(self.submit(doc).status_code,302)
            self.assertEqual((self.row().enabled,self.row().revision,self.row().host),(True,1,'smtp.example.test'))
            self.assertEqual(self.submit(doc).status_code,409)
            current=self.form();self.assertEqual(self.submit(current).status_code,302)
            self.assertEqual(self.row().revision,1)
            self.assertEqual(len(self.events()),1)
            self.assertEqual(self.events()[0].action,'settings.system_mail.update')
            self.assertNotIn('smtp.example.test',repr(self.events()[0].changes))
            self.assertNotIn('synthetic-mail-password',repr(self.events()[0].changes))
            self.assertEqual(self.submit(current,enabled='').status_code,302)
            self.assertEqual((self.row().enabled,self.row().revision),(False,2))

    def test_first_explicit_disabled_save_prevents_legacy_ambiguity(self):
        self.login('admin')
        with patch.dict('os.environ',{'SYSTEM_SMTP_ADMIN_ENABLED':'false'}),patch('services.system_mail.socket.getaddrinfo',side_effect=AssertionError('disabled connected')):
            doc=self.form()
            self.assertEqual(self.submit(doc,enabled='',host='',sender='').status_code,302)
            self.assertEqual((self.row().enabled,self.row().revision),(False,1))
            self.assertEqual(len(self.events()),1)
            self.assertTrue(self.events()[0].changes['entered_managed_mode'])
            self.assertEqual(self.submit(self.form(),enabled='',host='',sender='').status_code,302)
            self.assertEqual(len(self.events()),1)

    def test_invalid_csrf_and_acl(self):
        self.login('admin')
        with patch.dict('os.environ',system_env()),patch('services.system_mail.socket.getaddrinfo',side_effect=AssertionError('invalid connected')):
            doc=self.form()
            for change in ({'host':'127.0.0.1'},{'host':'smtp.attacker.test'},{'port':'25'},{'security':'plain'},
                           {'sender':'invalid'},{'csrf_token':''},{'password':'must-not-be-accepted'}):
                self.assertEqual(self.submit(doc,**change).status_code,400,change)
            self.assertEqual(self.row().revision,0);self.assertEqual(len(self.events()),0)
        self.app.config['WTF_CSRF_ENABLED']=False
        for role,code in (('editor',302),('researcher',403)):
            self.login(role)
            self.assertEqual(self.client.get(self.path).status_code,code)
            self.assertEqual(self.client.post(self.path,data={'action':'test','revision':'0','confirm_test':'1'}).status_code,code)
        self.assertEqual(self.row().revision,0);self.assertEqual(len(self.events()),0)

    def test_explicit_fixed_recipient_and_cooldown(self):
        self.login('admin')
        with patch.dict('os.environ',system_env()),patch('views.dashboard.settings.system_mail.send_test_mail',return_value=SMTPOutcome.ACCEPTED) as send:
            old=self.form();self.assertEqual(self.submit(old).status_code,302)
            doc=self.form();data={'csrf_token':doc.select_one('input[name=csrf_token]')['value'],'action':'test','revision':'1'}
            self.assertEqual(self.client.post(self.path,data=data).status_code,400);send.assert_not_called()
            with patch.dict('os.environ',{'SYSTEM_SMTP_TEST_RECIPIENT':'other@example.test'}):
                self.assertEqual(self.client.post(self.path,data={**data,'confirm_test':'1'}).status_code,400);send.assert_not_called()
            self.assertEqual(self.client.post(self.path,data={**data,'confirm_test':'1','recipient':'other@example.test'}).status_code,400)
            self.assertEqual(self.client.post(self.path,data={**data,'confirm_test':'1'}).status_code,302)
            send.assert_called_once();self.assertEqual(send.call_args.args[1],'admin@example.test')
            self.assertEqual(self.client.post(self.path,data={**data,'confirm_test':'1'}).status_code,429)
            self.assertEqual(send.call_count,1)
            self.assertEqual([x.action for x in self.events()],['settings.system_mail.update','settings.system_mail.test','settings.system_mail.test_result'])
            self.assertEqual(self.events()[-1].changes,{'revision':1,'outcome':'accepted'})
            self.assertNotIn('synthetic-mail-password',repr([x.changes for x in self.events()]))
            self.assertEqual(self.row().revision,1)
