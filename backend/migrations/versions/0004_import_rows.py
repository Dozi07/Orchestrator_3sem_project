from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0004"
down_revision = "0003"

processes = sa.table("processes", sa.column("id"), sa.column("steps", JSONB))
case3 = processes.c.id.in_(("limits", "prudential"))


def upgrade():
    op.create_table(
        "imported_files",
        sa.Column("run_id", sa.Uuid, sa.ForeignKey("runs.id"), primary_key=True),
        sa.Column("path", sa.Text, primary_key=True),
        sa.Column("sheet", sa.Text),
        sa.Column("columns", JSONB, nullable=False),
        sa.Column("row_count", sa.Integer, nullable=False),
    )
    op.create_table(
        "imported_rows",
        sa.Column("run_id", sa.Uuid, primary_key=True),
        sa.Column("path", sa.Text, primary_key=True),
        sa.Column("row_number", sa.Integer, primary_key=True),
        sa.Column("cells", JSONB, nullable=False),
        sa.ForeignKeyConstraint(("run_id", "path"), ("imported_files.run_id", "imported_files.path")),
    )
    op.execute(processes.update().where(case3).values(
        steps=sa.literal('[{"id": "load", "name": "Импорт в PostgreSQL"}]').cast(JSONB),
    ))


def downgrade():
    op.execute(processes.update().where(case3).values(
        steps=sa.literal(
            '[{"id": "load", "name": "Загрузка"}, {"id": "prepare", "name": "Подготовка данных"}, '
            '{"id": "calculate", "name": "Расчёт"}]'
        ).cast(JSONB),
    ))
    op.drop_table("imported_rows")
    op.drop_table("imported_files")
