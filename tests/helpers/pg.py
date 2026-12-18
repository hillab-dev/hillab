"""A PostgreSQL schema of its own for a test's index (CI's PostgreSQL job)."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager


@contextmanager
def pg_schema(base: str) -> Iterator[str]:
    """Create an empty schema; yield an index URL that uses it; drop it at the end.

    The URL names the schema as its connections' ``application_name`` too, so the cleanup
    closes only this schema's connections: the suite runs in parallel, and other tests' indexes
    share the database."""
    from sqlalchemy import create_engine, text
    from sqlalchemy.pool import NullPool

    schema = "t_" + uuid.uuid4().hex[:12]
    admin = create_engine(base, poolclass=NullPool)
    with admin.begin() as c:
        c.execute(text(f"CREATE SCHEMA {schema}"))
    sep = "&" if "?" in base else "?"
    try:
        yield f"{base}{sep}options=-csearch_path%3D{schema}&application_name={schema}"
    finally:
        with admin.begin() as c:
            # Indexes the test made keep pooled connections; close them so they don't pile up.
            c.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE pid <> pg_backend_pid() AND datname = current_database() "
                    "AND application_name = :schema"
                ),
                {"schema": schema},
            )
            c.execute(text(f"DROP SCHEMA {schema} CASCADE"))
        admin.dispose()
