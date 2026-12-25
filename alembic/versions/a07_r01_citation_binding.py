"""A07 R01: exact citation snapshot, merge OCR P2 and dictionary branches."""
from alembic import op
import sqlalchemy as sa

revision = "a07_r01_citation_binding"
down_revision = ("a07_dictionary", "a064_ocr_manual_transcription")
branch_labels = None
depends_on = None

TABLE="dictionary_entries"

def upgrade():
    # Earlier cards lack proof of quote/note at the time of confirmation.
    # Nullable snapshot is intentional: public SQL excludes unbound rows.
    op.add_column(TABLE,sa.Column("citation_token",sa.String(64)))
    op.add_column(TABLE,sa.Column("source_quote",sa.Text()))
    op.add_column(TABLE,sa.Column("source_note",sa.Text()))
    op.add_column(TABLE,sa.Column("source_title",sa.String(255)))


def downgrade():
    if op.get_bind().execute(sa.text("SELECT 1 FROM dictionary_entries LIMIT 1")).first():
        raise RuntimeError("Откат отменит проверку точной цитаты заполненного словаря; нужна согласованная резервная копия.")
    for name in ("source_title","source_note","source_quote","citation_token"):
        op.drop_column(TABLE,name)
