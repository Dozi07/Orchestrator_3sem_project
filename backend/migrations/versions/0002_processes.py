from alembic import op
from sqlalchemy import column, table
from sqlalchemy.dialects.postgresql import JSONB

revision = "0002"
down_revision = "0001"

STEPS = [
    {"id": "load", "name": "Загрузка"},
    {"id": "prepare", "name": "Подготовка данных"},
    {"id": "calculate", "name": "Расчёт"},
]


def upgrade():
    process = table("processes", column("id"), column("name"), column("description"), column("steps", JSONB))
    op.bulk_insert(process, [
        {
            "id": "limits", "name": "Контроль лимитов рыночного риска торговой книги",
            "description": "Сделки, меры риска, репо и позиции по ценным бумагам.",
            "steps": STEPS,
        },
        {
            "id": "prudential", "name": "Оперативный расчёт пруденциального рыночного риска",
            "description": "Котировки, справочники, отчётность и позиции по ценным бумагам.",
            "steps": STEPS,
        },
    ])


def downgrade():
    op.execute("DELETE FROM processes WHERE id IN ('limits', 'prudential')")
