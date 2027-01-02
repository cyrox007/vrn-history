"""Real PostgreSQL: migration, deduplication and concurrent fake-only dispatch."""
import os
import unittest
from datetime import datetime,timedelta
from concurrent.futures import ThreadPoolExecutor
from threading import Lock
from time import sleep
from uuid import uuid4
from unittest.mock import Mock, patch
from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from sqlalchemy import create_engine,text
from sqlalchemy.orm import sessionmaker
from database import engine
from setting import config
from components.models import (User,Article,ArticleProfile,HistoricalEntity,ResearchWorkspaceItem,
    ThematicEmailPreference as Preference,ThematicEmailDelivery as Delivery,SystemMailSettings)
from services.thematic_notifications import configure,prepare_batch,dispatch_one
from services.system_mail import pinned_factories
from tasks.thematic_notifications import thematic_smtp_pilot
from test_thematic_smtp import pilot_env
from test_system_mail_transport import system_env
from smtp_fake_local import HOST,fake_tls_smtp


@unittest.skipUnless(os.getenv('RUN_SERVICE_INTEGRATION')=='1','requires isolated PostgreSQL')
class ThematicNotificationPostgresTests(unittest.TestCase):
    def test_migration_races_optout_and_late_commit_replay(self):
        self.assertEqual('vrn_history_integration',config.DB_NAME);self.assertIn(config.DB_HOST,('localhost','127.0.0.1','::1'))
        name='vrn_a12_'+uuid4().hex;target=None
        with engine.connect().execution_options(isolation_level='AUTOCOMMIT') as conn:conn.execute(text(f'CREATE DATABASE "{name}"'))
        try:
            with patch.object(config,'DB_NAME',name):
                target=create_engine(config.database_url());factory=sessionmaker(target);cfg=Config('alembic.ini')
                command.upgrade(cfg,'a10_research_workspace');command.upgrade(cfg,'a12_thematic_email')
                with target.connect() as conn:self.assertEqual(('a12_thematic_email',),MigrationContext.configure(conn).get_current_heads())
                command.downgrade(cfg,'a10_research_workspace');command.upgrade(cfg,'head')
                with factory() as db:
                    user=User.create_user(db,'a12-researcher','a12-researcher@example.test','synthetic-password',role='editor');uid=user.id
                    db.add(ResearchWorkspaceItem(owner_id=uid,kind='subscription',title='Тема',text='',filters={'q':'Петров','kind':'person'},created_at=datetime.utcnow()-timedelta(days=1)));db.commit()
                    configure(db,uid,True);db.commit()
                def article(status='published',updated=None):
                    with factory() as db:
                        a=Article(title='Иван Петров',slug=uuid4().hex,status=status,content='<p>Тест</p>',updated_at=updated or datetime.utcnow())
                        ent=HistoricalEntity(kind='person',slug=uuid4().hex,canonical_name='Персона',primary_article=a)
                        a.profile=ArticleProfile(entity=ent,kind='person');db.add(a);db.commit();return a.id
                first=article();article('draft')
                def scan(_):
                    with factory() as db:
                        result=prepare_batch(db);db.commit();return result
                with ThreadPoolExecutor(max_workers=2) as pool:self.assertEqual(1,sum(pool.map(scan,range(2))))
                with factory() as db:self.assertEqual(1,db.query(Delivery).count())
                delivered=[];lock=Lock()
                def fake(**message):
                    with lock:delivered.append(message)
                    sleep(.1);return True
                def send(_):
                    with factory() as db:return dispatch_one(db,fake)
                with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(send,range(2)))
                self.assertEqual(1,results.count('sent'));self.assertEqual(1,len(delivered))
                with factory() as db:
                    pref=db.get(Preference,uid);older=pref.enabled_at+timedelta(microseconds=1)
                    # Simulate a later commit carrying an earlier update time.
                    pref.cursor_at=datetime.utcnow();pref.cursor_id=2147483647;db.commit()
                second=article(updated=older)
                self.assertEqual(0,scan(0));self.assertEqual(1,scan(0))
                with factory() as db:
                    configure(db,uid,False);db.commit();self.assertEqual('suppressed',db.query(Delivery).filter_by(article_id=second).one().status)
                    self.assertIsNone(dispatch_one(db,lambda **_:self.fail('opt-out delivered')))
                    self.assertEqual('sent',db.query(Delivery).filter_by(article_id=first).one().status)
                # Controlled SMTP pilot uses the same durable owner/row locks.
                with factory() as db:
                    configure(db,uid,True);db.commit()
                third=article()
                def allowed(user):
                    return user.id==uid and user.email=='a12-researcher@example.test'
                with factory() as db:
                    self.assertEqual(1,prepare_batch(db,owner_id=uid,recipient_allowed=allowed));db.commit()
                def pilot_send(_):
                    with factory() as db:return dispatch_one(db,fake,owner_id=uid,recipient_allowed=allowed)
                with ThreadPoolExecutor(max_workers=2) as pool:pilot_results=list(pool.map(pilot_send,range(2)))
                self.assertEqual(1,pilot_results.count('sent'));self.assertEqual(2,len(delivered))
                with factory() as db:
                    self.assertEqual('sent',db.query(Delivery).filter_by(article_id=third).one().status)
                fourth=article()
                with factory() as db:
                    self.assertEqual(1,prepare_batch(db,owner_id=uid,recipient_allowed=allowed));db.commit()
                    # The eligibility guard is checked again after the durable claim.
                    checks=iter((True,False))
                    self.assertEqual('suppressed',dispatch_one(db,lambda **_:self.fail('recipient changed'),owner_id=uid,
                        recipient_allowed=lambda user:next(checks)))
                    self.assertEqual('suppressed',db.query(Delivery).filter_by(article_id=fourth).one().status)
                # Change settings using a separate actual committed PostgreSQL
                # session in the gap between preparation and dispatch. The
                # real task must keep the original outbox row recoverable.
                fifth=article()
                with factory() as db:
                    settings=db.get(SystemMailSettings,1);settings.enabled=True;settings.revision=1
                    settings.host=HOST;settings.sender='old@example.test';db.commit()
                env={**pilot_env(uid,'a12-researcher@example.test'),**system_env()}
                with fake_tls_smtp() as (port,context,received,authentication,names):
                    local_ssl,_=pinned_factories('127.0.0.1')
                    def ssl_fixture(host,configured_port,**kwargs):
                        self.assertEqual((HOST,465),(host,configured_port))
                        return local_ssl(host,port,timeout=kwargs['timeout'],context=context)
                    smtp_factory=Mock(side_effect=ssl_fixture)
                    def change_then_dispatch(db,transport,**kwargs):
                        with factory() as editor:
                            row=editor.get(SystemMailSettings,1,with_for_update=True)
                            row.sender='new@example.test';row.revision+=1;editor.commit()
                        return dispatch_one(db,transport,**kwargs)
                    with patch.dict('os.environ',env),patch('database.SessionFactory',factory),patch('services.system_mail.transport_factories',return_value=(smtp_factory,Mock())),patch('services.thematic_smtp.smtplib.SMTP_SSL',side_effect=AssertionError('legacy fallback')):
                        with patch('services.thematic_notifications.dispatch_one',side_effect=change_then_dispatch):
                            self.assertEqual({'state':'deferred','created':1},thematic_smtp_pilot.run())
                        smtp_factory.assert_not_called();self.assertEqual([],received)
                        with factory() as db:
                            pending=db.query(Delivery).filter_by(article_id=fifth,channel='email').one();outbox_id=pending.id
                            self.assertEqual(('pending',None,None),(pending.status,pending.claimed_at,pending.finished_at))
                        self.assertEqual({'state':'sent','created':0,'smtp_outcome':'accepted'},thematic_smtp_pilot.run())
                        self.assertEqual({'state':'idle','created':0},thematic_smtp_pilot.run())
                    smtp_factory.assert_called_once();self.assertEqual(1,len(received));self.assertEqual([HOST],names)
                    self.assertEqual(b'<new@example.test>',received[0][0]);self.assertEqual((b'<a12-researcher@example.test>',),received[0][1])
                    with factory() as db:
                        sent=db.get(Delivery,outbox_id);self.assertEqual('sent',sent.status)
                        self.assertIsNotNone(sent.claimed_at);self.assertIsNotNone(sent.finished_at)
                with self.assertRaises(RuntimeError):command.downgrade(cfg,'a10_research_workspace')
        finally:
            if target is not None:target.dispose()
            with engine.connect().execution_options(isolation_level='AUTOCOMMIT') as conn:conn.execute(text(f'DROP DATABASE "{name}" WITH (FORCE)'))
