import unittest
from urllib.parse import urlencode

import test_search_structured as structured_tests
from components.models import EventCitation, ResearchSource
from services.historical_relations import add_relation_evidence
from services.structured_search import structured_search_public_entities


class SearchEvidenceRuntimeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        structured_tests.StructuredSearchRuntimeTests.setUpClass()

    def setUp(self):
        self.case = structured_tests.StructuredSearchRuntimeTests(
            methodName="test_kind_period_place_and_event_type_find_exact_fact"
        )
        self.case.setUp()

        self.source = ResearchSource(
            source_type="archive",
            title="Государственный архив Воронежской области",
            archive_code="Ф. И-84. Оп. 1. Д. 12",
            url="https://archive.example.test/digital-copy",
            fingerprint="search-evidence-public-source",
        )
        self.case.fixture.db.add(self.source)
        self.case.fixture.db.flush()
        self.case.public_event.citations.append(
            EventCitation(
                source=self.source,
                pages="45–46",
                quote="В 1893 году определён к служению при Покровском храме.",
                note="Клировая ведомость",
                position=0,
            )
        )

        add_relation_evidence(
            self.case.fixture.db,
            source_entity_id=self.case.person.id,
            target_entity_id=self.case.church.id,
            relation_type="served_at",
            origin_article_id=self.case.fixture.article.id,
            note="Каноническая связь подтверждена опубликованным материалом",
            evidence_text="Служил при Покровском храме.",
        )
        add_relation_evidence(
            self.case.fixture.db,
            source_entity_id=self.case.person.id,
            target_entity_id=self.case.church.id,
            relation_type="associated_with",
            origin_article_id=self.case.fixture.draft.id,
            note="СКРЫТОЕ ЧЕРНОВОЕ ПОДТВЕРЖДЕНИЕ",
            evidence_text="СКРЫТЫЙ ЧЕРНОВОЙ ФРАГМЕНТ",
        )
        self.case.fixture.db.commit()

    def tearDown(self):
        self.case.tearDown()

    def _search(self, params):
        url = self.case.fixture._url("public.search") + "?" + urlencode(params)
        return self.case.fixture._get(url)

    def test_structured_result_keeps_direct_event_source_and_only_public_relation_evidence(self):
        rows = structured_search_public_entities(
            self.case.fixture.db,
            kind="person",
            event_type="service",
            year_from=1890,
            year_to=1899,
            place_entity_id=self.case.church.id,
        )

        self.assertEqual(len(rows), 1)
        event = rows[0].events[0]
        self.assertEqual(event.citations[0].source.title, self.source.title)
        self.assertEqual(event.citations[0].pages, "45–46")
        self.assertEqual(
            [item.relation.relation_type for item in rows[0].relations],
            ["served_at"],
        )
        self.assertEqual(
            rows[0].relations[0].evidence[0].origin_article.status,
            "published",
        )

    def test_search_page_explains_event_source_origin_and_public_relation(self):
        response = self._search({
            "kind": "person",
            "event_type": "service",
            "year_from": "1890",
            "year_to": "1899",
            "place": str(self.case.church.id),
        })
        self.assertEqual(response.status_code, 200, response.data[:500])
        body = response.get_data(as_text=True)

        self.assertIn("Почему найдено", body)
        self.assertIn("Государственный архив Воронежской области", body)
        self.assertIn("Ф. И-84. Оп. 1. Д. 12", body)
        self.assertIn("45–46", body)
        self.assertIn("Клировая ведомость", body)
        self.assertIn("В 1893 году определён к служению при Покровском храме.", body)
        self.assertIn("Цифровая копия", body)
        self.assertIn("Публикация:", body)
        self.assertIn(self.case.fixture.article.title, body)
        self.assertIn("Дополнительная каноническая связь", body)
        self.assertIn("Служил в", body)
        self.assertIn("Каноническая связь подтверждена опубликованным материалом", body)
        self.assertIn("Служил при Покровском храме.", body)
        self.assertNotIn("СКРЫТОЕ ЧЕРНОВОЕ ПОДТВЕРЖДЕНИЕ", body)
        self.assertNotIn("СКРЫТЫЙ ЧЕРНОВОЙ ФРАГМЕНТ", body)

    def test_relation_is_not_used_as_period_proof_without_selected_place(self):
        rows = structured_search_public_entities(
            self.case.fixture.db,
            kind="person",
            event_type="service",
            year_from=1890,
            year_to=1899,
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].relations, ())
        self.assertEqual(rows[0].events[0].citations[0].source.id, self.source.id)

    def test_event_without_direct_citation_does_not_borrow_other_event_source(self):
        response = self._search({
            "kind": "person",
            "event_type": "appointment",
            "year_from": "1888",
            "year_to": "1888",
            "place": str(self.case.church.id),
        })
        self.assertEqual(response.status_code, 200, response.data[:500])
        body = response.get_data(as_text=True)

        self.assertIn("Назначение в Покровский храм", body)
        self.assertIn("Почему найдено", body)
        self.assertIn("отдельная ссылка на исследовательский источник пока не прикреплена", body)
        self.assertNotIn("Государственный архив Воронежской области", body)
        self.assertNotIn("Клировая ведомость", body)


if __name__ == "__main__":
    unittest.main()
