from alembic import op
import sqlalchemy as sa

revision = "0003"
down_revision = "0002"


def upgrade():
    op.add_column(
        "runs", sa.Column("full_validation", sa.Boolean, server_default=sa.false(), nullable=False)
    )


def downgrade():
    op.drop_column("runs", "full_validation")
