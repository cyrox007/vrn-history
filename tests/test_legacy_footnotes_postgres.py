"""Upgrade an isolated populated pre-A01.1 PostgreSQL database."""
import json
import os
import subprocess
import sys
import unittest
from datetime import datetime
from unittest.mock import patch
from uuid import UUID, uuid4

import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy.orm import Session

from components.models import Article, ResearchSuggestion
from components.models.source import ArticleCitation
from database import engine
from scripts.backfill_legacy_footnotes import run
from services.article_revisions import restore_snapshot, snapshot_article
from services.research_sources import canonical_source_data, source_fingerprint
from setting import config


@unittest.skipUnless(os.getenv("RUN_SERVICE_INTEGRATION") == "1", "requires isolated PostgreSQL")
class LegacyFootnotesPostgresTests(unittest.TestCase):
    def test_standalone_read_only_dry_run_initializes_citation_backref(self):
        """The operator CLI starts a new process without a preconfigured ORM session."""
        self.assertEqual(config.DB_NAME, "vrn_history_integration")
        db_name = f"vrn_footnotes_cli_{uuid4().hex}"
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(sa.text(f'CREATE DATABASE "{db_name}"'))
        try:
            with patch.object(config, "DB_NAME", db_name):
                command.upgrade(Config("alembic.ini"), "head")
                target = sa.create_engine(config.database_url(), poolclass=sa.pool.NullPool)
                try:
                    with Session(target) as db:
                        reference = "<p>Запись (ВорЕВ, 1901. № 17. Ч. офиц. С. 314)</p>"
                        db.add_all([
                            Article(title="Публикация", slug="cli-published", content=reference,
                                    status="published"),
                            Article(title="Без ссылок", slug="cli-empty", content="<p>Текст</p>",
                                    status="published"),
                            Article(title="Черновик", slug="cli-draft", content=reference,
                                    status="draft"),
                        ])
                        db.commit()

                    # Independently enforce read-only even before the CLI creates its session.
                    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
                        conn.execute(sa.text(f'ALTER DATABASE "{db_name}" SET default_transaction_read_only = on'))

                    def snapshot():
                        with target.connect() as conn:
                            self.assertEqual(conn.scalar(sa.text("SHOW transaction_read_only")), "on")
                            tables = sorted(sa.inspect(conn).get_table_names(schema="public"))
                            return {table: conn.execute(sa.text(
                                f'SELECT to_jsonb(t)::text FROM public.{conn.dialect.identifier_preparer.quote(table)} t '
                                'ORDER BY to_jsonb(t)::text')).scalars().all() for table in tables}

                    before = snapshot()
                    env = dict(os.environ, DB_NAME=db_name,
                               PGOPTIONS="-c default_transaction_read_only=on")
                    result = subprocess.run(
                        [sys.executable, "-m", "scripts.backfill_legacy_footnotes", "--dry-run", "--batch-size", "1"],
                        env=env, capture_output=True, text=True, encoding="utf-8", timeout=60,
                    )
                    self.assertEqual(snapshot(), before)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    rows = [json.loads(line) for line in result.stdout.splitlines()]
                    self.assertEqual(rows[0], {"mode": "dry-run", "run_id": None})
                    self.assertEqual(rows[-1]["total"], {
                        "articles": 2, "links": 1, "review_cases": 0, "manual_articles": 0,
                    })
                    self.assertEqual(rows[-1]["sources"], {"created": 1, "reused": 0})
                finally:
                    target.dispose()
        finally:
            with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
                conn.execute(sa.text(f'DROP DATABASE "{db_name}"'))

    def test_existing_rows_upgrade_backfill_restore_and_downgrade(self):
        self.assertEqual(config.DB_NAME, "vrn_history_integration")
        db_name = f"vrn_footnotes_{uuid4().hex}"
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(sa.text(f'CREATE DATABASE "{db_name}"'))
        try:
            self._exercise_populated_upgrade(db_name)
        finally:
            with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
                conn.execute(sa.text(f'DROP DATABASE "{db_name}"'))

    def _exercise_populated_upgrade(self, db_name):
        cfg = Config("alembic.ini")
        old_version = "a7c4d2e9f130"
        title = "Воронежские епархиальные ведомости"
        meta = dict(title=title, publication=title, publication_year=1901, issue="17. Ч. офиц.")
        original = ("<p><b>Дореформенный набор</b>&nbsp;(ВорЕВ, 1901. № 17. Ч. офиц. С. 314)"
                    " (ЦВ, 1910. № 19/20. Ч. офиц. С. 153) [12]</p>")
        with patch.object(config, "DB_NAME", db_name):
            target = sa.create_engine(config.database_url(), poolclass=sa.pool.NullPool)
            command.upgrade(cfg, old_version)
            with target.begin() as conn:
                md = sa.MetaData()
                articles, sources, old_citations, local_sources = (sa.Table(name, md, autoload_with=conn) for name
                    in ("articles", "research_sources", "article_citations", "article_sources"))
                now = datetime(2023, 5, 1)
                article_id = conn.scalar(articles.insert().values(
                    title="Опубликованная статья", content=original, status="published",
                    slug="before-a011", created_at=now, updated_at=now,
                ).returning(articles.c.id))
                source_id = conn.scalar(sources.insert().values(
                    **canonical_source_data(meta), fingerprint=source_fingerprint(meta),
                    created_at=now, updated_at=now,
                ).returning(sources.c.id))
                citation_id = conn.scalar(old_citations.insert().values(
                    article_id=article_id, source_id=source_id, pages="314", position=0,
                ).returning(old_citations.c.id))
                conn.execute(local_sources.insert().values(article_id=article_id, **meta, pages="314", position=0))

            command.upgrade(cfg, "head")
            with Session(target) as db:
                article = db.get(Article, article_id)
                self.assertEqual(article.content, original)
                self.assertEqual(article.created_at, now)
                first = db.get(ArticleCitation, citation_id)
                key = first.citation_key
                self.assertEqual(str(UUID(key)), key)
                log = []
                dry = run(db, emit=lambda _: None)
                applied = run(db, apply=True, emit=log.append)
                run_id = UUID(json.loads(log[0])["run_id"])
                self.assertEqual(dry, applied)
                self.assertEqual(applied["sources"], {"created": 1, "reused": 1})
                self.assertEqual(applied["total"], {"articles": 1, "links": 2, "review_cases": 1, "manual_articles": 1})
                self.assertEqual(run(db, emit=lambda _: None)["total"]["links"], 0)
                final = snapshot_article(article)
                self.assertEqual(run(db, rollback=run_id, emit=lambda _: None)["total"]["restored"], 1)
                self.assertEqual(article.content, original)
                self.assertEqual(db.get(ArticleCitation, citation_id).citation_key, key)
                self.assertEqual(db.scalar(sa.select(sa.func.count()).select_from(ResearchSuggestion)), 0)
                restore_snapshot(db, article, final)
                self.assertEqual([row.citation_key for row in article.citations],
                                 [row["citation_key"] for row in final["sources"]])
                self.assertEqual(article.citations[-1].pages, "153")
                db.rollback()
            command.downgrade(cfg, old_version)
            with target.connect() as conn:
                self.assertNotIn("citation_key", {row["name"] for row in sa.inspect(conn).get_columns("article_citations")})
                self.assertEqual(conn.scalar(sa.select(articles.c.content).where(articles.c.id == article_id)), original)
                self.assertEqual(conn.scalar(sa.select(old_citations.c.id).where(old_citations.c.article_id == article_id)), citation_id)
            target.dispose()
