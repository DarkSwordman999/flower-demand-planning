"""Идемпотентность новых онлайн-заказов без хранения хеша персональных данных."""
from alembic import op
import sqlalchemy as sa

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("online_orders", sa.Column("request_fingerprint", sa.String(64), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("online_orders") as table:
        table.drop_column("request_fingerprint")
