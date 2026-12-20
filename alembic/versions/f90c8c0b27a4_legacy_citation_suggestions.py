"""Use the existing research review queue for unresolved legacy references."""
import sqlalchemy as sa
from alembic import op

revision = "f90c8c0b27a4"
down_revision = "f89b4c1832ae"
branch_labels = None
depends_on = None
CHECK = "ck_research_suggestions_type"


def _allow(values):
    with op.batch_alter_table("research_suggestions") as batch:
        batch.drop_constraint(CHECK, type_="check")
        batch.create_check_constraint(CHECK, f"suggestion_type IN ({values})")


def upgrade():
    _allow("'profile','event','relation','citation'")


def downgrade():
    db = op.get_bind()
    if db.execute(sa.text(
        "SELECT 1 FROM research_suggestions WHERE suggestion_type = 'citation' LIMIT 1"
    )).scalar() is not None:
        raise RuntimeError("Export or roll back legacy citation suggestions before downgrade")
    _allow("'profile','event','relation'")
