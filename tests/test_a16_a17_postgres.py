"""Actual PostgreSQL races and migration preservation (no provider calls)."""
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timedelta
from uuid import uuid4
from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from sqlalchemy import create_engine,text
from sqlalchemy.orm import sessionmaker
from unittest.mock import patch
from flask import Flask
from database import engine
from setting import config
from components.models import (User,Article,ArticleProfile,HistoricalEntity,ArticleComment,ResearchWorkspaceItem,
    ThematicEmailPreference as Preference,ThematicEmailDelivery as Delivery)
from services.article_discussion import comment_binding,submit_comment,moderate,withdraw_comment
from services.research_review import ReviewConflict
from services.telegram_thematic import issue_link_code,confirm_link_from_verified_adapter,configure_telegram
from services.thematic_notifications import configure,prepare_batch,dispatch_one


@unittest.skipUnless(os.getenv("RUN_SERVICE_INTEGRATION")=="1","requires isolated PostgreSQL")
class RemainingPostgresTests(unittest.TestCase):
    def test_existing_email_preserved_channel_and_comment_races(self):
        self.assertEqual("vrn_history_integration",config.DB_NAME);self.assertIn(config.DB_HOST,("localhost","127.0.0.1","::1"))
        name="vrn_a16_a17_"+uuid4().hex;target=None
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:conn.execute(text(f'CREATE DATABASE "{name}"'))
        try:
            with patch.object(config,"DB_NAME",name):
                cfg=Config("alembic.ini");command.upgrade(cfg,"a15_article_audio")
                target=create_engine(config.database_url());factory=sessionmaker(target)
                with target.begin() as conn:
                    # Insert the legacy data without relying on final ORM columns.
                    owner=conn.execute(text("INSERT INTO users(username,email,hash_password,role) VALUES ('old-reader','old-reader@example.test','unused','researcher') RETURNING id")).scalar_one()
                    aid=conn.execute(text("INSERT INTO articles(title,content,slug,status,created_at,updated_at,author_id) VALUES ('Old','old','old','published',CURRENT_TIMESTAMP,CURRENT_TIMESTAMP,:owner) RETURNING id"),dict(owner=owner)).scalar_one()
                    conn.execute(text("INSERT INTO thematic_email_preferences(owner_id,enabled,cursor_id) VALUES (:id,false,0)"),dict(id=owner))
                    conn.execute(text("INSERT INTO thematic_email_deliveries(owner_id,article_id,status,created_at) VALUES (:uid,:aid,'sent',CURRENT_TIMESTAMP)"),dict(uid=owner,aid=aid))
                command.upgrade(cfg,"head")
                with target.connect() as conn:self.assertEqual(("a20_system_mail_settings",),MigrationContext.configure(conn).get_current_heads())
                with factory() as db:
                    old=db.query(Delivery).one();self.assertEqual((owner,aid,"sent","email"),(old.owner_id,old.article_id,old.status,old.channel))
                    pref=db.get(Preference,owner);self.assertFalse(pref.telegram_enabled)
                    admin=User.create_user(db,"a17-admin","a17-admin@example.test","synthetic-password",role="admin")
                    reader=User.create_user(db,"a17-reader","a17-reader@example.test","synthetic-password",role="researcher")
                    admin_id,reader_id=admin.id,reader.id
                    db.add(ResearchWorkspaceItem(owner_id=reader_id,kind="subscription",title="Тема",text="",filters={"q":"Петров","kind":"person"},created_at=datetime.utcnow()-timedelta(days=1)));db.commit()
                    code=issue_link_code(db,reader_id);db.commit()
                def link(_):
                    with factory() as db:
                        try:
                            result=confirm_link_from_verified_adapter(db,code,"a"*64);db.commit();return result
                        except ValueError:db.rollback();return None
                with ThreadPoolExecutor(max_workers=2) as pool:self.assertEqual([reader_id], [x for x in pool.map(link,range(2)) if x])
                with factory() as db:
                    configure_telegram(db,reader_id,True);configure(db,reader_id,True);db.commit()
                    a=Article(title="Петров",content="<p>Учебная статья</p>",slug="a17-target",status="published",author_id=admin_id)
                    ent=HistoricalEntity(kind="person",slug="a17-person",canonical_name="Учебная персоналия",primary_article=a)
                    a.profile=ArticleProfile(entity=ent,kind="person");db.add(a);db.commit();article_id=a.id
                    binding=comment_binding(db,article_id)
                app=Flask(__name__);app.config["ARTICLE_COMMENTS_ENABLED"]=True
                def submit(_):
                    with factory() as db,app.app_context():
                        row=submit_comment(db,reader_id,dict(article_id=article_id,binding=binding,body="Учебный комментарий",display_name="Исследователь"))
                        cid=row.id;db.commit();return cid
                with ThreadPoolExecutor(max_workers=2) as pool:ids=list(pool.map(submit,range(2)))
                self.assertEqual(ids[0],ids[1]);cid=ids[0]
                def decide(approve):
                    with factory() as db,app.app_context():
                        try:
                            if approve:row=moderate(db,admin_id,article_id,dict(id=cid,version=1,decision="approve",binding=binding))
                            else:row=withdraw_comment(db,reader_id,dict(id=cid,version=1))
                            state=row.status;db.commit();return state
                        except (ReviewConflict,PermissionError,ValueError):db.rollback();return "conflict"
                with ThreadPoolExecutor(max_workers=2) as pool:states=list(pool.map(decide,[True,False]))
                self.assertEqual(1,states.count("conflict"))
                with factory() as db:self.assertEqual(2,db.get(ArticleComment,cid).version)
                def scan(_):
                    with factory() as db:
                        result=prepare_batch(db,"telegram");db.commit();return result
                with ThreadPoolExecutor(max_workers=2) as pool:self.assertEqual(1,sum(pool.map(scan,range(2))))
                with factory() as db:
                    self.assertEqual(1,prepare_batch(db));db.commit()
                    self.assertEqual({"telegram","email"},{r.channel for r in db.query(Delivery).filter_by(article_id=article_id)})
                seen=[]
                def send(_):
                    with factory() as db:return dispatch_one(db,lambda **message:(seen.append(message) or True),"telegram")
                with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(send,range(2)))
                self.assertEqual(1,results.count("sent"));self.assertEqual(1,len(seen))
                with factory() as db:
                    self.assertEqual("pending",db.query(Delivery).filter_by(channel="email",article_id=article_id).one().status)
                with self.assertRaises(RuntimeError):command.downgrade(cfg,"a16_telegram_channel")
        finally:
            if target is not None:target.dispose()
            with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:conn.execute(text(f'DROP DATABASE "{name}" WITH (FORCE)'))
