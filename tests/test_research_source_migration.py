import importlib.util
import unittest
from pathlib import Path

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations


ROOT = Path(__file__).resolve().parents[1]
MIGRATION_PATH = (
    ROOT / "alembic/versions/d9e4b7c2a510_add_research_sources_and_citations.py"
)


class ResearchSourceMigrationRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.engine = sa.create_engine("sqlite://")
        self.connection = self.engine.connect()
        metadata = sa.MetaData()
        self.articles = sa.Table(
            "articles",
            metadata,
            sa.Column("id", sa.Integer(), primary_key=True),
        )
        self.article_sources = sa.Table(
            "article_sources",
            metadata,
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("article_id", sa.Integer(), nullable=False),
            sa.Column("title", sa.String(255), nullable=False),
            sa.Column("publication", sa.String(255)),
            sa.Column("publication_year", sa.Integer()),
            sa.Column("issue", sa.String(80)),
            sa.Column("pages", sa.String(80)),
            sa.Column("archive_code", sa.String(160)),
            sa.Column("url", sa.String(500)),
            sa.Column("note", sa.Text()),
            sa.Column("position", sa.Integer(), nullable=False, default=0),
        )
        metadata.create_all(self.connection)
        self.connection.execute(self.articles.insert(), [{"id": 1}, {"id": 2}])
        common = {
            "title": "Воронежские епархиальные ведомости",
            "publication": "ВЕВ",
            "publication_year": 1909,
            "issue": "13",
            "archive_code": None,
            "url": "https://example.test/vev-1909-13",
            "position": 0,
        }
        self.connection.execute(
            self.article_sources.insert(),
            [
                {"id": 1, "article_id": 1, "pages": "10-12", "note": "Первая", **common},
                {"id": 2, "article_id": 2, "pages": "40", "note": "Вторая", **common},
            ],
        )
        self.connection.commit()

    def tearDown(self):
        self.connection.close()
        self.engine.dispose()

    def _migration(self):
        spec = importlib.util.spec_from_file_location("source_citation_migration", MIGRATION_PATH)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        context = MigrationContext.configure(self.connection)
        module.op = Operations(context)
        return module

    def test_upgrade_deduplicates_source_and_preserves_citation_locators(self):
        migration = self._migration()
        migration.upgrade()

        source_rows = self.connection.execute(
            sa.text("SELECT id, source_type, title FROM research_sources ORDER BY id")
        ).mappings().all()
        citations = self.connection.execute(
            sa.text(
                "SELECT article_id, source_id, pages, note "
                "FROM article_citations ORDER BY article_id"
            )
        ).mappings().all()

        self.assertEqual(len(source_rows), 1)
        self.assertEqual(source_rows[0]["source_type"], "publication")
        self.assertEqual(len(citations), 2)
        self.assertEqual(citations[0]["source_id"], citations[1]["source_id"])
        self.assertEqual([row["pages"] for row in citations], ["10-12", "40"])
        self.assertEqual([row["note"] for row in citations], ["Первая", "Вторая"])


if __name__ == "__main__":
    unittest.main()
