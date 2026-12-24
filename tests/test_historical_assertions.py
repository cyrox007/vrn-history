import unittest

from sqlalchemy import create_engine, event, select, delete
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError

from components.models import (Article, User, HistoricalEntity, HistoricalEvent,
    HistoricalEventParticipant, HistoricalRelation, HistoricalRelationEvidence,
    ResearchSource, ArticleCitation, EventCitation, HistoricalAssertion, AssertionDecision, AssertionLink, AssertionEvidence)
from database import Base
from services.historical_assertions import (
    create_group, create_assertion, add_evidence, review_assertion,
    link_alternatives, list_groups, list_links, list_decisions, link_relation_source,
)


class HistoricalAssertionsTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        @event.listens_for(self.engine, "connect")
        def enable_fk(conn, record):
            conn.isolation_level = None
            conn.execute("PRAGMA foreign_keys=ON")
        @event.listens_for(self.engine, "begin")
        def explicit_begin(conn):
            conn.exec_driver_sql("BEGIN")
        Base.metadata.create_all(self.engine)
        self.db = Session(self.engine)
        self.admin = self.user("admin", "admin")
        self.editor = self.user("editor", "editor")
        self.other = self.user("other", "editor")
        self.article = Article(title="Старая статья", slug="old", content="<p>Исходный HTML</p>",
                               status="published", author_id=self.editor.id)
        self.db.add(self.article)
        self.db.flush()
        self.entity = HistoricalEntity(kind="person", canonical_name="Иоанн", slug="john", primary_article_id=self.article.id)
        self.source = ResearchSource(title="Ведомости", source_type="publication", fingerprint="a"*64)
        self.second_source = ResearchSource(title="Архив", source_type="archive", fingerprint="b"*64)
        self.db.add_all([self.entity, self.source, self.second_source])
        self.db.flush()
        self.citation = ArticleCitation(article_id=self.article.id, source_id=self.source.id, pages="31")
        self.db.add_all([self.citation, ArticleCitation(article_id=self.article.id, source_id=self.second_source.id, pages="2")])
        self.db.commit()

    def user(self, name, role):
        row = User(username=name, email=name+"@example.test", hash_password="fixture", role=role, user_data={})
        self.db.add(row)
        self.db.flush()
        return row

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def group(self, typ="birth_date", fact="birth"):
        return create_group(self.db,self.editor.id,self.entity.id,typ,fact)

    def test_alternatives_sources_history_visibility_and_old_article(self):
        group = self.group()
        a = create_assertion(self.db,self.editor.id,group.id,value_kind="date",
                date={"date_qualifier":"exact","start_year":1891},origin_article_id=self.article.id,provenance="Профиль")
        b = create_assertion(self.db,self.editor.id,group.id,value_kind="date",
                date={"date_qualifier":"circa","start_year":1892,"date_original":"ок. 1892"})
        self.assertIsNone(a.start_month)
        self.assertIsNone(a.start_day)
        self.assertEqual(a.status,"unreviewed")
        self.assertFalse(a.is_public)
        e = add_evidence(self.db,self.editor.id,a.id,source_id=self.source.id,
                character="supports",article_citation_id=self.citation.id,locator="с. 31",quote="1891")
        add_evidence(self.db,self.editor.id,a.id,source_id=self.second_source.id,character="refutes")
        e2 = add_evidence(self.db,self.editor.id,b.id,source_id=self.source.id,character="supports")
        link_alternatives(self.db,self.editor.id,a.id,b.id,"contradiction",note="Две даты")
        review_assertion(self.db,self.editor.id,a.id,status="confirmed",primary=True,
                         argument="Сверено",evidence_ids=[e.id])
        self.assertFalse(a.is_public)
        review_assertion(self.db,self.editor.id,b.id,status="disputed",primary=True,public=True,
                         argument="Альтернатива",revision_reason="Новый источник",evidence_ids=[e2.id])
        self.assertFalse(a.is_primary)
        self.assertTrue(b.is_primary)
        self.assertTrue(b.is_public)
        history = list_decisions(self.db,self.editor.id,a.id)
        self.assertEqual(len(history),2)
        self.assertEqual(history[0].previous_status,"unreviewed")
        self.assertEqual(history[0].new_status,"confirmed")
        self.assertEqual(history[0].evidence_snapshot[0]["locator"],"с. 31")
        self.assertEqual(history[1].previous_primary,True)
        self.assertEqual(history[1].new_primary,False)
        self.assertTrue(all(item["assertion_id"]==a.id for item in history[1].evidence_snapshot))
        self.assertEqual(history[1].transition_context["basis_assertion_id"],b.id)
        self.assertEqual(list_links(self.db,self.editor.id,group.id)[0].kind,"contradiction")
        self.db.commit()
        self.assertEqual(self.db.get(Article,self.article.id).content,"<p>Исходный HTML</p>")
        self.assertEqual(self.db.query(ResearchSource).count(),2)
        self.assertEqual(len(list_groups(self.db,self.editor.id,self.entity.id)[0].assertions),2)
        self.assertEqual(self.db.get(ArticleCitation,self.citation.id).pages,"31")

    def test_date_precision_validation_and_types(self):
        group = self.group()
        for value in [
            {"date_qualifier":"unknown","date_original":"неизвестно"},
            {"date_qualifier":"exact","start_year":1900,"start_month":2},
            {"date_qualifier":"exact","start_year":1900,"start_month":2,"start_day":29,"calendar_style":"julian"},
            {"date_qualifier":"between","start_year":1900,"end_year":1904},
            {"date_qualifier":"before","start_year":1907},
        ]:
            row = create_assertion(self.db,self.editor.id,group.id,value_kind="date",date=value)
            for key, expected in value.items():
                self.assertEqual(getattr(row,key),expected)
        for value in [
            {"date_qualifier":"exact","start_year":1900,"start_month":2,"start_day":29,"calendar_style":"gregorian"},
            {"date_qualifier":"exact","start_year":1900,"start_day":1},
            {"date_qualifier":"between","start_year":1905,"end_year":1904},
            {"date_qualifier":"unknown","start_year":1900},
        ]:
            with self.assertRaises(ValueError):
                create_assertion(self.db,self.editor.id,group.id,value_kind="date",date=value)
        names = self.group("name","variants")
        a = create_assertion(self.db,self.editor.id,names.id,value_kind="text",value_text="Иоанн")
        b = create_assertion(self.db,self.editor.id,names.id,value_kind="text",value_text="Иван")
        self.assertEqual(list_links(self.db,self.editor.id,names.id),[])
        link_alternatives(self.db,self.editor.id,a.id,b.id,"variant")
        self.assertEqual(list_links(self.db,self.editor.id,names.id)[0].kind,"variant")

    def test_provenance_event_and_relation_reuse(self):
        related_article=Article(title="Пётр",slug="peter-article",content="<p>Пётр</p>",status="draft",author_id=self.editor.id)
        self.db.add(related_article);self.db.flush()
        related = HistoricalEntity(kind="person",canonical_name="Пётр",slug="peter",primary_article_id=related_article.id)
        existing = HistoricalEvent(event_type="ordination", title="Рукоположение", date_qualifier="exact",start_year=1901, origin_article_id=self.article.id)
        self.db.add_all([related,existing])
        self.db.flush()
        self.db.add(HistoricalEventParticipant(event_id=existing.id,entity_id=self.entity.id))
        link = HistoricalRelation(source_entity_id=self.entity.id,target_entity_id=related.id,relation_type="parent")
        cite = EventCitation(event_id=existing.id,source_id=self.source.id,pages="2")
        self.db.add_all([link,cite])
        self.db.flush()
        old = HistoricalRelationEvidence(relation_id=link.id,origin_article_id=self.article.id,evidence_text="Текст")
        self.db.add(old)
        self.db.flush()
        self.assertIsNone(old.source_id)
        link_relation_source(self.db,self.editor.id,old.id,source_id=self.source.id,article_citation_id=self.citation.id)
        self.assertEqual(old.source_id,self.source.id)
        ag = self.group("ordination","ordination-first")
        a = create_assertion(self.db,self.editor.id,ag.id,value_kind="event",reference_id=existing.id,value_text="Рукоположение 1901")
        add_evidence(self.db,self.editor.id,a.id,source_id=self.source.id,event_citation_id=cite.id,character="indirect")
        rg = self.group("kinship","parent")
        b = create_assertion(self.db,self.editor.id,rg.id,value_kind="relation",reference_id=link.id,value_text="Родитель Пётр")
        self.assertEqual(b.relation_id,link.id)
        self.assertEqual(self.db.query(HistoricalEvent).count(),1)
        self.assertEqual(self.db.query(HistoricalRelation).count(),1)
        self.assertEqual(self.db.get(HistoricalRelationEvidence,old.id).evidence_text,"Текст")

    def test_acl_and_failed_commands_are_atomic(self):
        group = self.group()
        a = create_assertion(self.db,self.editor.id,group.id,value_kind="date",date={"date_qualifier":"exact","start_year":1891})
        for actor in (self.other.id,None):
            with self.assertRaises(PermissionError):
                list_groups(self.db,actor,self.entity.id)
            with self.assertRaises(PermissionError):
                review_assertion(self.db,actor,a.id,status="tentative",argument="нет")
        with self.assertRaises(ValueError):
            add_evidence(self.db,self.admin.id,a.id,source_id=self.second_source.id,article_citation_id=self.citation.id,character="supports")
        with self.assertRaises(ValueError):
            review_assertion(self.db,self.admin.id,a.id,status="confirmed",argument="нет источника")
        self.assertEqual(self.db.query(AssertionDecision).count(),0)
        self.assertEqual(a.status,"unreviewed")
        self.assertEqual(a.evidence,[])
        with self.assertRaises(IntegrityError):
            create_group(self.db,self.admin.id,self.entity.id,"birth_date","birth")
        self.assertEqual(len(list_groups(self.db,self.admin.id,self.entity.id)),1)
        # Родительская транзакция остаётся под контролем вызывающего кода.
        self.db.commit()
        review_assertion(self.db,self.admin.id,a.id,status="tentative",argument="Проба")
        self.db.rollback()
        self.assertEqual(self.db.get(HistoricalAssertion,a.id).status,"unreviewed")

    def test_retargeted_exact_citation_is_not_direct_evidence(self):
        # Обычный доступ к старому источнику сохраняется независимо от точной ссылки.
        another_article = Article(title="Другая статья", slug="other-citation-article",
                                  content="<p>Другая ссылка</p>", status="published",
                                  author_id=self.other.id)
        origin_event = HistoricalEvent(event_type="ordination", title="Точное событие",
                                       date_qualifier="unknown", origin_article_id=self.article.id)
        other_event = HistoricalEvent(event_type="ordination", title="Другое событие",
                                      date_qualifier="unknown", origin_article_id=self.article.id)
        self.db.add_all([another_article, origin_event, other_event]); self.db.flush()
        self.db.add_all([
            ArticleCitation(article_id=another_article.id, source_id=self.source.id, pages="32"),
            EventCitation(event_id=other_event.id, source_id=self.source.id, pages="33"),
            HistoricalEventParticipant(event_id=origin_event.id, entity_id=self.entity.id),
            HistoricalEventParticipant(event_id=other_event.id, entity_id=self.entity.id),
        ])
        event_citation = EventCitation(event_id=origin_event.id, source_id=self.source.id, pages="31")
        self.db.add(event_citation); self.db.flush()
        group = self.group()
        for scope, citation in (("article", self.citation), ("event", event_citation)):
            with self.subTest(scope=scope):
                claim = create_assertion(self.db, self.editor.id, group.id, value_kind="text",
                                         value_text=scope, origin_article_id=self.article.id)
                evidence = add_evidence(self.db, self.editor.id, claim.id, source_id=self.source.id,
                                        character="supports", quote="Исходная цитата " + scope,
                                        **{scope + "_citation_id": citation.id})
                direct = add_evidence(self.db, self.editor.id, claim.id, source_id=self.source.id,
                                      character="context", quote="Прямое доказательство")
                review_assertion(self.db, self.editor.id, claim.id, argument="Исходное решение",
                                 evidence_ids=[evidence.id])
                self.db.commit()
                citation.source_id = self.second_source.id
                self.db.commit()
                editor_view = next(a for a in list_groups(self.db,self.editor.id,self.entity.id)[0].assertions
                                   if a.id==claim.id)
                self.assertIsNone(next(e for e in editor_view.evidence if e.id==evidence.id).quote)
                self.assertEqual(next(e for e in editor_view.evidence if e.id==direct.id).quote,
                                 "Прямое доказательство")
                count = self.db.query(AssertionDecision).count()
                with self.assertRaises(PermissionError):
                    review_assertion(self.db, self.editor.id, claim.id, status="confirmed",
                                     primary=True, argument="Недопустимый обход", evidence_ids=[evidence.id])
                self.assertEqual(self.db.query(AssertionDecision).count(), count)
                self.assertEqual(claim.status, "unreviewed")
                self.assertFalse(claim.is_primary)
                self.assertEqual(evidence.source_id,self.source.id)
                self.assertEqual(evidence.citation_scope,scope)
                admin_view = next(a for a in list_groups(self.db,self.admin.id,self.entity.id)[0].assertions
                                  if a.id==claim.id)
                historical = next(e for e in admin_view.evidence if e.id==evidence.id)
                self.assertEqual(historical.quote,"Исходная цитата " + scope)
                self.assertFalse(historical.admissible)
                with self.assertRaises(PermissionError):
                    review_assertion(self.db,self.admin.id,claim.id,argument="Администратор не исправляет привязку",
                                     evidence_ids=[evidence.id])
                review_assertion(self.db,self.editor.id,claim.id,argument="Действительное прямое свидетельство",
                                 evidence_ids=[direct.id])
                self.assertEqual(self.db.query(AssertionDecision).count(),count+1)
                self.db.commit()

    def test_unknown_provenance_never_admits_even_admin(self):
        group=self.group()
        claim=create_assertion(self.db,self.editor.id,group.id,value_kind="text",value_text="Неустановленное")
        proof=AssertionEvidence(assertion_id=claim.id,source_id=self.source.id,character="supports",
                                citation_scope="unknown",quote="Историческое свидетельство")
        self.db.add(proof);self.db.flush()
        for actor in (self.editor.id,self.admin.id):
            record=list_groups(self.db,actor,self.entity.id)[0].assertions[0].evidence[0]
            self.assertFalse(record.admissible)
            self.assertEqual(record.quote,"Историческое свидетельство" if actor==self.admin.id else None)
            with self.assertRaises(PermissionError):
                review_assertion(self.db,actor,claim.id,status="confirmed",argument="Недопустимо",
                                 evidence_ids=[proof.id])
        self.assertEqual(self.db.query(AssertionDecision).count(),0)
        self.assertEqual(claim.status,"unreviewed")

    def test_direct_evidence_loses_access_without_changing_provenance(self):
        article=Article(title="Другой владелец",slug="direct-r01",status="published",
                        content="<p>Источник</p>",author_id=self.other.id)
        source=ResearchSource(title="Прямой источник",source_type="archive",fingerprint="c"*64)
        self.db.add_all([article,source]);self.db.flush()
        self.db.add(ArticleCitation(article_id=article.id,source_id=source.id,pages="2"));self.db.flush()
        group=self.group()
        claim=create_assertion(self.db,self.editor.id,group.id,value_kind="text",value_text="Вариант")
        proof=add_evidence(self.db,self.editor.id,claim.id,source_id=source.id,character="supports")
        article.status="draft";self.db.flush()
        with self.assertRaises(PermissionError):
            review_assertion(self.db,self.editor.id,claim.id,status="confirmed",argument="Нет доступа",
                             evidence_ids=[proof.id])
        self.assertEqual(proof.citation_scope,"source")
        self.assertEqual(self.db.query(AssertionDecision).count(),0)
        review_assertion(self.db,self.admin.id,claim.id,status="confirmed",argument="Доступ администратора",
                         evidence_ids=[proof.id])
        self.assertEqual(self.db.query(AssertionDecision).count(),1)

    def test_batch_evidence_reads_do_not_grow_per_assertion(self):
        g = self.group()
        def add(i):
            a = create_assertion(self.db,self.editor.id,g.id,value_kind="text",value_text=str(i))
            add_evidence(self.db,self.editor.id,a.id,source_id=self.source.id,character="context")
        add(0)
        editor, entity = self.editor.id, self.entity.id
        self.db.commit()
        def count():
            statements = []
            def listener(*args):
                statements.append(args[2])
            self.db.expire_all()
            event.listen(self.engine,"before_cursor_execute",listener)
            try:
                result = list_groups(self.db,editor,entity)
                for a in result[0].assertions:
                    for e in a.evidence:
                        self.assertEqual(e.source.title,"Ведомости")
                    list(a.decisions)
                return len(statements)
            finally:
                event.remove(self.engine,"before_cursor_execute",listener)
        one = count()
        for i in range(1,21):
            add(i)
        self.db.commit()
        self.assertEqual(count(),one)

    def test_closed_citations_are_not_visible_to_other_editors(self):
        article = Article(title="Чужой черновик", slug="private", status="draft",
                          content="Закрытый текст", author_id=self.other.id)
        source = ResearchSource(title="Закрытый источник", source_type="publication", fingerprint="c"*64)
        self.db.add_all([article, source])
        self.db.flush()
        citation = ArticleCitation(article_id=article.id, source_id=source.id, pages="99")
        shared = ArticleCitation(article_id=article.id, source_id=self.source.id, pages="100")
        self.db.add_all([citation, shared])
        self.db.flush()
        group = self.group()
        a = create_assertion(self.db,self.editor.id,group.id,value_kind="text",value_text="Факт")
        for source_id, citation_id in [(source.id,None),(source.id,citation.id),(self.source.id,shared.id)]:
            with self.assertRaises(PermissionError):
                add_evidence(self.db,self.editor.id,a.id,source_id=source_id,article_citation_id=citation_id,character="context")
        with self.assertRaises(PermissionError):
            create_assertion(self.db,self.editor.id,group.id,value_kind="text",value_text="Факт",origin_article_id=article.id)
        hidden_event = HistoricalEvent(event_type="ordination", title="Закрытое событие", date_qualifier="unknown", origin_article_id=article.id)
        self.db.add(hidden_event)
        self.db.flush()
        self.db.add(HistoricalEventParticipant(event_id=hidden_event.id,entity_id=self.entity.id))
        event_citation = EventCitation(event_id=hidden_event.id,source_id=self.source.id,pages="101")
        self.db.add(event_citation)
        self.db.flush()
        with self.assertRaises(PermissionError):
            add_evidence(self.db,self.editor.id,a.id,source_id=self.source.id,event_citation_id=event_citation.id,character="context")
        hidden_shared=add_evidence(self.db,self.admin.id,a.id,source_id=self.source.id,article_citation_id=shared.id,character="context")
        with self.assertRaises(PermissionError):
            review_assertion(self.db,self.editor.id,a.id,status="tentative",argument="Нет доступа",evidence_ids=[hidden_shared.id])
        article.status = "published"
        self.db.flush()
        e = add_evidence(self.db,self.editor.id,a.id,source_id=source.id,article_citation_id=citation.id,character="context")
        self.assertEqual(e.source_id,source.id)
        article.status = "draft"
        self.db.flush()
        read = list_groups(self.db,self.editor.id,self.entity.id)[0].assertions[0].evidence
        closed = next(item for item in read if item.id==e.id)
        self.assertIsNone(closed.article_citation)
        self.assertIsNone(closed.source)
        shared_read=next(item for item in read if item.id==hidden_shared.id)
        self.assertIsNone(shared_read.article_citation)
        self.assertEqual(shared_read.source.id,self.source.id)
        with self.assertRaises(PermissionError):
            review_assertion(self.db,self.editor.id,a.id,status="tentative",argument="Нет доступа",evidence_ids=[e.id])
        read = list_groups(self.db,self.admin.id,self.entity.id)[0].assertions[0].evidence
        self.assertEqual(next(item for item in read if item.id==e.id).article_citation.pages,"99")

    def test_deleted_exact_reference_does_not_elevate_editor_access(self):
        survivor=ArticleCitation(article_id=self.article.id,source_id=self.source.id,pages="32")
        self.db.add(survivor);self.db.flush()
        group=self.group()
        a=create_assertion(self.db,self.editor.id,group.id,value_kind="text",value_text="Факт")
        exact=add_evidence(self.db,self.editor.id,a.id,source_id=self.source.id,character="supports",
            article_citation_id=self.citation.id,quote="Точный закрытый текст")
        direct=add_evidence(self.db,self.editor.id,a.id,source_id=self.source.id,character="supports",
            quote="Явное прямое свидетельство")
        review_assertion(self.db,self.editor.id,a.id,status="confirmed",
            argument="Сверено до удаления",evidence_ids=[exact.id])
        self.db.delete(self.citation);self.db.flush();self.db.expire(exact)
        self.assertEqual(exact.citation_scope,"article")
        self.assertIsNone(exact.article_citation_id)
        evidence=list_groups(self.db,self.editor.id,self.entity.id)[0].assertions[0].evidence
        old=next(item for item in evidence if item.id==exact.id)
        self.assertIsNone(old.quote)
        self.assertEqual(next(item for item in evidence if item.id==direct.id).quote,"Явное прямое свидетельство")
        history=list_decisions(self.db,self.editor.id,a.id)
        self.assertNotIn("Точный закрытый текст",str(history[0].evidence_snapshot))
        with self.assertRaises(PermissionError):
            review_assertion(self.db,self.editor.id,a.id,argument="Недопустимый обход",evidence_ids=[exact.id])
        admin_evidence=list_groups(self.db,self.admin.id,self.entity.id)[0].assertions[0].evidence
        self.assertEqual(next(item for item in admin_evidence if item.id==exact.id).quote,"Точный закрытый текст")
        self.assertFalse(next(item for item in admin_evidence if item.id==exact.id).admissible)
        with self.assertRaises(PermissionError):
            review_assertion(self.db,self.admin.id,a.id,argument="Недопустимый обход",evidence_ids=[exact.id])
        self.assertEqual(self.db.query(AssertionDecision).count(),1)
        self.assertEqual(a.status,"confirmed")

    def test_link_group_date_order_and_citation_retarget(self):
        g1 = self.group()
        g2 = self.group("name","second")
        a = create_assertion(self.db,self.editor.id,g1.id,value_kind="text",value_text="Первый")
        b = create_assertion(self.db,self.editor.id,g2.id,value_kind="text",value_text="Второй")
        with self.assertRaises(ValueError):
            link_alternatives(self.db,self.editor.id,a.id,b.id,"alternative")
        with self.assertRaises(IntegrityError), self.db.begin_nested():
            self.db.add(AssertionLink(group_id=g1.id,left_id=a.id,right_id=b.id,kind="alternative"))
            self.db.flush()
        with self.assertRaises(IntegrityError), self.db.begin_nested():
            self.db.add(HistoricalAssertion(group_id=g1.id,value_kind="date",
                        date_qualifier="between",start_year=1901,end_year=1900))
            self.db.flush()
        e = add_evidence(self.db,self.editor.id,a.id,source_id=self.source.id,
                         article_citation_id=self.citation.id,character="context",quote="Исходный текст")
        self.citation.source_id = self.second_source.id
        self.db.flush()
        self.db.expire(e)
        self.assertIsNone(e.article_citation)
        self.assertEqual(e.source_id,self.source.id)
        self.db.delete(self.citation)
        self.db.flush()
        self.db.expire(e)
        self.assertIsNone(e.article_citation_id)
        self.assertEqual(e.quote,"Исходный текст")
        with self.assertRaises(IntegrityError), self.db.begin_nested():
            self.db.execute(delete(ResearchSource).where(ResearchSource.id == self.source.id))
