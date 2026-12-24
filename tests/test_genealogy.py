"""Приёмка канонических родственников, научного порога и публичного интерфейса."""
import unittest
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import event, select

from components.models import (Article, ArticleProfile, ArticleCitation, AssertionEvidence,
    HistoricalAssertion, HistoricalAssertionGroup, HistoricalEntity, HistoricalRelation,
    HistoricalRelationEvidence, ResearchSource, User)
from services.genealogy import (MAX_NODES, MAX_EDGES, public_genealogy, public_person, search_people)
from services.genealogy_gedcom import render_gedcom
from services.historical_editor import command, choices
from services.historical_assertions import add_evidence, review_assertion
from services.historical_relations import public_entity_relations, sync_article_entity_relations
import test_public_routes_runtime as public_tests


class GenealogyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        public_tests.PublicRouteRuntimeTests.setUpClass()

    def setUp(self):
        self.fixture = public_tests.PublicRouteRuntimeTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.db = self.fixture.db
        self.author = User.create_user(self.db, "genealogy-editor", "gene-editor@example.test", "fixture-password")
        self.admin = User.create_user(self.db, "genealogy-admin", "gene-admin@example.test", "fixture-password", role="admin")
        self.root = self.person("Иоанн Исходный")
        self.source = ResearchSource(title="Метрическая книга", source_type="archive",
                                     fingerprint=uuid4().hex*2, archive_code="Ф. 1")
        self.db.add(self.source)
        self.db.flush()
        self.citation = ArticleCitation(source=self.source, article=self.root.primary_article, pages="27")
        self.db.add(self.citation)
        self.db.commit()

    def person(self, name, status="published", kind="person", owner=None):
        article = Article(title=name, slug=uuid4().hex, content="<p>Материал.</p>",
                          status=status, author=owner or self.author)
        row = HistoricalEntity(kind=kind, canonical_name=name, slug=uuid4().hex, primary_article=article)
        article.profile = ArticleProfile(kind="person" if kind=="person" else "temple", entity=row)
        self.db.add(row)
        self.db.flush()
        return row

    def add_claim(self, source, target, kind, status="confirmed", public=True,
                  origin=None, proof=True, character="supports", group_type="kinship"):
        origin = origin or source.primary_article
        relation = self.db.scalar(select(HistoricalRelation).where(
            HistoricalRelation.source_entity_id==source.id, HistoricalRelation.target_entity_id==target.id,
            HistoricalRelation.relation_type==kind))
        if relation is None:
            relation=HistoricalRelation(source_entity_id=source.id,target_entity_id=target.id,relation_type=kind)
            self.db.add(relation)
            self.db.flush()
            self.db.add(HistoricalRelationEvidence(relation_id=relation.id,origin_article_id=origin.id))
        group = HistoricalAssertionGroup(entity_id=source.id, assertion_type=group_type, fact_key=uuid4().hex)
        self.db.add(group)
        self.db.flush()
        assertion = HistoricalAssertion(group_id=group.id,value_kind="relation",value_text="Служебное значение",
            relation_id=relation.id, origin_article_id=origin.id, status=status, is_public=public,
            provenance="СЛУЖЕБНЫЙ-КОНТЕКСТ")
        self.db.add(assertion)
        self.db.flush()
        if proof:
            self.db.add(AssertionEvidence(assertion_id=assertion.id, source_id=self.source.id, character=character,
                article_citation_id=self.citation.id, locator="л. 27",
                quote="СЛУЖЕБНАЯ-ЦИТАТА", note="СЛУЖЕБНАЯ-ПОМЕТА"))
        self.db.flush()
        return relation, assertion

    def graph(self, depth=3):
        self.db.commit()
        return public_genealogy(self.db, public_person(self.db,self.root.slug), depth)

    def test_existing_editor_creates_reviewable_relation_preserves_provenance(self):
        father=self.person("Отец Маркер")
        church=self.person("Храм",kind="church")
        other=self.person("Закрытая персона",status="draft",owner=self.admin)
        self.db.commit()
        self.assertNotIn(church.id,{x["id"] for x in choices(
            self.db,self.author.id,self.root.primary_article_id,"person",q="Храм")["choices"]})
        params={"operation":"genealogy","entity_id":self.root.id,"target_id":father.id,
                "relation_type":"father_of","direction":"incoming"}
        data=command(self.db,self.author.id,self.root.primary_article_id,params)
        group=data["groups"][0]
        assertion_id=group["assertions"][0]["id"]
        relation_id=group["assertions"][0]["relation_id"]
        edge=self.db.get(HistoricalRelation,relation_id)
        self.assertEqual((edge.source_entity_id,edge.target_entity_id),(father.id,self.root.id))
        self.assertEqual(group["assertions"][0]["status"],"unreviewed")
        self.assertFalse(group["assertions"][0]["is_public"])
        self.assertEqual(self.graph().edges,())
        self.assertEqual(public_entity_relations(self.db,self.root.id),())
        again=command(self.db,self.author.id,self.root.primary_article_id,params)
        self.assertEqual(again["groups"][0]["editor_version"],group["editor_version"])
        self.assertEqual(self.db.query(HistoricalRelation).filter_by(relation_type="father_of").count(),1)
        self.assertEqual(self.db.query(HistoricalAssertion).filter_by(relation_id=relation_id).count(),1)
        with self.assertRaises(PermissionError):
            command(self.db,self.author.id,self.root.primary_article_id,{**params,"target_id":other.id})
        with self.assertRaises(PermissionError):
            command(self.db,self.author.id,self.root.primary_article_id,{**params,"target_id":church.id})
        with self.assertRaises(ValueError):
            command(self.db,self.author.id,self.root.primary_article_id,{**params,"target_id":self.root.id})
        proof=add_evidence(self.db,self.author.id,assertion_id,source_id=self.source.id,
                          article_citation_id=self.citation.id,character="supports")
        review_assertion(self.db,self.author.id,assertion_id,status="confirmed",public=True,
                         argument="Проверено",evidence_ids=[proof.id])
        graph=self.graph()
        self.assertEqual([p.name for p in graph.generations(ancestors=True)[0]],[father.canonical_name])
        sync_article_entity_relations(self.db,self.root.primary_article)
        self.db.commit()
        self.assertIsNotNone(self.db.get(HistoricalRelation,relation_id))
        self.assertEqual(len(self.graph().edges),1)
        # Симметричная связь не дублируется при создании с другой стороны.
        spouse={"operation":"genealogy","entity_id":self.root.id,"target_id":father.id,
                "relation_type":"spouse_of","direction":"outgoing"}
        command(self.db,self.author.id,self.root.primary_article_id,spouse)
        command(self.db,self.author.id,father.primary_article_id,{**spouse,"entity_id":father.id,"target_id":self.root.id})
        self.assertEqual(self.db.query(HistoricalRelation).filter_by(relation_type="spouse_of").count(),1)

    def test_public_graph_uses_proofs_and_statuses_not_legacy_or_hidden(self):
        father=self.person("Отец")
        grandfather=self.person("Дед")
        child=self.person("Ребёнок")
        spouse=self.person("Супруга")
        sibling=self.person("Сестра")
        godparent=self.person("Восприемник")
        uncertain=self.person("Возможный брат")
        beyond=self.person("Через спорную версию")
        refuted=self.person("Опровергнутая связь")
        private=self.person("Закрытое имя", status="draft")
        hidden_assertion=self.person("Скрытый вариант")
        bad_proof=self.person("Нет подтверждающего источника")
        self.add_claim(father,self.root,"father_of")
        self.add_claim(grandfather,father,"parent_of")
        self.add_claim(self.root,child,"parent_of")
        self.add_claim(self.root,spouse,"spouse_of")
        self.add_claim(self.root,sibling,"sibling_of")
        self.add_claim(godparent,self.root,"godparent_of")
        self.add_claim(self.root,uncertain,"sibling_of",status="tentative",character="indirect")
        self.add_claim(uncertain,beyond,"parent_of")
        self.add_claim(self.root,refuted,"spouse_of",status="refuted",character="refutes")
        self.add_claim(self.root,private,"parent_of")
        self.add_claim(self.root,hidden_assertion,"parent_of",public=False)
        self.add_claim(self.root,bad_proof,"parent_of",character="context")
        legacy=self.person("Нетипизированная связь")
        self.add_claim(self.root,legacy,"relative")
        graph=self.graph()
        self.assertEqual([[p.name for p in g] for g in graph.generations(ancestors=True)],[["Отец"],["Дед"]])
        self.assertEqual([[p.name for p in g] for g in graph.generations(ancestors=False)],[["Ребёнок"]])
        self.assertEqual(len(graph.path(grandfather.id)),2)
        self.assertEqual(len(graph.path(spouse.id)),1)
        self.assertEqual(graph.path(self.root.id),())
        self.assertIsNone(graph.path(uncertain.id))
        self.assertIsNone(graph.path(refuted.id))
        self.assertEqual([e.status for e in graph.edges if e.target==uncertain.id],["tentative"])
        self.assertEqual([e.status for e in graph.edges if e.target==refuted.id],["refuted"])
        for person in (beyond,private,hidden_assertion,bad_proof,legacy):
            self.assertNotIn(person.id,graph.people)
        self.assertEqual(search_people(self.db,"Закрытое"),())
        self.assertEqual(search_people(self.db,"%"),())
        exported=render_gedcom(graph).decode("utf-8-sig")
        self.assertIn("2 VERS 7.0",exported)
        self.assertIn("2 ROLE GODP",exported)
        self.assertIn("1 MARR Y",exported)
        self.assertIn("1 CHIL @I",exported)
        self.assertIn("1 SOUR @S",exported)
        self.assertIn("Метрическая книга",exported)
        self.assertNotIn("Возможный брат",exported)
        self.assertNotIn("Опровергнутая связь",exported)
        self.assertNotIn("СЛУЖЕБН",exported)
        # Отзыв точной ссылки при продолжающейся публичности источника.
        self.db.delete(self.citation)
        self.db.commit()
        self.assertEqual(self.graph().edges,())

    def test_conflicting_parents_and_cycles_do_not_produce_lineage(self):
        parent=self.person("Отец первый")
        alternate=self.person("Отец второй")
        self.add_claim(parent,self.root,"father_of")
        self.add_claim(alternate,self.root,"father_of")
        # Конкурирующий родитель найден даже при запросе глубины 1 от родителя.
        graph=public_genealogy(self.db,public_person(self.db,parent.slug),1)
        self.assertEqual(graph.edges[0].status,"conflict")
        self.assertIsNone(graph.path(self.root.id))
        cycle_a=self.person("Цикл A")
        cycle_b=self.person("Цикл B")
        self.add_claim(self.root,cycle_a,"parent_of")
        self.add_claim(cycle_a,cycle_b,"parent_of")
        self.add_claim(cycle_b,self.root,"parent_of")
        graph=self.graph()
        self.assertEqual(graph.generations(ancestors=True),())
        self.assertEqual(graph.generations(ancestors=False),())
        self.assertTrue(all(not edge.confirmed for edge in graph.edges))
        self.assertNotIn("1 CHIL",render_gedcom(graph).decode("utf-8-sig"))

    def test_http_tree_search_print_gedcom_no_store_and_revocation(self):
        father=self.person("Отец Генеалогический")
        private=self.person("Закрытый маркер",status="draft")
        relation,assertion=self.add_claim(father,self.root,"father_of")
        self.db.commit()
        url=self.fixture._url("public.person_genealogy",entity_slug=self.root.slug)
        page=self.fixture._get(url)
        self.assertEqual(page.status_code,200)
        self.assertEqual(page.headers["Cache-Control"],"no-store")
        self.assertIn("noindex",page.headers["X-Robots-Tag"])
        self.assertEqual(page.get_data(as_text=True).count('name="robots"'),1)
        body=page.get_data(as_text=True)
        for marker in ("Предки","Потомки","Отец Генеалогический","Метрическая книга","Скачать GEDCOM","Печать"):
            self.assertIn(marker,body)
        self.assertNotIn("СЛУЖЕБН",body)
        self.assertEqual(self.fixture._get(url+"?target="+father.slug).status_code,200)
        self.assertIn("кратчайшая найденная цепочка",self.fixture._get(url+"?target="+father.slug).get_data(as_text=True))
        self.assertEqual(self.fixture._get(url+"?target="+private.slug).status_code,404)
        self.assertEqual(self.fixture._get(url+"?depth=6").status_code,400)
        hidden=self.fixture._url("public.person_genealogy",entity_slug=private.slug)
        self.assertEqual(self.fixture._get(hidden).status_code,404)
        download=self.fixture._url("public.person_genealogy_gedcom",entity_slug=self.root.slug)
        resp=self.fixture._get(download)
        self.assertEqual(resp.status_code,200)
        self.assertIn("attachment",resp.headers["Content-Disposition"])
        self.assertIn("Отец Генеалогический",resp.data.decode("utf-8-sig"))
        self.db.get(HistoricalAssertion,assertion.id).is_public=False
        self.db.commit()
        self.assertNotIn("Отец Генеалогический",self.fixture._get(url).get_data(as_text=True))
        self.assertNotIn("Отец Генеалогический",self.fixture._get(download).data.decode("utf-8-sig"))

    def test_gedcom_cross_references_and_no_inferred_marriage(self):
        import re
        # Штатный экспорт не превращает значения имени/библиографии в теги.
        self.root.canonical_name="@Учебная / персона\n0 TRLR"
        parent1=self.person("Первый родитель")
        parent2=self.person("Второй родитель")
        self.add_claim(parent1,self.root,"father_of")
        self.add_claim(parent2,self.root,"mother_of")
        graph=self.graph()
        output=render_gedcom(graph).decode("utf-8-sig")
        lines=output.splitlines()
        self.assertIn("1 NAME @@Учебная ／ персона 0 TRLR",lines)
        self.assertEqual(lines.count("0 TRLR"),1)
        self.assertNotIn("1 MARR Y",lines)
        self.assertEqual(len([line for line in lines if line.endswith(" FAM")]),2)
        records={match.group(1) for line in lines if (match:=re.match(r"0 (@[IFS]\d+@) (INDI|FAM|SOUR)$",line))}
        pointers={match.group(1) for line in lines if (match:=re.match(r"[123] (?:HUSB|WIFE|CHIL|FAMS|FAMC|ASSO|SOUR) (@[IFS]\d+@)$",line))}
        self.assertLessEqual(pointers,records)
        self.assertEqual(len(graph.tree_layout()["paths"]),2)
        self.assertEqual(len(graph.tree_layout()["nodes"]),3)
        # Отзыв конкретного доказательства не трактуется как вывод нового брака.
        self.assertNotIn("1 SEX",output)

    def test_bounded_graph_queries_and_oversized_proof_batch(self):
        from services import genealogy
        for n in range(12):
            other=self.person("Брат "+str(n))
            self.add_claim(self.root,other,"sibling_of")
        self.db.commit()
        queries=[]
        def count(conn,cursor,statement,parameters,context,executemany):
            queries.append(statement)
        event.listen(self.fixture.engine,"before_cursor_execute",count)
        try:
            with patch.object(genealogy,"MAX_NODES",5), patch.object(genealogy,"MAX_EDGES",4):
                graph=self.graph(3)
            self.assertTrue(graph.incomplete)
            self.assertLessEqual(len(graph.people),5)
            self.assertLessEqual(len(graph.edges),4)
            self.assertLessEqual(len(queries),25)
        finally:
            event.remove(self.fixture.engine,"before_cursor_execute",count)
        from services.public_historical_assertions import public_relation_claims
        ids=[r.id for r in self.db.scalars(select(HistoricalRelation))]
        self.assertEqual(public_relation_claims(self.db,ids,max_assertions=2),({},True))
        self.assertEqual(public_relation_claims(self.db,ids,max_evidence=2),({},True))
        self.assertLessEqual(len(graph.people),MAX_NODES)
        self.assertLessEqual(len(graph.edges),MAX_EDGES)
