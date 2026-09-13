"""Regression coverage without application services or a production database."""
import ast
from pathlib import Path
from types import SimpleNamespace
import unittest
from datetime import date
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
                closed_year=None, current_state=None),
            sources=[SimpleNamespace(title="ВЕВ", publication=None, publication_year=1909,
                issue="13", pages="270", archive_code=None, url="javascript:alert(1)", note=None)],
            related_articles=[SimpleNamespace(title="Храм", category_slug=None, slug="temple",
                relation_type="served_at", note=None)])
        html = env.get_template("public/articles/research.html").render(article=article)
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
        from sqlalchemy import Column, Integer, String, create_engine
        from sqlalchemy.orm import declarative_base, relationship, Session
        base = declarative_base()
        scope = {"Base": base}
        model_tree = ast.parse((ROOT / "components/models/research.py").read_text())
        model_tree.body = [n for n in model_tree.body if not
            (isinstance(n, ast.ImportFrom) and n.module == "database")]
        exec(compile(model_tree, "<models>", "exec"), scope)
        class Article(base):
            __tablename__ = "articles"
            id = Column(Integer, primary_key=True)
            title = Column(String)
            status = Column(String)
            profile = relationship(scope["ArticleProfile"], back_populates="article",
                uselist=False, cascade="all, delete-orphan")
            sources = relationship(scope["ArticleSource"], back_populates="article",
                cascade="all, delete-orphan")
            outgoing_relations = relationship(scope["ArticleRelation"],
                foreign_keys=[scope["ArticleRelation"].article_id],
                back_populates="article", cascade="all, delete-orphan")
            incoming_relations = relationship(scope["ArticleRelation"],
                foreign_keys=[scope["ArticleRelation"].related_article_id],
                back_populates="related_article", cascade="all, delete-orphan")
        scope["Article"] = Article
        service_tree = ast.parse((ROOT / "services/research_data.py").read_text())
        service_tree.body = [n for n in service_tree.body if not
            (isinstance(n, ast.ImportFrom) and n.module.startswith("components."))]
        exec(compile(service_tree, "<service>", "exec"), scope)
        engine = create_engine("sqlite://")
        base.metadata.create_all(engine)
        with Session(engine) as session:
            article = Article(title="Иерей", status="published")
            target = Article(title="Храм", status="published")
            session.add_all([article, target])
            session.commit()
            form = MultiDict({"profile_kind": "person", "church_rank": "Иерей",
                "source_title": "ВЕВ", "source_year": "1909",
                "relation_target_id": str(target.id), "relation_type": "served_at"})
            payload = scope["parse_research_form"](form)
            scope["sync_article_research"](session, article, payload)
            session.commit()
            # Re-saving the same relation must not violate its unique constraint.
            scope["sync_article_research"](session, article, payload)
            session.commit()
            session.expire_all()
            self.assertEqual(article.profile.church_rank, "Иерей")
            self.assertEqual(article.sources[0].publication_year, 1909)
            self.assertEqual(len(article.outgoing_relations), 1)
            empty = scope["parse_research_form"](MultiDict())
            scope["sync_article_research"](session, article, empty)
            session.commit()
            self.assertEqual(article.sources, [])
            self.assertEqual(article.outgoing_relations, [])

    def test_admin_template_compiles(self):
        env = Environment(loader=FileSystemLoader(ROOT / "templates"))
        env.get_template("admin/articles/form.html")

if __name__ == "__main__":
    unittest.main()
