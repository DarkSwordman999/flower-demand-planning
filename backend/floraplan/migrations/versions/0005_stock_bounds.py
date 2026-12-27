"""Остаток и резерв должны быть неотрицательны, резерв не превышает остаток."""
from alembic import op
import sqlalchemy as sa

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

RULE = "qty >= 0 AND reserved >= 0 AND reserved <= qty + 0.000000001"


def upgrade() -> None:
    if not op.get_context().as_sql:
        invalid = op.get_bind().execute(sa.text("SELECT count(*) FROM batches WHERE NOT (" + RULE + ")")).scalar()
        if invalid:
            raise RuntimeError(f"До миграции необходимо сверить {invalid} партий с нарушенным остатком/резервом.")
    with op.batch_alter_table("batches") as batch:
        batch.create_check_constraint("ck_batches_stock_bounds", RULE)


def downgrade() -> None:
    with op.batch_alter_table("batches") as batch:
        batch.drop_constraint("ck_batches_stock_bounds", type_="check")
