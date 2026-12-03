from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, insert

revision = "0005"
down_revision = "0004"

processes = sa.table("processes", sa.column("id"), sa.column("name"), sa.column("description"),
                     sa.column("steps", JSONB))


def upgrade():
    op.add_column("imported_files", sa.Column("source_details", JSONB, nullable=False,
                                            server_default=sa.text("'{}'::jsonb")))
    op.execute(insert(processes).values({
        "id": "case3",
        "name": "Полный комплект кейса 3",
        "description": "Лимиты и оперативный расчёт пруденциального рыночного риска",
        "steps": [{"id": "load", "name": "Импорт в PostgreSQL"}],
    }).on_conflict_do_nothing(index_elements=["id"]))


def downgrade():
    # Existing run reports retain their process reference on downgrade.
    op.execute(processes.delete().where(
        processes.c.id == "case3",
        ~sa.exists(sa.select(1).select_from(sa.table("runs", sa.column("process_id")))
                   .where(sa.column("process_id") == "case3")),
    ))
    op.drop_column("imported_files", "source_details")
