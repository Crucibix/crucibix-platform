"""A failed statement's values (a name, an email) must not be in the error's text: it reaches the logs.

Run against the Postgres image production runs, because most of the values are in Postgres's own
message. Those tests need docker, and are skipped without it.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import textwrap
import time
import traceback
from collections.abc import Iterator

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DataError, DBAPIError, IntegrityError, OperationalError, StatementError

from crucibix_platform.persistence import error_values
from crucibix_platform.persistence.base import Base

EMAIL = "jane.o'brien@example.com"
NAME = 'Jane "JJ" Brien'
TRACES = ("jane", "brien", "example.com")
INSERT = "INSERT INTO people VALUES (:id, :email, :name, :age)"
JANE = {"id": 1, "email": EMAIL, "name": NAME, "age": 40}


def docker(*args: str) -> str:
    return subprocess.run(["docker", *args], check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture(scope="module")
def url() -> Iterator[str]:
    if not shutil.which("docker") or subprocess.run(["docker", "info"], capture_output=True).returncode:
        pytest.skip("needs docker")
    box = docker("run", "-d", "-e", "POSTGRES_PASSWORD=test", "-p", "127.0.0.1::5432", "postgres:16-alpine")
    try:
        port = docker("port", box, "5432").splitlines()[0].rsplit(":", 1)[1]
        for _ in range(100):  # over TCP: the temporary server of a first start has only its socket
            ready = ["docker", "exec", box, "pg_isready", "-q", "-h", "127.0.0.1"]
            if subprocess.run(ready, capture_output=True).returncode == 0:
                break
            time.sleep(0.2)
        yield f"postgresql+psycopg://postgres:test@127.0.0.1:{port}/postgres"
    finally:
        docker("rm", "-f", "-v", box)


@pytest.fixture
def engine(url: str) -> Iterator[Engine]:
    """Made as the services make theirs."""
    engine = create_engine(url, future=True, pool_pre_ping=True)
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS people"))
        conn.execute(
            text(
                "CREATE TABLE people (id int PRIMARY KEY, email text NOT NULL, name text, "
                "age int CONSTRAINT adults CHECK (age > 17), "
                "CONSTRAINT one_login UNIQUE (email) DEFERRABLE)"
            )
        )
        conn.execute(text(INSERT), JANE)
    yield engine
    engine.dispose()


def failure(engine: Engine, sql: str, params: object, *, first: str = "SELECT 1") -> tuple[DBAPIError, str]:
    """The error a statement ends in, and the traceback a service would log for it."""
    with pytest.raises(DBAPIError) as raised:
        with engine.begin() as conn:
            conn.execute(text(first))
            conn.execute(text(sql), params)  # type: ignore[call-overload]
    return raised.value, "".join(traceback.format_exception(raised.value))


def assert_nobody_named(log: str) -> None:
    assert [line for line in log.splitlines() if any(trace in line.lower() for trace in TRACES)] == []


def test_a_taken_email_is_not_in_the_error(engine: Engine) -> None:
    error, log = failure(engine, INSERT, {**JANE, "id": 2})
    assert isinstance(error, IntegrityError)
    assert_nobody_named(log)
    # What went wrong, where, and in which statement.
    assert 'UniqueViolation: duplicate key value violates unique constraint "one_login"\n' in log
    assert "[SQL: INSERT INTO people VALUES (%(id)s" in log


def test_nor_when_the_constraint_is_checked_at_commit(engine: Engine) -> None:
    error, log = failure(engine, INSERT, {**JANE, "id": 2}, first="SET CONSTRAINTS ALL DEFERRED")
    assert error.statement is None  # it was the COMMIT that failed
    assert_nobody_named(log)
    assert 'unique constraint "one_login"' in log


def test_a_failing_row_is_not_in_the_error(engine: Engine) -> None:
    _, log = failure(engine, INSERT, {**JANE, "id": 2, "age": 3})
    assert_nobody_named(log)
    assert 'new row for relation "people" violates check constraint "adults"' in log


def test_nor_are_the_rows_of_a_bulk_insert(engine: Engine) -> None:
    _, log = failure(engine, INSERT, [{**JANE, "id": 2, "age": 3}, {**JANE, "id": 3}])
    assert_nobody_named(log)


@pytest.mark.parametrize("value", [EMAIL, NAME, f"{NAME}\n{EMAIL}"])
def test_input_postgres_cannot_read_is_not_in_the_error(engine: Engine, value: str) -> None:
    error, log = failure(engine, "SELECT CAST(CAST(:value AS text) AS uuid)", {"value": value})
    assert isinstance(error, DataError)
    assert_nobody_named(log)
    assert 'invalid input syntax for type uuid: "..."' in log


def test_code_can_still_read_what_postgres_said(engine: Engine) -> None:
    """point-of-sale tells constraints apart by this; commerce-payments by the first line."""
    error, _ = failure(engine, INSERT, {**JANE, "id": 2})
    assert error.orig is not None
    assert error.orig.diag.constraint_name == "one_login"  # type: ignore[attr-defined]
    assert error.orig.sqlstate == "23505"  # type: ignore[attr-defined]
    assert str(error.orig) == 'duplicate key value violates unique constraint "one_login"'


def test_an_error_about_the_sql_itself_keeps_its_names(engine: Engine) -> None:
    _, log = failure(engine, "SELECT surname FROM people WHERE email = :email", {"email": EMAIL})
    assert_nobody_named(log)
    assert 'UndefinedColumn: column "surname" does not exist' in log


def test_an_unreachable_database_still_says_why() -> None:
    engine = create_engine(
        "postgresql+psycopg://crm_app@127.0.0.1:1/crm", connect_args={"connect_timeout": 2}
    )
    with pytest.raises(OperationalError, match="port 1 failed: Connection refused"):
        engine.connect()


# ── without Postgres ─────────────────────────────────────────────────────────


def test_the_parameters_are_not_in_the_error() -> None:
    with pytest.raises(OperationalError) as raised, create_engine("sqlite://").begin() as conn:
        conn.execute(text(INSERT), JANE)
    assert "no such table: people" in str(raised.value)
    assert "INSERT INTO people" in str(raised.value)
    assert_nobody_named(str(raised.value))


def test_nor_when_the_statement_never_reached_the_database() -> None:
    with pytest.raises(StatementError) as raised, create_engine("sqlite://").begin() as conn:
        conn.execute(text(INSERT), {"id": 1, "email": EMAIL})
    assert "A value is required for bind parameter" in str(raised.value)
    assert_nobody_named(str(raised.value))


@pytest.mark.parametrize(
    "module", ["persistence.base", "persistence.outbox", "events.aws", "events.consumer"]
)
def test_any_of_the_modules_a_service_process_uses_turns_it_on(module: str) -> None:
    """Also for an engine made before the import."""
    script = f"""
        from sqlalchemy import create_engine, text
        engine = create_engine("sqlite://")
        import crucibix_platform.{module}
        try:
            engine.connect().execute(text("SELECT * FROM people WHERE email = :e"), {{"e": "jane"}})
        except Exception as error:
            print(error)
    """
    run = subprocess.run([sys.executable, "-c", textwrap.dedent(script)], capture_output=True, text=True)
    assert "no such table: people" in run.stdout, run.stderr
    assert "jane" not in run.stdout


def test_turning_it_on_twice_is_turning_it_on_once() -> None:
    assert Base  # its import turned it on
    error_values.drop_values_from_errors()
    event.remove(Engine, "handle_error", error_values._drop_values)
    assert not event.contains(Engine, "handle_error", error_values._drop_values)
    error_values.drop_values_from_errors()
    assert event.contains(Engine, "handle_error", error_values._drop_values)
