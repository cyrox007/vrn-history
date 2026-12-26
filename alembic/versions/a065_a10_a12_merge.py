"""Merge independent OCR, researcher-role and thematic-email migrations.

No schema/data operation: each previously published revision retains its own
upgrade and downgrade guards. PostgreSQL applies all missing branches before
this mergepoint is recorded.
"""

revision = "a065_a10_a12_merge"
down_revision = ("a065_ocr_profiles", "a10_researcher_role", "a12_thematic_email")
branch_labels = None
depends_on = None


def upgrade():
    pass


def downgrade():
    pass
