"""SQLite and path plumbing shared by the dataset packages.

A dataset owns its schema, its version, and its queries. This module owns the
parts that must behave the same everywhere:

* where the repository and its data live (no absolute paths in code),
* how a connection is opened and guarded against a stale schema,
* the ``meta``/``data_version`` provenance block,
* the error vocabulary the MCP envelope and the CLI already speak.

The database layout is one file per dataset under ``data/<dataset>/``. That
keeps rebuilds and hydration independent: changing the schema for NORS must
not drop hydrated SERS detail.
"""
from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DEFAULT_LIMIT = 200
MAX_LIMIT = 1000


class ToolError(Exception):
    """Base exception for errors the tool layer can report to an agent."""

    code = "error"

    def __init__(self, message: str, hint: str | None = None) -> None:
        super().__init__(message)
        self.hint = hint


class NotFound(ToolError):
    code = "not_found"


class InvalidFilter(ToolError):
    code = "invalid_filter"


class ApiError(ToolError):
    code = "api_unavailable"


class Unavailable(ToolError):
    code = "unavailable"


class SchemaMismatch(Unavailable):
    """The database was built by a different version of the code."""

    code = "schema_mismatch"


# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------


def repo_root() -> Path:
    """Repository root, derived from this file rather than hard-coded."""
    return Path(__file__).resolve().parent.parent


def data_root() -> Path:
    """Directory holding every dataset's data.

    ``DVFISK_DATA_DIR`` moves the whole tree, which is what a test or a
    read-only checkout wants. Individual databases can still be overridden by
    their own ``<DATASET>_DB`` variable.
    """
    override = os.environ.get("DVFISK_DATA_DIR")
    return Path(override).expanduser() if override else repo_root() / "data"


def dataset_data_dir(dataset: str) -> Path:
    """Directory for one dataset, e.g. ``data/sers``."""
    return data_root() / dataset


# ---------------------------------------------------------------------------
# Time and provenance
# ---------------------------------------------------------------------------


def utc_now() -> str:
    return (
        datetime.now(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def meta(connection: sqlite3.Connection) -> dict[str, str]:
    return {
        row["key"]: row["value"]
        for row in connection.execute("SELECT key, value FROM meta")
    }


def data_version(connection: sqlite3.Connection) -> dict[str, Any]:
    """Compact provenance block attached to every tool response."""
    values = meta(connection)
    return {
        "built_at": values.get("built_at"),
        "source_sha256": (values.get("source_sha256") or "")[:12] or None,
        "schema_version": values.get("schema_version"),
    }


# ---------------------------------------------------------------------------
# Connections
# ---------------------------------------------------------------------------


def connect(
    path: Path | str,
    *,
    expected_schema: str,
    dataset: str,
    env_var: str,
    build_command: str,
    readonly: bool = True,
) -> sqlite3.Connection:
    """Open a dataset database and refuse a schema built by other code.

    A stale file would not fail loudly: it would answer with columns that have
    been renamed or dropped. Failing here keeps the mistake at the boundary.
    """
    path = Path(path).expanduser()
    if not path.exists():
        raise Unavailable(
            f"database not found: {path}",
            f"run `{build_command}` or set {env_var}",
        )

    if readonly:
        connection = sqlite3.connect(
            path.resolve().as_uri() + "?mode=ro",
            uri=True,
            timeout=5.0,
        )
    else:
        connection = sqlite3.connect(path, timeout=30.0)

    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA busy_timeout = 5000")
    if readonly:
        connection.execute("PRAGMA query_only = ON")
    _assert_schema(
        connection,
        path,
        expected_schema=expected_schema,
        dataset=dataset,
        env_var=env_var,
        build_command=build_command,
    )
    return connection


def _assert_schema(
    connection: sqlite3.Connection,
    path: Path,
    *,
    expected_schema: str,
    dataset: str,
    env_var: str,
    build_command: str,
) -> None:
    try:
        row = connection.execute(
            "SELECT value FROM meta WHERE key = 'schema_version'"
        ).fetchone()
    except sqlite3.Error as exc:
        raise SchemaMismatch(
            f"{path} has no schema metadata ({exc}); "
            f"it is not a {dataset} database",
            f"run `{build_command}` or set {env_var}",
        ) from None

    version = row[0] if row else None
    if version != expected_schema:
        raise SchemaMismatch(
            f"{path} is schema v{version or '?'}, this code needs "
            f"v{expected_schema}",
            f"run `{build_command} --rebuild`, then rehydrate the data you "
            "need",
        )


# ---------------------------------------------------------------------------
# Result helpers
# ---------------------------------------------------------------------------


def rows(cursor: sqlite3.Cursor) -> list[dict[str, Any]]:
    return [dict(row) for row in cursor.fetchall()]


def clamp(
    limit: int | None,
    default: int = DEFAULT_LIMIT,
    maximum: int = MAX_LIMIT,
) -> int:
    if limit is None:
        return default
    try:
        value = int(limit)
    except (TypeError, ValueError):
        return default
    return max(1, min(maximum, value))


def is_offline(dataset: str) -> bool:
    """True when network fetches are disabled for a dataset.

    ``DVFISK_OFFLINE=1`` covers every dataset; ``<DATASET>_OFFLINE=1`` is the
    per-dataset switch SERS already documents.
    """
    names = ("DVFISK_OFFLINE", f"{dataset.upper()}_OFFLINE")
    return any(
        os.environ.get(name, "").lower() in {"1", "true", "yes", "on"}
        for name in names
    )
