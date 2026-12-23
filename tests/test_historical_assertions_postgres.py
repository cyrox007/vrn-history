"""Проверка обновления заполненной А01, целостности и отката А02.1."""
import os
import unittest
import time
from threading import Barrier
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from uuid import uuid4

import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy.orm import Session

from database import engine
from setting import config
from components.models import (Article, User, HistoricalEntity, ResearchSource, ArticleCitation,
                               HistoricalEvent, HistoricalEventParticipant, EventCitation, ArticleProfile,
                               HistoricalRelation, HistoricalRelationEvidence, HistoricalAssertion, AssertionLink, ResearchSuggestion, HistoricalAssertionGroup, AssertionEvidence)
from services.historical_assertions import create_group, create_assertion, add_evidence, review_assertion, link_alternatives
from services.research_review import register_assertion_question, resolve_question, ReviewConflict, question_stats


@unittest.skipUnless(os.getenv("RUN_SERVICE_INTEGRATION") == "1", "requires isolated PostgreSQL")
class HistoricalAssertionsPostgresTests(unittest.TestCase):
    def test_u01_role_normalization_on_postgresql(self):
        self.assertEqual(config.DB_NAME, "vrn_history_integration")
        name = "vrn_u01_roles_" + uuid4().hex
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(sa.text(f'CREATE DATABASE "{name}"'))
        try:
            with patch.object(config, "DB_NAME", name):
                target = sa.create_engine(config.database_url(), poolclass=sa.pool.NullPool)
                try:
                    command.upgrade(Config("alembic.ini"), "head")
                    from test_user_role_normalization import exercise_role_normalization
                    exercise_role_normalization(self, target)
                    # Другая транзакция меняет роль после preview: apply обязан её перечитать.
                    from scripts.normalize_user_roles import run
                    with Session(target) as reader:
                        legacy = User(username="u01-race", email="u01-race@example.test",
                                      hash_password="fixture", user_data={"firstname": "Старый"})
                        reader.add(legacy); reader.commit()
                        user_id = legacy.id
                        self.assertTrue(run(reader, {user_id: "admin"})["ready"])
                        with Session(target) as writer:
                            writer.get(User, user_id).user_data = {"role": "editor", "firstname": "Старый"}
                            writer.commit()
                        result = run(reader, {user_id: "admin"}, apply=True)
                        self.assertFalse(result["ready"])
                        self.assertEqual(result["conflicting_explicit_roles"], [user_id])
                        self.assertEqual(result["updated"], 0)
                        reader.rollback()
                    with Session(target) as verification:
                        self.assertEqual(verification.get(User, user_id).role, "editor")
                finally:
                    target.dispose()
        finally:
            with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
                conn.execute(sa.text(f'DROP DATABASE "{name}"'))

    def test_u02_concurrent_user_identity_conflict_on_postgresql(self):
        self.assertEqual(config.DB_NAME, "vrn_history_integration")
        name = "vrn_u02_identity_" + uuid4().hex
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(sa.text(f'CREATE DATABASE "{name}"'))
        try:
            with patch.object(config, "DB_NAME", name):
                target = sa.create_engine(config.database_url(), poolclass=sa.pool.NullPool)
                try:
                    command.upgrade(Config("alembic.ini"), "head")
                    # Одинаковый логин и межколоночное совпадение проверяются
                    # двумя независимыми соединениями с барьером до команды.
                    for idx, pair in enumerate((
                        (("same-user", "first@example.test"), ("same-user", "second@example.test")),
                        (("cross@example.test", "third@example.test"), ("cross-user", "cross@example.test")),
                    )):
                        barrier = Barrier(2)
                        def register(identity):
                            with Session(target) as db:
                                barrier.wait(timeout=10)
                                try:
                                    row = User.create_user(db,*identity,"fixture-password")
                                    row_id = row.id
                                    db.commit()
                                    return ("created", row_id)
                                except (ValueError, sa.exc.IntegrityError):
                                    db.rollback()
                                    return ("rejected", None)
                        with ThreadPoolExecutor(max_workers=2) as pool:
                            results = list(pool.map(register,pair))
                        self.assertEqual(sorted(state for state,_ in results), ["created","rejected"])
                        with Session(target) as db:
                            self.assertEqual(db.scalar(sa.select(sa.func.count(User.id))), idx+1)
                            users,pages = User.get_users(db,role="editor",query=pair[0][0].split("@")[0])
                            self.assertEqual(len(users),1)
                    # Ранее созданная роль, пароль и связи читаются через те же ORM.
                    with Session(target) as db:
                        self.assertEqual(len(User.get_users(db,role="editor")[0]),2)
                finally:
                    target.dispose()
        finally:
            with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
                conn.execute(sa.text(f'DROP DATABASE "{name}"'))

    def test_u03_account_lifecycle_migration_and_ordinary_changes(self):
        self.assertEqual(config.DB_NAME, "vrn_history_integration")
        name = "vrn_u03_lifecycle_" + uuid4().hex
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(sa.text(f'CREATE DATABASE "{name}"'))
        try:
            with patch.object(config, "DB_NAME", name):
                target = sa.create_engine(config.database_url(), poolclass=sa.pool.NullPool)
                cfg = Config("alembic.ini")
                try:
                    command.upgrade(cfg,"a025c69ref01")
                    with target.begin() as conn:
                        md=sa.MetaData()
                        users=sa.Table("users",md,autoload_with=conn)
                        articles=sa.Table("articles",md,autoload_with=conn)
                        from datetime import datetime
                        now=datetime.utcnow()
                        author_id=conn.scalar(users.insert().values(username="u03-author",email="author@example.test",
                            hash_password="fixture-original",user_data={"role":"editor","firstname":"Автор"}).returning(users.c.id))
                        article_id=conn.scalar(articles.insert().values(title="Архив",slug="u03-archive",content="<p>История</p>",
                            status="published",author_id=author_id,created_at=now,updated_at=now).returning(articles.c.id))
                    command.upgrade(cfg,"head")
                    with Session(target) as db:
                        author=db.get(User,author_id)
                        self.assertEqual((author.is_blocked,author.must_change_password,author.session_version), (False,False,0))
                        self.assertEqual((author.hash_password,author.role,author.user_data["firstname"]),("fixture-original","editor","Автор"))
                    # Нет изменений нового состояния: допустим пустой откат, затем повторное обновление.
                    command.downgrade(cfg,"a025c69ref01")
                    command.upgrade(cfg,"head")
                    with Session(target) as db:
                        first=User.create_user(db,"u03-admin-a","admin-a@example.test","fixture-password",role="admin")
                        second=User.create_user(db,"u03-admin-b","admin-b@example.test","fixture-password",role="admin",temporary=True)
                        ids=(first.id,second.id)
                        db.commit()
                    # Администратор до смены временного пароля ещё не заменяет
                    # действующего оператора. Проверка выполняется под тем же lock.
                    with Session(target) as db:
                        original=db.get(User,ids[0])
                        state=(original.hash_password,original.session_version)
                        with self.assertRaises(ValueError):
                            User.reset_temporary_password(db,ids[0],ids[0],"new-temporary")
                        db.rollback()
                        original=db.get(User,ids[0])
                        self.assertEqual((original.hash_password,original.session_version),state)
                        self.assertTrue(original.has_access)
                        self.assertFalse(db.get(User,ids[1]).has_access)
                        second=db.get(User,ids[1])
                        second.replace_password("ready-password",temporary=False)
                        db.commit()
                    with Session(target) as db:
                        User.set_blocked(db,ids[0],author_id,True)
                        db.commit()
                    with Session(target) as db:
                        author=db.get(User,author_id)
                        article=db.get(Article,article_id)
                        self.assertTrue(author.is_blocked)
                        self.assertEqual((article.author_id,article.content),(author_id,"<p>История</p>"))
                        User.set_blocked(db,ids[0],author_id,False)
                        db.commit()
                    from services.admin_audit import stage_user_activity
                    from components.models import UserActivity
                    with Session(target) as db:
                        User.set_blocked(db,ids[0],author_id,True)
                        stage_user_activity(db, actor_id=ids[0], username="synthetic-admin",
                                            target_id=author_id, action="user.block",
                                            description="Блокировка пользователя", revoke=True)
                        db.flush()
                        db.rollback()
                    with Session(target) as db:
                        self.assertFalse(db.get(User,author_id).is_blocked)
                        self.assertEqual(db.get(User,author_id).session_version,2)
                        self.assertEqual(db.scalar(sa.select(sa.func.count(UserActivity.id)).where(
                            UserActivity.entity_id == author_id)),0)
                    # Две штатные административные команды одновременно с независимыми транзакциями.
                    # Общая блокировка жизненного цикла защищает инвариант активного администратора.
                    barrier=Barrier(2)
                    def update_account(pair):
                        with Session(target) as db:
                            barrier.wait(timeout=10)
                            try:
                                User.set_blocked(db,pair[0],pair[1],True)
                                stage_user_activity(db, actor_id=pair[0], username="synthetic-admin",
                                                    target_id=pair[1], action="user.block",
                                                    description="Блокировка пользователя", revoke=True)
                                db.commit()
                                return "saved"
                            except (PermissionError,ValueError):
                                db.rollback()
                                return "rejected"
                    with ThreadPoolExecutor(max_workers=2) as pool:
                        states=list(pool.map(update_account,[ids,tuple(reversed(ids))]))
                    self.assertEqual(sorted(states),["rejected","saved"])
                    with Session(target) as db:
                        admins=db.scalars(sa.select(User).where(User.id.in_(ids))).all()
                        self.assertEqual(sum(row.has_access and row.is_admin for row in admins),1)
                        self.assertEqual(db.scalar(sa.select(sa.func.count(UserActivity.id)).where(
                            UserActivity.action == "user.block")),1)
                        self.assertEqual(db.scalar(sa.select(sa.func.count(UserActivity.id)).where(
                            UserActivity.action == "user.sessions.revoke")),1)
                        self.assertEqual(db.get(User,author_id).session_version,2)
                    # После действовавшего состояния откат не должен терять отзыв сессий.
                    with self.assertRaises(RuntimeError):
                        command.downgrade(cfg,"a025c69ref01")
                    with Session(target) as db:
                        self.assertEqual(db.get(User,author_id).session_version,2)
                        self.assertEqual(db.get(Article,article_id).author_id,author_id)
                finally:
                    target.dispose()
        finally:
            with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
                conn.execute(sa.text(f'DROP DATABASE "{name}"'))

    def test_u014_article_management_and_reference_scopes(self):
        self.assertEqual(config.DB_NAME, "vrn_history_integration")
        from services.historical_access import article_manageable, article_visible, managed_article
        with Session(engine) as db:
            suffix = uuid4().hex
            editor = User(username="u014-editor-"+suffix, email="editor-"+suffix+"@example.test",
                          hash_password="fixture", user_data={"role": "editor"})
            admin = User(username="u014-admin-"+suffix, email="admin-"+suffix+"@example.test",
                         hash_password="fixture", user_data={"role": "admin"})
            db.add_all([editor, admin]); db.flush()
            fixtures = [
                Article(title=title, slug="u014-"+str(n)+"-"+suffix, content="<p>Материал</p>",
                        status=status, author_id=actor.id)
                for n,(title,status,actor) in enumerate((
                    ("Своя статья", "draft", editor), ("История", "deleted", editor),
                    ("Чужая публикация", "published", admin), ("Чужой черновик", "draft", admin),
                ))
            ]
            db.add_all(fixtures); db.flush()
            own, deleted, published, other = (a.id for a in fixtures)
            ids = [a.id for a in fixtures]
            def selected(scope):
                return set(db.scalars(sa.select(Article.id).where(Article.id.in_(ids), scope)))
            self.assertEqual(selected(article_manageable(editor)), {own, deleted})
            self.assertEqual(selected(article_manageable(editor, include_deleted=False)), {own})
            self.assertEqual(selected(article_visible(editor)), {own, published})
            self.assertEqual(selected(article_manageable(admin)), set(ids))
            self.assertEqual(selected(article_visible(admin)), {own, published, other})
            self.assertEqual(managed_article(db, editor, own).id, own)
            editor.is_blocked = True
            self.assertEqual(selected(article_manageable(editor)), set())
            self.assertEqual(selected(article_visible(editor)), set())
            db.rollback()

    def test_populated_upgrade_and_downgrade(self):
        self.assertEqual(config.DB_NAME,"vrn_history_integration")
        name = "vrn_assertions_" + uuid4().hex
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(sa.text(f'CREATE DATABASE "{name}"'))
        try:
            self.exercise(name)
        finally:
            with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
                conn.execute(sa.text(f'DROP DATABASE "{name}"'))

    def test_archive_review_queue(self):
        self.assertEqual(config.DB_NAME, "vrn_history_integration")
        name = "vrn_archive_review_" + uuid4().hex
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(sa.text(f'CREATE DATABASE "{name}"'))
        try:
            with patch.object(config, "DB_NAME", name):
                target = sa.create_engine(config.database_url(), poolclass=sa.pool.NullPool)
                try:
                    command.upgrade(Config("alembic.ini"), "head")
                    from test_archive_research_review import exercise_postgres_archive
                    exercise_postgres_archive(self, target)
                finally:
                    target.dispose()
        finally:
            with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
                conn.execute(sa.text(f'DROP DATABASE "{name}"'))

    def test_deleted_exact_citation_does_not_become_direct_public_evidence(self):
        """Удаление точной ссылки не должно раскрывать свидетельство как прямое."""
        self.assertEqual(config.DB_NAME, "vrn_history_integration")
        name = "vrn_a025_" + uuid4().hex
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(sa.text(f'CREATE DATABASE "{name}"'))
        try:
            with patch.object(config, "DB_NAME", name):
                target = sa.create_engine(config.database_url(), poolclass=sa.pool.NullPool)
                try:
                    command.upgrade(Config("alembic.ini"), "head")
                    from services.public_historical_assertions import get_public_article_assertions
                    with Session(target) as db:
                        admin = User(username="a025-admin", email="a025@example.test",
                            hash_password="fixture-disabled", user_data={"role": "admin"})
                        article = Article(title="Публикация", slug="a025-article", content="<p>Исходник</p>",
                            status="published", author=admin)
                        other = Article(title="Другой открытый материал", slug="a025-other",
                            content="<p>Ссылка на тот же источник</p>", status="published")
                        source = ResearchSource(title="Открытый источник", source_type="archive", fingerprint="a"*64)
                        db.add_all([article, other, source]); db.flush()
                        entity = HistoricalEntity(kind="person", canonical_name="Исследователь", slug="a025-person",
                            primary_article_id=article.id)
                        exact = ArticleCitation(article=article, source=source, quote="Исходник", pages="27")
                        survivor = ArticleCitation(article=other, source=source, quote="Другой текст", pages="99")
                        db.add_all([entity, exact, survivor]); db.flush()
                        db.add(ArticleProfile(article=article,entity=entity,kind="person"));db.flush()
                        group = create_group(db,admin.id,entity.id,"other","Проверка точного свидетельства")
                        event=HistoricalEvent(event_type="other",title="Открытое событие",origin_article_id=article.id)
                        event.participants.append(HistoricalEventParticipant(entity_id=entity.id))
                        db.add(event);db.flush()
                        event_cite=EventCitation(event=event,source=source,pages="44")
                        db.add(event_cite);db.flush()
                        def reviewed(value, citation_id=None, event_citation_id=None):
                            row = create_assertion(db,admin.id,group.id,value_kind="text",value_text=value,
                                origin_article_id=article.id)
                            e = add_evidence(db,admin.id,row.id,source_id=source.id,character="supports",
                                article_citation_id=citation_id,event_citation_id=event_citation_id,locator="л. 27")
                            review_assertion(db,admin.id,row.id,status="confirmed",public=True,
                                argument="Проверено",evidence_ids=[e.id])
                            return row.id, e.id
                        exact_id, evidence_id = reviewed("ТОЧНОЕ-СВИДЕТЕЛЬСТВО", exact.id)
                        direct_id, _ = reviewed("ПРЯМОЕ-СВИДЕТЕЛЬСТВО")
                        event_id,event_evidence_id=reviewed("СВИДЕТЕЛЬСТВО-СОБЫТИЯ",event_citation_id=event_cite.id)
                        event_cite_id=event_cite.id
                        article_id, exact_citation_id, survivor_id, admin_id = article.id, exact.id, survivor.id, admin.id
                        db.commit()
                    def values(db):
                        return {item.value for group in get_public_article_assertions(db,article_id) for item in group.alternatives}
                    with Session(target) as db:
                        self.assertEqual(values(db), {"ТОЧНОЕ-СВИДЕТЕЛЬСТВО", "ПРЯМОЕ-СВИДЕТЕЛЬСТВО","СВИДЕТЕЛЬСТВО-СОБЫТИЯ"})
                        db.delete(db.get(ArticleCitation,exact_citation_id))
                        db.commit()
                    with Session(target) as db:
                        self.assertIsNotNone(db.get(ArticleCitation,survivor_id))
                        self.assertIsNone(db.get(AssertionEvidence,evidence_id).article_citation_id)
                        self.assertEqual(db.get(HistoricalAssertion,exact_id).status,"confirmed")
                        self.assertTrue(db.get(HistoricalAssertion,exact_id).is_public)
                        self.assertEqual(db.get(Article,article_id).content,"<p>Исходник</p>")
                        print("А02.5_DELETED_EXACT", sorted(values(db)), flush=True)
                        self.assertEqual(db.get(AssertionEvidence,evidence_id).citation_scope,"article")
                        self.assertEqual(values(db), {"ПРЯМОЕ-СВИДЕТЕЛЬСТВО","СВИДЕТЕЛЬСТВО-СОБЫТИЯ"},
                            "Удалённая точная цитата не должна становиться прямым открытым свидетельством")
                        db.delete(db.get(EventCitation,event_cite_id))
                        db.commit()
                        self.assertEqual(db.get(AssertionEvidence,event_evidence_id).citation_scope,"event")
                        self.assertIsNone(db.get(AssertionEvidence,event_evidence_id).event_citation_id)
                        self.assertEqual(values(db), {"ПРЯМОЕ-СВИДЕТЕЛЬСТВО"})
                        self.assertEqual(db.get(HistoricalAssertion,event_id).status,"confirmed")
                        # Новая явная прямая запись не переиспользует утраченную точную.
                        replacement=add_evidence(db,admin_id,exact_id,source_id=db.get(AssertionEvidence,evidence_id).source_id,
                            character="supports",locator="л. 27")
                        self.assertNotEqual(replacement.id,evidence_id)
                        self.assertEqual(replacement.citation_scope,"source")
                        db.rollback()
                    from a025_scientific_scenarios import exercise_scientific_scenarios
                    exercise_scientific_scenarios(self,target)
                    from a025_evidence_concurrency import exercise_evidence_concurrency
                    exercise_evidence_concurrency(self,target)
                    from a025_acceptance_fixtures import exercise_mixed_archive_and_restore
                    exercise_mixed_archive_and_restore(self,target,name)
                finally:
                    target.dispose()
        finally:
            with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
                conn.execute(sa.text(f'DROP DATABASE "{name}"'))

    def exercise(self, name):
        cfg = Config("alembic.ini")
        with patch.object(config,"DB_NAME",name):
            target = sa.create_engine(config.database_url(),poolclass=sa.pool.NullPool)
            try:
                command.upgrade(cfg,"72ab4d6e8f91")
                # До миграции отражаем старую схему (без новых nullable полей).
                with target.begin() as conn:
                    md = sa.MetaData()
                    tables = {n:sa.Table(n,md,autoload_with=conn) for n in
                              ("users","articles","historical_entities","research_sources","article_citations",
                               "historical_relations","historical_relation_evidence")}
                    from datetime import datetime
                    now=datetime.utcnow()
                    def insert(name, **values):
                        t=tables[name]
                        return conn.scalar(t.insert().values(**values).returning(t.c.id))
                    user=insert("users",username="testadmin",email="test@example.test",hash_password="fixture",user_data={"role":"admin"})
                    article=insert("articles",title="До А02",slug="before-a02",content="<p>Исходник</p>",
                                   status="published",author_id=user,created_at=now,updated_at=now)
                    entity=insert("historical_entities",kind="person",canonical_name="Иоанн",slug="person-a02",
                                  primary_article_id=article,created_at=now,updated_at=now)
                    other=insert("historical_entities",kind="person",canonical_name="Пётр",slug="peter-a02",
                                 created_at=now,updated_at=now)
                    source=insert("research_sources",source_type="archive",title="Архив",fingerprint="a"*64,
                                  created_at=now,updated_at=now)
                    citation=insert("article_citations",article_id=article,source_id=source,citation_key=str(uuid4()),position=0)
                    relation=insert("historical_relations",source_entity_id=entity,target_entity_id=other,
                                    relation_type="parent",created_at=now,updated_at=now)
                    old=insert("historical_relation_evidence",relation_id=relation,origin_article_id=article,created_at=now)
                command.upgrade(cfg,"head")
                with Session(target) as db:
                    self.assertEqual(db.get(Article,article).content,"<p>Исходник</p>")
                    self.assertIsNone(db.get(HistoricalRelationEvidence,old).source_id)
                    group=create_group(db,user,entity,"birth_date","birth")
                    a=create_assertion(db,user,group.id,value_kind="date",date={"date_qualifier":"exact","start_year":1900})
                    b=create_assertion(db,user,group.id,value_kind="date",date={"date_qualifier":"exact","start_year":1901})
                    e=add_evidence(db,user,a.id,source_id=source,article_citation_id=citation,character="supports")
                    review_assertion(db,user,a.id,status="confirmed",primary=True,argument="Проверено",evidence_ids=[e.id])
                    review_assertion(db,user,b.id,primary=True,argument="Альтернатива")
                    self.assertFalse(a.is_primary)
                    self.assertTrue(b.is_primary)
                    self.assertEqual(db.query(ResearchSource).count(),1)
                    link_alternatives(db,user,a.id,b.id,"contradiction")
                    second=create_group(db,user,entity,"name","name")
                    c=create_assertion(db,user,second.id,value_kind="text",value_text="Иоанн")
                    with self.assertRaises(sa.exc.IntegrityError), db.begin_nested():
                        db.add(AssertionLink(group_id=group.id,left_id=a.id,right_id=c.id,kind="alternative"))
                        db.flush()
                    with self.assertRaises(sa.exc.IntegrityError), db.begin_nested():
                        db.add(HistoricalAssertion(group_id=group.id,value_kind="date",
                                   date_qualifier="between",start_year=1902,end_year=1901))
                        db.flush()
                    db.delete(db.get(ArticleCitation,citation))
                    db.flush()
                    db.expire(e)
                    self.assertIsNone(e.article_citation_id)
                    self.assertEqual(e.source_id,source)
                    with self.assertRaises(sa.exc.IntegrityError), db.begin_nested():
                        db.execute(sa.delete(ResearchSource).where(ResearchSource.id==source))
                    # Откат пробного удаления ссылки: исходная запись остаётся в БД.
                    db.rollback()
                    self.assertEqual(db.get(ArticleCitation,citation).id,citation)
                    # Повторный запуск в той же БД после отката транзакции.
                    group=create_group(db,user,entity,"birth_date","birth")
                    a=create_assertion(db,user,group.id,value_kind="date",date={"date_qualifier":"exact","start_year":1900})
                    add_evidence(db,user,a.id,source_id=source,article_citation_id=citation,character="supports")
                    db.commit()
                with self.assertRaises(RuntimeError):
                    command.downgrade(cfg,"72ab4d6e8f91")
                with Session(target) as db:
                    self.assertEqual(db.query(HistoricalAssertionGroup).count(),1)
                    self.assertEqual(db.query(AssertionEvidence).count(),1)
                    # Удаляем исключительно синтетические данные для проверки пустого отката.
                    db.execute(sa.delete(HistoricalAssertionGroup))
                    db.execute(sa.update(HistoricalRelationEvidence).where(HistoricalRelationEvidence.id==old).values(source_id=source,article_citation_id=citation))
                    db.commit()
                with self.assertRaises(RuntimeError):
                    command.downgrade(cfg,"72ab4d6e8f91")
                with Session(target) as db:
                    self.assertEqual(db.get(HistoricalRelationEvidence,old).source_id,source)
                    db.execute(sa.update(HistoricalRelationEvidence).where(HistoricalRelationEvidence.id==old).values(source_id=None,article_citation_id=None))
                    db.commit()
                command.downgrade(cfg,"72ab4d6e8f91")
                with target.connect() as conn:
                    self.assertNotIn("historical_assertions",sa.inspect(conn).get_table_names())
                    self.assertEqual(conn.scalar(sa.select(tables["articles"].c.content)),"<p>Исходник</p>")
                    self.assertEqual(conn.scalar(sa.select(tables["article_citations"].c.id)),citation)
                    self.assertEqual(conn.scalar(sa.select(tables["historical_relation_evidence"].c.id)),old)
                # Обновление уже заполненной схемы А02.1 без потери прежней истории.
                command.upgrade(cfg,"f2a02b1c69de")
                with target.begin() as conn:
                    md=sa.MetaData()
                    gs=sa.Table("historical_assertion_groups",md,autoload_with=conn)
                    assertions=sa.Table("historical_assertions",md,autoload_with=conn)
                    history=sa.Table("historical_assertion_decisions",md,autoload_with=conn)
                    old_group=conn.scalar(gs.insert().values(entity_id=entity,assertion_type="name",fact_key="old-a02").returning(gs.c.id))
                    old_assertion=conn.scalar(assertions.insert().values(group_id=old_group,value_kind="text",value_text="Иоанн").returning(assertions.c.id))
                    old_proofs=sa.Table("historical_assertion_evidence",md,autoload_with=conn)
                    valid_old=conn.scalar(old_proofs.insert().values(assertion_id=old_assertion,source_id=source,article_citation_id=citation,character="supports").returning(old_proofs.c.id))
                    unknown_old=conn.scalar(old_proofs.insert().values(assertion_id=old_assertion,source_id=source,character="context").returning(old_proofs.c.id))
                    lost_old=conn.scalar(old_proofs.insert().values(assertion_id=old_assertion,source_id=source,character="refutes").returning(old_proofs.c.id))
                    old_snapshot=[{"id":lost_old,"assertion_id":old_assertion,"source_id":source,"article_citation_id":999999,"event_citation_id":None}]
                    old_decision=conn.scalar(history.insert().values(assertion_id=old_assertion,editor_id=user,editor_name="testadmin",
                        previous_status="unreviewed",new_status="tentative",previous_primary=False,new_primary=False,
                        previous_public=False,new_public=False,argument="До миграции",evidence_snapshot=old_snapshot).returning(history.c.id))
                command.upgrade(cfg,"head")
                with Session(target) as db:
                    from components.models import AssertionDecision
                    self.assertEqual(db.get(AssertionDecision,old_decision).argument,"До миграции")
                    self.assertIsNone(db.get(AssertionDecision,old_decision).transition_context)
                    self.assertEqual(db.get(HistoricalAssertionGroup,old_group).editor_version,2)
                    self.assertEqual(db.get(AssertionDecision,old_decision).evidence_snapshot,old_snapshot)
                    self.assertEqual(db.get(AssertionEvidence,valid_old).citation_scope,"article")
                    self.assertEqual(db.get(AssertionEvidence,unknown_old).citation_scope,"unknown")
                    self.assertEqual(db.get(AssertionEvidence,lost_old).citation_scope,"article")
                with self.assertRaises(RuntimeError):
                    command.downgrade(cfg,"a02r01c69e01")
                # Два настоящих соединения PostgreSQL.
                with Session(target) as db:
                    g=create_group(db,user,entity,"birth_date","race")
                    a=create_assertion(db,user,g.id,value_kind="date",date={"date_qualifier":"exact","start_year":1862})
                    b=create_assertion(db,user,g.id,value_kind="date",date={"date_qualifier":"exact","start_year":1863})
                    add_evidence(db,user,a.id,source_id=source,character="supports")
                    add_evidence(db,user,b.id,source_id=source,character="refutes")
                    row=register_assertion_question(db,user,article_id=article,group_id=g.id,
                        fragment="Исходник",reason="Противоречие")
                    query_id,version,chosen=row.id,row.version,a.id
                    db.commit()
                barrier=Barrier(2)
                def review(action):
                    with Session(target) as db:
                        barrier.wait(timeout=10)
                        try:
                            resolve_question(db,user,query_id,expected_version=version,action=action,
                                             reason="Решение",detail={"assertion_id":chosen})
                            db.commit()
                            return "success"
                        except ReviewConflict:
                            db.rollback()
                            return "conflict"
                with ThreadPoolExecutor(max_workers=2) as pool:
                    self.assertCountEqual(pool.map(review,["accept","reject"]),["success","conflict"])
                with Session(target) as db:
                    self.assertEqual(len(db.get(ResearchSuggestion,query_id).decision_history),1)
                    # Отдельная гонка двух редакторских команд библиографического вопроса.
                    article_row=db.get(Article,article)
                    article_row.content="<p>Исходник [12]</p>"
                    from services.legacy_footnotes import refresh_article_citation_suggestions
                    refresh_article_citation_suggestions(db,article_row)
                    citation_question=db.scalar(sa.select(ResearchSuggestion).where(
                        ResearchSuggestion.article_id==article,ResearchSuggestion.suggestion_type=="citation"))
                    qid,qversion=citation_question.id,citation_question.version
                    db.commit()
                barrier=Barrier(2)
                def review_citation(_):
                    with Session(target) as db:
                        barrier.wait(timeout=10)
                        try:
                            resolve_question(db,user,qid,expected_version=qversion,action="accept",
                                             reason="Сопоставление",detail={"source_id":source})
                            db.commit()
                            return "success"
                        except ReviewConflict:
                            db.rollback();return "conflict"
                with ThreadPoolExecutor(max_workers=2) as pool:
                    self.assertCountEqual(pool.map(review_citation,[1,2]),["success","conflict"])
                with Session(target) as db:
                    self.assertEqual(len(db.get(ResearchSuggestion,qid).decision_history),1)
                    # Лабораторный массив отдельной базы: измеряем агрегат и страницу.
                    articles=[Article(title="Архив",slug=f"perf-{i}",content="<p>Исходник</p>",
                                      status="published",author_id=user,preview_image="preview.png") for i in range(1500)]
                    db.add_all(articles)
                    db.flush()
                    db.add_all([ResearchSuggestion(article_id=r.id,suggestion_type="citation",target_key="bracket",
                        payload_json="{}",evidence_text="[1]",fingerprint=f"{i:064x}",
                        extractor_version="legacy-footnotes-v1",content_hash="f"*64,
                        status="deferred" if i%3==0 else "pending") for i,r in enumerate(articles)])
                    groups=[HistoricalAssertionGroup(entity_id=entity,assertion_type="name",fact_key=f"perf-{i}") for i in range(20)]
                    db.add_all(groups)
                    db.flush()
                    variants=[HistoricalAssertion(group_id=g.id,value_kind="text",value_text="Вариант") for g in groups]
                    db.add_all(variants)
                    db.flush()
                    db.add_all([AssertionEvidence(assertion_id=a.id,source_id=source,character="context")
                                for i,a in enumerate(variants) for _ in range(i%5+1)])
                    db.add_all([ResearchSuggestion(article_id=r.id,suggestion_type="assertion" if i<20 else "citation",
                        assertion_group_id=groups[i].id if i<20 else None,target_key="bracket",
                        payload_json="{}",evidence_text="[2]",fingerprint=f"{i+2000:064x}",
                        extractor_version="legacy-footnotes-v1",content_hash="f"*64,status="pending")
                        for i,r in enumerate(articles[:100])])
                    db.commit()
                    statements=[]
                    def listener(*args):
                        statements.append(args[2])
                    sa.event.listen(target,"before_cursor_execute",listener)
                    try:
                        start=time.perf_counter()
                        stats=question_stats(db,user)
                        page=Article._research_problematic(db,user,0,50,None,None)
                        print(f"А02.1_PG_QUEUE articles=1500 questions={stats['research_questions']} SQL={len(statements)} ms={(time.perf_counter()-start)*1000:.2f} page={len(page)}")
                        self.assertEqual(stats["research_articles"],1500)
                        self.assertEqual(stats["research_questions"],1600)
                        self.assertEqual(len(page),50)
                        self.assertLessEqual(len(statements),4)
                    finally:
                        sa.event.remove(target,"before_cursor_execute",listener)
            finally:
                target.dispose()
