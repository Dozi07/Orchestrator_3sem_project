from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

# libpq reads PGHOST, PGUSER, PGPASSWORD and PGDATABASE from the environment.
engine = create_engine(
    "postgresql+psycopg://", pool_pre_ping=True, hide_parameters=True,
    connect_args={"connect_timeout": 3},
)
Session = sessionmaker(engine, expire_on_commit=False)
