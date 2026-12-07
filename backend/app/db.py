"""Engine, session factory and the database-level append-only guard."""

from __future__ import annotations

from collections.abc import Iterator

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.orm import Session, sessionmaker

from .models.base import Base


def make_engine(url: str, echo: bool = False) -> Engine:
    connect_args: dict[str, object] = {}
    if url.startswith("sqlite"):
        connect_args["check_same_thread"] = False
    return create_engine(url, echo=echo, future=True, connect_args=connect_args)


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False, future=True)


def append_only_tables() -> list[str]:
    """Every table carrying a `row_hash` — the set the database guard covers."""
    from .models import tables  # noqa: F401  (import registers the mappers)

    return [t.name for t in Base.metadata.sorted_tables if "row_hash" in t.columns]


def trigger_statements(dialect: str, append_only: list[str]) -> list[str]:
    """The DDL that makes the evidence tables append-only, for one dialect.

    Factored out so a permitted retention purge drops and reinstates exactly the same guard
    it removed, on the same connection, rather than a second copy of these statements.
    """
    statements: list[str] = []
    if dialect == "sqlite":
        for table in append_only:
            statements.append(
                f"CREATE TRIGGER IF NOT EXISTS {table}_no_update BEFORE UPDATE ON {table} "
                f"BEGIN SELECT RAISE(ABORT, '{table} is append-only'); END"
            )
            statements.append(
                f"CREATE TRIGGER IF NOT EXISTS {table}_no_delete BEFORE DELETE ON {table} "
                f"BEGIN SELECT RAISE(ABORT, '{table} is append-only'); END"
            )
    elif dialect == "postgresql":
        statements.append(
            "CREATE OR REPLACE FUNCTION northstar_forbid_change() RETURNS trigger AS $$ "
            "BEGIN RAISE EXCEPTION '% is append-only', TG_TABLE_NAME; END; "
            "$$ LANGUAGE plpgsql"
        )
        statements.append(
            "CREATE OR REPLACE FUNCTION northstar_forbid_truncate() RETURNS trigger AS $$ "
            "BEGIN RAISE EXCEPTION '% is append-only', TG_TABLE_NAME; END; "
            "$$ LANGUAGE plpgsql"
        )
        for table in append_only:
            statements.append(f"DROP TRIGGER IF EXISTS {table}_no_change ON {table}")
            statements.append(
                f"CREATE TRIGGER {table}_no_change BEFORE UPDATE OR DELETE ON {table} "
                "FOR EACH ROW EXECUTE FUNCTION northstar_forbid_change()"
            )
            statements.append(f"DROP TRIGGER IF EXISTS {table}_no_truncate ON {table}")
            statements.append(
                f"CREATE TRIGGER {table}_no_truncate BEFORE TRUNCATE ON {table} "
                "FOR EACH STATEMENT EXECUTE FUNCTION northstar_forbid_truncate()"
            )
    else:  # pragma: no cover - unknown dialect is a configuration error, not a code path
        raise RuntimeError(f"append-only guard not implemented for dialect {dialect!r}")
    return statements


def install_append_only_triggers(engine: Engine) -> None:
    """Refuse UPDATE, DELETE and TRUNCATE on the evidence tables at the database.

    SQLite and PostgreSQL both support the guard; PostgreSQL is the production database
    and its version is what the CI service container exercises.
    """
    statements = trigger_statements(engine.dialect.name, append_only_tables())
    with engine.begin() as conn:
        for statement in statements:
            conn.execute(text(statement))


def create_schema(engine: Engine) -> None:
    from .models import tables  # noqa: F401  (import registers the mappers)

    Base.metadata.create_all(engine)
    install_append_only_triggers(engine)


def session_scope(factory: sessionmaker[Session]) -> Iterator[Session]:
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


# main.py's import name; both spellings point at the same guard.
apply_append_only_triggers = install_append_only_triggers
