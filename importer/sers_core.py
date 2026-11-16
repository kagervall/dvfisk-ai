"""Core query and hydration layer for the SERS SQLite index.

Both adapters are thin wrappers over this module:

* ``sers_index.py`` — CLI for humans and shell-capable agents.
* ``mcp_server.py`` — MCP tools for Hermes, opencode, and other agents.

Keeping the logic here means the two cannot drift. Nothing in this module
depends on the MCP SDK.
"""
from __future__ import annotations

import difflib
import fcntl
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from dvfisk import DVFiskClient, DVFiskError
from vix_columns import SCHEMA_VERSION, VIX_FIELDS, VIX_NAMES, VIX_SQL, VIX_TYPES

DB_NAME = "sers.sqlite3"
DEFAULT_LIMIT = 200
MAX_LIMIT = 1000
DEFAULT_VIX_MAX_AGE_HOURS = 24 * 7

# The VIX detail endpoint reports the class as an integer 1-5, while the
# aggregated endpoint reports it as a letter. Verified against overlapping
# sites: viX_klass 2 <-> "G" (God), 5 <-> "D" (Dålig).
VIX_KLASS_LABELS = {
    1: "Hög",
    2: "God",
    3: "Måttlig",
    4: "Otillräcklig",
    5: "Dålig",
}


class SersError(Exception):
    """Base exception for errors raised by the SERS core layer."""

    code = "error"

    def __init__(self, message: str, hint: str | None = None) -> None:
        super().__init__(message)
        self.hint = hint


class SersNotFound(SersError):
    code = "not_found"


class SersInvalidFilter(SersError):
    code = "invalid_filter"


class SersApiError(SersError):
    code = "api_unavailable"


class SersUnavailable(SersError):
    code = "unavailable"


class SersSchemaMismatch(SersUnavailable):
    """The database was built by a different version of this code."""

    code = "schema_mismatch"


# ---------------------------------------------------------------------------
# Paths and connections
# ---------------------------------------------------------------------------


def repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def default_db_path() -> Path:
    override = os.environ.get("SERS_DB")
    if override:
        return Path(override).expanduser()
    return repo_root() / "data_raw" / DB_NAME


def offline() -> bool:
    return os.environ.get("SERS_OFFLINE", "").lower() in {"1", "true", "yes", "on"}


def connect(db_path: Path | None = None, *, readonly: bool = True) -> sqlite3.Connection:
    path = Path(db_path).expanduser() if db_path else default_db_path()
    if not path.exists():
        raise SersUnavailable(
            f"database not found: {path} (run importer/fetch_sers.py and "
            "importer/build_db.py, or set SERS_DB)"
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
    _assert_schema(connection, path)
    return connection


def _assert_schema(connection: sqlite3.Connection, path: Path) -> None:
    """Refuse to read a database built by incompatible code.

    A stale file would not fail loudly: it would answer with columns that have
    been renamed or dropped. Failing here keeps the mistake at the boundary.
    """
    try:
        row = connection.execute(
            "SELECT value FROM meta WHERE key = 'schema_version'"
        ).fetchone()
    except sqlite3.Error as exc:
        raise SersSchemaMismatch(
            f"{path} has no schema metadata ({exc}); "
            "it is not a SERS database",
            "point SERS_DB at data_raw/sers.sqlite3, or build one with "
            "importer/build_db.py",
        ) from None

    version = row[0] if row else None
    if version != SCHEMA_VERSION:
        raise SersSchemaMismatch(
            f"{path} is schema v{version or '?'}, this code needs "
            f"v{SCHEMA_VERSION}",
            "run python3 importer/build_db.py --rebuild, then rehydrate the "
            "basins you need",
        )


@contextmanager
def open_db(
    db_path: Path | None = None,
    *,
    readonly: bool = True,
) -> Iterable[sqlite3.Connection]:
    connection = connect(db_path, readonly=readonly)
    try:
        yield connection
    finally:
        connection.close()


def _table_exists(connection: sqlite3.Connection, name: str) -> bool:
    row = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (name,),
    ).fetchone()
    return row is not None


def _rows(cursor: sqlite3.Cursor) -> list[dict[str, Any]]:
    return [dict(row) for row in cursor.fetchall()]


def _clamp(limit: int | None, default: int = DEFAULT_LIMIT) -> int:
    if limit is None:
        return default
    return max(1, min(int(limit), MAX_LIMIT))


# ---------------------------------------------------------------------------
# Snapshot metadata
# ---------------------------------------------------------------------------


def _meta(connection: sqlite3.Connection) -> dict[str, str]:
    return {
        row["key"]: row["value"]
        for row in connection.execute("SELECT key, value FROM meta")
    }


def data_version(connection: sqlite3.Connection) -> dict[str, Any]:
    """Compact provenance block attached to every tool response."""
    meta = _meta(connection)
    return {
        "built_at": meta.get("built_at"),
        "source_sha256": (meta.get("source_sha256") or "")[:12] or None,
        "schema_version": meta.get("schema_version"),
    }


def snapshot_info(connection: sqlite3.Connection) -> dict[str, Any]:
    meta = _meta(connection)
    counties = connection.execute("SELECT COUNT(*) FROM county").fetchone()[0]
    streams = connection.execute(
        "SELECT COUNT(DISTINCT vattendrag) FROM site"
    ).fetchone()[0]
    species = connection.execute(
        "SELECT COUNT(DISTINCT species) FROM site_species"
    ).fetchone()[0]
    years = connection.execute(
        "SELECT MIN(first_year), MAX(last_year) FROM site"
    ).fetchone()
    totals = connection.execute(
        "SELECT SUM(no_catch), SUM(n_occasions) FROM site"
    ).fetchone()

    hydrated = []
    if _table_exists(connection, "vix_cache"):
        hydrated = _rows(
            connection.execute(
                """
                SELECT haro_nr, fetched_at, n_rows, min_year, max_year, status
                FROM vix_cache
                WHERE status = 'ok'
                ORDER BY haro_nr
                """
            )
        )

    return {
        "schema_version": meta.get("schema_version"),
        "snapshot_fetched_at": meta.get("snapshot_fetched_at"),
        "built_at": meta.get("built_at"),
        "source_sha256": meta.get("source_sha256"),
        "row_counts": {
            "site": connection.execute("SELECT COUNT(*) FROM site").fetchone()[0],
            "site_year": connection.execute(
                "SELECT COUNT(*) FROM site_year"
            ).fetchone()[0],
            "site_species": connection.execute(
                "SELECT COUNT(*) FROM site_species"
            ).fetchone()[0],
            "county": counties,
            "drainage_basin": connection.execute(
                "SELECT COUNT(*) FROM drainage_basin"
            ).fetchone()[0],
        },
        "distinct": {"streams": streams, "species": species},
        "years": {"first": years[0], "last": years[1]},
        "totals": {
            "no_catch_sites": totals[0],
            "sampling_occasions": totals[1],
        },
        "vix_detail": {
            "hydrated_basins": len(hydrated),
            "basins": hydrated,
        },
        "offline": offline(),
    }


# ---------------------------------------------------------------------------
# Local discovery
# ---------------------------------------------------------------------------


def list_counties(connection: sqlite3.Connection) -> dict[str, Any]:
    rows = _rows(
        connection.execute(
            """
            SELECT s.lan,
                   COUNT(*)                     AS n_sites,
                   COUNT(DISTINCT s.vattendrag) AS n_streams,
                   MIN(s.first_year)            AS first_year,
                   MAX(s.last_year)             AS last_year
            FROM site s
            GROUP BY s.lan
            ORDER BY s.lan
            """
        )
    )
    return {
        "count": len(rows),
        "counties": rows,
        "data_version": data_version(connection),
    }


def list_basins(
    connection: sqlite3.Connection,
    *,
    min_year: int | None = None,
) -> dict[str, Any]:
    rows = _rows(
        connection.execute(
            """
            SELECT haro_nr, basin_name, n_sites, n_streams, first_year, last_year
            FROM v_basin_summary
            WHERE (:min_year IS NULL OR last_year >= :min_year)
            ORDER BY basin_name
            """,
            {"min_year": min_year},
        )
    )
    return {
        "count": len(rows),
        "basins": rows,
        "data_version": data_version(connection),
    }


def list_streams(
    connection: sqlite3.Connection,
    *,
    lan: str | None = None,
    haro_nr: int | None = None,
    min_year: int | None = None,
    limit: int | None = DEFAULT_LIMIT,
    offset: int = 0,
) -> dict[str, Any]:
    lan = _canonical_county(connection, lan) if lan else None
    if haro_nr is not None:
        _require_basin(connection, haro_nr)

    where = ["(:lan IS NULL OR s.lan = :lan)"]
    params: dict[str, Any] = {
        "lan": lan,
        "haro_nr": haro_nr,
        "min_year": min_year,
    }
    if haro_nr is not None:
        where.append("s.haro_nr = :haro_nr")

    base = f"""
        FROM site s
        WHERE {' AND '.join(where)}
        GROUP BY s.lan, s.vattendrag
        HAVING (:min_year IS NULL OR MAX(s.last_year) >= :min_year)
    """
    total = connection.execute(
        f"SELECT COUNT(*) FROM (SELECT 1 {base})",
        params,
    ).fetchone()[0]

    limit = _clamp(limit)
    rows = _rows(
        connection.execute(
            f"""
            SELECT s.lan,
                   s.vattendrag,
                   COUNT(*)          AS n_sites,
                   MIN(s.first_year) AS first_year,
                   MAX(s.last_year)  AS last_year
            {base}
            ORDER BY s.lan, s.vattendrag
            LIMIT :limit OFFSET :offset
            """,
            {**params, "limit": limit, "offset": max(0, offset)},
        )
    )
    return {
        "total": total,
        "count": len(rows),
        "offset": max(0, offset),
        "truncated": max(0, offset) + len(rows) < total,
        "streams": rows,
        "data_version": data_version(connection),
    }


def _canonical_county(connection: sqlite3.Connection, name: str) -> str:
    names = [row[0] for row in connection.execute("SELECT lan FROM county")]
    folded = name.strip().casefold()
    for candidate in names:
        if candidate.casefold() == folded:
            return candidate
    suggestions = difflib.get_close_matches(name, names, n=3, cutoff=0.5)
    raise SersInvalidFilter(
        f"unknown county: {name!r}",
        hint="try one of: " + ", ".join(suggestions or names[:5]),
    )


def _require_basin(connection: sqlite3.Connection, haro_nr: int) -> None:
    row = connection.execute(
        "SELECT 1 FROM drainage_basin WHERE haro_nr = ?", (haro_nr,)
    ).fetchone()
    if row is None:
        raise SersInvalidFilter(
            f"unknown drainage basin code: {haro_nr!r}",
            hint="use list_basins() or resolve_name() to find the haro_nr code",
        )


def _canonical_stream(
    connection: sqlite3.Connection,
    name: str,
    *,
    lan: str | None = None,
) -> str:
    sql = "SELECT DISTINCT vattendrag FROM site"
    params: dict[str, Any] = {}
    if lan:
        sql += " WHERE lan = :lan"
        params["lan"] = lan
    names = [row[0] for row in connection.execute(sql, params)]
    folded = name.strip().casefold()
    for candidate in names:
        if candidate.casefold() == folded:
            return candidate
    suggestions = difflib.get_close_matches(name, names, n=5, cutoff=0.6)
    raise SersInvalidFilter(
        f"unknown watercourse: {name!r}"
        + (f" in {lan}" if lan else ""),
        hint=("did you mean: " + ", ".join(suggestions))
        if suggestions
        else "use resolve_name() to search watercourse names",
    )


def _canonical_species(connection: sqlite3.Connection, name: str) -> str:
    names = [
        row[0]
        for row in connection.execute("SELECT DISTINCT species FROM site_species")
    ]
    folded = name.strip().casefold()
    for candidate in names:
        if candidate.casefold() == folded:
            return candidate
    suggestions = difflib.get_close_matches(name, names, n=5, cutoff=0.6)
    raise SersInvalidFilter(
        f"unknown species: {name!r}",
        hint=("did you mean: " + ", ".join(suggestions))
        if suggestions
        else "use resolve_name() to search species names",
    )


RESOLVE_KINDS = ("county", "basin", "stream", "site")
SUGGESTION_LIMIT = 5


def _resolve_group(item: dict[str, Any]) -> tuple[Any, ...]:
    """Collapse exact matches that name the same place.

    A basin and a watercourse with the same name and the same ``haro_nr`` are
    one thing to the caller (Rickleån), so they must not read as two competing
    candidates. Two sites are always distinct.
    """
    kind = item["kind"]
    if kind == "site":
        return ("site", item.get("lokal_id"))
    if kind in ("basin", "stream"):
        kind = "watercourse"
    return (kind, item["name"].casefold(), item.get("haro_nr"))


def _fuzzy_suggestions(
    connection: sqlite3.Connection,
    folded: str,
    cap: int,
    want: Iterable[str],
) -> list[dict[str, Any]]:
    """Near-name suggestions across every kind, for a name that matched nothing.

    Substring search catches a truncated name; ``difflib`` catches a misspelt
    one (Rickleåm -> Rickleån). Both are worth offering, because a caller that
    sees no exact match otherwise has nothing to go on.
    """
    pool: dict[str, list[dict[str, Any]]] = {}

    def add(key: str, item: dict[str, Any]) -> None:
        pool.setdefault(key.casefold(), []).append(item)

    if "county" in want:
        for (lan,) in connection.execute("SELECT lan FROM county ORDER BY lan"):
            add(lan, {"kind": "county", "name": lan})

    if "basin" in want:
        for row in connection.execute(
            "SELECT haro_nr, name FROM drainage_basin ORDER BY name"
        ):
            add(
                row["name"],
                {"kind": "basin", "name": row["name"], "haro_nr": row["haro_nr"]},
            )

    if "stream" in want:
        for row in connection.execute(
            """
            SELECT vattendrag, lan, haro_nr, COUNT(*) AS n_sites,
                   MIN(first_year) AS first_year, MAX(last_year) AS last_year
            FROM site
            GROUP BY vattendrag, lan, haro_nr
            ORDER BY vattendrag
            """
        ):
            add(
                row["vattendrag"],
                {
                    "kind": "stream",
                    "name": row["vattendrag"],
                    "lan": row["lan"],
                    "haro_nr": row["haro_nr"],
                    "n_sites": row["n_sites"],
                    "first_year": row["first_year"],
                    "last_year": row["last_year"],
                },
            )

    if "site" in want:
        for row in connection.execute(
            """
            SELECT lokal_id, provplats_id, vattendrag, lokal, lan, haro_nr
            FROM site
            WHERE lokal IS NOT NULL
            ORDER BY vattendrag, lokal
            """
        ):
            add(
                row["lokal"],
                {
                    "kind": "site",
                    "lokal_id": row["lokal_id"],
                    "provplats_id": row["provplats_id"],
                    "name": row["lokal"],
                    "vattendrag": row["vattendrag"],
                    "lan": row["lan"],
                    "haro_nr": row["haro_nr"],
                },
            )

    hits: list[dict[str, Any]] = []
    for row in [item for items in pool.values() for item in items]:
        if len(hits) >= cap:
            break
        if folded in row["name"].casefold():
            hits.append(row)
    if hits:
        return hits[:cap]

    close = difflib.get_close_matches(folded, list(pool), n=cap, cutoff=0.7)
    for name in close:
        for row in pool[name]:
            if len(hits) >= cap:
                return hits
            hits.append(row)
    return hits[:cap]


def resolve_name(
    connection: sqlite3.Connection,
    text: str,
    *,
    kind: str | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    """Resolve a user-supplied name to exact counties, basins, streams, sites.

    The response is built so a caller can decide whether it has an answer or a
    question:

    * ``exact_matches`` -- exact hits, capped at ``limit``
    * ``exact_total``   -- how many exist, including those not returned
    * ``kinds``         -- exact hits per kind, zeros included
    * ``suggestions``   -- near misses, only when nothing matched exactly
    * ``truncated``     -- ``exact_total`` exceeds the returned list
    * ``ambiguous``     -- more than one distinct place matched

    ``ambiguous`` is the field that matters: it is true for two sites named
    Fräkenbäcken in different basins, and false for a basin and a watercourse
    that share a name and a ``haro_nr``.

    A narrowed search that returns nothing does not mean the name is unknown:
    the same name may match another kind, so resolve again without ``kind``.
    """
    needle = text.strip()
    if not needle:
        raise SersInvalidFilter("empty name")
    if kind is not None and kind not in RESOLVE_KINDS:
        raise SersInvalidFilter(
            f"unknown kind: {kind!r}",
            hint="use one of: " + ", ".join(RESOLVE_KINDS),
        )

    folded = needle.casefold()
    limit = _clamp(limit, default=20)

    exact: list[dict[str, Any]] = []
    suggestions: list[dict[str, Any]] = []
    kinds = {name: 0 for name in RESOLVE_KINDS}
    groups: set[tuple[Any, ...]] = set()
    seen: set[tuple[Any, ...]] = set()
    offered: set[tuple[Any, ...]] = set()
    want = (kind,) if kind else RESOLVE_KINDS

    def record(item: dict[str, Any], key: tuple[Any, ...]) -> None:
        if key in seen:
            return
        seen.add(key)
        kinds[item["kind"]] += 1
        groups.add(_resolve_group(item))
        if len(exact) < limit:
            exact.append(item)

    def offer(item: dict[str, Any], key: tuple[Any, ...]) -> None:
        group = _resolve_group(item)
        if (
            len(suggestions) < SUGGESTION_LIMIT
            and key not in seen
            and group not in offered
        ):
            offered.add(group)
            suggestions.append(item)

    if "county" in want:
        for (lan,) in connection.execute("SELECT lan FROM county ORDER BY lan"):
            item = {"kind": "county", "name": lan}
            key = ("county", lan.casefold())
            if lan.casefold() == folded:
                record(item, key)
            elif folded in lan.casefold():
                offer(item, key)

    if "basin" in want:
        for row in connection.execute(
            "SELECT haro_nr, name FROM drainage_basin ORDER BY name"
        ):
            item = {"kind": "basin", "name": row["name"], "haro_nr": row["haro_nr"]}
            key = ("basin", row["haro_nr"])
            if row["name"].casefold() == folded:
                record(item, key)
            elif folded in row["name"].casefold():
                offer(item, key)

    if "stream" in want:
        for row in connection.execute(
            """
            SELECT vattendrag, lan, haro_nr, COUNT(*) AS n_sites,
                   MIN(first_year) AS first_year, MAX(last_year) AS last_year
            FROM site
            GROUP BY vattendrag, lan, haro_nr
            ORDER BY vattendrag
            """
        ):
            item = {
                "kind": "stream",
                "name": row["vattendrag"],
                "lan": row["lan"],
                "haro_nr": row["haro_nr"],
                "n_sites": row["n_sites"],
                "first_year": row["first_year"],
                "last_year": row["last_year"],
            }
            key = ("stream", row["vattendrag"].casefold(), row["lan"], row["haro_nr"])
            if row["vattendrag"].casefold() == folded:
                record(item, key)
            elif folded in row["vattendrag"].casefold():
                offer(item, key)

    if "site" in want:
        for row in connection.execute(
            """
            SELECT lokal_id, provplats_id, vattendrag, lokal, lan, haro_nr
            FROM site
            WHERE lokal = ? COLLATE NOCASE OR lokal_id = ?
            ORDER BY vattendrag, lokal
            """,
            (needle, needle),
        ):
            item = {
                "kind": "site",
                "lokal_id": row["lokal_id"],
                "provplats_id": row["provplats_id"],
                "name": row["lokal"],
                "vattendrag": row["vattendrag"],
                "lan": row["lan"],
                "haro_nr": row["haro_nr"],
            }
            record(item, ("site", row["lokal_id"]))

    exact_total = sum(kinds.values())
    if exact_total == 0:
        # Substring hits already landed in ``suggestions``; a typo produced
        # nothing at all, so top up with near names across every kind.
        for item in _fuzzy_suggestions(connection, folded, SUGGESTION_LIMIT, want):
            key = (
                ("site", item["lokal_id"])
                if item["kind"] == "site"
                else (item["kind"], item["name"].casefold(), item.get("haro_nr"))
            )
            offer(item, key)

    return {
        "query": text,
        "kind": kind,
        "exact": exact_total > 0,
        "exact_total": exact_total,
        "kinds": kinds,
        "exact_matches": exact,
        "suggestions": [] if exact_total else suggestions,
        "truncated": exact_total > len(exact),
        "ambiguous": len(groups) > 1,
        "data_version": data_version(connection),
    }


# ---------------------------------------------------------------------------
# Site queries
# ---------------------------------------------------------------------------


def find_sites(
    connection: sqlite3.Connection,
    *,
    lan: str | None = None,
    haro_nr: int | None = None,
    vattendrag: str | None = None,
    species: str | None = None,
    min_year: int | None = None,
    limit: int | None = DEFAULT_LIMIT,
    offset: int = 0,
) -> dict[str, Any]:
    """Find sites, returning the lokal_id list plus join keys."""
    lan = _canonical_county(connection, lan) if lan else None
    if haro_nr is not None:
        _require_basin(connection, haro_nr)
    if vattendrag:
        vattendrag = _canonical_stream(connection, vattendrag, lan=lan)
    if species:
        species = _canonical_species(connection, species)

    where = ["1 = 1"]
    params: dict[str, Any] = {}
    if lan:
        where.append("s.lan = :lan")
        params["lan"] = lan
    if haro_nr is not None:
        where.append("s.haro_nr = :haro_nr")
        params["haro_nr"] = haro_nr
    if vattendrag:
        where.append("s.vattendrag = :vattendrag")
        params["vattendrag"] = vattendrag
    if min_year is not None:
        where.append("s.last_year >= :min_year")
        params["min_year"] = min_year
    if species:
        where.append(
            "EXISTS (SELECT 1 FROM site_species sp "
            "WHERE sp.lokal_id = s.lokal_id AND sp.species = :species)"
        )
        params["species"] = species

    clause = " AND ".join(where)
    total = connection.execute(
        f"SELECT COUNT(*) FROM site s WHERE {clause}",
        params,
    ).fetchone()[0]

    has_detail = (
        "(s.provplats_id IS NOT NULL AND EXISTS ("
        "SELECT 1 FROM vix_sampling v WHERE v.\"provplatsID\" = s.provplats_id))"
        if _table_exists(connection, "vix_sampling")
        else "0"
    )

    limit = _clamp(limit)
    offset = max(0, offset)
    rows = _rows(
        connection.execute(
            f"""
            SELECT s.lokal_id,
                   s.provplats_id,
                   s.lan,
                   s.haro_nr,
                   s.vattendrag,
                   s.lokal,
                   s.first_year,
                   s.last_year,
                   s.n_occasions,
                   s.n_years,
                   s.latest_vix_value,
                   s.latest_vix_class,
                   {has_detail} AS has_detail
            FROM site s
            WHERE {clause}
            ORDER BY s.lan, s.vattendrag, s.lokal, s.lokal_id
            LIMIT :limit OFFSET :offset
            """,
            {**params, "limit": limit, "offset": offset},
        )
    )

    return {
        "query": {
            "lan": lan,
            "haro_nr": haro_nr,
            "vattendrag": vattendrag,
            "species": species,
            "min_year": min_year,
        },
        "total": total,
        "count": len(rows),
        "offset": offset,
        "truncated": offset + len(rows) < total,
        "sites": rows,
        "data_version": data_version(connection),
    }


def get_site(
    connection: sqlite3.Connection,
    *,
    lokal_id: str | None = None,
    provplats_id: int | None = None,
) -> dict[str, Any]:
    if (lokal_id is None) == (provplats_id is None):
        raise SersInvalidFilter(
            "provide exactly one of lokal_id or provplats_id"
        )

    if lokal_id is not None:
        row = connection.execute(
            "SELECT * FROM site WHERE lokal_id = ?", (lokal_id,)
        ).fetchone()
    else:
        row = connection.execute(
            "SELECT * FROM site WHERE provplats_id = ?", (provplats_id,)
        ).fetchone()

    if row is None:
        raise SersNotFound(
            f"site not found: "
            f"{lokal_id if lokal_id is not None else provplats_id!r}",
            "use find_sites() to locate a site",
        )

    site = dict(row)
    site["latest_vix_class_label"] = _class_label(site.get("latest_vix_class"))

    years = [
        r[0]
        for r in connection.execute(
            "SELECT year FROM site_year WHERE lokal_id = ? ORDER BY year",
            (site["lokal_id"],),
        )
    ]
    species = [
        r[0]
        for r in connection.execute(
            "SELECT species FROM site_species WHERE lokal_id = ? ORDER BY species",
            (site["lokal_id"],),
        )
    ]

    detail: list[dict[str, Any]] = []
    if site["provplats_id"] is not None and _table_exists(connection, "vix_sampling"):
        detail = _rows(
            connection.execute(
                """
                SELECT "år", "månad", "fiskedatum", "vix", "viX_klass",
                       "artantal", "öring0", "öring", "öringtot",
                       "lax0", "lax", "laxtot"
                FROM vix_sampling
                WHERE "provplatsID" = ?
                ORDER BY "år", "fiskedatum"
                """,
                (site["provplats_id"],),
            )
        )
        for item in detail:
            item["vix_class_label"] = VIX_KLASS_LABELS.get(
                item.get("viX_klass")
            )

    return {
        "site": site,
        "years": years,
        "species": species,
        "no_catch": bool(site["no_catch"]),
        "vix_detail": detail,
        "data_version": data_version(connection),
    }


def _class_label(code: str | None) -> str | None:
    if not code:
        return None
    labels = {
        "H": "Hög",
        "G": "God",
        "M": "Måttlig",
        "O": "Otillräcklig",
        "D": "Dålig",
    }
    return labels.get(code)


def fetch_plan(
    connection: sqlite3.Connection,
    *,
    min_year: int | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Basins worth hydrating, largest first, with an estimated row count.

    ``est_detail_rows`` over-estimates (it sums the aggregated occasion counts,
    which include occasions the detail endpoint may report differently) but
    ranks basins correctly, which is all it is for.
    """
    rows = _rows(
        connection.execute(
            """
            SELECT s.haro_nr,
                   b.name          AS basin_name,
                   COUNT(*)        AS n_sites,
                   SUM(s.n_occasions) AS est_detail_rows,
                   MAX(s.last_year)   AS last_year
            FROM site s
            JOIN drainage_basin b ON b.haro_nr = s.haro_nr
            WHERE (:min_year IS NULL OR s.last_year >= :min_year)
            GROUP BY s.haro_nr, b.name
            ORDER BY est_detail_rows DESC, n_sites DESC
            LIMIT :limit
            """,
            {"min_year": min_year, "limit": limit or -1},
        )
    )
    total = connection.execute(
        """
        SELECT COUNT(*) FROM (
            SELECT 1 FROM site s
            WHERE (:min_year IS NULL OR s.last_year >= :min_year)
            GROUP BY s.haro_nr
        )
        """,
        {"min_year": min_year},
    ).fetchone()[0]
    hydrated = set()
    if _table_exists(connection, "vix_cache"):
        hydrated = {
            row[0]
            for row in connection.execute(
                "SELECT haro_nr FROM vix_cache WHERE status = 'ok'"
            )
        }
    for row in rows:
        row["hydrated"] = row["haro_nr"] in hydrated
    return {
        "total": total,
        "count": len(rows),
        "truncated": len(rows) < total,
        "basins": rows,
        "data_version": data_version(connection),
    }


# ---------------------------------------------------------------------------
# VIX detail hydration
# ---------------------------------------------------------------------------


def _utc_now() -> str:
    return (
        datetime.now(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def _age_hours(stamp: str | None) -> float | None:
    if not stamp:
        return None
    try:
        parsed = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return None
    return (datetime.now(timezone.utc) - parsed).total_seconds() / 3600


def _int_or_none(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _vix_warnings(rows: Iterable[dict[str, Any]]) -> list[str]:
    """Surface values worth a look without rejecting the download.

    The class is stored verbatim, so a new class code from SLU appears in the
    data instead of failing the whole basin. The warning is the signal that
    the label table needs a look.
    """
    warnings: list[str] = []
    unknown = sorted(
        {
            row.get("viX_klass")
            for row in rows
            if row.get("viX_klass") not in (None, "")
            and _int_or_none(row.get("viX_klass")) not in VIX_KLASS_LABELS
        },
        key=str,
    )
    if unknown:
        warnings.append(
            "unknown viX_klass value(s) stored as-is: "
            + ", ".join(str(value) for value in unknown)
        )
    return warnings


@contextmanager
def _basin_lock(haro_nr: int, db_path: Path | None) -> Iterable[None]:
    path = Path(db_path).expanduser() if db_path else default_db_path()
    lock_dir = path.parent / "locks"
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock_file = lock_dir / f"vix-{haro_nr}.lock"
    handle = lock_file.open("a+")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(handle, fcntl.LOCK_UN)
        handle.close()


def _coerce(value: Any, sql_type: str, field: str) -> Any:
    """Store an API value in the type the manifest declares for it.

    Values are kept as the API sent them -- no trimming, no sentinel mapping:
    the -9 and 0 codes the SERS documentation defines are data, not errors.
    Only the SQLite affinity is enforced, so a numeric value sent as a string
    does not silently become text.
    """
    if value is None or value == "":
        return None if sql_type != "TEXT" else value
    if sql_type == "TEXT":
        return value if isinstance(value, str) else str(value)
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise SersApiError(
            f"VIX field {field!r} should be {sql_type} but the API sent "
            f"{value!r}"
        ) from None
    if sql_type == "INTEGER":
        if not number.is_integer():
            raise SersApiError(
                f"VIX field {field!r} should be INTEGER but the API sent "
                f"{value!r}"
            )
        return int(number)
    return number


def _curate_vix_row(
    row: dict[str, Any],
    haro_nr: int,
) -> tuple[Any, ...]:
    """Flatten one API row into the insert tuple.

    Every declared field is stored under its own name. Anything the spec does
    not know about ends up in ``extra_json`` rather than being dropped, so a
    newer API is still fully captured by an older build.
    """
    canonical = json.dumps(row, sort_keys=True, ensure_ascii=False)
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    extra = {key: value for key, value in row.items() if key not in VIX_TYPES}
    return (
        haro_nr,
        digest,
        *(_coerce(row.get(name), sql_type, name) for name, sql_type in VIX_FIELDS),
        json.dumps(extra, sort_keys=True, ensure_ascii=False) if extra else None,
    )


#: Column names of the insert, in the order ``_curate_vix_row`` produces them.
VIX_COLUMNS = ("basin_haro_nr", "content_hash", *VIX_SQL, "extra_json")

VIX_INSERT = (
    "INSERT OR IGNORE INTO vix_sampling ("
    + ", ".join(VIX_COLUMNS)
    + ") VALUES ("
    + ", ".join("?" * len(VIX_COLUMNS))
    + ")"
)

#: Default output of vix_series(): the per-occasion fields an analysis usually
#: starts from. Every other field is one ``fields=[...]`` away.
DEFAULT_VIX_FIELDS = (
    "år",
    "månad",
    "fiskedatum",
    "provplatsID",
    "lokalnr",
    "vattendrag",
    "lokal",
    "kommun",
    "län",
    "vix",
    "viX_klass",
    "artantal",
    "öring0",
    "öring",
    "öringtot",
    "lax0",
    "lax",
    "laxtot",
    "harr0",
    "harr",
    "harrtot",
    "metod",
    "syfte",
    "area",
    "bredd",
    "langd",
    "vattente",
)


def _resolve_vix_fields(fields: Iterable[str] | None) -> tuple[str, ...]:
    """Validate requested field names, with suggestions for a typo."""
    if not fields:
        return DEFAULT_VIX_FIELDS
    if isinstance(fields, str):
        fields = [fields]
    chosen: list[str] = []
    unknown: list[str] = []
    for name in fields:
        name = str(name).strip()
        if name in VIX_TYPES:
            if name not in chosen:
                chosen.append(name)
        else:
            unknown.append(name)
    if unknown:
        suggestions = difflib.get_close_matches(
            unknown[0], VIX_NAMES, n=5, cutoff=0.5
        )
        hint = (
            f"did you mean {', '.join(suggestions)}? "
            if suggestions
            else ""
        )
        raise SersInvalidFilter(
            f"unknown VIX field(s): {', '.join(unknown)}",
            f"{hint}call list_vix_fields() for all {len(VIX_NAMES)} names",
        )
    return tuple(chosen)


def _attach_data_version(
    payload: dict[str, Any], db_path: Path | None = None
) -> dict[str, Any]:
    """Wrap a hydration result so it carries the same provenance as reads."""
    with open_db(db_path) as connection:
        payload["data_version"] = data_version(connection)
    return payload


def hydrate_basin(
    haro_nr: int,
    *,
    force: bool = False,
    max_age_hours: float = DEFAULT_VIX_MAX_AGE_HOURS,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Fetch all VIX detail rows for one basin into SQLite.

    A basin is the smallest slice the API offers. Fetching one is idempotent:
    a cache younger than ``max_age_hours`` (168 h by default) is returned
    without a network call unless ``force`` is set. Without ``force`` the
    answer can therefore be up to 7 days old.
    """
    with open_db(db_path) as connection:
        _require_basin(connection, haro_nr)
        cached = None
        if _table_exists(connection, "vix_cache"):
            row = connection.execute(
                "SELECT * FROM vix_cache WHERE haro_nr = ?", (haro_nr,)
            ).fetchone()
            cached = dict(row) if row else None

    if cached and cached.get("status") == "ok" and not force:
        age = _age_hours(cached.get("fetched_at"))
        if age is not None and age <= max_age_hours:
            return _attach_data_version(
                {**cached, "cached": True, "stale": False}, db_path
            )

    if offline():
        if cached:
            return _attach_data_version(
                {
                    **cached,
                    "cached": True,
                    "stale": True,
                    "warning": "offline mode; serving cached detail",
                },
                db_path,
            )
        raise SersApiError(
            "offline mode is enabled and this basin has no cached VIX detail"
        )

    with _basin_lock(haro_nr, db_path):
        # Another process may have hydrated while we waited for the lock.
        with open_db(db_path) as connection:
            row = connection.execute(
                "SELECT * FROM vix_cache WHERE haro_nr = ?", (haro_nr,)
            ).fetchone()
            current = dict(row) if row else None
        if current and current.get("status") == "ok" and not force:
            age = _age_hours(current.get("fetched_at"))
            if age is not None and age <= max_age_hours:
                return _attach_data_version(
                    {**current, "cached": True, "stale": False}, db_path
                )

        try:
            with DVFiskClient() as client:
                payload = client.get_sers_vix_report(drainage_basin=haro_nr)
        except DVFiskError as exc:
            if current:
                return _attach_data_version(
                    {
                        **current,
                        "cached": True,
                        "stale": True,
                        "warning": f"API fetch failed, serving cache: {exc}",
                    },
                    db_path,
                )
            raise SersApiError(str(exc)) from exc

        curated = [_curate_vix_row(item, haro_nr) for item in payload]
        digest = hashlib.sha256(
            "\n".join(sorted(row[1] for row in curated)).encode("utf-8")
        ).hexdigest()
        years = [
            year
            for year in (_int_or_none(item.get("år")) for item in payload)
            if year is not None
        ]
        warnings = _vix_warnings(payload)
        fetched_at = _utc_now()

        connection = connect(db_path, readonly=False)
        try:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                "DELETE FROM vix_sampling WHERE basin_haro_nr = ?", (haro_nr,)
            )
            connection.executemany(VIX_INSERT, curated)
            connection.execute(
                """
                INSERT INTO vix_cache
                    (haro_nr, fetched_at, status, n_rows, min_year, max_year, sha256)
                VALUES (?, ?, 'ok', ?, ?, ?, ?)
                ON CONFLICT(haro_nr) DO UPDATE SET
                    fetched_at = excluded.fetched_at,
                    status = excluded.status,
                    n_rows = excluded.n_rows,
                    min_year = excluded.min_year,
                    max_year = excluded.max_year,
                    sha256 = excluded.sha256
                """,
                (
                    haro_nr,
                    fetched_at,
                    len(curated),
                    min(years) if years else None,
                    max(years) if years else None,
                    digest,
                ),
            )
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    result = {
        "haro_nr": haro_nr,
        "fetched_at": fetched_at,
        "status": "ok",
        "n_rows": len(curated),
        "min_year": min(years) if years else None,
        "max_year": max(years) if years else None,
        "sha256": digest,
        "cached": False,
        "stale": False,
    }
    if warnings:
        result["warnings"] = warnings
    return _attach_data_version(
        result,
        db_path,
    )


def vix_series(
    connection: sqlite3.Connection,
    *,
    provplats_id: int | None = None,
    lokal_id: str | None = None,
    vattendrag: str | None = None,
    haro_nr: int | None = None,
    min_year: int | None = None,
    max_year: int | None = None,
    fields: Iterable[str] | None = None,
    limit: int | None = DEFAULT_LIMIT,
    offset: int = 0,
) -> dict[str, Any]:
    """Query hydrated per-occasion VIX detail locally.

    ``fields`` replaces the default output with exactly the columns named,
    from any of the 244; see :func:`list_vix_fields`. Unknown names are
    rejected with suggestions rather than silently ignored.
    """
    if not _table_exists(connection, "vix_sampling"):
        raise SersUnavailable(
            "VIX detail is not available in this database; "
            "call hydrate_basin(haro_nr) first"
        )
    if not any((provplats_id, lokal_id, vattendrag, haro_nr)):
        raise SersInvalidFilter(
            "provide at least one of provplats_id, lokal_id, vattendrag, "
            "or haro_nr"
        )

    where = ["1 = 1"]
    params: dict[str, Any] = {}
    if lokal_id is not None:
        row = connection.execute(
            "SELECT provplats_id FROM site WHERE lokal_id = ?", (lokal_id,)
        ).fetchone()
        if row is None:
            raise SersNotFound(f"site not found: {lokal_id!r}")
        if row[0] is None:
            raise SersNotFound(
                f"site {lokal_id!r} has no provplats_id and cannot be "
                "joined to VIX detail"
            )
        provplats_id = row[0]
    if provplats_id is not None:
        where.append('"provplatsID" = :provplats_id')
        params["provplats_id"] = provplats_id
    if vattendrag:
        vattendrag = _canonical_stream(connection, vattendrag)
        where.append("vattendrag = :vattendrag")
        params["vattendrag"] = vattendrag
    if haro_nr is not None:
        _require_basin(connection, haro_nr)
        where.append("basin_haro_nr = :haro_nr")
        params["haro_nr"] = haro_nr
    if min_year is not None:
        where.append('"år" >= :min_year')
        params["min_year"] = min_year
    if max_year is not None:
        where.append('"år" <= :max_year')
        params["max_year"] = max_year

    clause = " AND ".join(where)
    total = connection.execute(
        f"SELECT COUNT(*) FROM vix_sampling WHERE {clause}", params
    ).fetchone()[0]

    chosen = _resolve_vix_fields(fields)
    columns = ", ".join(VIX_SQL[VIX_NAMES.index(name)] for name in chosen)
    limit = _clamp(limit)
    offset = max(0, offset)
    rows = _rows(
        connection.execute(
            f"""
            SELECT {columns}
            FROM vix_sampling
            WHERE {clause}
            ORDER BY "år", "fiskedatum", "provplatsID", "lokalnr"
            LIMIT :limit OFFSET :offset
            """,
            {**params, "limit": limit, "offset": offset},
        )
    )
    for row in rows:
        if "viX_klass" in row:
            row["vix_class_label"] = VIX_KLASS_LABELS.get(row["viX_klass"])

    cache = _rows(
        connection.execute(
            "SELECT haro_nr, fetched_at, n_rows, min_year, max_year FROM vix_cache"
        )
    ) if _table_exists(connection, "vix_cache") else []

    return {
        "total": total,
        "count": len(rows),
        "offset": offset,
        "truncated": offset + len(rows) < total,
        "fields": list(chosen),
        "rows": rows,
        "cache": cache,
        "data_version": data_version(connection),
    }


def list_vix_fields(
    connection: sqlite3.Connection,
    *,
    match: str | None = None,
    limit: int | None = 300,
    offset: int = 0,
) -> dict[str, Any]:
    """Describe the VIX detail columns.

    ``vix_sampling`` mirrors the 244 fields of the API, which is more than a
    reply can carry. This is the discovery step: search by name or by any of
    the labels, then pass the names to ``vix_series(fields=[...])``.
    """
    if not _table_exists(connection, "vix_field"):
        raise SersUnavailable(
            "this database has no vix_field table; rebuild it with "
            "importer/build_db.py --rebuild"
        )

    where = "1 = 1"
    params: dict[str, Any] = {}
    if match:
        where = (
            "(name LIKE :q OR label_sv LIKE :q OR label_en LIKE :q "
            "OR note LIKE :q)"
        )
        params["q"] = f"%{match}%"

    total = connection.execute(
        f"SELECT COUNT(*) FROM vix_field WHERE {where}", params
    ).fetchone()[0]
    limit = _clamp(limit)
    offset = max(0, offset)
    rows = _rows(
        connection.execute(
            f"""
            SELECT name, sql_type, label_sv, label_en, unit, note
            FROM vix_field
            WHERE {where}
            ORDER BY name
            LIMIT :limit OFFSET :offset
            """,
            {**params, "limit": limit, "offset": offset},
        )
    )
    return {
        "total": total,
        "count": len(rows),
        "offset": offset,
        "truncated": offset + len(rows) < total,
        "fields": rows,
        "default_fields": list(DEFAULT_VIX_FIELDS),
        "data_version": data_version(connection),
    }


# ---------------------------------------------------------------------------
# Snapshot refresh (admin)
# ---------------------------------------------------------------------------


def refresh_snapshot(db_path: Path | None = None, *, timeout: float = 300.0) -> dict[str, Any]:
    """Refetch the JSON snapshot and rebuild the database.

    Hydrated VIX detail is lost by the rebuild; it is refetched per basin on
    demand, so this is a deliberate trade: a fresh snapshot is worth more than
    a stale cache.
    """
    root = repo_root()
    environment = dict(os.environ)
    target = Path(db_path).expanduser() if db_path else default_db_path()
    environment["SERS_DB"] = str(target)

    build = [sys.executable, str(root / "importer" / "build_db.py"), "--rebuild"]
    # build_db.py takes --db explicitly; it does not read SERS_DB itself.
    build += ["--db", str(target)]

    steps = [
        ("fetch", [sys.executable, str(root / "importer" / "fetch_sers.py"), "--force"]),
        ("build", build),
    ]
    output: list[str] = []
    for name, command in steps:
        result = subprocess.run(
            command,
            cwd=root,
            env=environment,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        output.append(result.stdout)
        if result.returncode != 0:
            raise SersError(
                f"{name} failed (exit {result.returncode}): "
                f"{result.stderr.strip()[:500]}"
            )
    return {"status": "ok", "output": "\n".join(output).strip()}
