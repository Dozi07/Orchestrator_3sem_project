from alembic import op
import sqlalchemy as sa

revision = "0006"
down_revision = "0005"


def upgrade():
    op.add_column("runs", sa.Column("uses_uploads", sa.Boolean, nullable=False, server_default=sa.false()))
    op.create_table(
        "import_uploads",
        sa.Column("run_id", sa.Uuid, sa.ForeignKey("runs.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("filename", sa.Text, primary_key=True),
        sa.Column("content", sa.LargeBinary, nullable=False),
    )


def downgrade():
    op.drop_table("import_uploads")
    op.drop_column("runs", "uses_uploads")
