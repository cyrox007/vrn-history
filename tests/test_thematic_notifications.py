"""Thematic opt-in, existing filters, dedupe, revocation and fake-only delivery."""
import unittest
from datetime import datetime,timedelta
from uuid import uuid4
from unittest.mock import Mock, patch
import smtplib
from components.models import (Article,ArticleProfile,HistoricalEntity,User,ResearchWorkspaceItem,
    ThematicEmailPreference as Preference,ThematicEmailDelivery as Delivery)
from services.thematic_notifications import configure,prepare_batch,dispatch_one
from tasks.thematic_notifications import prepare_thematic_email, thematic_smtp_pilot, thematic_smtp_pilot_scheduled
from test_thematic_smtp import pilot_env
from test_system_mail_transport import system_env
from components.models import SystemMailSettings
import test_admin_runtime_routes as fixtures


class ThematicNotificationTests(unittest.TestCase):
    def setUp(self):
        self.fx=fixtures.AdminRuntimeRouteTests();self.fx.setUpClass();self.fx.setUp();self.db=self.fx.db;self.owner=self.fx.editor_id
    def tearDown(self):self.fx.tearDown()
    def subscribe(self,query='Петров',kind='person',owner=None):
        row=ResearchWorkspaceItem(owner_id=owner or self.owner,kind='subscription',title='Тема',text='',filters={'q':query,'kind':kind},created_at=datetime.utcnow()-timedelta(days=1));self.db.add(row);self.db.commit();return row.id
    def article(self,title='Иван Петров',status='published',kind='person'):
        a=Article(title=title,slug=uuid4().hex,status=status,content='<p>Тестовый текст</p>',author_id=self.fx.admin_id,updated_at=datetime.utcnow())
        e=HistoricalEntity(kind=kind,slug=uuid4().hex,canonical_name='Каноническое имя',primary_article=a)
        a.profile=ArticleProfile(article=a,entity=e,kind='person' if kind=='person' else 'temple');self.db.add(a);self.db.commit();return a.id
    def test_default_off_consent_scope_and_deduplication(self):
        self.subscribe();self.subscribe('Иван');self.subscribe(owner=self.fx.admin_id)
        old=self.article();self.assertEqual(0,prepare_batch(self.db));self.db.commit()
        configure(self.db,self.owner,True);self.db.commit();first=self.article();self.article(status='draft');self.article('Другой человек');self.article('Петров храм',kind='church')
        self.assertEqual(1,prepare_batch(self.db));self.db.commit();self.assertEqual(0,prepare_batch(self.db));self.db.commit()
        row=self.db.query(Delivery).one();self.assertEqual((self.owner,first,'pending'),(row.owner_id,row.article_id,row.status));self.assertNotEqual(old,first)
        delivered=[]
        self.assertEqual('sent',dispatch_one(self.db,lambda **message:(delivered.append(message) or True)));self.assertIsNone(dispatch_one(self.db,lambda **message:self.fail('duplicate')))
        self.assertEqual(1,len(delivered));self.assertEqual('editor@example.test',delivered[0]['recipient']);self.assertEqual('sent',self.db.query(Delivery).one().status)
    def test_historical_orthography_is_shared_by_subscription_and_title(self):
        # Both spellings express the same search term, without changing the
        # title delivered or applying the query length cap to article titles.
        self.subscribe('место');self.subscribe('мѣсто')
        configure(self.db,self.owner,True);self.db.commit()
        historical_title='Мѣсто '+('описаніе историческаго источника '*5).strip()
        self.assertGreater(len(historical_title),120)
        first=self.article(historical_title)
        second=self.article('Место служения')
        self.article('Иная запись')
        self.article('Мѣсто закрытое',status='draft')
        self.article('Мѣсто храма',kind='church')
        self.assertEqual(2,prepare_batch(self.db));self.db.commit()
        self.assertEqual({first,second},{r.article_id for r in self.db.query(Delivery).all()})
        # Recheck at dispatch also accepts a historical spelling introduced
        # after queue preparation; dedupe and publication threshold remain.
        self.db.get(Article,second).title='Мѣсто служенія';self.db.commit()
        delivered=[]
        self.assertEqual('sent',dispatch_one(self.db,lambda **message:(delivered.append(message) or True)))
        self.assertEqual('sent',dispatch_one(self.db,lambda **message:(delivered.append(message) or True)))
        self.assertIsNone(dispatch_one(self.db,lambda **message:self.fail('duplicate')))
        self.assertEqual({historical_title,'Мѣсто служенія'},{message['title'] for message in delivered})
    def test_unsubscribe_withdrawal_and_ambiguous_no_retry(self):
        sid=self.subscribe();configure(self.db,self.owner,True);self.db.commit();first=self.article();self.assertEqual(1,prepare_batch(self.db));self.db.commit()
        configure(self.db,self.owner,False);self.db.commit();self.assertIsNone(dispatch_one(self.db,lambda **_:self.fail('opt-out')));self.assertEqual('suppressed',self.db.query(Delivery).one().status)
        configure(self.db,self.owner,True);self.db.commit();second=self.article();self.assertEqual(1,prepare_batch(self.db));self.db.commit()
        self.db.get(Article,second).status='draft';self.db.commit();self.assertEqual('suppressed',dispatch_one(self.db,lambda **_:self.fail('withdrawn')))
        third=self.article();self.assertEqual(1,prepare_batch(self.db));self.db.commit();self.assertEqual('uncertain',dispatch_one(self.db,lambda **_:None));self.assertIsNone(dispatch_one(self.db,lambda **_:self.fail('retry ambiguous')))
        fourth=self.article();self.assertEqual(1,prepare_batch(self.db));self.db.commit();self.db.delete(self.db.get(ResearchWorkspaceItem,sid));self.db.commit();self.assertEqual('suppressed',dispatch_one(self.db,lambda **_:self.fail('subscription removed')))
    def test_invalid_legacy_filters_never_prepare_or_dispatch(self):
        sid=self.subscribe('Петров')
        configure(self.db,self.owner,True);self.db.commit()
        invalid='Петров '+'я'*114
        first=self.article(invalid);self.assertEqual(1,prepare_batch(self.db));self.db.commit()
        self.db.get(ResearchWorkspaceItem,sid).filters={'q':invalid,'kind':'person'}
        self.db.commit()
        second=self.article(invalid)
        self.assertEqual(0,prepare_batch(self.db));self.db.commit()
        self.assertEqual('suppressed',dispatch_one(self.db,lambda **message:self.fail('Invalid legacy subscription delivered')))
        self.assertEqual(invalid,self.db.get(ResearchWorkspaceItem,sid).filters['q'])
        self.assertEqual(first,self.db.query(Delivery).one().article_id)
        self.assertNotEqual(first,second)
    def test_email_change_revokes_consent_and_celery_disabled(self):
        self.subscribe();configure(self.db,self.owner,True);self.db.commit();self.article();self.assertEqual(1,prepare_batch(self.db));self.db.commit()
        self.db.get(User,self.owner).email='new@example.test';self.db.commit()
        self.assertEqual('suppressed',dispatch_one(self.db,lambda **_:self.fail('email changed')))
        self.assertEqual(0,prepare_batch(self.db));self.db.commit();self.assertFalse(self.db.get(Preference,self.owner).enabled)
        with patch.dict('os.environ',{'THEMATIC_EMAIL_PREPARE_ENABLED':'false'}):
            self.assertEqual({'state':'disabled','created':0},prepare_thematic_email.apply().get())
        # No real adapter, only the explicit preparation task.
        with patch.dict('os.environ',{'THEMATIC_EMAIL_PREPARE_ENABLED':'true'}),patch('database.SessionFactory',return_value=self.db):
            self.assertEqual({'state':'prepared_only','created':0},prepare_thematic_email.apply().get())
    def test_workspace_settings_are_owner_scoped(self):
        url=self.fx._url('researcher.workspace');self.fx._login_as(self.owner)
        self.assertEqual(200,self.fx.client.post(url,json={'action':'enable_thematic_email','owner_id':self.fx.admin_id}).status_code)
        self.assertTrue(self.db.get(Preference,self.owner).enabled);self.assertIsNone(self.db.get(Preference,self.fx.admin_id))
        self.assertEqual(200,self.fx.client.post(url,json={'action':'disable_thematic_email'}).status_code);self.assertFalse(self.db.get(Preference,self.owner,populate_existing=True).enabled)

    def test_controlled_smtp_task_only_selected_account_and_no_duplicate(self):
        self.subscribe();self.subscribe(owner=self.fx.admin_id)
        configure(self.db,self.owner,True);configure(self.db,self.fx.admin_id,True);self.db.commit()
        article=self.article()
        self.assertEqual(2,prepare_batch(self.db));self.db.commit()
        client=Mock();client.send_message.return_value={}
        env=pilot_env(self.owner)
        with patch.dict('os.environ',{'THEMATIC_EMAIL_PILOT_ENABLED':'false'}),patch('services.thematic_smtp.smtplib.SMTP_SSL',side_effect=AssertionError('disabled')):
            self.assertEqual({'state':'disabled','created':0},thematic_smtp_pilot.run())
        with patch.dict('os.environ',{**env,'THEMATIC_SMTP_PASSWORD':''}),patch('services.thematic_smtp.smtplib.SMTP_SSL',side_effect=AssertionError('invalid')):
            self.assertEqual({'state':'invalid_configuration','created':0},thematic_smtp_pilot.run())
        with patch.dict('os.environ',{**env,'THEMATIC_EMAIL_PILOT_RECIPIENT':'other@example.test'}),patch('database.SessionFactory',return_value=self.db),patch('services.thematic_smtp.smtplib.SMTP_SSL',side_effect=AssertionError('wrong recipient')):
            self.assertEqual({'state':'recipient_not_allowed','created':0},thematic_smtp_pilot.run())
        with patch.dict('os.environ',env),patch('database.SessionFactory',return_value=self.db),patch('services.thematic_smtp.smtplib.SMTP_SSL',return_value=client) as factory:
            self.assertEqual({'state':'sent','created':0,'smtp_outcome':'accepted'},thematic_smtp_pilot.run())
            self.assertEqual({'state':'idle','created':0},thematic_smtp_pilot.run())
            self.assertEqual(1,factory.call_count)
        self.assertEqual(['editor@example.test'],client.send_message.call_args.kwargs['to_addrs'])
        self.assertEqual({(self.owner,article,'sent'),(self.fx.admin_id,article,'pending')},
                         {(r.owner_id,r.article_id,r.status) for r in self.db.query(Delivery).all()})

    def test_smtp_pilot_prepares_only_confirmed_account_and_does_not_retry_rejections(self):
        self.subscribe();self.subscribe(owner=self.fx.admin_id)
        configure(self.db,self.owner,True);configure(self.db,self.fx.admin_id,True);self.db.commit()
        env=pilot_env(self.owner)
        for error,expected in ((smtplib.SMTPDataError(451,b'temporary'),'rejected_transient'),
                               (smtplib.SMTPDataError(550,b'permanent'),'rejected_permanent'),
                               (TimeoutError('after DATA'),'unknown')):
            article=self.article()
            client=Mock();client.send_message.side_effect=error
            with patch.dict('os.environ',env),patch('database.SessionFactory',return_value=self.db),patch('services.thematic_smtp.smtplib.SMTP_SSL',return_value=client) as factory:
                self.assertEqual({'state':'uncertain','created':1,'smtp_outcome':expected},thematic_smtp_pilot.run())
                self.assertEqual({'state':'idle','created':0},thematic_smtp_pilot.run())
                self.assertEqual(1,factory.call_count)
            row=self.db.query(Delivery).filter_by(article_id=article).one()
            self.assertEqual((self.owner,'uncertain'),(row.owner_id,row.status))
        self.assertEqual(0,self.db.query(Delivery).filter_by(owner_id=self.fx.admin_id).count())

    def test_smtp_pilot_respects_unsubscribe_and_withdrawal(self):
        self.subscribe();configure(self.db,self.owner,True);self.db.commit()
        first=self.article();self.assertEqual(1,prepare_batch(self.db));self.db.commit()
        configure(self.db,self.owner,False);self.db.commit()
        with patch.dict('os.environ',pilot_env(self.owner)),patch('database.SessionFactory',return_value=self.db),patch('services.thematic_smtp.smtplib.SMTP_SSL',side_effect=AssertionError('opt-out')):
            self.assertEqual({'state':'idle','created':0},thematic_smtp_pilot.run())
        self.assertEqual('suppressed',self.db.query(Delivery).filter_by(article_id=first).one().status)
        configure(self.db,self.owner,True);self.db.commit()
        second=self.article();self.assertEqual(1,prepare_batch(self.db));self.db.commit()
        self.db.get(Article,second).status='draft';self.db.commit()
        with patch.dict('os.environ',pilot_env(self.owner)),patch('database.SessionFactory',return_value=self.db),patch('services.thematic_smtp.smtplib.SMTP_SSL',side_effect=AssertionError('withdrawn')):
            self.assertEqual({'state':'suppressed','created':0},thematic_smtp_pilot.run())
        self.assertEqual('suppressed',self.db.query(Delivery).filter_by(article_id=second).one().status)

    def test_queued_scheduled_pilot_rechecks_automatic_flag_in_worker(self):
        env=pilot_env(self.owner)
        self.assertNotEqual(thematic_smtp_pilot.name,thematic_smtp_pilot_scheduled.name)
        # A previously queued automatic invocation arrives after automatic
        # scheduling is turned off, while the independent manual pilot remains on.
        for flags in ({'THEMATIC_EMAIL_PILOT_SCHEDULE_ENABLED':'false'},
                      {'THEMATIC_EMAIL_PILOT_SCHEDULE_ENABLED':'true','THEMATIC_EMAIL_PILOT_ENABLED':'false'}):
            with patch.dict('os.environ',{**env,**flags}),patch('database.SessionFactory',side_effect=AssertionError('disabled task touched DB')),patch('services.thematic_smtp.smtplib.SMTP_SSL',side_effect=AssertionError('disabled task sent')):
                self.assertEqual({'state':'disabled','created':0},thematic_smtp_pilot_scheduled.run())
        self.subscribe();configure(self.db,self.owner,True);self.db.commit();self.article()
        client=Mock();client.send_message.return_value={}
        with patch.dict('os.environ',{**env,'THEMATIC_EMAIL_PILOT_SCHEDULE_ENABLED':'true'}),patch('database.SessionFactory',return_value=self.db),patch('services.thematic_smtp.smtplib.SMTP_SSL',return_value=client) as factory:
            self.assertEqual({'state':'sent','created':1,'smtp_outcome':'accepted'},thematic_smtp_pilot_scheduled.run())
            self.assertEqual(1,factory.call_count)
        with patch.dict('os.environ',{**env,'THEMATIC_EMAIL_PILOT_SCHEDULE_ENABLED':'false'}),patch('database.SessionFactory',return_value=self.db),patch('services.thematic_smtp.smtplib.SMTP_SSL',side_effect=AssertionError('duplicate')):
            self.assertEqual({'state':'idle','created':0},thematic_smtp_pilot.run())

    def test_wrong_pilot_recipient_with_stale_consent_preserves_preferences_and_queue(self):
        self.subscribe();configure(self.db,self.owner,True);self.db.commit()
        article=self.article();self.assertEqual(1,prepare_batch(self.db));self.db.commit()
        # The account now has a different email. The OLD configured pilot is
        # outside its exact recipient boundary, not authorized to change consent.
        self.db.get(User,self.owner).email='changed@example.test';self.db.commit()
        def state():
            pref=self.db.get(Preference,self.owner,populate_existing=True)
            row=self.db.query(Delivery).filter_by(article_id=article).one()
            return (pref.enabled,pref.enabled_at,pref.email_binding,pref.cursor_at,pref.cursor_id,pref.checked_at,
                    row.status,row.claimed_at,row.finished_at)
        prior=state()
        self.assertTrue(prior[0]);self.assertEqual('pending',prior[6])
        with patch.dict('os.environ',pilot_env(self.owner)),patch('database.SessionFactory',return_value=self.db),patch('services.thematic_smtp.smtplib.SMTP_SSL',side_effect=AssertionError('mismatched recipient')):
            self.assertEqual({'state':'recipient_not_allowed','created':0},thematic_smtp_pilot.run())
        self.assertEqual(prior,state())

    def test_system_mail_is_not_pilot_opt_in_and_never_falls_back_after_save(self):
        self.subscribe();configure(self.db,self.owner,True);self.db.commit();self.article()
        row=self.db.get(SystemMailSettings,1);row.revision=1;row.enabled=True
        row.host='smtp.example.test';row.port=465;row.security='ssl';row.sender='system@example.test';self.db.commit()
        env={**pilot_env(self.owner),**system_env()}
        with patch.dict('os.environ',{**env,'THEMATIC_EMAIL_PILOT_ENABLED':'false'}),patch('database.SessionFactory',side_effect=AssertionError('disabled pilot touched DB')):
            self.assertEqual({'state':'disabled','created':0},thematic_smtp_pilot.run())
        client=Mock();client.send_message.return_value={};factory=Mock(return_value=client)
        with patch.dict('os.environ',env),patch('database.SessionFactory',return_value=self.db),patch('services.system_mail.transport_factories',return_value=(factory,Mock())),patch('services.thematic_smtp.smtplib.SMTP_SSL',side_effect=AssertionError('legacy fallback')):
            self.assertEqual({'state':'sent','created':1,'smtp_outcome':'accepted'},thematic_smtp_pilot.run())
            self.assertEqual(['editor@example.test'],client.send_message.call_args.kwargs['to_addrs'])
            self.assertEqual('system@example.test',client.send_message.call_args.kwargs['from_addr'])
            self.assertEqual(('synthetic-mail-user','synthetic-mail-password'),client.login.call_args.args)
        self.article();row=self.db.get(SystemMailSettings,1);row.enabled=False;row.revision=2;self.db.commit()
        for gate in ('true','false'):
            with patch.dict('os.environ',{**env,'SYSTEM_SMTP_ADMIN_ENABLED':gate}),patch('database.SessionFactory',return_value=self.db),patch('services.system_mail.transport_factories',side_effect=AssertionError('disabled connected')),patch('services.thematic_smtp.smtplib.SMTP_SSL',side_effect=AssertionError('legacy fallback')):
                self.assertEqual({'state':'system_mail_disabled','created':0},thematic_smtp_pilot.run())
        self.assertEqual(1,self.db.query(Delivery).count())

    def test_stale_smtp_settings_release_only_unstarted_attempt(self):
        self.subscribe();configure(self.db,self.owner,True);self.db.commit();first=self.article()
        settings=self.db.get(SystemMailSettings,1);settings.revision=1;settings.enabled=True
        settings.host='smtp.example.test';settings.sender='old@example.test';self.db.commit()
        env={**pilot_env(self.owner),**system_env()}
        client=Mock();client.send_message.return_value={};factory=Mock(return_value=client)

        def run(*,change=None):
            def dispatch(db,transport,**kwargs):
                if change:
                    current=db.get(SystemMailSettings,1);change(current);current.revision+=1;db.commit()
                return dispatch_one(db,transport,**kwargs)
            with patch.dict('os.environ',env),patch('database.SessionFactory',return_value=self.db),patch('services.system_mail.transport_factories',return_value=(factory,Mock())),patch('services.thematic_notifications.dispatch_one',side_effect=dispatch),patch('services.thematic_smtp.smtplib.SMTP_SSL',side_effect=AssertionError('legacy fallback')):
                return thematic_smtp_pilot.run()

        self.assertEqual({'state':'deferred','created':1},run(change=lambda row:setattr(row,'sender','new@example.test')))
        factory.assert_not_called()
        delivery=self.db.query(Delivery).filter_by(article_id=first).one()
        self.assertEqual(('pending',None,None),(delivery.status,delivery.claimed_at,delivery.finished_at))
        self.assertEqual({'state':'sent','created':0,'smtp_outcome':'accepted'},run())
        self.assertEqual('new@example.test',client.send_message.call_args.kwargs['from_addr'])
        self.assertEqual({'state':'idle','created':0},run());self.assertEqual(1,factory.call_count)

        second=self.article()
        self.assertEqual({'state':'deferred','created':1},run(change=lambda row:setattr(row,'enabled',False)))
        self.assertEqual({'state':'system_mail_disabled','created':0},run());self.assertEqual(1,factory.call_count)
        self.assertEqual('pending',self.db.query(Delivery).filter_by(article_id=second).one().status)
        settings=self.db.get(SystemMailSettings,1);settings.enabled=True;settings.revision+=1;self.db.commit()
        configure(self.db,self.owner,False);self.db.commit()
        self.assertEqual({'state':'idle','created':0},run());self.assertEqual(1,factory.call_count)
        self.assertEqual('suppressed',self.db.query(Delivery).filter_by(article_id=second).one().status)

        configure(self.db,self.owner,True);self.db.commit();third=self.article()
        self.assertEqual({'state':'deferred','created':1},run(change=lambda row:setattr(row,'sender','current@example.test')))
        self.db.get(Article,third).status='draft';self.db.commit()
        self.assertEqual({'state':'suppressed','created':0},run());self.assertEqual(1,factory.call_count)
        fourth=self.article();client.send_message.side_effect=TimeoutError('synthetic timeout after DATA')
        self.assertEqual({'state':'uncertain','created':1,'smtp_outcome':'unknown'},run())
        settings=self.db.get(SystemMailSettings,1);settings.sender='other@example.test';settings.revision+=1;self.db.commit()
        self.assertEqual({'state':'idle','created':0},run());self.assertEqual(2,factory.call_count)
        delivery=self.db.query(Delivery).filter_by(article_id=fourth).one()
        self.assertEqual('uncertain',delivery.status);self.assertIsNotNone(delivery.claimed_at);self.assertIsNotNone(delivery.finished_at)
