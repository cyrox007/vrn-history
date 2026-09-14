import unittest
from types import SimpleNamespace
from urllib.parse import urlencode

import test_search_structured as structured_tests
from services.historical_query import interpret_historical_query


class HistoricalQueryInterpreterTests(unittest.TestCase):
    def test_service_place_and_decade_are_interpreted_without_guessing(self):
        church = SimpleNamespace(id=17, canonical_name="Покровский храм")
        result = interpret_historical_query(
            "кто служил в Покровском храме в 1890-х",
            [church],
        )

        self.assertEqual(result.kind, "person")
        self.assertEqual(result.event_type, "service")
        self.assertEqual((result.year_from, result.year_to), (1890, 1899))
        self.assertEqual(result.place_entity_id, 17)
        self.assertEqual(result.place_label, "Покровский храм")
        self.assertTrue(result.recognized)

    def test_exact_year_and_event_are_supported(self):
        result = interpret_historical_query(
            "кто был назначен в Покровском храме в 1888 году",
            [SimpleNamespace(id=3, canonical_name="Покровский храм")],
        )
        self.assertEqual(result.event_type, "appointment")
        self.assertEqual((result.year_from, result.year_to), (1888, 1888))

    def test_unknown_text_does_not_invent_structured_facts(self):
        result = interpret_historical_query("непонятный исследовательский запрос", [])
        self.assertFalse(result.recognized)
        self.assertIsNone(result.kind)
        self.assertIsNone(result.event_type)
        self.assertIsNone(result.place_entity_id)
        self.assertIsNone(result.year_from)


class NaturalQueryRuntimeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        structured_tests.StructuredSearchRuntimeTests.setUpClass()

    def setUp(self):
        self.case = structured_tests.StructuredSearchRuntimeTests(
            methodName="test_kind_period_place_and_event_type_find_exact_fact"
        )
        self.case.setUp()

    def tearDown(self):
        self.case.tearDown()

    def _search(self, params):
        url = self.case.fixture._url("public.search") + "?" + urlencode(params)
        return self.case.fixture._get(url)

    def test_question_applies_person_service_place_and_decade(self):
        response = self._search({
            "question": "кто служил в Покровском храме в 1890-х",
        })
        self.assertEqual(response.status_code, 200, response.data[:500])
        body = response.get_data(as_text=True)

        self.assertIn("Мы поняли запрос так", body)
        self.assertIn("Тип объекта: Персона", body)
        self.assertIn("Факт: Служение", body)
        self.assertIn("Место: Покровский храм", body)
        self.assertIn("Период: 1890–1899", body)
        self.assertIn("Иван Петров", body)
        self.assertIn("Служение в Покровском храме", body)
        self.assertNotIn("Назначение в Покровский храм", body)
        self.assertNotIn("Черновое служение", body)

    def test_manual_filters_override_the_interpreted_question(self):
        response = self._search({
            "question": "кто служил в Покровском храме в 1890-х",
            "q": "",
            "kind": "person",
            "event_type": "appointment",
            "place": str(self.case.church.id),
            "year_from": "1888",
            "year_to": "1888",
        })
        self.assertEqual(response.status_code, 200, response.data[:500])
        body = response.get_data(as_text=True)

        self.assertIn("ниже используются выбранные вами фильтры", body)
        self.assertIn("Назначение в Покровский храм", body)
        self.assertNotIn("Служение в Покровском храме", body)

    def test_unrecognized_question_does_not_return_every_entity(self):
        response = self._search({
            "question": "непонятный исследовательский запрос",
        })
        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        self.assertIn("Не удалось уверенно разобрать вопрос", body)
        self.assertNotIn("Найдено:", body)


if __name__ == "__main__":
    unittest.main()
