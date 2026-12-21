"""Regression coverage without a production database."""
import ast
from pathlib import Path
from types import SimpleNamespace
import unittest
from datetime import date

from services.bibliographic_formatter import article_bibliography

from jinja2 import Environment, FileSystemLoader
from werkzeug.datastructures import MultiDict

ROOT = Path(__file__).resolve().parents[1]


class ResearchCompletionTests(unittest.TestCase):
    def test_row_limit_rejects_instead_of_truncating(self):
        tree = ast.parse((ROOT / "services/research_data.py").read_text())
        node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_rows")
        scope = {}
        exec(compile(ast.Module(body=[node], type_ignores=[]), "<rows>", "exec"), scope)
        form = MultiDict([("source_title", str(i)) for i in range(51)])
        with self.assertRaises(ValueError):
            scope["_rows"](form, ("source_title",))
        self.assertEqual(len(scope["_rows"](form, ("source_title",), limit=None)), 51)

    def test_public_research_output_and_escaping(self):
        env = Environment(loader=FileSystemLoader(ROOT / "templates"), autoescape=True)
        env.globals["url_for"] = lambda endpoint, **kw: "/articles/" + kw["article_slug"]
        article = SimpleNamespace(
            profile=SimpleNamespace(kind="person", alternate_names="<script>x</script>",
                birth_date=date(1887, 8, 6), death_date=None, church_rank="Иерей",
                secular_name=None, location=None, founded_year=None,
                closed_year=None, current_state=None, entity=None),
            sources=[SimpleNamespace(id=1, title="ВЕВ", publication=None, publication_year=1909,
                issue="13", pages="270", archive_code=None, url="javascript:alert(1)", note=None)],
            related_articles=[SimpleNamespace(title="Храм", category_slug=None, slug="temple",
                relation_type="served_at", note=None)])
        html = env.get_template("public/articles/research.html").render(article=article, bibliography=article_bibliography(article.sources, []))
        self.assertIn("06.08.1887", html)
        self.assertIn("ВЕВ", html)
        self.assertIn("/articles/temple", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertNotIn("javascript:", html)
        self.assertNotIn("None", html)
        article.profile = None
        article.sources = []
        article.related_articles = []
        self.assertNotIn("<section", env.get_template("public/articles/research.html").render(article=article))

    def test_research_round_trip(self):
        from sqlalchemy import create_engine
        from sqlalchemy.orm import Session

        from components.models import Article, HistoricalEntity
        from database import Base
        from services.research_data import parse_research_form, sync_article_research

        engine = create_engine("sqlite://")
        Base.metadata.create_all(engine)
        try:
            with Session(engine) as session:
                article = Article(
                    title="Иерей", content="<p>Текст</p>", slug="ierey",
                    status="published",
                )
                target = Article(
                    title="Храм", content="<p>Храм</p>", slug="khram",
                    status="published",
                )
                session.add_all([article, target])
                session.commit()
                form = MultiDict({"profile_kind": "person", "church_rank": "Иерей",
                    "source_title": "ВЕВ", "source_year": "1909",
                    "relation_target_id": str(target.id), "relation_type": "served_at"})
                payload = parse_research_form(form)
                sync_article_research(session, article, payload)
                session.commit()
                entity_id = article.profile.entity_id
                # Re-saving the same relation must not violate its unique constraint
                # and must keep the same stable person identity.
                sync_article_research(session, article, payload)
                session.commit()
                session.expire_all()
                self.assertEqual(article.profile.church_rank, "Иерей")
                self.assertEqual(article.sources[0].publication_year, 1909)
                self.assertEqual(len(article.outgoing_relations), 1)
                self.assertEqual(article.profile.entity_id, entity_id)
                self.assertEqual(session.get(HistoricalEntity, entity_id).kind, "person")

                empty = parse_research_form(MultiDict())
                sync_article_research(session, article, empty)
                session.commit()
                self.assertEqual(article.sources, [])
                self.assertEqual(article.outgoing_relations, [])
                self.assertIsNone(article.profile.entity_id)
                self.assertIsNotNone(session.get(HistoricalEntity, entity_id))
        finally:
            Base.metadata.drop_all(engine)
            engine.dispose()

    def test_admin_template_compiles(self):
        env = Environment(loader=FileSystemLoader(ROOT / "templates"))
        env.get_template("admin/articles/form.html")


if __name__ == "__main__":
    unittest.main()
