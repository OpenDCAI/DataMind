"""Postgres dialect unit tests (no server, no psycopg needed).

DSN handling and the read-only hook are exercised without building an
engine, so these stay hermetic in a base install where the `postgres`
extra (psycopg) is not present — same reason the provider registers
without the driver installed.
"""
from __future__ import annotations

import pytest

from datamind.capabilities.db.providers.postgres import PostgresDialect
from datamind.core.errors import ConfigError
from datamind.core.protocols import DatabaseDialect


def test_dialect_satisfies_protocol():
    assert isinstance(PostgresDialect(), DatabaseDialect)


def test_registered_as_postgres():
    from datamind.capabilities.db import providers  # noqa: F401  (registers all)
    from datamind.core.registry import db_registry

    assert db_registry.get_class("postgres") is PostgresDialect
    assert isinstance(db_registry.create("postgres"), PostgresDialect)


@pytest.mark.parametrize(
    ("dsn", "expected"),
    [
        (
            "postgres://user:pw@host:5432/dbname",
            "postgresql+psycopg://user:pw@host:5432/dbname",
        ),
        (
            "postgresql://user:pw@host/dbname?sslmode=require",
            "postgresql+psycopg://user:pw@host/dbname?sslmode=require",
        ),
        (
            "postgresql+psycopg://user:pw@host:5432/dbname",
            "postgresql+psycopg://user:pw@host:5432/dbname",
        ),
        # An explicit driver choice is left untouched.
        (
            "postgresql+asyncpg://user:pw@host:5432/dbname",
            "postgresql+asyncpg://user:pw@host:5432/dbname",
        ),
    ],
)
def test_normalize_dsn(dsn, expected):
    assert PostgresDialect._normalize_dsn(dsn) == expected


@pytest.mark.parametrize(
    "dsn", ["mysql+pymysql://user:pw@host/db", "sqlite:///t.db", "host:5432/db"]
)
def test_normalize_dsn_rejects_other_schemes_without_echoing_password(dsn):
    with pytest.raises(ConfigError) as exc:
        PostgresDialect._normalize_dsn(dsn)
    assert "pw" not in str(exc.value)


def test_build_engine_requires_dsn():
    with pytest.raises(ConfigError):
        PostgresDialect().build_engine(None)


def test_before_query_sets_transaction_read_only():
    executed = []

    class FakeConn:
        def execute(self, statement):
            executed.append(str(statement))

    PostgresDialect()._before_query(FakeConn())
    assert executed == ["SET TRANSACTION READ ONLY"]


def test_quote_ident_escapes_double_quotes():
    assert PostgresDialect()._quote_ident('we"ird') == '"we""ird"'
