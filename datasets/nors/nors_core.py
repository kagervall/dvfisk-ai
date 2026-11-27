"""Core query and hydration layer for the NORS SQLite index.

Both adapters are thin wrappers over this module:

* ``nors_index.py`` — CLI for humans and shell-capable agents.
* ``mcp_server.py`` — MCP tools for Hermes, opencode, and other agents.

The design idea is different from SERS. The aggregated NORS report is only
about 4 MB and covers every lake, so lake-level questions are answered from
the local index without any network call. The detail endpoints are per lake
and small, so ``hydrate_lake`` fetches one lake's catch rows (and optionally
individual fish lengths) only when a question needs within-lake detail.
"""
from __future__ import annotations

import difflib
import fcntl
import hashlib
import json
import math
import os
import sqlite3
import statistics
import subprocess
import sys
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from dvfisk.client import DVFiskClient, DVFiskError
from dvfisk.db import (
    DEFAULT_LIMIT,
    ApiError as NorsApiError,
    InvalidFilter as NorsInvalidFilter,
    NotFound as NorsNotFound,
    SchemaMismatch as NorsSchemaMismatch,
    ToolError as NorsError,
    Unavailable as NorsUnavailable,
    clamp as _clamp,
    connect as _connect,
    data_version,
    dataset_data_dir,
    is_offline,
    meta as _meta,
    repo_root,
    rows as _rows,
    utc_now,
)
from datasets.nors.build_db import SCHEMA_VERSION
from datasets.nors.nors_labels import (
    DEFAULT_FISH_FIELDS,
    DEFAULT_LAKE_FIELDS,
    DEFAULT_NET_FIELDS,
    STATUS_CLASSES,
    STATUS_CODES,
    canonical_species,
    species_variants,
)

DB_NAME = "nors.sqlite3"
DEFAULT_MAX_AGE_HOURS = 24 * 7
BUILD_COMMAND = "python3 -m datasets.nors.build_db"

RESOLVE_KINDS = ("county", "basin", "lake", "site", "species")
DEFAULT_RESOLVE_KINDS = ("county", "basin", "lake", "species")
SUGGESTION_LIMIT = 5
CATCH_LEVELS = ("net", "fish")

#: Ordering for depth zones, which are strings from the API.
DEPTH_ZONE_ORDER = (
    "<3 m",
    "3-5.9 m",
    "6-11.9 m",
    "12-19.9 m",
    "20-35 m",
    "35-50 m",
    "50-75 m",
    ">75 m",
    "0-6 m",
    "6-12 m",
    "12-18 m",
)

NET_FIELDS = (
    "datum",
    "year",
    "lokal",
    "net_number",
    "net_number_int",
    "net_type",
    "net_code",
    "species",
    "depth_from",
    "depth_to",
    "depth_zone",
    "count",
    "weight_g",
)

FISH_FIELDS = (
    "datum",
    "year",
    "lokal",
    "net_number",
    "species",
    "length_mm",
)


# ---------------------------------------------------------------------------
# Paths and connections
# ---------------------------------------------------------------------------


def default_db_path() -> Path:
    override = os.environ.get("NORS_DB")
    if override:
        return Path(override).expanduser()
    return dataset_data_dir("nors") / DB_NAME


def offline() -> bool:
    return is_offline("nors")


def connect(
    db_path: Path | None = None, *, readonly: bool = True
) -> sqlite3.Connection:
    path = Path(db_path).expanduser() if db_path else default_db_path()
    return _connect(
        path,
        expected_schema=SCHEMA_VERSION,
        dataset="NORS",
        env_var="NORS_DB",
        build_command=BUILD_COMMAND,
        readonly=readonly,
    )


@contextmanager
def open_db(
    db_path: Path | None = None, *, readonly: bool = True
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


def _float_or_none(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _norm_text(value: Any) -> str:
    return str(value or "").strip()


def _norm_lokal(value: Any) -> str:
    return _norm_text(value)


def _net_number(value: Any) -> tuple[str, int | None]:
    if value is None or value == "":
        return "", None
    if isinstance(value, float) and value.is_integer():
        number = int(value)
        return str(number), number
    text = str(value).strip()
    return text, _int_or_none(text)


# ---------------------------------------------------------------------------
# Snapshot metadata
# ---------------------------------------------------------------------------


def snapshot_info(connection: sqlite3.Connection) -> dict[str, Any]:
    meta = _meta(connection)
    years = connection.execute(
        "SELECT MIN(first_year), MAX(last_year) FROM lake_site"
    ).fetchone()
    species = connection.execute(
        "SELECT COUNT(*) FROM species WHERE name = canonical"
    ).fetchone()[0]

    cache_rows: list[dict[str, Any]] = []
    if _table_exists(connection, "nors_cache"):
        cache_rows = _rows(
            connection.execute(
                """
                SELECT scope, scope_key, kind, fetched_at, n_rows, status
                FROM nors_cache
                ORDER BY fetched_at DESC
                """
            )
        )

    fangst_lakes = [
        row
        for row in cache_rows
        if row["kind"] == "fangst" and row["scope"] == "lake"
    ]
    individ_lakes = [
        row
        for row in cache_rows
        if row["kind"] == "individ" and row["scope"] == "lake"
    ]
    fangst_counties = [
        row
        for row in cache_rows
        if row["kind"] == "fangst" and row["scope"] == "county"
    ]
    individ_counties = [
        row
        for row in cache_rows
        if row["kind"] == "individ" and row["scope"] == "county"
    ]

    return {
        "schema_version": meta.get("schema_version"),
        "snapshot_fetched_at": meta.get("snapshot_fetched_at"),
        "built_at": meta.get("built_at"),
        "source_sha256": meta.get("source_sha256"),
        "row_counts": {
            "lake": connection.execute("SELECT COUNT(*) FROM lake").fetchone()[0],
            "lake_site": connection.execute(
                "SELECT COUNT(*) FROM lake_site"
            ).fetchone()[0],
            "lake_year": connection.execute(
                "SELECT COUNT(*) FROM lake_year"
            ).fetchone()[0],
            "lake_species": connection.execute(
                "SELECT COUNT(*) FROM lake_species"
            ).fetchone()[0],
            "species": species,
            "county": connection.execute("SELECT COUNT(*) FROM county").fetchone()[0],
            "drainage_basin": connection.execute(
                "SELECT COUNT(*) FROM drainage_basin"
            ).fetchone()[0],
            "lake_municipality": connection.execute(
                "SELECT COUNT(*) FROM lake_municipality"
            ).fetchone()[0],
        },
        "years": {"first": years[0], "last": years[1]},
        "eqr8": {
            "with_latest": connection.execute(
                "SELECT COUNT(*) FROM lake_site WHERE latest_eqr8 IS NOT NULL"
            ).fetchone()[0]
        },
        "detail": {
            "fangst_lakes": sum(
                1
                for row in fangst_lakes
                if row["status"] == "ok" and row["n_rows"] > 0
            ),
            "individ_lakes": sum(
                1
                for row in individ_lakes
                if row["status"] == "ok" and row["n_rows"] > 0
            ),
            "fangst_counties": sum(
                1
                for row in fangst_counties
                if row["status"] == "ok" and row["n_rows"] > 0
            ),
            "individ_counties": sum(
                1
                for row in individ_counties
                if row["status"] == "ok" and row["n_rows"] > 0
            ),
            "cache": cache_rows,
        },
        "offline": offline(),
        "data_version": data_version(connection),
    }


# ---------------------------------------------------------------------------
# Reference lists
# ---------------------------------------------------------------------------


def list_counties(connection: sqlite3.Connection) -> dict[str, Any]:
    rows = _rows(
        connection.execute(
            """
            SELECT c.lan,
                   c.api_lan,
                   c.has_detail,
                   COUNT(DISTINCT l.lake_key) AS n_lakes,
                   MIN(s.first_year)          AS first_year,
                   MAX(s.last_year)           AS last_year
            FROM county c
            LEFT JOIN lake l ON l.county = c.lan
            LEFT JOIN lake_site s ON s.lake_key = l.lake_key
            GROUP BY c.lan, c.api_lan, c.has_detail
            ORDER BY c.lan
            """
        )
    )
    for row in rows:
        row["has_detail"] = bool(row["has_detail"])
    return {
        "count": len(rows),
        "counties": rows,
        "data_version": data_version(connection),
    }


def list_basins(
    connection: sqlite3.Connection, *, min_year: int | None = None
) -> dict[str, Any]:
    rows = _rows(
        connection.execute(
            """
            SELECT b.haro_nr,
                   b.name,
                   COUNT(DISTINCT l.lake_key) AS n_lakes,
                   MIN(s.first_year)          AS first_year,
                   MAX(s.last_year)           AS last_year
            FROM drainage_basin b
            LEFT JOIN lake l ON l.basin_nr = b.haro_nr
            LEFT JOIN lake_site s ON s.lake_key = l.lake_key
            GROUP BY b.haro_nr, b.name
            HAVING (:min_year IS NULL OR MAX(s.last_year) >= :min_year)
            ORDER BY b.name
            """,
            {"min_year": min_year},
        )
    )
    return {
        "count": len(rows),
        "basins": rows,
        "data_version": data_version(connection),
    }


def list_species(connection: sqlite3.Connection) -> dict[str, Any]:
    rows = _rows(
        connection.execute(
            """
            SELECT sp.name,
                   sp.canonical,
                   sp.n_lakes,
                   GROUP_CONCAT(sa.alias, ', ') AS aliases
            FROM species sp
            LEFT JOIN species_alias sa ON sa.canonical = sp.name
            WHERE sp.name = sp.canonical
            GROUP BY sp.name, sp.canonical, sp.n_lakes
            ORDER BY sp.n_lakes DESC, sp.name
            """
        )
    )
    return {
        "count": len(rows),
        "species": rows,
        "data_version": data_version(connection),
    }


# ---------------------------------------------------------------------------
# Canonicalisation helpers
# ---------------------------------------------------------------------------


def _canonical_county(
    connection: sqlite3.Connection, name: str
) -> dict[str, Any]:
    needle = name.strip()
    row = connection.execute(
        """
        SELECT lan, api_lan, has_detail
        FROM county
        WHERE lan = :needle COLLATE NOCASE
           OR api_lan = :needle COLLATE NOCASE
        """,
        {"needle": needle},
    ).fetchone()
    if row is not None:
        return {
            "lan": row["lan"],
            "api_lan": row["api_lan"],
            "has_detail": bool(row["has_detail"]),
        }

    names = [
        row[0]
        for row in connection.execute(
            "SELECT lan FROM county UNION SELECT api_lan FROM county "
            "WHERE api_lan IS NOT NULL"
        )
    ]
    suggestions = difflib.get_close_matches(needle, names, n=3, cutoff=0.5)
    raise NorsInvalidFilter(
        f"unknown county: {name!r}",
        hint="try one of: " + ", ".join(suggestions or sorted(names)[:5]),
    )


def _canonical_basin(
    connection: sqlite3.Connection, haro_nr: int | str
) -> int:
    code = _int_or_none(haro_nr)
    if code is None:
        raise NorsInvalidFilter(f"unknown drainage basin code: {haro_nr!r}")
    row = connection.execute(
        "SELECT 1 FROM drainage_basin WHERE haro_nr = ?", (code,)
    ).fetchone()
    if row is None:
        raise NorsInvalidFilter(
            f"unknown drainage basin code: {haro_nr!r}",
            hint="use list_basins() or resolve_name() to find the haro_nr code",
        )
    return code


def _canonical_species(
    connection: sqlite3.Connection, name: str
) -> str:
    needle = name.strip()
    row = connection.execute(
        "SELECT canonical FROM species WHERE name = :needle COLLATE NOCASE",
        {"needle": needle},
    ).fetchone()
    if row is None:
        row = connection.execute(
            "SELECT canonical FROM species_alias "
            "WHERE alias = :needle COLLATE NOCASE",
            {"needle": needle},
        ).fetchone()
    if row is None:
        mapped = canonical_species(needle)
        row = connection.execute(
            "SELECT canonical FROM species WHERE name = :needle COLLATE NOCASE",
            {"needle": mapped},
        ).fetchone()
    if row is not None:
        return row[0]

    # A species can exist only in the detail endpoint (for example Strömming
    # in Kalmar). Accept it once the lake's detail is hydrated.
    for table in ("fangst", "individ"):
        if _table_exists(connection, table):
            detail = connection.execute(
                f"SELECT species FROM {table} "
                "WHERE species = :needle COLLATE NOCASE LIMIT 1",
                {"needle": needle},
            ).fetchone()
            if detail is not None:
                return canonical_species(detail[0])

    names = [
        row[0]
        for row in connection.execute(
            "SELECT name FROM species UNION SELECT alias FROM species_alias"
        )
    ]
    for table in ("fangst", "individ"):
        if _table_exists(connection, table):
            names.extend(
                row[0]
                for row in connection.execute(
                    f"SELECT DISTINCT species FROM {table}"
                )
                if row[0]
            )
    suggestions = difflib.get_close_matches(needle, names, n=5, cutoff=0.6)
    raise NorsInvalidFilter(
        f"unknown species: {name!r}",
        hint=("did you mean: " + ", ".join(suggestions))
        if suggestions
        else "use list_species() to see the species names",
    )


def _species_names(
    connection: sqlite3.Connection, canonical: str
) -> list[str]:
    names = {canonical}
    names.update(species_variants(canonical))
    names.update(
        row[0]
        for row in connection.execute(
            "SELECT name FROM species WHERE canonical = ?", (canonical,)
        )
    )
    names.update(
        row[0]
        for row in connection.execute(
            "SELECT alias FROM species_alias WHERE canonical = ?", (canonical,)
        )
    )
    return sorted(name for name in names if name)


def _validate_status_class(value: str | None) -> str | None:
    if value is None:
        return None
    code = value.strip().upper()
    if code not in STATUS_CODES:
        raise NorsInvalidFilter(
            f"unknown status class: {value!r}",
            hint="use one of: " + ", ".join(code for code, _ in STATUS_CLASSES),
        )
    return code


def _validate_net_type(value: str | None, *, default: str = "B") -> str:
    if value is None:
        return default
    code = value.strip()
    upper = code.upper()
    if upper == "ALL":
        return "all"
    if upper not in {"B", "P"}:
        raise NorsInvalidFilter(
            f"unknown net type: {value!r}", hint="use one of: B, P, all"
        )
    return upper


def _validate_method(connection: sqlite3.Connection, value: str | None) -> str | None:
    if value is None:
        return None
    methods = [
        row[0]
        for row in connection.execute(
            "SELECT DISTINCT method FROM lake_site WHERE method IS NOT NULL"
        )
    ]
    folded = value.strip().casefold()
    for method in methods:
        if method.casefold() == folded:
            return method
    suggestions = difflib.get_close_matches(value, methods, n=3, cutoff=0.5)
    raise NorsInvalidFilter(
        f"unknown method: {value!r}",
        hint="try one of: " + ", ".join(suggestions or sorted(methods)),
    )


def _lake_row(
    connection: sqlite3.Connection,
    lake_key: str | None = None,
    name: str | None = None,
    county: str | None = None,
) -> dict[str, Any]:
    if lake_key:
        row = connection.execute(
            "SELECT * FROM lake WHERE lake_key = ?", (lake_key,)
        ).fetchone()
        if row is None:
            raise NorsNotFound(f"lake not found: {lake_key!r}")
        return dict(row)

    if not name:
        raise NorsInvalidFilter("provide lake_key or name")

    where = "(name_folded = :folded OR full_name = :name COLLATE NOCASE "
    where += "OR lake_key = :name)"
    params: dict[str, Any] = {"folded": name.strip().casefold(), "name": name.strip()}
    if county:
        canonical = _canonical_county(connection, county)
        where += " AND county = :lan"
        params["lan"] = canonical["lan"]

    rows = _rows(
        connection.execute(
            f"SELECT * FROM lake WHERE {where} ORDER BY name, lake_key",
            params,
        )
    )
    if not rows:
        raise NorsNotFound(
            f"lake not found: {name!r}",
            hint="use resolve_name() to search lake names",
        )
    if len(rows) > 1:
        candidates = ", ".join(
            f"{row['lake_key']} {row['name']} ({row['county']})"
            for row in rows[:5]
        )
        raise NorsInvalidFilter(
            f"lake name is ambiguous: {name!r}",
            hint=f"use lake_key; candidates: {candidates}",
        )
    return rows[0]


def _lake_item(
    connection: sqlite3.Connection,
    row: dict[str, Any],
    *,
    with_stats: bool = False,
) -> dict[str, Any]:
    item = {
        "kind": "lake",
        "name": row["name"],
        "lake_key": row["lake_key"],
        "full_name": row["full_name"],
        "county": row["county"],
        "basin_nr": row["basin_nr"],
        "basin_name": row["basin_name"],
        "n_sites": row["n_sites"],
        "first_year": row["first_year"],
        "last_year": row["last_year"],
        "area_ha": row["area_ha"],
        "max_depth_m": row["max_depth_m"],
    }
    if with_stats and row["n_sites"] == 1:
        stats = connection.execute(
            "SELECT latest_eqr8, eqr8_class FROM lake_site "
            "WHERE lake_key = ? AND latest_eqr8 IS NOT NULL LIMIT 1",
            (row["lake_key"],),
        ).fetchone()
        if stats is not None:
            item["latest_eqr8"] = stats["latest_eqr8"]
            item["eqr8_class"] = stats["eqr8_class"]
    return item


def _resolve_group(item: dict[str, Any]) -> tuple[Any, ...]:
    kind = item["kind"]
    if kind == "lake":
        return ("lake", item["lake_key"])
    if kind == "site":
        return ("site", item["lake_key"], item["lokal"])
    if kind == "county":
        return ("county", item["name"])
    if kind == "basin":
        return ("basin", item["haro_nr"])
    if kind == "species":
        return ("species", item["name"])
    return (kind, item.get("name"))


# ---------------------------------------------------------------------------
# Name resolution
# ---------------------------------------------------------------------------


def resolve_name(
    connection: sqlite3.Connection,
    text: str,
    *,
    kind: str | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    """Resolve a user-supplied name to exact counties, basins, lakes, species.

    The response separates an answer from a question:

    * ``exact_matches`` -- exact hits, capped at ``limit``
    * ``exact_total``   -- how many exist, including those not returned
    * ``kinds``         -- exact hits per kind, zeros included
    * ``suggestions``   -- near misses, only when nothing matched exactly
    * ``truncated``     -- ``exact_total`` exceeds the returned list
    * ``ambiguous``     -- more than one distinct place matched

    ``site`` matches are excluded unless ``kind="site"`` is requested, because
    ``Hela sjön`` is the sub-site name of more than four thousand lakes.
    """
    needle = text.strip()
    if not needle:
        raise NorsInvalidFilter("empty name")
    if kind is not None and kind not in RESOLVE_KINDS:
        raise NorsInvalidFilter(
            f"unknown kind: {kind!r}",
            hint="use one of: " + ", ".join(RESOLVE_KINDS),
        )

    folded = needle.casefold()
    limit = _clamp(limit, default=20)
    want = (kind,) if kind else DEFAULT_RESOLVE_KINDS

    exact: list[dict[str, Any]] = []
    suggestions: list[dict[str, Any]] = []
    kinds = {name: 0 for name in RESOLVE_KINDS}
    groups: set[tuple[Any, ...]] = set()
    seen: set[tuple[Any, ...]] = set()
    offered: set[tuple[Any, ...]] = set()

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
        for row in connection.execute(
            "SELECT lan, api_lan, has_detail FROM county ORDER BY lan"
        ):
            names = [row["lan"], row["api_lan"]]
            item = {
                "kind": "county",
                "name": row["lan"],
                "api_lan": row["api_lan"],
                "has_detail": bool(row["has_detail"]),
            }
            key = ("county", row["lan"])
            if any(name and name.casefold() == folded for name in names):
                record(item, key)
            elif any(name and folded in name.casefold() for name in names):
                offer(item, key)

    if "basin" in want:
        for row in connection.execute(
            "SELECT haro_nr, name FROM drainage_basin ORDER BY name"
        ):
            item = {
                "kind": "basin",
                "name": row["name"],
                "haro_nr": row["haro_nr"],
            }
            key = ("basin", row["haro_nr"])
            if str(row["haro_nr"]) == needle or row["name"].casefold() == folded:
                record(item, key)
            elif folded in row["name"].casefold():
                offer(item, key)

    if "lake" in want:
        for row in connection.execute(
            "SELECT * FROM lake WHERE name_folded = :folded "
            "OR full_name = :needle COLLATE NOCASE "
            "OR lake_key = :needle ORDER BY name, lake_key",
            {"folded": folded, "needle": needle},
        ):
            record(
                _lake_item(connection, dict(row), with_stats=True),
                ("lake", row["lake_key"]),
            )
        if not exact:
            for row in connection.execute(
                "SELECT * FROM lake WHERE name_folded LIKE :like "
                "OR full_name LIKE :like ORDER BY name, lake_key LIMIT 50",
                {"like": f"%{folded}%"},
            ):
                offer(
                    _lake_item(connection, dict(row)),
                    ("lake", row["lake_key"]),
                )

    if "site" in want:
        for row in connection.execute(
            """
            SELECT s.lake_key, s.lokal, s.station_id, s.first_year, s.last_year,
                   l.name AS lake_name, l.county, l.basin_nr
            FROM lake_site s
            JOIN lake l ON l.lake_key = s.lake_key
            WHERE s.lokal = :needle COLLATE NOCASE
            ORDER BY l.county, l.name, s.lokal
            """,
            {"needle": needle},
        ):
            item = {
                "kind": "site",
                "lake_key": row["lake_key"],
                "lake_name": row["lake_name"],
                "lokal": row["lokal"],
                "station_id": row["station_id"],
                "county": row["county"],
                "basin_nr": row["basin_nr"],
                "first_year": row["first_year"],
                "last_year": row["last_year"],
            }
            record(item, ("site", row["lake_key"], row["lokal"]))
        if not exact:
            for row in connection.execute(
                """
                SELECT s.lake_key, s.lokal, s.station_id, s.first_year,
                       s.last_year, l.name AS lake_name, l.county, l.basin_nr
                FROM lake_site s
                JOIN lake l ON l.lake_key = s.lake_key
                WHERE s.lokal LIKE :like
                ORDER BY l.county, l.name, s.lokal LIMIT 50
                """,
                {"like": f"%{needle}%"},
            ):
                item = {
                    "kind": "site",
                    "lake_key": row["lake_key"],
                    "lake_name": row["lake_name"],
                    "lokal": row["lokal"],
                    "station_id": row["station_id"],
                    "county": row["county"],
                    "basin_nr": row["basin_nr"],
                    "first_year": row["first_year"],
                    "last_year": row["last_year"],
                }
                offer(item, ("site", row["lake_key"], row["lokal"]))

    if "species" in want:
        for row in connection.execute(
            """
            SELECT sp.name, sp.canonical, sp.n_lakes,
                   (SELECT GROUP_CONCAT(sa.alias, ', ')
                      FROM species_alias sa
                     WHERE sa.canonical = sp.name) AS aliases
            FROM species sp
            WHERE sp.name = sp.canonical
              AND (sp.name = :needle COLLATE NOCASE
                   OR EXISTS (SELECT 1 FROM species_alias sa
                               WHERE sa.canonical = sp.name
                                 AND sa.alias = :needle COLLATE NOCASE))
            ORDER BY sp.n_lakes DESC, sp.name
            """,
            {"needle": needle},
        ):
            item = {
                "kind": "species",
                "name": row["name"],
                "aliases": row["aliases"].split(", ") if row["aliases"] else [],
                "n_lakes": row["n_lakes"],
            }
            record(item, ("species", row["name"]))
        if not exact:
            for row in connection.execute(
                """
                SELECT sp.name, sp.canonical, sp.n_lakes,
                       (SELECT GROUP_CONCAT(sa.alias, ', ')
                          FROM species_alias sa
                         WHERE sa.canonical = sp.name) AS aliases
                FROM species sp
                WHERE sp.name = sp.canonical
                  AND (sp.name LIKE :like
                       OR EXISTS (SELECT 1 FROM species_alias sa
                                   WHERE sa.canonical = sp.name
                                     AND sa.alias LIKE :like))
                ORDER BY sp.n_lakes DESC, sp.name LIMIT 20
                """,
                {"like": f"%{needle}%"},
            ):
                item = {
                    "kind": "species",
                    "name": row["name"],
                    "aliases": row["aliases"].split(", ") if row["aliases"] else [],
                    "n_lakes": row["n_lakes"],
                }
                offer(item, ("species", row["name"]))

    exact_total = sum(kinds.values())
    if exact_total == 0 and not suggestions:
        # A typo produced no substring hit. Offer near names across the
        # requested kinds, so the caller has something to correct.
        pool: list[tuple[str, str, dict[str, Any], tuple[Any, ...]]] = []
        if "county" in want:
            for row in connection.execute("SELECT lan FROM county"):
                pool.append((
                    row["lan"],
                    "county",
                    {"kind": "county", "name": row["lan"]},
                    ("county", row["lan"]),
                ))
        if "basin" in want:
            for row in connection.execute(
                "SELECT haro_nr, name FROM drainage_basin"
            ):
                pool.append((
                    row["name"],
                    "basin",
                    {
                        "kind": "basin",
                        "name": row["name"],
                        "haro_nr": row["haro_nr"],
                    },
                    ("basin", row["haro_nr"]),
                ))
        if "lake" in want:
            for row in connection.execute(
                "SELECT lake_key, name FROM lake"
            ):
                pool.append((
                    row["name"],
                    "lake",
                    {
                        "kind": "lake",
                        "name": row["name"],
                        "lake_key": row["lake_key"],
                    },
                    ("lake", row["lake_key"]),
                ))
        if "species" in want:
            for row in connection.execute(
                "SELECT name FROM species WHERE name = canonical"
            ):
                pool.append((
                    row["name"],
                    "species",
                    {"kind": "species", "name": row["name"]},
                    ("species", row["name"]),
                ))
        close = difflib.get_close_matches(
            needle, [item[0] for item in pool], n=SUGGESTION_LIMIT, cutoff=0.7
        )
        for name in close:
            for candidate in pool:
                if candidate[0] == name:
                    offer(candidate[2], candidate[3])
                    break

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
# Lake queries
# ---------------------------------------------------------------------------


def find_lakes(
    connection: sqlite3.Connection,
    *,
    county: str | None = None,
    basin_nr: int | None = None,
    species: str | None = None,
    name: str | None = None,
    min_year: int | None = None,
    max_year: int | None = None,
    eqr8_class: str | None = None,
    method: str | None = None,
    municipality: str | None = None,
    has_eqr8: bool | None = None,
    limit: int | None = DEFAULT_LIMIT,
    offset: int = 0,
) -> dict[str, Any]:
    """Find lakes and their sub-sites in the local NORS index.

    One row per ``lake_site``. Most lakes have a single row called
    ``Hela sjön``; large lakes return several rows. ``lake_total`` counts
    distinct water bodies, while ``total`` counts site rows.
    """
    lan = _canonical_county(connection, county)["lan"] if county else None
    code = _canonical_basin(connection, basin_nr) if basin_nr is not None else None
    canonical = _canonical_species(connection, species) if species else None
    status = _validate_status_class(eqr8_class)
    method = _validate_method(connection, method)
    if municipality is not None:
        mapped = connection.execute(
            "SELECT COUNT(*) FROM lake_municipality"
        ).fetchone()[0]
        if not mapped:
            raise NorsUnavailable(
                "municipality mapping is not available in this database",
                "run fetch_nors with --municipalities, then rebuild",
            )

    where = ["1 = 1"]
    params: dict[str, Any] = {}
    if lan:
        where.append("l.county = :lan")
        params["lan"] = lan
    if code is not None:
        where.append("l.basin_nr = :basin_nr")
        params["basin_nr"] = code
    if name:
        where.append("l.name_folded LIKE :name")
        params["name"] = f"%{name.strip().casefold()}%"
    if min_year is not None:
        where.append("s.last_year >= :min_year")
        params["min_year"] = min_year
    if max_year is not None:
        where.append("s.first_year <= :max_year")
        params["max_year"] = max_year
    if status:
        where.append("s.eqr8_class = :eqr8_class")
        params["eqr8_class"] = status
    if has_eqr8 is True:
        where.append("s.latest_eqr8 IS NOT NULL")
    elif has_eqr8 is False:
        where.append("s.latest_eqr8 IS NULL")
    if method:
        where.append("s.method = :method")
        params["method"] = method
    if municipality:
        where.append(
            "EXISTS (SELECT 1 FROM lake_municipality lm "
            "WHERE lm.lake_key = l.lake_key AND lm.kommun = :kommun COLLATE NOCASE)"
        )
        params["kommun"] = municipality.strip()
    if canonical:
        names = _species_names(connection, canonical)
        placeholders = []
        for index, value in enumerate(names):
            key = f"sp{index}"
            placeholders.append(f":{key}")
            params[key] = value
        where.append(
            "EXISTS (SELECT 1 FROM lake_species ls "
            "WHERE ls.lake_key = l.lake_key AND ls.lokal = s.lokal "
            f"AND ls.species IN ({', '.join(placeholders)}))"
        )

    clause = " AND ".join(where)
    totals = connection.execute(
        f"""
        SELECT COUNT(*) AS total,
               COUNT(DISTINCT l.lake_key) AS lake_total
        FROM lake l
        JOIN lake_site s ON s.lake_key = l.lake_key
        WHERE {clause}
        """,
        params,
    ).fetchone()

    limit = _clamp(limit)
    offset = max(0, offset)
    rows = _rows(
        connection.execute(
            f"""
            SELECT l.lake_key,
                   l.name,
                   l.full_name,
                   l.county,
                   l.basin_nr,
                   l.basin_name,
                   l.area_ha,
                   l.max_depth_m,
                   l.elevation_m,
                   l.n_sites,
                   s.lokal,
                   s.station_id,
                   s.first_year,
                   s.last_year,
                   s.n_years,
                   s.n_occasions,
                   s.latest_eqr8,
                   s.eqr8_class,
                   s.latest_aindex,
                   s.aindex_class,
                   s.latest_eindex,
                   s.eindex_class,
                   s.npue_total,
                   s.wpue_total,
                   s.dominant_species,
                   s.dominant_species_pct,
                   s.n_species,
                   s.no_catch,
                   s.method,
                   s.net_type,
                   s.eqr8_mapping,
                   EXISTS (
                       SELECT 1 FROM fangst f WHERE f.lake_key = l.lake_key
                   ) AS has_fangst,
                   EXISTS (
                       SELECT 1 FROM individ i WHERE i.lake_key = l.lake_key
                   ) AS has_individ
            FROM lake l
            JOIN lake_site s ON s.lake_key = l.lake_key
            WHERE {clause}
            ORDER BY l.county, l.name, s.lokal, l.lake_key
            LIMIT :limit OFFSET :offset
            """,
            {**params, "limit": limit, "offset": offset},
        )
    )
    for row in rows:
        row["no_catch"] = bool(row["no_catch"])
        row["has_fangst"] = bool(row["has_fangst"])
        row["has_individ"] = bool(row["has_individ"])

    return {
        "query": {
            "county": lan,
            "basin_nr": code,
            "species": canonical,
            "name": name,
            "min_year": min_year,
            "max_year": max_year,
            "eqr8_class": status,
            "method": method,
            "municipality": municipality,
            "has_eqr8": has_eqr8,
        },
        "total": totals["total"],
        "lake_total": totals["lake_total"],
        "count": len(rows),
        "offset": offset,
        "truncated": offset + len(rows) < totals["total"],
        "lakes": rows,
        "data_version": data_version(connection),
    }


def get_lake(
    connection: sqlite3.Connection,
    *,
    lake_key: str | None = None,
    name: str | None = None,
    county: str | None = None,
) -> dict[str, Any]:
    """Everything recorded for one lake, including its sub-sites and years."""
    lake = _lake_row(connection, lake_key=lake_key, name=name, county=county)
    sites = _rows(
        connection.execute(
            "SELECT * FROM lake_site WHERE lake_key = ? ORDER BY lokal",
            (lake["lake_key"],),
        )
    )

    years_by_site: dict[str, list[dict[str, Any]]] = {}
    for row in connection.execute(
        "SELECT lokal, year, eqr8 FROM lake_year "
        "WHERE lake_key = ? ORDER BY lokal, year",
        (lake["lake_key"],),
    ):
        years_by_site.setdefault(row["lokal"], []).append(
            {"year": row["year"], "eqr8": row["eqr8"]}
        )

    species_by_site: dict[str, list[str]] = {}
    for row in connection.execute(
        "SELECT lokal, species FROM lake_species "
        "WHERE lake_key = ? ORDER BY lokal, species",
        (lake["lake_key"],),
    ):
        species_by_site.setdefault(row["lokal"], []).append(row["species"])

    for site in sites:
        site["no_catch"] = bool(site["no_catch"])
        site["years"] = [
            item["year"] for item in years_by_site.get(site["lokal"], [])
        ]
        site["eqr8_series"] = years_by_site.get(site["lokal"], [])
        site["species"] = species_by_site.get(site["lokal"], [])

    municipalities = _rows(
        connection.execute(
            "SELECT kommun, lan FROM lake_municipality "
            "WHERE lake_key = ? ORDER BY kommun",
            (lake["lake_key"],),
        )
    )
    detail = _cache_rows(connection, lake["lake_key"])

    return {
        "lake": lake,
        "sites": sites,
        "municipalities": municipalities,
        "detail": detail,
        "data_version": data_version(connection),
    }


def lake_series(
    connection: sqlite3.Connection,
    *,
    lake_key: str,
    lokal: str | None = None,
    min_year: int | None = None,
    max_year: int | None = None,
    net_type: str | None = "B",
) -> dict[str, Any]:
    """Per-year series for one lake.

    The aggregate gives the sampled years and, when the source series is
    unambiguous, EQR8. If catch detail is hydrated, the same rows gain
    per-year effort, species richness, NPUE and WPUE computed from the detail
    rows. ``net_type='B'`` is the default because the official NPUE/WPUE
    figures are benthic-net only.
    """
    lake = _lake_row(connection, lake_key=lake_key)
    net_type = _validate_net_type(net_type)

    site_clause = "AND lokal = :lokal" if lokal is not None else ""
    params: dict[str, Any] = {
        "lake_key": lake["lake_key"],
        "lokal": lokal,
        "min_year": min_year,
        "max_year": max_year,
        "net_type": net_type,
    }

    rows = _rows(
        connection.execute(
            f"""
            SELECT year,
                   MIN(eqr8) AS eqr8_min,
                   MAX(eqr8) AS eqr8_max,
                   COUNT(eqr8) AS n_eqr8_sites,
                   COUNT(*) AS n_sites
            FROM lake_year
            WHERE lake_key = :lake_key {site_clause}
              AND (:min_year IS NULL OR year >= :min_year)
              AND (:max_year IS NULL OR year <= :max_year)
            GROUP BY year
            ORDER BY year
            """,
            params,
        )
    )

    mappings = [
        row[0]
        for row in connection.execute(
            f"SELECT eqr8_mapping FROM lake_site WHERE lake_key = :lake_key "
            f"{site_clause}",
            params,
        )
    ]
    if not mappings:
        mapping = "unknown"
    elif len(set(mappings)) == 1:
        mapping = mappings[0]
    else:
        mapping = "mixed"

    cache = _cache_rows(connection, lake["lake_key"])
    fangst = next(
        (
            row
            for row in cache
            if row["kind"] == "fangst" and row["status"] == "ok" and row["n_rows"] > 0
        ),
        None,
    )
    individ = next(
        (
            row
            for row in cache
            if row["kind"] == "individ"
            and row["status"] == "ok"
            and row["n_rows"] > 0
        ),
        None,
    )

    detail_by_year: dict[int, dict[str, Any]] = {}
    if fangst:
        detail_rows = _rows(
            connection.execute(
                f"""
                SELECT year,
                       COUNT(DISTINCT datum || '|' || lokal || '|' || net_number)
                                                                   AS n_nets,
                       SUM(count)                                  AS n_fish,
                       SUM(weight_g)                               AS weight_g,
                       COUNT(DISTINCT CASE WHEN count > 0 THEN species END)
                                                                   AS n_species
                FROM fangst
                WHERE lake_key = :lake_key {site_clause}
                  AND (:net_type = 'all' OR net_type = :net_type)
                  AND (:min_year IS NULL OR year >= :min_year)
                  AND (:max_year IS NULL OR year <= :max_year)
                GROUP BY year
                ORDER BY year
                """,
                params,
            )
        )
        for row in detail_rows:
            detail_by_year[row["year"]] = {
                "n_nets": row["n_nets"],
                "n_fish": row["n_fish"],
                "weight_g": row["weight_g"],
                "n_species": row["n_species"],
                "npue": (
                    row["n_fish"] / row["n_nets"] if row["n_nets"] else None
                ),
                "wpue": (
                    row["weight_g"] / row["n_nets"] if row["n_nets"] else None
                ),
            }

    if individ:
        length_rows = _rows(
            connection.execute(
                f"""
                SELECT year,
                       COUNT(*)        AS n_individ,
                       AVG(length_mm)  AS mean_length_mm
                FROM individ
                WHERE lake_key = :lake_key {site_clause}
                  AND (:min_year IS NULL OR year >= :min_year)
                  AND (:max_year IS NULL OR year <= :max_year)
                GROUP BY year
                ORDER BY year
                """,
                params,
            )
        )
        for row in length_rows:
            target = detail_by_year.setdefault(row["year"], {})
            target["n_individ"] = row["n_individ"]
            target["mean_length_mm"] = row["mean_length_mm"]

    for row in rows:
        row["eqr8"] = row["eqr8_max"] if row["n_eqr8_sites"] == 1 else None
        row["eqr8_available"] = row["eqr8"] is not None
        row.update(detail_by_year.get(row["year"], {}))

    note = None
    if lokal is None and lake["n_sites"] > 1:
        note = (
            "This lake has several sub-sites; eqr8 is only filled when a year "
            "has exactly one site value. Pass lokal= for a site-specific series."
        )
    elif mapping == "unknown":
        note = (
            "The source EQR8 series cannot be mapped to years for this site; "
            "only the latest eqR8 is reliable. Hydrate the lake for per-year "
            "catch metrics."
        )
    elif mapping == "mixed":
        note = (
            "Sub-sites map EQR8 to years differently; pass lokal= to get one "
            "site's mapping."
        )

    return {
        "lake": {
            "lake_key": lake["lake_key"],
            "name": lake["name"],
            "county": lake["county"],
            "n_sites": lake["n_sites"],
        },
        "lokal": lokal,
        "eqr8_mapping": mapping,
        "eqr8_note": note,
        "detail": {
            "fangst": bool(fangst),
            "individ": bool(individ),
            "net_type": net_type,
        },
        "count": len(rows),
        "rows": rows,
        "cache": cache,
        "data_version": data_version(connection),
    }


# ---------------------------------------------------------------------------
# Detail hydration
# ---------------------------------------------------------------------------


def _cache_rows(
    connection: sqlite3.Connection, lake_key: str
) -> list[dict[str, Any]]:
    """Cache rows relevant to a lake: its own and its county's."""
    if not _table_exists(connection, "nors_cache"):
        return []
    lake = connection.execute(
        "SELECT county FROM lake WHERE lake_key = ?", (lake_key,)
    ).fetchone()
    clauses = ["(scope = 'lake' AND scope_key = :lake_key)"]
    params: dict[str, Any] = {"lake_key": lake_key}
    if lake is not None:
        clauses.append("(scope = 'county' AND scope_key = :county)")
        params["county"] = lake["county"]
    return _rows(
        connection.execute(
            "SELECT scope, scope_key, kind, lan, vatten, fetched_at, status, "
            f"n_rows, min_date, max_date FROM nors_cache "
            f"WHERE {' OR '.join(clauses)} "
            "ORDER BY scope DESC, kind",
            params,
        )
    )


def _cache_row(
    connection: sqlite3.Connection, lake_key: str, kind: str
) -> dict[str, Any] | None:
    if not _table_exists(connection, "nors_cache"):
        return None
    row = connection.execute(
        "SELECT * FROM nors_cache WHERE scope = 'lake' "
        "AND scope_key = ? AND kind = ?",
        (lake_key, kind),
    ).fetchone()
    return dict(row) if row else None


def _county_cache_row(
    connection: sqlite3.Connection, lan: str, kind: str
) -> dict[str, Any] | None:
    if not _table_exists(connection, "nors_cache"):
        return None
    row = connection.execute(
        "SELECT * FROM nors_cache WHERE scope = 'county' "
        "AND scope_key = ? AND kind = ?",
        (lan, kind),
    ).fetchone()
    return dict(row) if row else None


def _detail_source(
    connection: sqlite3.Connection, lake_key: str, kind: str
) -> dict[str, Any] | None:
    """Return the best local source for one lake's detail.

    An individually hydrated lake wins over a county hydration; otherwise a
    county cache row is used. ``source`` says which one supplied the rows.
    """
    row = _cache_row(connection, lake_key, kind)
    if row and row.get("status") == "ok" and row.get("n_rows"):
        return {**row, "source": "lake"}
    lake = connection.execute(
        "SELECT county FROM lake WHERE lake_key = ?", (lake_key,)
    ).fetchone()
    if lake is not None:
        county_row = _county_cache_row(connection, lake["county"], kind)
        if (
            county_row
            and county_row.get("status") == "ok"
            and county_row.get("n_rows")
        ):
            return {**county_row, "source": "county"}
    return None


def _cache_fresh(row: dict[str, Any] | None, max_age_hours: float) -> bool:
    if row is None:
        return False
    if row.get("status") not in {"ok", "empty"}:
        return False
    age = _age_hours(row.get("fetched_at"))
    return age is not None and age <= max_age_hours


@contextmanager
def _lake_lock(lake_key: str, db_path: Path | None) -> Iterable[None]:
    path = Path(db_path).expanduser() if db_path else default_db_path()
    lock_dir = path.parent / "locks"
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock_file = lock_dir / f"lake-{lake_key}.lock"
    handle = lock_file.open("a+")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(handle, fcntl.LOCK_UN)
        handle.close()


@contextmanager
def _county_lock(lan: str, db_path: Path | None) -> Iterable[None]:
    path = Path(db_path).expanduser() if db_path else default_db_path()
    lock_dir = path.parent / "locks"
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock_file = lock_dir / f"county-{lan}.lock"
    handle = lock_file.open("a+")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(handle, fcntl.LOCK_UN)
        handle.close()


def _curate_fangst(
    row: dict[str, Any], lake_key: str, lan: str, vatten: str
) -> tuple:
    canonical = json.dumps(row, sort_keys=True, ensure_ascii=False)
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    datum = _norm_text(row.get("datum"))
    year = int(datum[:4]) if datum[:4].isdigit() else None
    net_text, net_int = _net_number(row.get("nätnummer"))
    return (
        lake_key,
        lan,
        vatten,
        _norm_lokal(row.get("lokal")),
        datum,
        year,
        net_text,
        net_int,
        _norm_text(row.get("b_P")) or None,
        _norm_text(row.get("nätkod")) or None,
        _norm_text(row.get("art")) or None,
        _float_or_none(row.get("djup1")),
        _float_or_none(row.get("djup2")),
        _norm_text(row.get("djupzon")) or None,
        _float_or_none(row.get("antal")),
        _float_or_none(row.get("vikt")),
        digest,
    )


def _curate_individ(
    row: dict[str, Any], lake_key: str, lan: str, vatten: str
) -> tuple:
    datum = _norm_text(row.get("datum"))
    year = int(datum[:4]) if datum[:4].isdigit() else None
    return (
        lake_key,
        lan,
        vatten,
        _norm_lokal(row.get("lokal")),
        datum,
        year,
        _int_or_none(row.get("nätnummer")),
        _norm_text(row.get("art")) or None,
        _float_or_none(row.get("längd")),
    )


FANGST_COLUMNS = (
    "lake_key, lan, vatten, lokal, datum, year, net_number, net_number_int, "
    "net_type, net_code, species, depth_from, depth_to, depth_zone, count, "
    "weight_g, content_hash"
)
FANGST_INSERT = (
    f"INSERT INTO fangst ({FANGST_COLUMNS}) VALUES "
    f"({','.join('?' * len(FANGST_COLUMNS.split(',')))})"
)

INDIVID_COLUMNS = (
    "lake_key, lan, vatten, lokal, datum, year, net_number, species, length_mm"
)
INDIVID_INSERT = (
    f"INSERT INTO individ ({INDIVID_COLUMNS}) VALUES "
    f"({','.join('?' * len(INDIVID_COLUMNS.split(',')))})"
)


def _store_fangst(
    db_path: Path | None,
    lake_key: str,
    lan: str,
    vatten: str,
    payload: list[dict[str, Any]],
    fetched_at: str,
) -> dict[str, Any]:
    curated = [
        _curate_fangst(row, lake_key, lan, vatten) for row in payload
    ]
    dates = sorted({
        row[4] for row in curated if row[4]
    })
    digest = hashlib.sha256(
        "\n".join(sorted(row[-1] for row in curated)).encode("utf-8")
    ).hexdigest()
    status = "ok" if curated else "empty"

    connection = connect(db_path, readonly=False)
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("DELETE FROM fangst WHERE lake_key = ?", (lake_key,))
        if curated:
            connection.executemany(FANGST_INSERT, curated)
        connection.execute(
            """
            INSERT INTO nors_cache
                (scope, scope_key, kind, lan, vatten, fetched_at, status,
                 n_rows, min_date, max_date, sha256)
            VALUES ('lake', ?, 'fangst', ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(scope, scope_key, kind) DO UPDATE SET
                lan = excluded.lan,
                vatten = excluded.vatten,
                fetched_at = excluded.fetched_at,
                status = excluded.status,
                n_rows = excluded.n_rows,
                min_date = excluded.min_date,
                max_date = excluded.max_date,
                sha256 = excluded.sha256
            """,
            (
                lake_key,
                lan,
                vatten,
                fetched_at,
                status,
                len(curated),
                dates[0] if dates else None,
                dates[-1] if dates else None,
                digest,
            ),
        )
        connection.commit()
    except BaseException:
        connection.rollback()
        raise
    finally:
        connection.close()

    return {
        "kind": "fangst",
        "status": status,
        "n_rows": len(curated),
        "fetched_at": fetched_at,
        "min_date": dates[0] if dates else None,
        "max_date": dates[-1] if dates else None,
    }


def _store_individ(
    db_path: Path | None,
    lake_key: str,
    lan: str,
    vatten: str,
    payload: list[dict[str, Any]],
    fetched_at: str,
) -> dict[str, Any]:
    curated = [
        _curate_individ(row, lake_key, lan, vatten) for row in payload
    ]
    dates = sorted({
        row[4] for row in curated if row[4]
    })
    status = "ok" if curated else "empty"

    connection = connect(db_path, readonly=False)
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("DELETE FROM individ WHERE lake_key = ?", (lake_key,))
        if curated:
            connection.executemany(INDIVID_INSERT, curated)
        connection.execute(
            """
            INSERT INTO nors_cache
                (scope, scope_key, kind, lan, vatten, fetched_at, status,
                 n_rows, min_date, max_date, sha256)
            VALUES ('lake', ?, 'individ', ?, ?, ?, ?, ?, ?, ?, NULL)
            ON CONFLICT(scope, scope_key, kind) DO UPDATE SET
                lan = excluded.lan,
                vatten = excluded.vatten,
                fetched_at = excluded.fetched_at,
                status = excluded.status,
                n_rows = excluded.n_rows,
                min_date = excluded.min_date,
                max_date = excluded.max_date,
                sha256 = NULL
            """,
            (
                lake_key,
                lan,
                vatten,
                fetched_at,
                status,
                len(curated),
                dates[0] if dates else None,
                dates[-1] if dates else None,
            ),
        )
        connection.commit()
    except BaseException:
        connection.rollback()
        raise
    finally:
        connection.close()

    return {
        "kind": "individ",
        "status": status,
        "n_rows": len(curated),
        "fetched_at": fetched_at,
        "min_date": dates[0] if dates else None,
        "max_date": dates[-1] if dates else None,
    }


def _count_for_lake(
    connection: sqlite3.Connection, table: str, lake_key: str
) -> dict[str, Any]:
    row = connection.execute(
        f"SELECT COUNT(*) AS n_rows, MIN(datum) AS min_date, "
        f"MAX(datum) AS max_date FROM {table} WHERE lake_key = ?",
        (lake_key,),
    ).fetchone()
    return {
        "n_rows": row["n_rows"] if row else 0,
        "min_date": row["min_date"] if row else None,
        "max_date": row["max_date"] if row else None,
    }


def _county_cache_result(
    connection: sqlite3.Connection,
    lan: str,
    row: dict[str, Any] | None,
    kind: str,
) -> dict[str, Any]:
    if row is None:
        return {"status": "missing", "n_rows": 0, "n_lakes": 0}
    table = "fangst" if kind == "fangst" else "individ"
    n_lakes = connection.execute(
        f"SELECT COUNT(DISTINCT f.lake_key) FROM {table} f "
        "JOIN lake l ON l.lake_key = f.lake_key WHERE l.county = ?",
        (lan,),
    ).fetchone()[0]
    return {
        "status": row.get("status"),
        "n_rows": row.get("n_rows"),
        "n_lakes": n_lakes,
        "fetched_at": row.get("fetched_at"),
        "min_date": row.get("min_date"),
        "max_date": row.get("max_date"),
    }


def _store_county_fangst(
    db_path: Path | None,
    lan: str,
    api_lan: str,
    payload: list[dict[str, Any]],
    lake_map: dict[str, str],
    fetched_at: str,
) -> dict[str, Any]:
    curated: list[tuple] = []
    lakes: set[str] = set()
    unmatched = 0
    for row in payload:
        vatten = _norm_text(row.get("vatten"))
        lake_key = lake_map.get(vatten)
        if not lake_key:
            unmatched += 1
            continue
        curated.append(_curate_fangst(row, lake_key, api_lan, vatten))
        lakes.add(lake_key)
    dates = sorted({row[4] for row in curated if row[4]})
    digest = hashlib.sha256(
        "\n".join(sorted(row[-1] for row in curated)).encode("utf-8")
    ).hexdigest()
    status = "ok" if curated else "empty"

    connection = connect(db_path, readonly=False)
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("BEGIN IMMEDIATE")
        if curated:
            connection.execute(
                "DELETE FROM fangst WHERE lake_key IN "
                "(SELECT lake_key FROM lake WHERE county = ?)",
                (lan,),
            )
            connection.executemany(FANGST_INSERT, curated)
        connection.execute(
            """
            INSERT INTO nors_cache
                (scope, scope_key, kind, lan, vatten, fetched_at, status,
                 n_rows, min_date, max_date, sha256)
            VALUES ('county', ?, 'fangst', ?, NULL, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(scope, scope_key, kind) DO UPDATE SET
                lan = excluded.lan,
                vatten = NULL,
                fetched_at = excluded.fetched_at,
                status = excluded.status,
                n_rows = excluded.n_rows,
                min_date = excluded.min_date,
                max_date = excluded.max_date,
                sha256 = excluded.sha256
            """,
            (
                lan,
                api_lan,
                fetched_at,
                status,
                len(curated),
                dates[0] if dates else None,
                dates[-1] if dates else None,
                digest,
            ),
        )
        connection.commit()
    except BaseException:
        connection.rollback()
        raise
    finally:
        connection.close()

    return {
        "kind": "fangst",
        "status": status,
        "n_rows": len(curated),
        "n_lakes": len(lakes),
        "n_unmatched": unmatched,
        "fetched_at": fetched_at,
        "min_date": dates[0] if dates else None,
        "max_date": dates[-1] if dates else None,
    }


def _store_county_individ(
    db_path: Path | None,
    lan: str,
    api_lan: str,
    payload: list[dict[str, Any]],
    lake_map: dict[str, str],
    fetched_at: str,
) -> dict[str, Any]:
    curated: list[tuple] = []
    lakes: set[str] = set()
    unmatched = 0
    for row in payload:
        vatten = _norm_text(row.get("vatten"))
        lake_key = lake_map.get(vatten)
        if not lake_key:
            unmatched += 1
            continue
        curated.append(_curate_individ(row, lake_key, api_lan, vatten))
        lakes.add(lake_key)
    dates = sorted({row[4] for row in curated if row[4]})
    status = "ok" if curated else "empty"

    connection = connect(db_path, readonly=False)
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("BEGIN IMMEDIATE")
        if curated:
            connection.execute(
                "DELETE FROM individ WHERE lake_key IN "
                "(SELECT lake_key FROM lake WHERE county = ?)",
                (lan,),
            )
            connection.executemany(INDIVID_INSERT, curated)
        connection.execute(
            """
            INSERT INTO nors_cache
                (scope, scope_key, kind, lan, vatten, fetched_at, status,
                 n_rows, min_date, max_date, sha256)
            VALUES ('county', ?, 'individ', ?, NULL, ?, ?, ?, ?, ?, NULL)
            ON CONFLICT(scope, scope_key, kind) DO UPDATE SET
                lan = excluded.lan,
                vatten = NULL,
                fetched_at = excluded.fetched_at,
                status = excluded.status,
                n_rows = excluded.n_rows,
                min_date = excluded.min_date,
                max_date = excluded.max_date,
                sha256 = NULL
            """,
            (
                lan,
                api_lan,
                fetched_at,
                status,
                len(curated),
                dates[0] if dates else None,
                dates[-1] if dates else None,
            ),
        )
        connection.commit()
    except BaseException:
        connection.rollback()
        raise
    finally:
        connection.close()

    return {
        "kind": "individ",
        "status": status,
        "n_rows": len(curated),
        "n_lakes": len(lakes),
        "n_unmatched": unmatched,
        "fetched_at": fetched_at,
        "min_date": dates[0] if dates else None,
        "max_date": dates[-1] if dates else None,
    }


def hydrate_county(
    county: str,
    *,
    include_individ: bool = False,
    force: bool = False,
    max_age_hours: float = DEFAULT_MAX_AGE_HOURS,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Fetch one county's catch detail and distribute it to its lakes.

    This is the bulk alternative to ``hydrate_lake``: one request for the
    whole county (0.4-30 MB), cached as ``scope='county'``. Query tools use
    the county cache when a lake has no individual cache. Individual fish are
    opt-in and can be large.
    """
    with open_db(db_path) as connection:
        canonical = _canonical_county(connection, county)
        lan = canonical["lan"]
        api_lan = canonical["api_lan"]
        has_detail = canonical["has_detail"]
        lake_map = {
            row["full_name"]: row["lake_key"]
            for row in connection.execute(
                "SELECT lake_key, full_name FROM lake WHERE county = ?", (lan,)
            )
        }
        cached = {
            kind: _county_cache_row(connection, lan, kind)
            for kind in ("fangst", "individ")
        }

    if not api_lan or not has_detail:
        raise NorsUnavailable(
            f"{lan} has no detail endpoint",
            "the NORS detail API does not cover NORGE",
        )

    requested = ["fangst"] + (["individ"] if include_individ else [])
    fresh = {
        kind: _cache_fresh(cached.get(kind), max_age_hours) for kind in requested
    }

    if all(fresh.values()) and not force:
        with open_db(db_path) as connection:
            result = {
                "county": lan,
                "api_lan": api_lan,
                "cached": True,
                "stale": False,
                "fangst": _county_cache_result(
                    connection, lan, cached.get("fangst"), "fangst"
                ),
                "individ": (
                    _county_cache_result(
                        connection, lan, cached.get("individ"), "individ"
                    )
                    if include_individ or cached.get("individ")
                    else {"status": "skipped"}
                ),
            }
        return _attach_data_version(result, db_path)

    if offline():
        if all(cached.get(kind) for kind in requested):
            with open_db(db_path) as connection:
                result = {
                    "county": lan,
                    "api_lan": api_lan,
                    "cached": True,
                    "stale": True,
                    "fangst": _county_cache_result(
                        connection, lan, cached.get("fangst"), "fangst"
                    ),
                    "individ": (
                        _county_cache_result(
                            connection, lan, cached.get("individ"), "individ"
                        )
                        if include_individ or cached.get("individ")
                        else {"status": "skipped"}
                    ),
                    "warning": "offline mode; serving cached detail",
                }
            return _attach_data_version(result, db_path)
        raise NorsApiError(
            "offline mode is enabled and this county has no cached detail"
        )

    results: dict[str, dict[str, Any]] = {}
    warnings: list[str] = []
    served_from_cache: list[str] = []
    with _county_lock(lan, db_path):
        with open_db(db_path) as connection:
            current = {
                kind: _county_cache_row(connection, lan, kind)
                for kind in requested
            }

        for kind in requested:
            row = current.get(kind)
            if not force and _cache_fresh(row, max_age_hours):
                served_from_cache.append(kind)
                with open_db(db_path) as connection:
                    results[kind] = _county_cache_result(
                        connection, lan, row, kind
                    )
                continue
            fetched_at = utc_now()
            try:
                with DVFiskClient() as client:
                    if kind == "fangst":
                        payload = client.get_nors_fangst_report(county=api_lan)
                    else:
                        payload = client.get_nors_individ_report(county=api_lan)
            except DVFiskError as exc:
                if row is not None:
                    with open_db(db_path) as connection:
                        results[kind] = {
                            **_county_cache_result(
                                connection, lan, row, kind
                            ),
                            "stale": True,
                            "warning": f"API fetch failed, serving cache: {exc}",
                        }
                    warnings.append(f"{kind}: {exc}")
                    continue
                if kind == "individ" and results.get("fangst"):
                    results[kind] = {
                        "status": "error",
                        "n_rows": 0,
                        "n_lakes": 0,
                        "error": str(exc),
                    }
                    warnings.append(f"individ: {exc}")
                    continue
                raise NorsApiError(str(exc)) from exc

            if kind == "fangst":
                results[kind] = _store_county_fangst(
                    db_path,
                    lan,
                    api_lan,
                    payload,
                    lake_map,
                    fetched_at,
                )
            else:
                results[kind] = _store_county_individ(
                    db_path,
                    lan,
                    api_lan,
                    payload,
                    lake_map,
                    fetched_at,
                )
            if results[kind]["status"] == "empty":
                warnings.append(
                    f"{kind}: the API returned no rows for this county"
                )

    result: dict[str, Any] = {
        "county": lan,
        "api_lan": api_lan,
        "cached": all(kind in served_from_cache for kind in requested),
        "stale": any(
            results.get(kind, {}).get("stale") for kind in requested
        ),
        "fangst": results.get("fangst"),
        "individ": (
            results.get("individ")
            if include_individ or cached.get("individ")
            else {"status": "skipped"}
        ),
    }
    if warnings:
        result["warnings"] = warnings
    return _attach_data_version(result, db_path)


def hydrate_lake(
    lake_key: str | None = None,
    *,
    name: str | None = None,
    county: str | None = None,
    include_individ: bool = False,
    force: bool = False,
    max_age_hours: float = DEFAULT_MAX_AGE_HOURS,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Fetch one lake's catch detail (and optionally individual lengths).

    One lake is the smallest useful slice. The catch endpoint is a few KB to a
    few MB; individual lengths are 4-6x larger, so they are opt-in. A fresh
    cache is reused for ``max_age_hours`` (168 h by default) unless ``force``
    is set.
    """
    with open_db(db_path) as connection:
        lake = _lake_row(connection, lake_key=lake_key, name=name, county=county)
        county_row = connection.execute(
            "SELECT api_lan, has_detail FROM county WHERE lan = ?",
            (lake["county"],),
        ).fetchone()
        cached = {
            kind: _cache_row(connection, lake["lake_key"], kind)
            for kind in ("fangst", "individ")
        }
        county_cached = {
            kind: _county_cache_row(connection, lake["county"], kind)
            for kind in ("fangst", "individ")
        }

    api_lan = county_row["api_lan"] if county_row else None
    if not api_lan or not county_row["has_detail"]:
        raise NorsUnavailable(
            f"{lake['name']} is in {lake['county']}, which has no detail "
            "endpoint",
            "the NORS detail API does not cover NORGE",
        )

    requested = ["fangst"] + (["individ"] if include_individ else [])
    fresh = {
        kind: _cache_fresh(cached.get(kind), max_age_hours) for kind in requested
    }
    county_covered = all(
        county_cached.get(kind) is not None
        and county_cached[kind].get("status") == "ok"
        and county_cached[kind].get("n_rows")
        and _cache_fresh(county_cached[kind], max_age_hours)
        for kind in requested
    )

    if all(fresh.values()) and not force:
        return _attach_data_version(
            {
                "lake_key": lake["lake_key"],
                "name": lake["name"],
                "lan": api_lan,
                "cached": True,
                "stale": False,
                "fangst": _cache_result(cached["fangst"]),
                "individ": (
                    _cache_result(cached["individ"])
                    if include_individ or cached.get("individ")
                    else {"status": "skipped"}
                ),
                "data_version": None,
            },
            db_path,
        )

    if not force and not any(fresh.values()) and county_covered:
        with open_db(db_path) as connection:
            payloads: dict[str, dict[str, Any]] = {}
            for kind in requested:
                table = "fangst" if kind == "fangst" else "individ"
                counts = _count_for_lake(connection, table, lake["lake_key"])
                payloads[kind] = {
                    "status": "ok",
                    "source": "county",
                    "n_rows": counts["n_rows"],
                    "fetched_at": county_cached[kind].get("fetched_at"),
                    "min_date": counts["min_date"],
                    "max_date": counts["max_date"],
                }
        return _attach_data_version(
            {
                "lake_key": lake["lake_key"],
                "name": lake["name"],
                "lan": api_lan,
                "cached": True,
                "stale": False,
                "fangst": payloads["fangst"],
                "individ": payloads.get(
                    "individ",
                    _cache_result(cached["individ"])
                    if cached.get("individ")
                    else {"status": "skipped"},
                ),
            },
            db_path,
        )

    if offline():
        if all(cached.get(kind) for kind in requested):
            return _attach_data_version(
                {
                    "lake_key": lake["lake_key"],
                    "name": lake["name"],
                    "lan": api_lan,
                    "cached": True,
                    "stale": True,
                    "fangst": _cache_result(cached["fangst"]),
                    "individ": (
                        _cache_result(cached["individ"])
                        if include_individ or cached.get("individ")
                        else {"status": "skipped"}
                    ),
                    "warning": "offline mode; serving cached detail",
                    "data_version": None,
                },
                db_path,
            )
        if county_covered:
            with open_db(db_path) as connection:
                payloads: dict[str, dict[str, Any]] = {}
                for kind in requested:
                    table = "fangst" if kind == "fangst" else "individ"
                    counts = _count_for_lake(
                        connection, table, lake["lake_key"]
                    )
                    payloads[kind] = {
                        "status": "ok",
                        "source": "county",
                        "n_rows": counts["n_rows"],
                        "fetched_at": county_cached[kind].get("fetched_at"),
                        "min_date": counts["min_date"],
                        "max_date": counts["max_date"],
                    }
            return _attach_data_version(
                {
                    "lake_key": lake["lake_key"],
                    "name": lake["name"],
                    "lan": api_lan,
                    "cached": True,
                    "stale": True,
                    "fangst": payloads["fangst"],
                    "individ": payloads.get(
                        "individ",
                        _cache_result(cached["individ"])
                        if cached.get("individ")
                        else {"status": "skipped"},
                    ),
                    "warning": "offline mode; serving cached county detail",
                },
                db_path,
            )
        raise NorsApiError(
            "offline mode is enabled and this lake has no cached detail"
        )

    results: dict[str, dict[str, Any]] = {}
    warnings: list[str] = []
    served_from_cache: list[str] = []
    with _lake_lock(lake["lake_key"], db_path):
        # Another process may have hydrated while we waited for the lock.
        with open_db(db_path) as connection:
            current = {
                kind: _cache_row(connection, lake["lake_key"], kind)
                for kind in requested
            }

        for kind in requested:
            row = current.get(kind)
            if not force and _cache_fresh(row, max_age_hours):
                results[kind] = _cache_result(row)
                served_from_cache.append(kind)
                continue
            fetched_at = utc_now()
            try:
                with DVFiskClient() as client:
                    if kind == "fangst":
                        payload = client.get_nors_fangst_report(
                            county=api_lan, lake=lake["full_name"]
                        )
                    else:
                        payload = client.get_nors_individ_report(
                            county=api_lan, lake=lake["full_name"]
                        )
            except DVFiskError as exc:
                if row is not None:
                    results[kind] = {
                        **_cache_result(row),
                        "stale": True,
                        "warning": f"API fetch failed, serving cache: {exc}",
                    }
                    warnings.append(f"{kind}: {exc}")
                    continue
                if kind == "individ":
                    # Catch detail is already useful on its own; do not throw
                    # away a successful fangst fetch because lengths failed.
                    results[kind] = {
                        "status": "error",
                        "n_rows": 0,
                        "error": str(exc),
                    }
                    warnings.append(f"individ: {exc}")
                    continue
                raise NorsApiError(str(exc)) from exc

            if kind == "fangst":
                results[kind] = _store_fangst(
                    db_path,
                    lake["lake_key"],
                    api_lan,
                    lake["full_name"],
                    payload,
                    fetched_at,
                )
            else:
                results[kind] = _store_individ(
                    db_path,
                    lake["lake_key"],
                    api_lan,
                    lake["full_name"],
                    payload,
                    fetched_at,
                )
            if results[kind]["status"] == "empty":
                warnings.append(
                    f"{kind}: the API returned no rows for this lake"
                )

    result: dict[str, Any] = {
        "lake_key": lake["lake_key"],
        "name": lake["name"],
        "lan": api_lan,
        "cached": all(kind in served_from_cache for kind in requested),
        "stale": any(
            results.get(kind, {}).get("stale") for kind in requested
        ),
        "fangst": results.get("fangst", _cache_result(cached.get("fangst"))),
        "individ": (
            results.get("individ", _cache_result(cached.get("individ")))
            if include_individ or cached.get("individ")
            else {"status": "skipped"}
        ),
    }
    if warnings:
        result["warnings"] = warnings
    return _attach_data_version(result, db_path)


def _cache_result(row: dict[str, Any] | None) -> dict[str, Any]:
    if row is None:
        return {"status": "missing", "n_rows": 0}
    return {
        "status": row.get("status"),
        "n_rows": row.get("n_rows"),
        "fetched_at": row.get("fetched_at"),
        "min_date": row.get("min_date"),
        "max_date": row.get("max_date"),
    }


def _attach_data_version(
    payload: dict[str, Any], db_path: Path | None = None
) -> dict[str, Any]:
    with open_db(db_path) as connection:
        payload["data_version"] = data_version(connection)
    return payload


def _require_detail(
    connection: sqlite3.Connection, lake_key: str, kind: str
) -> dict[str, Any]:
    row = _detail_source(connection, lake_key, kind)
    if row is None:
        raise NorsUnavailable(
            f"{kind} detail is not hydrated for this lake or its county",
            f"call hydrate_lake({lake_key!r}"
            + (", include_individ=True" if kind == "individ" else "")
            + "), or hydrate_county(county)",
        )
    return row


# ---------------------------------------------------------------------------
# Analysis tools
# ---------------------------------------------------------------------------


def _detail_where(
    *,
    lake_key: str,
    lokal: str | None = None,
    year: int | None = None,
    net_type: str | None = None,
    species: str | None = None,
) -> tuple[str, dict[str, Any]]:
    where = ["lake_key = :lake_key"]
    params: dict[str, Any] = {"lake_key": lake_key}
    if lokal is not None:
        where.append("lokal = :lokal")
        params["lokal"] = lokal
    if year is not None:
        where.append("year = :year")
        params["year"] = year
    if net_type and net_type != "all":
        where.append("net_type = :net_type")
        params["net_type"] = net_type
    if species:
        where.append("species = :species")
        params["species"] = species
    return " AND ".join(where), params


def species_summary(
    connection: sqlite3.Connection,
    *,
    lake_key: str,
    lokal: str | None = None,
    year: int | None = None,
    net_type: str | None = "B",
    species: str | None = None,
) -> dict[str, Any]:
    """Per-species catch summary for one hydrated lake.

    ``net_type='B'`` is the default so ``npue`` and ``wpue`` match SLU's
    official benthic-net figures. Use ``'all'`` when pelagic catches matter.
    """
    lake = _lake_row(connection, lake_key=lake_key)
    _require_detail(connection, lake["lake_key"], "fangst")
    net_type = _validate_net_type(net_type)
    canonical = _canonical_species(connection, species) if species else None
    raw_names = _species_names(connection, canonical) if canonical else None

    effort_where, effort_params = _detail_where(
        lake_key=lake["lake_key"], lokal=lokal, year=year, net_type=net_type
    )
    effort = connection.execute(
        f"""
        SELECT COUNT(DISTINCT datum || '|' || lokal || '|' || net_number)
                                                          AS n_nets,
               COUNT(DISTINCT datum)                       AS n_dates
        FROM fangst
        WHERE {effort_where}
        """,
        effort_params,
    ).fetchone()
    n_nets = effort["n_nets"] or 0
    n_dates = effort["n_dates"] or 0

    where, params = _detail_where(
        lake_key=lake["lake_key"],
        lokal=lokal,
        year=year,
        net_type=net_type,
        species=None,
    )
    species_clause = ""
    if raw_names:
        placeholders = []
        for index, value in enumerate(raw_names):
            key = f"sp{index}"
            placeholders.append(f":{key}")
            params[key] = value
        species_clause = f" AND species IN ({', '.join(placeholders)})"

    rows = _rows(
        connection.execute(
            f"""
            SELECT species,
                   SUM(count)    AS n,
                   SUM(weight_g) AS weight_g,
                   COUNT(DISTINCT CASE WHEN count > 0
                                       THEN datum || '|' || lokal || '|' || net_number END)
                                 AS n_nets_with_catch
            FROM fangst
            WHERE {where}{species_clause}
            GROUP BY species
            ORDER BY n DESC, species
            """,
            params,
        )
    )

    # Collapse aliases (Gers/Gärs) onto the canonical name.
    combined: dict[str, dict[str, Any]] = {}
    for row in rows:
        canonical_name = canonical_species(row["species"])
        target = combined.setdefault(
            canonical_name,
            {
                "species": canonical_name,
                "canonical": canonical_name,
                "raw_names": [],
                "n": 0.0,
                "weight_g": 0.0,
                "n_nets_with_catch": 0,
            },
        )
        target["raw_names"].append(row["species"])
        target["n"] += row["n"] or 0.0
        target["weight_g"] += row["weight_g"] or 0.0
        target["n_nets_with_catch"] = max(
            target["n_nets_with_catch"], row["n_nets_with_catch"] or 0
        )

    total_n = sum(item["n"] for item in combined.values())
    total_weight = sum(item["weight_g"] for item in combined.values())
    for item in combined.values():
        item["raw_names"] = sorted(set(item["raw_names"]))
        item["pct_n"] = (item["n"] / total_n * 100) if total_n else None
        item["pct_weight"] = (
            item["weight_g"] / total_weight * 100 if total_weight else None
        )
        item["npue"] = (item["n"] / n_nets) if n_nets else None
        item["wpue"] = (item["weight_g"] / n_nets) if n_nets else None

    # Optional length statistics from the individual endpoint.
    individ = _cache_row(connection, lake["lake_key"], "individ")
    if individ and individ.get("status") == "ok" and individ.get("n_rows"):
        where_ind, params_ind = _detail_where(
            lake_key=lake["lake_key"], lokal=lokal, year=year
        )
        if raw_names:
            placeholders = []
            for index, value in enumerate(raw_names):
                key = f"sp{index}"
                placeholders.append(f":{key}")
                params_ind[key] = value
            where_ind += f" AND species IN ({', '.join(placeholders)})"
        length_rows = _rows(
            connection.execute(
                f"""
                SELECT species, length_mm FROM individ
                WHERE {where_ind} AND length_mm IS NOT NULL
                """,
                params_ind,
            )
        )
        lengths: dict[str, list[float]] = {}
        for row in length_rows:
            lengths.setdefault(
                canonical_species(row["species"]), []
            ).append(float(row["length_mm"]))
        for name, values in lengths.items():
            target = combined.setdefault(
                name,
                {
                    "species": name,
                    "canonical": name,
                    "raw_names": [],
                    "n": 0.0,
                    "weight_g": 0.0,
                    "n_nets_with_catch": 0,
                },
            )
            target["n_individ"] = len(values)
            target["mean_length_mm"] = statistics.mean(values)
            target["median_length_mm"] = statistics.median(values)

    species_rows = sorted(
        combined.values(), key=lambda row: (-row["n"], row["species"])
    )
    return {
        "lake": {
            "lake_key": lake["lake_key"],
            "name": lake["name"],
            "county": lake["county"],
        },
        "query": {
            "lokal": lokal,
            "year": year,
            "net_type": net_type,
            "species": canonical,
        },
        "effort": {"n_nets": n_nets, "n_dates": n_dates},
        "total": {"n": total_n, "weight_g": total_weight},
        "count": len(species_rows),
        "species": species_rows,
        "cache": _cache_rows(connection, lake["lake_key"]),
        "data_version": data_version(connection),
    }


def depth_summary(
    connection: sqlite3.Connection,
    *,
    lake_key: str,
    lokal: str | None = None,
    year: int | None = None,
    net_type: str | None = "B",
    species: str | None = None,
) -> dict[str, Any]:
    """Catch by depth zone, mirroring the Fångst per djupzon table."""
    lake = _lake_row(connection, lake_key=lake_key)
    _require_detail(connection, lake["lake_key"], "fangst")
    net_type = _validate_net_type(net_type)
    canonical = _canonical_species(connection, species) if species else None
    raw_names = _species_names(connection, canonical) if canonical else None

    where, params = _detail_where(
        lake_key=lake["lake_key"], lokal=lokal, year=year, net_type=net_type
    )
    effort_rows = _rows(
        connection.execute(
            f"""
            SELECT depth_zone,
                   net_type,
                   COUNT(DISTINCT datum || '|' || lokal || '|' || net_number)
                                                           AS n_nets,
                   COUNT(DISTINCT CASE WHEN count > 0 THEN species END)
                                                           AS n_species,
                   SUM(count)                                  AS n_fish,
                   SUM(weight_g)                               AS weight_g
            FROM fangst
            WHERE {where}
            GROUP BY depth_zone, net_type
            """,
            params,
        )
    )

    species_clause = ""
    species_params = dict(params)
    if raw_names:
        placeholders = []
        for index, value in enumerate(raw_names):
            key = f"sp{index}"
            placeholders.append(f":{key}")
            species_params[key] = value
        species_clause = f" AND species IN ({', '.join(placeholders)})"
    catch_by = _rows(
        connection.execute(
            f"""
            SELECT depth_zone,
                   net_type,
                   SUM(count)    AS n_fish,
                   SUM(weight_g) AS weight_g
            FROM fangst
            WHERE {where}{species_clause}
            GROUP BY depth_zone, net_type
            """,
            species_params,
        )
    )
    catch_by_zone = {
        (row["depth_zone"], row["net_type"]): row for row in catch_by
    }

    top_rows = _rows(
        connection.execute(
            f"""
            SELECT depth_zone, net_type, species, SUM(count) AS n
            FROM fangst
            WHERE {where}{species_clause} AND count > 0
            GROUP BY depth_zone, net_type, species
            ORDER BY depth_zone, net_type, n DESC
            """,
            species_params,
        )
    )
    top_totals: dict[tuple[str, str], dict[str, float]] = {}
    for row in top_rows:
        key = (row["depth_zone"], row["net_type"])
        name = canonical_species(row["species"])
        bucket = top_totals.setdefault(key, {})
        bucket[name] = bucket.get(name, 0.0) + (row["n"] or 0.0)
    top_by_zone: dict[tuple[str, str], list[dict[str, Any]]] = {
        key: [
            {"species": name, "n": value}
            for name, value in sorted(
                values.items(), key=lambda item: (-item[1], item[0])
            )[:3]
        ]
        for key, values in top_totals.items()
    }

    zone_rank = {zone: index for index, zone in enumerate(DEPTH_ZONE_ORDER)}
    zones = []
    for row in effort_rows:
        key = (row["depth_zone"], row["net_type"])
        catch = catch_by_zone.get(key)
        n_fish = catch["n_fish"] if catch else None
        weight = catch["weight_g"] if catch else None
        n_nets = row["n_nets"] or 0
        zones.append(
            {
                "depth_zone": row["depth_zone"],
                "net_type": row["net_type"],
                "n_nets": n_nets,
                "n_fish": n_fish,
                "weight_g": weight,
                "npue": (n_fish / n_nets) if n_fish is not None and n_nets else None,
                "wpue": (weight / n_nets) if weight is not None and n_nets else None,
                "n_species": row["n_species"],
                "top_species": top_by_zone.get(key, []),
            }
        )
    zones.sort(
        key=lambda row: (
            row["net_type"],
            zone_rank.get(row["depth_zone"], 999),
            row["depth_zone"],
        )
    )

    return {
        "lake": {
            "lake_key": lake["lake_key"],
            "name": lake["name"],
            "county": lake["county"],
        },
        "query": {
            "lokal": lokal,
            "year": year,
            "net_type": net_type,
            "species": canonical,
        },
        "count": len(zones),
        "zones": zones,
        "cache": _cache_rows(connection, lake["lake_key"]),
        "data_version": data_version(connection),
    }


def length_distribution(
    connection: sqlite3.Connection,
    *,
    lake_key: str,
    species: str,
    lokal: str | None = None,
    year: int | None = None,
    class_width: int = 10,
    min_length: float | None = None,
    max_length: float | None = None,
) -> dict[str, Any]:
    """Length histogram from the individual-fish endpoint."""
    lake = _lake_row(connection, lake_key=lake_key)
    _require_detail(connection, lake["lake_key"], "individ")
    canonical = _canonical_species(connection, species)
    raw_names = _species_names(connection, canonical)
    width = max(1, min(100, int(class_width)))

    where, params = _detail_where(
        lake_key=lake["lake_key"], lokal=lokal, year=year
    )
    placeholders = []
    for index, value in enumerate(raw_names):
        key = f"sp{index}"
        placeholders.append(f":{key}")
        params[key] = value
    where += f" AND species IN ({', '.join(placeholders)})"
    if min_length is not None:
        where += " AND length_mm >= :min_length"
        params["min_length"] = min_length
    if max_length is not None:
        where += " AND length_mm <= :max_length"
        params["max_length"] = max_length

    values = [
        float(row[0])
        for row in connection.execute(
            f"SELECT length_mm FROM individ WHERE {where}", params
        )
        if row[0] is not None and float(row[0]) > 0
    ]
    if not values:
        raise NorsNotFound(
            f"no individual lengths for {canonical!r} in this lake",
            "hydrate with hydrate_lake(include_individ=True) and check the "
            "year/species filter",
        )

    start = math.floor(min(values) / width) * width
    end = (math.floor(max(values) / width) + 1) * width
    bins = []
    cursor = start
    while cursor < end:
        upper = cursor + width
        count = sum(1 for value in values if cursor <= value < upper)
        bins.append(
            {
                "from_mm": cursor,
                "to_mm": upper,
                "n": count,
                "pct": count / len(values) * 100,
            }
        )
        cursor = upper

    geometric = math.exp(
        sum(math.log(value) for value in values) / len(values)
    )
    return {
        "lake": {
            "lake_key": lake["lake_key"],
            "name": lake["name"],
            "county": lake["county"],
        },
        "query": {
            "species": canonical,
            "raw_names": raw_names,
            "lokal": lokal,
            "year": year,
            "class_width": width,
            "min_length": min_length,
            "max_length": max_length,
        },
        "n": len(values),
        "stats": {
            "min_mm": min(values),
            "max_mm": max(values),
            "mean_mm": statistics.mean(values),
            "median_mm": statistics.median(values),
            "geometric_mean_mm": geometric,
        },
        "bins": bins,
        "cache": _cache_rows(connection, lake["lake_key"]),
        "data_version": data_version(connection),
    }


def catch_rows(
    connection: sqlite3.Connection,
    *,
    lake_key: str,
    level: str = "net",
    lokal: str | None = None,
    year: int | None = None,
    species: str | None = None,
    depth_zone: str | None = None,
    net_type: str | None = None,
    min_length: float | None = None,
    max_length: float | None = None,
    fields: Iterable[str] | None = None,
    limit: int | None = DEFAULT_LIMIT,
    offset: int = 0,
) -> dict[str, Any]:
    """Raw detail rows, bounded and field-selectable."""
    lake = _lake_row(connection, lake_key=lake_key)
    if level not in CATCH_LEVELS:
        raise NorsInvalidFilter(
            f"unknown level: {level!r}", hint="use one of: net, fish"
        )
    is_net = level == "net"
    kind = "fangst" if is_net else "individ"
    _require_detail(connection, lake["lake_key"], kind)

    allowed = NET_FIELDS if is_net else FISH_FIELDS
    default = DEFAULT_NET_FIELDS if is_net else DEFAULT_FISH_FIELDS
    chosen = _resolve_fields(fields, allowed, kind, default=default)
    if not is_net and (depth_zone or net_type):
        raise NorsInvalidFilter(
            "depth_zone and net_type are only available at level='net'"
        )
    if is_net and (min_length is not None or max_length is not None):
        raise NorsInvalidFilter(
            "min_length and max_length are only available at level='fish'"
        )

    canonical = _canonical_species(connection, species) if species else None
    where = ["lake_key = :lake_key"]
    params: dict[str, Any] = {"lake_key": lake["lake_key"]}
    if lokal is not None:
        where.append("lokal = :lokal")
        params["lokal"] = lokal
    if year is not None:
        where.append("year = :year")
        params["year"] = year
    if depth_zone:
        where.append("depth_zone = :depth_zone")
        params["depth_zone"] = depth_zone
    if net_type and net_type != "all":
        code = _validate_net_type(net_type)
        where.append("net_type = :net_type")
        params["net_type"] = code
    if canonical:
        names = _species_names(connection, canonical)
        placeholders = []
        for index, value in enumerate(names):
            key = f"sp{index}"
            placeholders.append(f":{key}")
            params[key] = value
        where.append(f"species IN ({', '.join(placeholders)})")
    if not is_net:
        if min_length is not None:
            where.append("length_mm >= :min_length")
            params["min_length"] = min_length
        if max_length is not None:
            where.append("length_mm <= :max_length")
            params["max_length"] = max_length

    clause = " AND ".join(where)
    total = connection.execute(
        f"SELECT COUNT(*) FROM {kind} WHERE {clause}", params
    ).fetchone()[0]
    limit = _clamp(limit)
    offset = max(0, offset)
    order = (
        "datum, lokal, net_number_int, species, depth_from"
        if is_net
        else "datum, lokal, net_number, species, length_mm"
    )
    rows = _rows(
        connection.execute(
            f"SELECT {', '.join(chosen)} FROM {kind} WHERE {clause} "
            f"ORDER BY {order} LIMIT :limit OFFSET :offset",
            {**params, "limit": limit, "offset": offset},
        )
    )
    return {
        "lake": {
            "lake_key": lake["lake_key"],
            "name": lake["name"],
            "county": lake["county"],
        },
        "level": level,
        "query": {
            "lokal": lokal,
            "year": year,
            "species": canonical,
            "depth_zone": depth_zone,
            "net_type": net_type,
            "min_length": min_length,
            "max_length": max_length,
        },
        "total": total,
        "count": len(rows),
        "offset": offset,
        "truncated": offset + len(rows) < total,
        "fields": list(chosen),
        "rows": rows,
        "cache": _cache_rows(connection, lake["lake_key"]),
        "data_version": data_version(connection),
    }


def _resolve_fields(
    fields: Iterable[str] | None,
    allowed: Iterable[str],
    kind: str,
    *,
    default: Iterable[str] | None = None,
) -> tuple[str, ...]:
    if not fields:
        return tuple(default or allowed)
    if isinstance(fields, str):
        fields = [fields]
    chosen: list[str] = []
    unknown: list[str] = []
    for name in fields:
        name = str(name).strip()
        if name in allowed:
            if name not in chosen:
                chosen.append(name)
        else:
            unknown.append(name)
    if unknown:
        suggestions = difflib.get_close_matches(
            unknown[0], list(allowed), n=5, cutoff=0.5
        )
        hint = (
            f"did you mean {', '.join(suggestions)}? "
            if suggestions
            else ""
        )
        raise NorsInvalidFilter(
            f"unknown {kind} field(s): {', '.join(unknown)}",
            f"{hint}use list_fields(scope='{kind}') for the available names",
        )
    return tuple(chosen)


def list_fields(
    connection: sqlite3.Connection,
    *,
    match: str | None = None,
    scope: str | None = None,
    limit: int | None = 300,
    offset: int = 0,
) -> dict[str, Any]:
    """Describe the NORS columns, including the cryptic index names."""
    where = ["1 = 1"]
    params: dict[str, Any] = {}
    if match:
        where.append(
            "(name LIKE :q OR label_sv LIKE :q OR label_en LIKE :q "
            "OR note LIKE :q)"
        )
        params["q"] = f"%{match}%"
    if scope:
        known = {
            row[0]
            for row in connection.execute(
                "SELECT DISTINCT scope FROM nors_field"
            )
        }
        if scope not in known:
            raise NorsInvalidFilter(
                f"unknown scope: {scope!r}",
                hint="use one of: " + ", ".join(sorted(known)),
            )
        where.append("scope = :scope")
        params["scope"] = scope

    clause = " AND ".join(where)
    total = connection.execute(
        f"SELECT COUNT(*) FROM nors_field WHERE {clause}", params
    ).fetchone()[0]
    limit = _clamp(limit)
    offset = max(0, offset)
    rows = _rows(
        connection.execute(
            f"""
            SELECT name, scope, sql_type, label_sv, label_en, unit, note
            FROM nors_field
            WHERE {clause}
            ORDER BY scope, name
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
        "default_fields": {
            "find_lakes": list(DEFAULT_LAKE_FIELDS),
            "catch_net": list(DEFAULT_NET_FIELDS),
            "catch_fish": list(DEFAULT_FISH_FIELDS),
        },
        "data_version": data_version(connection),
    }


def status_summary(
    connection: sqlite3.Connection,
    *,
    county: str | None = None,
    basin_nr: int | None = None,
    min_year: int | None = None,
    max_year: int | None = None,
    index: str = "eqr8",
    method: str | None = None,
) -> dict[str, Any]:
    """Count lakes by status class for one index.

    ``index`` is ``eqr8``, ``aindex`` or ``eindex``. Classes are H/G/M/O/D;
    sites without a value are reported separately as ``missing``, because a
    missing index is not the same as a bad class.
    """
    columns = {
        "eqr8": ("latest_eqr8", "eqr8_class"),
        "aindex": ("latest_aindex", "aindex_class"),
        "eindex": ("latest_eindex", "eindex_class"),
    }
    key = str(index or "eqr8").strip().lower()
    if key not in columns:
        raise NorsInvalidFilter(
            f"unknown index: {index!r}",
            hint="use one of: eqr8, aindex, eindex",
        )
    value_column, class_column = columns[key]
    lan = _canonical_county(connection, county)["lan"] if county else None
    code = _canonical_basin(connection, basin_nr) if basin_nr is not None else None
    method = _validate_method(connection, method)

    where = ["1 = 1"]
    params: dict[str, Any] = {}
    if lan:
        where.append("l.county = :lan")
        params["lan"] = lan
    if code is not None:
        where.append("l.basin_nr = :basin_nr")
        params["basin_nr"] = code
    if min_year is not None:
        where.append("s.last_year >= :min_year")
        params["min_year"] = min_year
    if max_year is not None:
        where.append("s.first_year <= :max_year")
        params["max_year"] = max_year
    if method:
        where.append("s.method = :method")
        params["method"] = method
    clause = " AND ".join(where)

    rows = _rows(
        connection.execute(
            f"""
            SELECT s.{class_column} AS status_class,
                   COUNT(*)            AS n_sites,
                   COUNT(DISTINCT l.lake_key) AS n_lakes
            FROM lake l
            JOIN lake_site s ON s.lake_key = l.lake_key
            WHERE {clause}
            GROUP BY s.{class_column}
            """,
            params,
        )
    )
    classes = {
        status_code: {
            "code": status_code,
            "label": label,
            "n_sites": 0,
            "n_lakes": 0,
        }
        for status_code, label in STATUS_CLASSES
    }
    missing_sites = 0
    missing_lakes = 0
    for row in rows:
        row_code = row["status_class"]
        if row_code is None:
            missing_sites += row["n_sites"]
            missing_lakes += row["n_lakes"]
        elif row_code in classes:
            classes[row_code]["n_sites"] += row["n_sites"]
            classes[row_code]["n_lakes"] += row["n_lakes"]

    totals = connection.execute(
        f"""
        SELECT COUNT(*) AS n_sites, COUNT(DISTINCT l.lake_key) AS n_lakes
        FROM lake l JOIN lake_site s ON s.lake_key = l.lake_key
        WHERE {clause}
        """,
        params,
    ).fetchone()
    with_index = connection.execute(
        f"""
        SELECT COUNT(*) AS n_sites, COUNT(DISTINCT l.lake_key) AS n_lakes
        FROM lake l JOIN lake_site s ON s.lake_key = l.lake_key
        WHERE {clause} AND s.{value_column} IS NOT NULL
        """,
        params,
    ).fetchone()

    for item in classes.values():
        item["pct_sites"] = (
            item["n_sites"] / with_index["n_sites"] * 100
            if with_index["n_sites"]
            else None
        )
        item["pct_lakes"] = (
            item["n_lakes"] / with_index["n_lakes"] * 100
            if with_index["n_lakes"]
            else None
        )

    return {
        "query": {
            "county": lan,
            "basin_nr": code,
            "min_year": min_year,
            "max_year": max_year,
            "index": key,
            "method": method,
        },
        "index": key,
        "total": {
            "n_sites": totals["n_sites"],
            "n_lakes": totals["n_lakes"],
            "n_sites_with_index": with_index["n_sites"],
            "n_lakes_with_index": with_index["n_lakes"],
        },
        "classes": list(classes.values()),
        "missing": {
            "n_sites": missing_sites,
            "n_lakes": missing_lakes,
        },
        "note": (
            "n_lakes counts lakes with at least one site in the class; a "
            "multi-site lake can appear in more than one class."
        ),
        "data_version": data_version(connection),
    }


def compare_lakes(
    connection: sqlite3.Connection,
    *,
    lake_keys: Iterable[str],
    year: int | None = None,
    net_type: str | None = "B",
) -> dict[str, Any]:
    """Compare several lakes side by side.

    Latest indices are reported only when a lake has one sub-site; a
    multi-site lake gets ``n_sites_with_eqr8`` instead of an invented
    lake-level value. With ``year``, per-year detail metrics are added when
    the lake's detail is hydrated.
    """
    if isinstance(lake_keys, str):
        lake_keys = [lake_keys]
    keys = list(dict.fromkeys(str(key).strip() for key in lake_keys if str(key).strip()))
    if len(keys) < 2:
        raise NorsInvalidFilter("provide at least two lake keys")
    if len(keys) > 10:
        raise NorsInvalidFilter("compare at most ten lakes at a time")
    net_type = _validate_net_type(net_type)

    lakes: list[dict[str, Any]] = []
    for lake_key in keys:
        lake = get_lake(connection, lake_key=lake_key)
        meta = lake["lake"]
        sites = lake["sites"]
        site = sites[0] if len(sites) == 1 else None
        species = sorted(
            {
                canonical_species(name)
                for item in sites
                for name in item.get("species", [])
            }
        )
        mappings = {item["eqr8_mapping"] for item in sites}
        mapping = (
            next(iter(mappings))
            if len(mappings) == 1
            else ("mixed" if mappings else None)
        )
        detail = lake["detail"]
        fangst_source = next(
            (
                row["scope"]
                for row in detail
                if row["kind"] == "fangst"
                and row["status"] == "ok"
                and row["n_rows"] > 0
            ),
            None,
        )
        individ_source = next(
            (
                row["scope"]
                for row in detail
                if row["kind"] == "individ"
                and row["status"] == "ok"
                and row["n_rows"] > 0
            ),
            None,
        )
        if _count_for_lake(connection, "fangst", lake_key)["n_rows"] == 0:
            fangst_source = None
        if _count_for_lake(connection, "individ", lake_key)["n_rows"] == 0:
            individ_source = None
        item: dict[str, Any] = {
            "lake_key": meta["lake_key"],
            "name": meta["name"],
            "full_name": meta["full_name"],
            "county": meta["county"],
            "basin_nr": meta["basin_nr"],
            "basin_name": meta["basin_name"],
            "area_ha": meta["area_ha"],
            "max_depth_m": meta["max_depth_m"],
            "elevation_m": meta["elevation_m"],
            "n_sites": meta["n_sites"],
            "first_year": meta["first_year"],
            "last_year": meta["last_year"],
            "n_species": len(species),
            "eqr8_mapping": mapping,
            "n_sites_with_eqr8": sum(
                1 for row in sites if row.get("latest_eqr8") is not None
            ),
            "latest_eqr8": site["latest_eqr8"] if site else None,
            "eqr8_class": site["eqr8_class"] if site else None,
            "latest_aindex": site["latest_aindex"] if site else None,
            "aindex_class": site["aindex_class"] if site else None,
            "latest_eindex": site["latest_eindex"] if site else None,
            "eindex_class": site["eindex_class"] if site else None,
            "npue_total": site["npue_total"] if site else None,
            "wpue_total": site["wpue_total"] if site else None,
            "dominant_species": site["dominant_species"] if site else None,
            "dominant_species_pct": (
                site["dominant_species_pct"] if site else None
            ),
            "method": site["method"] if site else None,
            "has_fangst": fangst_source is not None,
            "fangst_source": fangst_source,
            "has_individ": individ_source is not None,
            "individ_source": individ_source,
        }
        if year is not None:
            item["year"] = year
            if fangst_source is None:
                item["year_detail"] = None
                item["year_detail_available"] = False
            else:
                series = lake_series(
                    connection,
                    lake_key=lake_key,
                    min_year=year,
                    max_year=year,
                    net_type=net_type,
                )
                row = series["rows"][0] if series["rows"] else None
                available = row is not None and row.get("n_nets") is not None
                item["year_detail"] = (
                    {
                        "n_nets": row.get("n_nets"),
                        "n_fish": row.get("n_fish"),
                        "weight_g": row.get("weight_g"),
                        "n_species": row.get("n_species"),
                        "npue": row.get("npue"),
                        "wpue": row.get("wpue"),
                        "n_individ": row.get("n_individ"),
                        "mean_length_mm": row.get("mean_length_mm"),
                    }
                    if available
                    else None
                )
                item["year_detail_available"] = available
        lakes.append(item)

    return {
        "count": len(lakes),
        "year": year,
        "net_type": net_type,
        "lakes": lakes,
        "data_version": data_version(connection),
    }


# ---------------------------------------------------------------------------
# Snapshot refresh (admin)
# ---------------------------------------------------------------------------


def refresh_snapshot(
    db_path: Path | None = None, *, timeout: float = 600.0
) -> dict[str, Any]:
    """Refetch the aggregated snapshot and rebuild the database.

    Hydrated detail is lost by the rebuild; it is refetched per lake on
    demand. The municipality mapping is refreshed as part of the fetch.
    """
    root = repo_root()
    environment = dict(os.environ)
    target = Path(db_path).expanduser() if db_path else default_db_path()
    environment["NORS_DB"] = str(target)
    environment["PYTHONPATH"] = os.pathsep.join(
        filter(None, [str(root), environment.get("PYTHONPATH")])
    )

    build = [
        sys.executable,
        "-m",
        "datasets.nors.build_db",
        "--rebuild",
        "--db",
        str(target),
    ]
    steps = [
        ("fetch", [sys.executable, "-m", "datasets.nors.fetch_nors", "--force"]),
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
            raise NorsError(
                f"{name} failed (exit {result.returncode}): "
                f"{result.stderr.strip()[:500]}"
            )
    return {"status": "ok", "output": "\n".join(output).strip()}
