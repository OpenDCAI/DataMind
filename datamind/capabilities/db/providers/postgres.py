"""PostgreSQL dialect.

Install the extra first: `pip install datamind[postgres]` (psycopg).
Expected DSN format:

    postgresql+psycopg://user:password@host:5432/dbname

Bare `postgres://` and `postgresql://` DSNs (the form most hosted
providers hand out) are accepted too and default to the psycopg driver.
An explicit driver, e.g. `postgresql+asyncpg://...`, is left untouched.

Hosted example — Floo managed Postgres: Floo runs production web apps
with managed Postgres, auth, scheduled jobs and storage, all managed
through its MCP server and API (https://getfloo.com/docs/guides/mcp).
Provision a Postgres database there, take the connection string it
gives you, and point DataMind at it:

    DATAMIND__DB__DIALECT=postgres
    DATAMIND__DB__DSN=postgresql://user:password@host:5432/dbname?sslmode=require

(Keep `?sslmode=require` if your provider requires TLS, drop it if not.
Any other hosted or self-hosted Postgres works the same way.)

We mark each query transaction read-only before running it. Closing the
query connection rolls it back without changing pooled session defaults.
On servers where the user lacks the privilege this is a no-op — the
upstream safeguard (is_destructive / contains_multiple_statements) still
holds the line.
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import text

from datamind.core.errors import ConfigError
from datamind.core.registry import db_registry

from ..base import BaseSQLDialect


@db_registry.register("postgres")
class PostgresDialect(BaseSQLDialect):
    name = "postgres"
    driver_hint = "psycopg"

    @staticmethod
    def _normalize_dsn(dsn: str) -> str:
        if not dsn.startswith(("postgres://", "postgresql://", "postgresql+")):
            # Don't echo the DSN back: it may carry a password.
            raise ConfigError(
                "invalid postgres DSN, expected e.g. "
                "postgresql+psycopg://user:pw@host:5432/dbname"
            )
        # Default to the psycopg driver (the `postgres` extra) for the
        # bare schemes hosted providers hand out.
        for prefix in ("postgres://", "postgresql://"):
            if dsn.startswith(prefix):
                return "postgresql+psycopg://" + dsn[len(prefix):]
        return dsn

    def build_engine(self, dsn: str | None = None, **kwargs: Any):
        if not dsn:
            raise ConfigError(
                "postgres dialect requires a DSN, e.g. "
                "postgresql+psycopg://user:pw@host:5432/dbname"
            )
        return super().build_engine(self._normalize_dsn(dsn), **kwargs)

    def _before_query(self, conn: Any) -> None:
        # Scope read-only to this transaction, not future pooled writes.
        # Must run before the first query in the transaction, which is
        # where BaseSQLDialect calls this hook.
        try:
            conn.execute(text("SET TRANSACTION READ ONLY"))
        except Exception:  # pragma: no cover
            pass

    def _quote_ident(self, name: str) -> str:
        return '"' + name.replace('"', '""') + '"'
