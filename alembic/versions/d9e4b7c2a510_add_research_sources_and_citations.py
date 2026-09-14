"""Add reusable research sources and article citations.

Revision ID: d9e4b7c2a510
Revises: c8d3f2a1b640
"""
import hashlib
import json
import re

from alembic import op
import sqlalchemy as sa


revision = "d9e4b7c2a510"
down_revision = "c8d3f2a1b640"
branch_labels = None
depends_on = None


def _text(value):
    if value is None:
        return None
    value = re.sub(r"\s+", " ", str(value)).strip()
    return value or None


def _canonical(row):
    archive_code = _text(row["archive_code"])
    publication = _text(row["publication"])
    url = _text(row["url"])
    source_type = (
        "archive" if archive_code
        else "publication" if publication or row["publication_year"]
        else "web" if url
        else "other"
    )
    return {
        "source_type": source_type,
        "title": _text(row["title"]) or "Источник",
        "publication": publication,
        "publication_year": row["publication_year"],
        "issue": _text(row["issue"]),
        "archive_code": archive_code,
        "url": url,
    }


def _fingerprint(canonical):
    normalized = {
        key: (value.casefold() if isinstance(value, str) else value)
        for key, value in canonical.items()
    }
    raw = json.dumps(
        normalized,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def upgrade():
    op.create_table(
        "research_sources",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("source_type", sa.String(length=24), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("publication", sa.String(length=255), nullable=True),
        sa.Column("publication_year", sa.Integer(), nullable=True),
        sa.Column("issue", sa.String(length=80), nullable=True),
        sa.Column("archive_code", sa.String(length=160), nullable=True),
        sa.Column("url", sa.String(length=500), nullable=True),
        sa.Column("fingerprint", sa.String(length=64), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(), nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.Column(
            "updated_at", sa.DateTime(), nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.CheckConstraint(
            "source_type IN ('archive', 'publication', 'web', 'other')",
            name="ck_research_sources_type",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("fingerprint", name="uq_research_sources_fingerprint"),
    )
    op.create_index(
        "ix_research_sources_type_title",
        "research_sources", ["source_type", "title", "id"],
    )
    op.create_index(
        "ix_research_sources_archive_code",
        "research_sources", ["archive_code", "id"],
    )

    op.create_table(
        "article_citations",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("article_id", sa.Integer(), nullable=False),
        sa.Column("source_id", sa.Integer(), nullable=False),
        sa.Column("pages", sa.String(length=80), nullable=True),
        sa.Column("quote", sa.Text(), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("position", sa.Integer(), nullable=False, server_default="0"),
        sa.ForeignKeyConstraint(
            ["article_id"], ["articles.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["source_id"], ["research_sources.id"], ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_article_citations_article_position",
        "article_citations", ["article_id", "position", "id"],
    )
    op.create_index(
        "ix_article_citations_source",
        "article_citations", ["source_id", "article_id", "id"],
    )

    # Conservative backfill: only exactly equivalent normalized bibliographic
    # metadata is deduplicated. Pages and notes remain citation-local.
    bind = op.get_bind()
    source_table = sa.table(
        "research_sources",
        sa.column("source_type", sa.String()),
        sa.column("title", sa.String()),
        sa.column("publication", sa.String()),
        sa.column("publication_year", sa.Integer()),
        sa.column("issue", sa.String()),
        sa.column("archive_code", sa.String()),
        sa.column("url", sa.String()),
        sa.column("fingerprint", sa.String()),
    )
    citation_table = sa.table(
        "article_citations",
        sa.column("article_id", sa.Integer()),
        sa.column("source_id", sa.Integer()),
        sa.column("pages", sa.String()),
        sa.column("note", sa.Text()),
        sa.column("position", sa.Integer()),
    )
    rows = bind.execute(sa.text("""
        SELECT id, article_id, title, publication, publication_year, issue,
               pages, archive_code, url, note, position
        FROM article_sources
        ORDER BY article_id, position, id
    """)).mappings()

    source_ids = {}
    for row in rows:
        canonical = _canonical(row)
        fingerprint = _fingerprint(canonical)
        source_id = source_ids.get(fingerprint)
        if source_id is None:
            bind.execute(
                source_table.insert().values(
                    **canonical,
                    fingerprint=fingerprint,
                )
            )
            source_id = bind.execute(
                sa.text(
                    "SELECT id FROM research_sources "
                    "WHERE fingerprint = :fingerprint"
                ),
                {"fingerprint": fingerprint},
            ).scalar_one()
            source_ids[fingerprint] = source_id

        bind.execute(
            citation_table.insert().values(
                article_id=row["article_id"],
                source_id=source_id,
                pages=_text(row["pages"]),
                note=_text(row["note"]),
                position=row["position"] or 0,
            )
        )


def downgrade():
    op.drop_index("ix_article_citations_source", table_name="article_citations")
    op.drop_index(
        "ix_article_citations_article_position", table_name="article_citations"
    )
    op.drop_table("article_citations")

    op.drop_index("ix_research_sources_archive_code", table_name="research_sources")
    op.drop_index("ix_research_sources_type_title", table_name="research_sources")
    op.drop_table("research_sources")
