from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0001"
down_revision = None


def timing():
    return (
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("duration_ms", sa.Integer),
        sa.Column("error", sa.Text),
    )


def upgrade():
    op.create_table(
        "processes",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("name", sa.Text, nullable=False),
        sa.Column("description", sa.Text, nullable=False),
        sa.Column("steps", JSONB, nullable=False),
    )
    op.create_table(
        "runs",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("process_id", sa.String(32), sa.ForeignKey("processes.id"), nullable=False),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("fail_step", sa.String(16)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("deadline_at", sa.DateTime(timezone=True)),
        *timing(),
        sa.CheckConstraint("status IN ('pending','running','succeeded','failed')"),
    )
    op.create_index("ix_runs_queue", "runs", ["status", "created_at", "id"])
    op.create_index("ix_runs_deadline", "runs", ["status", "deadline_at"])
    op.create_index("ix_runs_history", "runs", ["created_at", "id"])
    op.create_table(
        "step_attempts",
        sa.Column("run_id", sa.Uuid, sa.ForeignKey("runs.id"), primary_key=True),
        sa.Column("position", sa.Integer, primary_key=True),
        sa.Column("attempt", sa.Integer, primary_key=True),
        sa.Column("step", sa.String(16), nullable=False),
        sa.Column("name", sa.Text, nullable=False),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("result", JSONB),
        *timing(),
        sa.CheckConstraint("status IN ('pending','running','succeeded','failed','skipped')"),
    )
    op.create_table(
        "events",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("run_id", sa.Uuid, sa.ForeignKey("runs.id"), nullable=False),
        sa.Column("step", sa.String(16)),
        sa.Column("attempt", sa.Integer),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("message", sa.Text, nullable=False),
        sa.Column("details", JSONB, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_events_run_order", "events", ["run_id", "id"])


def downgrade():
    for table in ("events", "step_attempts", "runs", "processes"):
        op.drop_table(table)
