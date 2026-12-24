import unittest
from datetime import date

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from werkzeug.datastructures import MultiDict

from components.models import Article, Category, User
from components.models.user import default_user_data
from database import Base
from services.research_data import (
    build_research_form_context,
    parse_research_form,
    sync_article_research,
)


class ResearchValidationTests(unittest.TestCase):
    def test_rejects_unknown_kind_invalid_dates_and_invalid_years(self):
        with self.assertRaisesRegex(ValueError, "Неизвестный тип"):
            parse_research_form(MultiDict({"profile_kind": "unknown"}))

        with self.assertRaisesRegex(ValueError, "формат"):
            parse_research_form(MultiDict({"birth_date": "13.09.1900"}))

        with self.assertRaisesRegex(ValueError, "раньше даты рождения"):
            parse_research_form(
                MultiDict({"birth_date": "1900-01-02", "death_date": "1900-01-01"})
            )

        with self.assertRaisesRegex(ValueError, "год должен быть"):
            parse_research_form(MultiDict({"founded_year": "0"}))

        with self.assertRaisesRegex(ValueError, "укажите год числом"):
            parse_research_form(MultiDict({"source_year": "год", "source_title": "Архив"}))

    def test_rejects_unsafe_source_url_and_invalid_relation(self):
        with self.assertRaisesRegex(ValueError, "http:// или https://"):
            parse_research_form(
                MultiDict({"source_title": "Архив", "source_url": "javascript:alert(1)"})
            )

        with self.assertRaisesRegex(ValueError, "существующую статью"):
            parse_research_form(
                MultiDict({"relation_target_id": "abc", "relation_type": "served_at"})
            )

        with self.assertRaisesRegex(ValueError, "корректный тип"):
            parse_research_form(
                MultiDict({"relation_target_id": "1", "relation_type": "bad"})
            )

    def test_sources_and_relations_are_deduplicated_and_normalized(self):
        form = MultiDict(
            [
                ("profile_kind", "person"),
                ("alternate_names", " Иван Иванов "),
                ("source_title", ""),
                ("source_title", "ГАВО"),
                ("source_publication", "ВЕВ"),
                ("source_publication", ""),
                ("source_year", "1909"),
                ("source_year", ""),
                ("source_issue", ""),
                ("source_issue", "13"),
                ("source_pages", ""),
                ("source_pages", "270"),
                ("source_archive_code", ""),
                ("source_archive_code", "Ф. 1"),
                ("source_url", "https://example.test/source"),
                ("source_url", ""),
                ("source_note", ""),
                ("source_note", "примечание"),
                ("relation_target_id", "7"),
                ("relation_target_id", "7"),
                ("relation_type", "served_at"),
                ("relation_type", "served_at"),
                ("relation_note", "первая"),
                ("relation_note", "дубликат"),
            ]
        )
        payload = parse_research_form(form)
        self.assertEqual(payload["profile"]["alternate_names"], "Иван Иванов")
        self.assertEqual(len(payload["sources"]), 2)
        self.assertEqual(payload["sources"][0]["title"], "ВЕВ")
        self.assertEqual(payload["sources"][0]["publication_year"], 1909)
        self.assertEqual(payload["sources"][1]["archive_code"], "Ф. 1")
        self.assertEqual(len(payload["relations"]), 1)
        self.assertEqual(payload["relations"][0]["note"], "первая")


class ResearchSyncTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine)
        self.session = self.Session()
        user = User(
            username="research",
            email="research@example.test",
            hash_password="unused",
            role="editor", user_data=default_user_data(),
        )
        category = Category(name="Исследования", slug="research")
        self.article = Article(
            title="Персона", content="text", slug="person", status="published",
            author=user, category=category,
        )
        self.target = Article(
            title="Храм", content="text", slug="temple", status="published",
            author=user, category=category,
        )
        self.deleted = Article(
            title="Удалено", content="text", slug="deleted", status="deleted",
            author=user, category=category,
        )
        self.session.add_all([self.article, self.target, self.deleted])
        self.session.commit()

    def tearDown(self):
        self.session.close()
        Base.metadata.drop_all(self.engine)
        self.engine.dispose()

    @staticmethod
    def _payload(target_id):
        return {
            "profile": {
                "kind": "person",
                "alternate_names": None,
                "birth_date": date(1900, 1, 1),
                "death_date": None,
                "church_rank": None,
                "secular_name": "Иван",
                "location": None,
                "founded_year": None,
                "closed_year": None,
                "current_state": None,
            },
            "sources": [{"title": "ГАВО", "publication": None, "publication_year": None,
                         "issue": None, "pages": None, "archive_code": "Ф. 1",
                         "url": None, "note": None}],
            "relations": [{"related_article_id": target_id, "relation_type": "served_at", "note": None}],
        }

    def test_sync_replaces_structured_data_and_context_resolves_selected_titles(self):
        sync_article_research(self.session, self.article, self._payload(self.target.id))
        self.session.commit()
        self.assertEqual(self.article.profile.secular_name, "Иван")
        self.assertEqual(self.article.sources[0].title, "ГАВО")
        self.assertEqual(self.article.outgoing_relations[0].related_article_id, self.target.id)

        context = build_research_form_context(self.session, self.article)
        relation = context["research"]["relations"][0]
        self.assertEqual(relation["relation_target_title"], "Храм")

        empty = parse_research_form(MultiDict())
        sync_article_research(self.session, self.article, empty)
        self.session.commit()
        self.assertEqual(self.article.sources, [])
        self.assertEqual(self.article.outgoing_relations, [])

    def test_sync_rejects_self_deleted_and_missing_relations(self):
        with self.assertRaisesRegex(ValueError, "сама с собой"):
            sync_article_research(self.session, self.article, self._payload(self.article.id))

        with self.assertRaisesRegex(ValueError, "не найдена"):
            sync_article_research(self.session, self.article, self._payload(self.deleted.id))

        with self.assertRaisesRegex(ValueError, "не найдена"):
            sync_article_research(self.session, self.article, self._payload(999999))

    def test_context_preserves_posted_rows_after_validation_error(self):
        form = MultiDict(
            [
                ("profile_kind", "temple"),
                ("location", "Воронеж"),
                ("source_title", "Архив"),
                ("relation_target_id", str(self.target.id)),
                ("relation_type", "served_at"),
            ]
        )
        context = build_research_form_context(self.session, form=form)["research"]
        self.assertEqual(context["profile"]["kind"], "temple")
        self.assertEqual(context["profile"]["location"], "Воронеж")
        self.assertEqual(context["sources"][0]["source_title"], "Архив")
        self.assertEqual(context["relations"][0]["relation_target_title"], "Храм")


if __name__ == "__main__":
    unittest.main()
