"""Core query and hydration layer for the KUL SQLite catalog.

The KUL API is hierarchical: county -> location -> fishing type -> year. The
catalog is crawled once and is small. Detail data is fetched for one location
and fishing type, all years at once, and cached.

Adapters:

* ``kul_index.py`` — CLI for humans and shell-capable agents.
* ``mcp_server.py`` — MCP tools for Hermes, opencode, and other agents.

Nothing in this module depends on the MCP SDK.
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
    ApiError as KulApiError,
    InvalidFilter as KulInvalidFilter,
    NotFound as KulNotFound,
    SchemaMismatch as KulSchemaMismatch,
    ToolError as KulError,
    Unavailable as KulUnavailable,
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
from datasets.kul.build_db import SCHEMA_VERSION
from datasets.kul.kul_labels import (
    DEFAULT_FANGST_FIELDS,
    DEFAULT_INDIVID_FIELDS,
    DEFAULT_LANGD_FIELDS,
    DEFAULT_LOCATION_FIELDS,
    canonical_species,
    species_variants,
)

DB_NAME = "kul.sqlite3"
DEFAULT_MAX_AGE_HOURS = 24 * 7
BUILD_COMMAND = "python3 -m datasets.kul.build_db"

RESOLVE_KINDS = ("county", "location", "fiske")
SUGGESTION_LIMIT = 5
CATCH_LEVELS = ("fangst", "langd", "individ")

#: Every selectable column in ``fangst``, for fangst_rows(fields=[...]).
FANGST_FIELDS = (
    "lokal_id",
    "lan",
    "lokal",
    "fiske",
    "year",
    "fiskedatum",
    "fangstomrade",
    "djupstratum",
    "stationsnr",
    "obsid",
    "lat",
    "long",
    "storning",
    "fangsttyp",
    "art",
    "anstrangning",
    "anstrangning_enhet",
    "antal",
    "vikt_kg",
    "beraknad_vikt_kg",
    "antal_per_anstr",
    "fisketid",
    "fisketid_enhet",
    "antal_redskap",
    "redskap_enhet",
    "information",
)


# ---------------------------------------------------------------------------
# Paths and connections
# ---------------------------------------------------------------------------


def default_db_path() -> Path:
    override = os.environ.get("KUL_DB")
    if override:
        return Path(override).expanduser()
    return dataset_data_dir("kul") / DB_NAME


def offline() -> bool:
    return is_offline("kul")


def connect(
    db_path: Path | None = None, *, readonly: bool = True
) -> sqlite3.Connection:
    path = Path(db_path).expanduser() if db_path else default_db_path()
    return _connect(
        path,
        expected_schema=SCHEMA_VERSION,
        dataset="KUL",
        env_var="KUL_DB",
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
        return int(float(str(value).replace(",", ".")))
    except (TypeError, ValueError):
        return None


def _float_or_none(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(str(value).replace(",", ".").strip())
    except (TypeError, ValueError):
        return None


def _norm_text(value: Any) -> str:
    return str(value or "").strip()


# ---------------------------------------------------------------------------
# Catalog metadata
# ---------------------------------------------------------------------------


def snapshot_info(connection: sqlite3.Connection) -> dict[str, Any]:
    meta = _meta(connection)
    years = connection.execute(
        "SELECT MIN(year), MAX(year) FROM location_year"
    ).fetchone()
    cache_rows = _rows(
        connection.execute(
            """
            SELECT lokal_id, fiske, kind, lan, lokal, fetched_at, status,
                   n_rows, min_year, max_year
            FROM kul_cache
            ORDER BY fetched_at DESC
            """
        )
    )
    return {
        "schema_version": meta.get("schema_version"),
        "snapshot_fetched_at": meta.get("snapshot_fetched_at"),
        "built_at": meta.get("built_at"),
        "source_sha256": meta.get("source_sha256"),
        "row_counts": {
            "county": connection.execute("SELECT COUNT(*) FROM county").fetchone()[0],
            "location": connection.execute(
                "SELECT COUNT(*) FROM location"
            ).fetchone()[0],
            "location_county": connection.execute(
                "SELECT COUNT(*) FROM location_county"
            ).fetchone()[0],
            "fishing_type": connection.execute(
                "SELECT COUNT(*) FROM fishing_type"
            ).fetchone()[0],
            "location_year": connection.execute(
                "SELECT COUNT(*) FROM location_year"
            ).fetchone()[0],
            "location_species": connection.execute(
                "SELECT COUNT(*) FROM location_species"
            ).fetchone()[0],
            "fangst": connection.execute("SELECT COUNT(*) FROM fangst").fetchone()[0],
            "langd": connection.execute("SELECT COUNT(*) FROM langd").fetchone()[0],
            "individ": connection.execute(
                "SELECT COUNT(*) FROM individ"
            ).fetchone()[0],
        },
        "years": {"first": years[0], "last": years[1]},
        "detail": {
            "combinations": len({
                (row["lokal_id"], row["fiske"])
                for row in cache_rows
                if row["status"] == "ok" and row["n_rows"] > 0
            }),
            "fangst": sum(
                1 for row in cache_rows
                if row["kind"] == "fangst"
                and row["status"] == "ok"
                and row["n_rows"] > 0
            ),
            "langd": sum(
                1 for row in cache_rows
                if row["kind"] == "langd"
                and row["status"] == "ok"
                and row["n_rows"] > 0
            ),
            "individ": sum(
                1 for row in cache_rows
                if row["kind"] == "individ"
                and row["status"] == "ok"
                and row["n_rows"] > 0
            ),
            "cache": cache_rows,
        },
        "offline": offline(),
        "data_version": data_version(connection),
    }


def list_counties(connection: sqlite3.Connection) -> dict[str, Any]:
    rows = _rows(
        connection.execute(
            """
            SELECT c.lan,
                   COUNT(DISTINCT lc.lokal_id) AS n_locations,
                   COUNT(DISTINCT ft.fiske)    AS n_fishing_types,
                   MIN(ly.year)                AS first_year,
                   MAX(ly.year)                AS last_year
            FROM county c
            LEFT JOIN location_county lc ON lc.lan = c.lan
            LEFT JOIN fishing_type ft ON ft.lokal_id = lc.lokal_id
            LEFT JOIN location_year ly
                   ON ly.lokal_id = ft.lokal_id AND ly.fiske = ft.fiske
            GROUP BY c.lan
            ORDER BY c.lan
            """
        )
    )
    return {
        "count": len(rows),
        "counties": rows,
        "data_version": data_version(connection),
    }


# ---------------------------------------------------------------------------
# Canonicalisation
# ---------------------------------------------------------------------------


def _canonical_county(connection: sqlite3.Connection, name: str) -> str:
    needle = name.strip()
    row = connection.execute(
        "SELECT lan FROM county WHERE lan = ? COLLATE NOCASE", (needle,)
    ).fetchone()
    if row is not None:
        return row[0]
    names = [row[0] for row in connection.execute("SELECT lan FROM county")]
    suggestions = difflib.get_close_matches(needle, names, n=3, cutoff=0.5)
    raise KulInvalidFilter(
        f"unknown county: {name!r}",
        hint="try one of: " + ", ".join(suggestions or names[:5]),
    )


def _location_row(
    connection: sqlite3.Connection,
    lokal_id: int | None = None,
    name: str | None = None,
    county: str | None = None,
) -> dict[str, Any]:
    if lokal_id is not None:
        row = connection.execute(
            "SELECT * FROM location WHERE lokal_id = ?", (lokal_id,)
        ).fetchone()
        if row is None:
            raise KulNotFound(f"location not found: {lokal_id!r}")
        return dict(row)

    if not name:
        raise KulInvalidFilter("provide lokal_id or name")

    params: dict[str, Any] = {"folded": name.strip().casefold()}
    where = "name_folded = :folded"
    if county:
        params["lan"] = _canonical_county(connection, county)
        where += (
            " AND EXISTS (SELECT 1 FROM location_county lc "
            "WHERE lc.lokal_id = location.lokal_id AND lc.lan = :lan)"
        )
    rows = _rows(
        connection.execute(
            f"SELECT * FROM location WHERE {where} ORDER BY name, lokal_id",
            params,
        )
    )
    if not rows:
        raise KulNotFound(
            f"location not found: {name!r}",
            hint="use resolve_name() to search location names",
        )
    if len(rows) > 1:
        candidates = ", ".join(
            f"{row['lokal_id']} {row['name']}" for row in rows[:5]
        )
        raise KulInvalidFilter(
            f"location name is ambiguous: {name!r}",
            hint=f"use lokal_id; candidates: {candidates}",
        )
    return rows[0]


def _fishing_type_row(
    connection: sqlite3.Connection, lokal_id: int, fiske: str
) -> dict[str, Any]:
    row = connection.execute(
        "SELECT * FROM fishing_type WHERE lokal_id = ? AND fiske = ?",
        (lokal_id, fiske),
    ).fetchone()
    if row is not None:
        return dict(row)
    names = [
        row[0]
        for row in connection.execute(
            "SELECT fiske FROM fishing_type WHERE lokal_id = ? ORDER BY fiske",
            (lokal_id,),
        )
    ]
    suggestions = difflib.get_close_matches(fiske, names, n=5, cutoff=0.5)
    raise KulInvalidFilter(
        f"unknown fishing type for location {lokal_id}: {fiske!r}",
        hint="try one of: " + ", ".join(suggestions or names[:5]),
    )


def _canonical_species(connection: sqlite3.Connection, name: str) -> str:
    needle = name.strip()
    canonical = canonical_species(needle)
    # KUL has no species catalog table; accept the name if it appears in
    # hydrated data, otherwise raise with suggestions from hydrated species.
    names = [
        row[0]
        for row in connection.execute(
            "SELECT DISTINCT species FROM location_species"
        )
    ]
    for candidate in {needle, canonical}:
        for known in names:
            if known.casefold() == candidate.casefold():
                return canonical_species(known)
    suggestions = difflib.get_close_matches(needle, names, n=5, cutoff=0.6)
    raise KulInvalidFilter(
        f"unknown or not yet hydrated species: {name!r}",
        hint=(
            "did you mean: " + ", ".join(suggestions)
            if suggestions
            else "hydrate a location first with hydrate_kul()"
        ),
    )


def _species_names(connection: sqlite3.Connection, canonical: str) -> list[str]:
    names = {canonical}
    names.update(species_variants(canonical))
    names.update(
        row[0]
        for row in connection.execute(
            "SELECT DISTINCT species FROM location_species WHERE species = ?",
            (canonical,),
        )
    )
    return sorted(name for name in names if name)


# ---------------------------------------------------------------------------
# Catalog queries
# ---------------------------------------------------------------------------


def find_locations(
    connection: sqlite3.Connection,
    *,
    county: str | None = None,
    name: str | None = None,
    fishing_type: str | None = None,
    species: str | None = None,
    min_year: int | None = None,
    max_year: int | None = None,
    limit: int | None = DEFAULT_LIMIT,
    offset: int = 0,
) -> dict[str, Any]:
    """Find KUL locations in the local catalog.

    ``fishing_type`` is an exact API string. ``species`` works only after at
    least one location/fishing combination has been hydrated, because species
    are not part of the catalog.
    """
    lan = _canonical_county(connection, county) if county else None
    canonical = _canonical_species(connection, species) if species else None

    where = ["1 = 1"]
    params: dict[str, Any] = {}
    if lan:
        where.append(
            "EXISTS (SELECT 1 FROM location_county lc "
            "WHERE lc.lokal_id = l.lokal_id AND lc.lan = :lan)"
        )
        params["lan"] = lan
    if name:
        where.append("l.name_folded LIKE :name")
        params["name"] = f"%{name.strip().casefold()}%"
    if fishing_type:
        where.append(
            "EXISTS (SELECT 1 FROM fishing_type ft "
            "WHERE ft.lokal_id = l.lokal_id AND ft.fiske = :fiske)"
        )
        params["fiske"] = fishing_type.strip()
    if min_year is not None and max_year is not None:
        where.append(
            "EXISTS (SELECT 1 FROM location_year ly "
            "WHERE ly.lokal_id = l.lokal_id AND ly.year BETWEEN :min_year AND :max_year)"
        )
        params["min_year"] = min_year
        params["max_year"] = max_year
    elif min_year is not None:
        where.append(
            "EXISTS (SELECT 1 FROM location_year ly "
            "WHERE ly.lokal_id = l.lokal_id AND ly.year >= :min_year)"
        )
        params["min_year"] = min_year
    elif max_year is not None:
        where.append(
            "EXISTS (SELECT 1 FROM location_year ly "
            "WHERE ly.lokal_id = l.lokal_id AND ly.year <= :max_year)"
        )
        params["max_year"] = max_year
    if canonical:
        names = _species_names(connection, canonical)
        placeholders = []
        for index, value in enumerate(names):
            key = f"sp{index}"
            placeholders.append(f":{key}")
            params[key] = value
        where.append(
            "EXISTS (SELECT 1 FROM location_species ls "
            "WHERE ls.lokal_id = l.lokal_id "
            f"AND ls.species IN ({', '.join(placeholders)}))"
        )

    clause = " AND ".join(where)
    total = connection.execute(
        f"SELECT COUNT(*) FROM location l WHERE {clause}", params
    ).fetchone()[0]
    limit = _clamp(limit)
    offset = max(0, offset)
    rows = _rows(
        connection.execute(
            f"""
            SELECT l.lokal_id,
                   l.name,
                   l.api_lan,
                   l.n_counties,
                   COUNT(DISTINCT ft.fiske) AS n_fishing_types,
                   MIN(ly.year)              AS first_year,
                   MAX(ly.year)              AS last_year,
                   EXISTS (SELECT 1 FROM fangst f WHERE f.lokal_id = l.lokal_id)
                                                       AS has_fangst,
                   EXISTS (SELECT 1 FROM langd d WHERE d.lokal_id = l.lokal_id)
                                                       AS has_langd,
                   EXISTS (SELECT 1 FROM individ i WHERE i.lokal_id = l.lokal_id)
                                                       AS has_individ
            FROM location l
            LEFT JOIN fishing_type ft ON ft.lokal_id = l.lokal_id
            LEFT JOIN location_year ly
                   ON ly.lokal_id = l.lokal_id AND ly.fiske = ft.fiske
            WHERE {clause}
            GROUP BY l.lokal_id
            ORDER BY l.name, l.lokal_id
            LIMIT :limit OFFSET :offset
            """,
            {**params, "limit": limit, "offset": offset},
        )
    )
    for row in rows:
        row["has_fangst"] = bool(row["has_fangst"])
        row["has_langd"] = bool(row["has_langd"])
        row["has_individ"] = bool(row["has_individ"])

    if rows:
        ids = [row["lokal_id"] for row in rows]
        placeholders = ",".join("?" * len(ids))
        fishing_rows = _rows(
            connection.execute(
                f"SELECT lokal_id, fiske, first_year, last_year, n_years "
                f"FROM fishing_type WHERE lokal_id IN ({placeholders}) "
                "ORDER BY fiske",
                ids,
            )
        )
        by_location: dict[int, list[dict[str, Any]]] = {}
        for item in fishing_rows:
            by_location.setdefault(item["lokal_id"], []).append(
                {
                    "fiske": item["fiske"],
                    "first_year": item["first_year"],
                    "last_year": item["last_year"],
                    "n_years": item["n_years"],
                }
            )
        for row in rows:
            row["fishing_types"] = by_location.get(row["lokal_id"], [])

    return {
        "query": {
            "county": lan,
            "name": name,
            "fishing_type": fishing_type,
            "species": canonical,
            "min_year": min_year,
            "max_year": max_year,
        },
        "total": total,
        "count": len(rows),
        "offset": offset,
        "truncated": offset + len(rows) < total,
        "locations": rows,
        "data_version": data_version(connection),
    }


def get_location(
    connection: sqlite3.Connection,
    *,
    lokal_id: int | None = None,
    name: str | None = None,
    county: str | None = None,
) -> dict[str, Any]:
    """Everything recorded in the catalog for one location."""
    location = _location_row(
        connection, lokal_id=lokal_id, name=name, county=county
    )
    counties = _rows(
        connection.execute(
            "SELECT lan FROM location_county WHERE lokal_id = ? ORDER BY lan",
            (location["lokal_id"],),
        )
    )
    fishing_types = _rows(
        connection.execute(
            "SELECT fiske, n_years, first_year, last_year "
            "FROM fishing_type WHERE lokal_id = ? ORDER BY fiske",
            (location["lokal_id"],),
        )
    )
    years_by_fiske: dict[str, list[int]] = {}
    for row in connection.execute(
        "SELECT fiske, year FROM location_year "
        "WHERE lokal_id = ? ORDER BY fiske, year",
        (location["lokal_id"],),
    ):
        years_by_fiske.setdefault(row["fiske"], []).append(row["year"])
    for item in fishing_types:
        item["years"] = years_by_fiske.get(item["fiske"], [])

    species = [
        row[0]
        for row in connection.execute(
            "SELECT species FROM location_species "
            "WHERE lokal_id = ? ORDER BY species",
            (location["lokal_id"],),
        )
    ]
    detail = _cache_rows(connection, location["lokal_id"])
    return {
        "location": location,
        "counties": [row["lan"] for row in counties],
        "fishing_types": fishing_types,
        "species": species,
        "detail": detail,
        "data_version": data_version(connection),
    }


def list_fishing_types(
    connection: sqlite3.Connection, lokal_id: int
) -> dict[str, Any]:
    location = _location_row(connection, lokal_id=lokal_id)
    rows = _rows(
        connection.execute(
            "SELECT fiske, n_years, first_year, last_year "
            "FROM fishing_type WHERE lokal_id = ? ORDER BY fiske",
            (lokal_id,),
        )
    )
    return {
        "location": {
            "lokal_id": location["lokal_id"],
            "name": location["name"],
        },
        "count": len(rows),
        "fishing_types": rows,
        "data_version": data_version(connection),
    }


def list_years(
    connection: sqlite3.Connection, lokal_id: int, fiske: str
) -> dict[str, Any]:
    location = _location_row(connection, lokal_id=lokal_id)
    _fishing_type_row(connection, lokal_id, fiske)
    years = [
        row[0]
        for row in connection.execute(
            "SELECT year FROM location_year "
            "WHERE lokal_id = ? AND fiske = ? ORDER BY year",
            (lokal_id, fiske),
        )
    ]
    return {
        "location": {
            "lokal_id": location["lokal_id"],
            "name": location["name"],
        },
        "fiske": fiske,
        "count": len(years),
        "years": years,
        "data_version": data_version(connection),
    }


def resolve_name(
    connection: sqlite3.Connection,
    text: str,
    *,
    kind: str | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    """Resolve a county, location, or fishing-type name exactly."""
    needle = text.strip()
    if not needle:
        raise KulInvalidFilter("empty name")
    if kind is not None and kind not in RESOLVE_KINDS:
        raise KulInvalidFilter(
            f"unknown kind: {kind!r}",
            hint="use one of: " + ", ".join(RESOLVE_KINDS),
        )
    folded = needle.casefold()
    limit = _clamp(limit, default=20)
    want = (kind,) if kind else RESOLVE_KINDS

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
        groups.add(key)
        if len(exact) < limit:
            exact.append(item)

    def offer(item: dict[str, Any], key: tuple[Any, ...]) -> None:
        if (
            len(suggestions) < SUGGESTION_LIMIT
            and key not in seen
            and key not in offered
        ):
            offered.add(key)
            suggestions.append(item)

    if "county" in want:
        for row in connection.execute("SELECT lan FROM county ORDER BY lan"):
            item = {"kind": "county", "name": row["lan"]}
            key = ("county", row["lan"])
            if row["lan"].casefold() == folded:
                record(item, key)
            elif folded in row["lan"].casefold():
                offer(item, key)

    if "location" in want:
        for row in connection.execute(
            "SELECT * FROM location WHERE name_folded = :folded "
            "OR CAST(lokal_id AS TEXT) = :needle ORDER BY name, lokal_id",
            {"folded": folded, "needle": needle},
        ):
            item = {
                "kind": "location",
                "lokal_id": row["lokal_id"],
                "name": row["name"],
                "api_lan": row["api_lan"],
                "n_counties": row["n_counties"],
            }
            record(item, ("location", row["lokal_id"]))
        if not exact:
            for row in connection.execute(
                "SELECT * FROM location WHERE name_folded LIKE :like "
                "ORDER BY name, lokal_id LIMIT 50",
                {"like": f"%{folded}%"},
            ):
                item = {
                    "kind": "location",
                    "lokal_id": row["lokal_id"],
                    "name": row["name"],
                    "api_lan": row["api_lan"],
                    "n_counties": row["n_counties"],
                }
                offer(item, ("location", row["lokal_id"]))

    if "fiske" in want:
        for row in connection.execute(
            """
            SELECT fiske,
                   COUNT(DISTINCT lokal_id) AS n_locations,
                   MIN(first_year) AS first_year,
                   MAX(last_year) AS last_year
            FROM fishing_type
            WHERE fiske = :needle COLLATE NOCASE
            GROUP BY fiske
            ORDER BY fiske
            """,
            {"needle": needle},
        ):
            item = {
                "kind": "fiske",
                "name": row["fiske"],
                "n_locations": row["n_locations"],
                "first_year": row["first_year"],
                "last_year": row["last_year"],
            }
            record(item, ("fiske", row["fiske"]))
        if not exact:
            for row in connection.execute(
                """
                SELECT fiske,
                       COUNT(DISTINCT lokal_id) AS n_locations,
                       MIN(first_year) AS first_year,
                       MAX(last_year) AS last_year
                FROM fishing_type
                WHERE fiske LIKE :like
                GROUP BY fiske
                ORDER BY n_locations DESC, fiske LIMIT 20
                """,
                {"like": f"%{needle}%"},
            ):
                item = {
                    "kind": "fiske",
                    "name": row["fiske"],
                    "n_locations": row["n_locations"],
                    "first_year": row["first_year"],
                    "last_year": row["last_year"],
                }
                offer(item, ("fiske", row["fiske"]))

    exact_total = sum(kinds.values())
    if exact_total == 0 and not suggestions:
        pool: list[tuple[str, str, dict[str, Any], tuple[Any, ...]]] = []
        if "county" in want:
            for row in connection.execute("SELECT lan FROM county"):
                pool.append((
                    row["lan"],
                    "county",
                    {"kind": "county", "name": row["lan"]},
                    ("county", row["lan"]),
                ))
        if "location" in want:
            for row in connection.execute("SELECT lokal_id, name FROM location"):
                pool.append((
                    row["name"],
                    "location",
                    {
                        "kind": "location",
                        "lokal_id": row["lokal_id"],
                        "name": row["name"],
                    },
                    ("location", row["lokal_id"]),
                ))
        if "fiske" in want:
            for row in connection.execute(
                "SELECT DISTINCT fiske FROM fishing_type"
            ):
                pool.append((
                    row["fiske"],
                    "fiske",
                    {"kind": "fiske", "name": row["fiske"]},
                    ("fiske", row["fiske"]),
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


def list_species(connection: sqlite3.Connection) -> dict[str, Any]:
    """Canonical species that have appeared in hydrated KUL detail."""
    rows = _rows(
        connection.execute(
            """
            SELECT species, COUNT(DISTINCT lokal_id) AS n_locations
            FROM location_species
            GROUP BY species
            ORDER BY n_locations DESC, species
            """
        )
    )
    return {
        "count": len(rows),
        "species": rows,
        "note": "Species appear after a location/fishing combination is hydrated.",
        "data_version": data_version(connection),
    }


# ---------------------------------------------------------------------------
# Detail hydration
# ---------------------------------------------------------------------------


def _cache_rows(
    connection: sqlite3.Connection, lokal_id: int
) -> list[dict[str, Any]]:
    return _rows(
        connection.execute(
            "SELECT lokal_id, fiske, kind, lan, lokal, fetched_at, status, "
            "n_rows, min_year, max_year FROM kul_cache "
            "WHERE lokal_id = ? ORDER BY fiske, kind",
            (lokal_id,),
        )
    )


def _cache_row(
    connection: sqlite3.Connection, lokal_id: int, fiske: str, kind: str
) -> dict[str, Any] | None:
    row = connection.execute(
        "SELECT * FROM kul_cache WHERE lokal_id = ? AND fiske = ? AND kind = ?",
        (lokal_id, fiske, kind),
    ).fetchone()
    return dict(row) if row else None


def _cache_fresh(row: dict[str, Any] | None, max_age_hours: float) -> bool:
    if row is None:
        return False
    if row.get("status") not in {"ok", "empty"}:
        return False
    age = _age_hours(row.get("fetched_at"))
    return age is not None and age <= max_age_hours


@contextmanager
def _combo_lock(
    lokal_id: int, fiske: str, db_path: Path | None
) -> Iterable[None]:
    path = Path(db_path).expanduser() if db_path else default_db_path()
    lock_dir = path.parent / "locks"
    lock_dir.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha1(fiske.encode("utf-8")).hexdigest()[:12]
    lock_file = lock_dir / f"kul-{lokal_id}-{digest}.lock"
    handle = lock_file.open("a+")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(handle, fcntl.LOCK_UN)
        handle.close()


def _content_hash(row: dict[str, Any]) -> str:
    canonical = json.dumps(row, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _curate_fangst(
    row: dict[str, Any], lokal_id: int, lan: str, lokal: str, fiske: str
) -> tuple:
    datum = _norm_text(row.get("fiskedatum"))
    year = int(datum[:4]) if datum[:4].isdigit() else None
    return (
        lokal_id,
        lan,
        lokal,
        fiske,
        year,
        datum,
        _norm_text(row.get("fångstområde")) or None,
        _norm_text(row.get("djupstratum")) or None,
        _norm_text(row.get("stationsNr")) or None,
        _norm_text(row.get("obsId")) or None,
        _float_or_none(row.get("latGrader")),
        _float_or_none(row.get("longGrader")),
        _norm_text(row.get("störning")) or None,
        _norm_text(row.get("fångsttyp")) or None,
        _norm_text(row.get("artbestämning")) or None,
        _float_or_none(row.get("ansträngning")),
        _norm_text(row.get("ansträngningEnhet")) or None,
        _int_or_none(row.get("antal")),
        _float_or_none(row.get("vikt")),
        _float_or_none(row.get("beräknadVikt")),
        _float_or_none(row.get("antalPerAnstr")),
        _float_or_none(row.get("fisketid")),
        _norm_text(row.get("fisketidEnhet")) or None,
        _float_or_none(row.get("antalRedskap")),
        _norm_text(row.get("redskapEnhet")) or None,
        _norm_text(row.get("information")) or None,
        _content_hash(row),
    )


def _curate_langd(
    row: dict[str, Any], lokal_id: int, lan: str, lokal: str, fiske: str
) -> tuple:
    return (
        lokal_id,
        lan,
        lokal,
        _norm_text(row.get("fångstområde")) or None,
        fiske,
        _int_or_none(row.get("år")),
        _norm_text(row.get("artbestämning")) or None,
        _norm_text(row.get("längdstandard")) or None,
        _float_or_none(row.get("längd")),
        _norm_text(row.get("längdIntervall")) or None,
        _int_or_none(row.get("antal")),
        _norm_text(row.get("redskap")) or None,
        _content_hash(row),
    )


def _curate_individ(
    row: dict[str, Any], lokal_id: int, lan: str, lokal: str, fiske: str
) -> tuple:
    return (
        lokal_id,
        lan,
        lokal,
        fiske,
        _int_or_none(row.get("fiskeÅr")),
        _norm_text(row.get("artBestämning")) or None,
        _norm_text(row.get("löpNr")) or None,
        _float_or_none(row.get("slutlängdMm")),
        _norm_text(row.get("kön")) or None,
        _float_or_none(row.get("ålder")),
        _float_or_none(row.get("totalViktGram")),
        _float_or_none(row.get("somatiskVikt")),
        _norm_text(row.get("somatiskViktTyp")) or None,
        _norm_text(row.get("undersökningsPlan")) or None,
        _norm_text(row.get("redskapKod")) or None,
        _norm_text(row.get("godkäntProv")) or None,
        _norm_text(row.get("godkändÅldersläsning")) or None,
        _content_hash(row),
    )


FANGST_COLUMNS = (
    "lokal_id, lan, lokal, fiske, year, fiskedatum, fangstomrade, "
    "djupstratum, stationsnr, obsid, lat, long, storning, fangsttyp, art, "
    "anstrangning, anstrangning_enhet, antal, vikt_kg, beraknad_vikt_kg, "
    "antal_per_anstr, fisketid, fisketid_enhet, antal_redskap, "
    "redskap_enhet, information, content_hash"
)
FANGST_INSERT = (
    f"INSERT INTO fangst ({FANGST_COLUMNS}) VALUES "
    f"({','.join('?' * len(FANGST_COLUMNS.split(',')))})"
)

LANGD_COLUMNS = (
    "lokal_id, lan, lokal, fangstomrade, fiske, year, art, langdstandard, "
    "langd_cm, langd_intervall, antal, redskap, content_hash"
)
LANGD_INSERT = (
    f"INSERT INTO langd ({LANGD_COLUMNS}) VALUES "
    f"({','.join('?' * len(LANGD_COLUMNS.split(',')))})"
)

INDIVID_COLUMNS = (
    "lokal_id, lan, lokal, fiske, year, art, lopnr, slutlangd_mm, kon, "
    "alder, totalvikt_g, somatisk_vikt_g, somatisk_vikt_typ, "
    "undersokningsplan, redskap_kod, godkant_prov, godkand_alderslasning, "
    "content_hash"
)
INDIVID_INSERT = (
    f"INSERT INTO individ ({INDIVID_COLUMNS}) VALUES "
    f"({','.join('?' * len(INDIVID_COLUMNS.split(',')))})"
)


def _store_rows(
    db_path: Path | None,
    lokal_id: int,
    fiske: str,
    lan: str,
    lokal: str,
    kind: str,
    table: str,
    insert_sql: str,
    rows: list[tuple],
    year_index: int,
    fetched_at: str,
) -> dict[str, Any]:
    years = sorted({row[year_index] for row in rows if row[year_index] is not None})
    digest = hashlib.sha256(
        "\n".join(sorted(row[-1] for row in rows)).encode("utf-8")
    ).hexdigest()
    status = "ok" if rows else "empty"

    connection = connect(db_path, readonly=False)
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(
            f"DELETE FROM {table} WHERE lokal_id = ? AND fiske = ?",
            (lokal_id, fiske),
        )
        if rows:
            connection.executemany(insert_sql, rows)
        connection.execute(
            """
            INSERT INTO kul_cache
                (lokal_id, fiske, kind, lan, lokal, fetched_at, status,
                 n_rows, min_year, max_year, sha256)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(lokal_id, fiske, kind) DO UPDATE SET
                lan = excluded.lan,
                lokal = excluded.lokal,
                fetched_at = excluded.fetched_at,
                status = excluded.status,
                n_rows = excluded.n_rows,
                min_year = excluded.min_year,
                max_year = excluded.max_year,
                sha256 = excluded.sha256
            """,
            (
                lokal_id,
                fiske,
                kind,
                lan,
                lokal,
                fetched_at,
                status,
                len(rows),
                years[0] if years else None,
                years[-1] if years else None,
                digest,
            ),
        )
        _refresh_location_species(connection, lokal_id, fiske)
        connection.commit()
    except BaseException:
        connection.rollback()
        raise
    finally:
        connection.close()

    return {
        "kind": kind,
        "status": status,
        "n_rows": len(rows),
        "fetched_at": fetched_at,
        "min_year": years[0] if years else None,
        "max_year": years[-1] if years else None,
    }


def _refresh_location_species(
    connection: sqlite3.Connection, lokal_id: int, fiske: str
) -> None:
    raw = [
        row[0]
        for row in connection.execute(
            """
            SELECT DISTINCT art FROM fangst
            WHERE lokal_id = ? AND fiske = ? AND art IS NOT NULL AND art <> ''
            UNION
            SELECT DISTINCT art FROM langd
            WHERE lokal_id = ? AND fiske = ? AND art IS NOT NULL AND art <> ''
            UNION
            SELECT DISTINCT art FROM individ
            WHERE lokal_id = ? AND fiske = ? AND art IS NOT NULL AND art <> ''
            """,
            (lokal_id, fiske, lokal_id, fiske, lokal_id, fiske),
        )
    ]
    species = sorted({canonical_species(value) for value in raw if value})
    connection.execute(
        "DELETE FROM location_species WHERE lokal_id = ? AND fiske = ?",
        (lokal_id, fiske),
    )
    connection.executemany(
        "INSERT OR IGNORE INTO location_species(lokal_id, fiske, species) "
        "VALUES (?, ?, ?)",
        [(lokal_id, fiske, value) for value in species],
    )


def _store_fangst(
    db_path: Path | None,
    lokal_id: int,
    fiske: str,
    lan: str,
    lokal: str,
    payload: list[dict[str, Any]],
    fetched_at: str,
) -> dict[str, Any]:
    rows = [
        _curate_fangst(row, lokal_id, lan, lokal, fiske) for row in payload
    ]
    return _store_rows(
        db_path,
        lokal_id,
        fiske,
        lan,
        lokal,
        "fangst",
        "fangst",
        FANGST_INSERT,
        rows,
        4,
        fetched_at,
    )


def _store_langd(
    db_path: Path | None,
    lokal_id: int,
    fiske: str,
    lan: str,
    lokal: str,
    payload: list[dict[str, Any]],
    fetched_at: str,
) -> dict[str, Any]:
    rows = [
        _curate_langd(row, lokal_id, lan, lokal, fiske) for row in payload
    ]
    return _store_rows(
        db_path,
        lokal_id,
        fiske,
        lan,
        lokal,
        "langd",
        "langd",
        LANGD_INSERT,
        rows,
        5,
        fetched_at,
    )


def _store_individ(
    db_path: Path | None,
    lokal_id: int,
    fiske: str,
    lan: str,
    lokal: str,
    payload: list[dict[str, Any]],
    fetched_at: str,
) -> dict[str, Any]:
    rows = [
        _curate_individ(row, lokal_id, lan, lokal, fiske) for row in payload
    ]
    return _store_rows(
        db_path,
        lokal_id,
        fiske,
        lan,
        lokal,
        "individ",
        "individ",
        INDIVID_INSERT,
        rows,
        4,
        fetched_at,
    )


def _cache_result(row: dict[str, Any] | None) -> dict[str, Any]:
    if row is None:
        return {"status": "missing", "n_rows": 0}
    return {
        "status": row.get("status"),
        "n_rows": row.get("n_rows"),
        "fetched_at": row.get("fetched_at"),
        "min_year": row.get("min_year"),
        "max_year": row.get("max_year"),
    }


def _attach_data_version(
    payload: dict[str, Any], db_path: Path | None = None
) -> dict[str, Any]:
    with open_db(db_path) as connection:
        payload["data_version"] = data_version(connection)
    return payload


def hydrate_kul(
    lokal_id: int,
    fiske: str,
    *,
    include_individ: bool = False,
    include_langd: bool = True,
    force: bool = False,
    max_age_hours: float = DEFAULT_MAX_AGE_HOURS,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Fetch one location/fishing combination into the local detail tables.

    All years are fetched at once. Catch detail is the default; aggregated
    length classes are included by default because they are small.
    Individual sampled fish are opt-in because they are the largest view.
    """
    with open_db(db_path) as connection:
        location = _location_row(connection, lokal_id=lokal_id)
        _fishing_type_row(connection, lokal_id, fiske)
        cached = {
            kind: _cache_row(connection, lokal_id, fiske, kind)
            for kind in CATCH_LEVELS
        }

    api_lan = location["api_lan"]
    if not api_lan:
        raise KulUnavailable(
            f"location {lokal_id} has no API county",
            "rebuild the catalog with fetch_kul.py",
        )

    requested = ["fangst"]
    if include_langd:
        requested.append("langd")
    if include_individ:
        requested.append("individ")
    fresh = {
        kind: _cache_fresh(cached.get(kind), max_age_hours) for kind in requested
    }

    if all(fresh.values()) and not force:
        return _attach_data_version(
            {
                "lokal_id": lokal_id,
                "name": location["name"],
                "lan": api_lan,
                "fiske": fiske,
                "cached": True,
                "stale": False,
                "fangst": _cache_result(cached["fangst"]),
                "langd": _cache_result(cached["langd"])
                if include_langd or cached.get("langd")
                else {"status": "skipped"},
                "individ": _cache_result(cached["individ"])
                if include_individ or cached.get("individ")
                else {"status": "skipped"},
            },
            db_path,
        )

    if offline():
        if all(cached.get(kind) for kind in requested):
            return _attach_data_version(
                {
                    "lokal_id": lokal_id,
                    "name": location["name"],
                    "lan": api_lan,
                    "fiske": fiske,
                    "cached": True,
                    "stale": True,
                    "fangst": _cache_result(cached["fangst"]),
                    "langd": _cache_result(cached["langd"])
                    if include_langd or cached.get("langd")
                    else {"status": "skipped"},
                    "individ": _cache_result(cached["individ"])
                    if include_individ or cached.get("individ")
                    else {"status": "skipped"},
                    "warning": "offline mode; serving cached detail",
                },
                db_path,
            )
        raise KulApiError(
            "offline mode is enabled and this combination has no cached detail"
        )

    results: dict[str, dict[str, Any]] = {}
    warnings: list[str] = []
    served_from_cache: list[str] = []
    with _combo_lock(lokal_id, fiske, db_path):
        with open_db(db_path) as connection:
            current = {
                kind: _cache_row(connection, lokal_id, fiske, kind)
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
                        payload = client.get_kul_fangst_report(
                            county=api_lan,
                            location_id=lokal_id,
                            fishing=fiske,
                        )
                    elif kind == "langd":
                        payload = client.get_kul_langd_report(
                            county=api_lan,
                            location_id=lokal_id,
                            fishing=fiske,
                        )
                    else:
                        payload = client.get_kul_individ_report(
                            county=api_lan,
                            location_id=lokal_id,
                            fishing=fiske,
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
                if kind != "fangst" and results.get("fangst"):
                    results[kind] = {
                        "status": "error",
                        "n_rows": 0,
                        "error": str(exc),
                    }
                    warnings.append(f"{kind}: {exc}")
                    continue
                raise KulApiError(str(exc)) from exc

            if kind == "fangst":
                results[kind] = _store_fangst(
                    db_path,
                    lokal_id,
                    fiske,
                    api_lan,
                    location["name"],
                    payload,
                    fetched_at,
                )
            elif kind == "langd":
                results[kind] = _store_langd(
                    db_path,
                    lokal_id,
                    fiske,
                    api_lan,
                    location["name"],
                    payload,
                    fetched_at,
                )
            else:
                results[kind] = _store_individ(
                    db_path,
                    lokal_id,
                    fiske,
                    api_lan,
                    location["name"],
                    payload,
                    fetched_at,
                )
            if results[kind]["status"] == "empty":
                warnings.append(
                    f"{kind}: the API returned no rows for this combination"
                )

    result: dict[str, Any] = {
        "lokal_id": lokal_id,
        "name": location["name"],
        "lan": api_lan,
        "fiske": fiske,
        "cached": all(kind in served_from_cache for kind in requested),
        "stale": any(
            results.get(kind, {}).get("stale") for kind in requested
        ),
        "fangst": results.get("fangst", _cache_result(cached.get("fangst"))),
        "langd": (
            results.get("langd", _cache_result(cached.get("langd")))
            if include_langd or cached.get("langd")
            else {"status": "skipped"}
        ),
        "individ": (
            results.get("individ", _cache_result(cached.get("individ")))
            if include_individ or cached.get("individ")
            else {"status": "skipped"}
        ),
    }
    if warnings:
        result["warnings"] = warnings
    return _attach_data_version(result, db_path)


def _require_detail(
    connection: sqlite3.Connection, lokal_id: int, fiske: str, kind: str
) -> dict[str, Any]:
    row = _cache_row(connection, lokal_id, fiske, kind)
    if row is None or row.get("status") != "ok" or not row.get("n_rows"):
        flag = {
            "fangst": "",
            "langd": "include_langd=True",
            "individ": "include_individ=True",
        }[kind]
        raise KulUnavailable(
            f"{kind} detail is not hydrated for this location/fiske",
            f"call hydrate_kul({lokal_id}, {fiske!r}"
            + (f", {flag}" if flag else "")
            + ")",
        )
    return row


# ---------------------------------------------------------------------------
# Analysis
# ---------------------------------------------------------------------------


def _detail_where(
    *,
    lokal_id: int,
    fiske: str,
    year: int | None = None,
    species: str | None = None,
) -> tuple[str, dict[str, Any]]:
    where = ["lokal_id = :lokal_id", "fiske = :fiske"]
    params: dict[str, Any] = {"lokal_id": lokal_id, "fiske": fiske}
    if year is not None:
        where.append("year = :year")
        params["year"] = year
    if species:
        where.append("art = :species")
        params["species"] = species
    return " AND ".join(where), params


def fangst_summary(
    connection: sqlite3.Connection,
    *,
    lokal_id: int,
    fiske: str,
    year: int | None = None,
    species: str | None = None,
) -> dict[str, Any]:
    """Per-species catch summary for one hydrated location/fiske."""
    location = _location_row(connection, lokal_id=lokal_id)
    _fishing_type_row(connection, lokal_id, fiske)
    _require_detail(connection, lokal_id, fiske, "fangst")
    canonical = _canonical_species(connection, species) if species else None
    raw_names = _species_names(connection, canonical) if canonical else None

    effort_where, effort_params = _detail_where(
        lokal_id=lokal_id, fiske=fiske, year=year
    )
    effort = connection.execute(
        f"""
        SELECT COUNT(*) AS n_stations,
               SUM(anstrangning) AS effort
        FROM (
            SELECT COALESCE(obsid, fiskedatum || '|' || stationsnr)
                       AS station_key,
                   MAX(anstrangning) AS anstrangning
            FROM fangst
            WHERE {effort_where}
            GROUP BY station_key
        )
        """,
        effort_params,
    ).fetchone()
    n_stations = effort["n_stations"] or 0
    effort_value = effort["effort"] or 0.0
    n_dates = connection.execute(
        f"SELECT COUNT(DISTINCT fiskedatum) FROM fangst WHERE {effort_where}",
        effort_params,
    ).fetchone()[0]

    where, params = _detail_where(lokal_id=lokal_id, fiske=fiske, year=year)
    species_clause = ""
    if raw_names:
        placeholders = []
        for index, value in enumerate(raw_names):
            key = f"sp{index}"
            placeholders.append(f":{key}")
            params[key] = value
        species_clause = f" AND art IN ({', '.join(placeholders)})"

    rows = _rows(
        connection.execute(
            f"""
            SELECT art,
                   SUM(antal)          AS n,
                   SUM(vikt_kg)        AS weight_kg,
                   SUM(beraknad_vikt_kg) AS calculated_weight_kg,
                   COUNT(DISTINCT CASE WHEN antal > 0
                       THEN COALESCE(obsid, fiskedatum || '|' || stationsnr)
                       END) AS n_stations_with_catch
            FROM fangst
            WHERE {where}{species_clause}
            GROUP BY art
            ORDER BY n DESC, art
            """,
            params,
        )
    )
    combined: dict[str, dict[str, Any]] = {}
    for row in rows:
        name = canonical_species(row["art"])
        target = combined.setdefault(
            name,
            {
                "species": name,
                "canonical": name,
                "raw_names": [],
                "n": 0,
                "weight_kg": 0.0,
                "calculated_weight_kg": 0.0,
                "n_stations_with_catch": 0,
            },
        )
        target["raw_names"].append(row["art"])
        target["n"] += row["n"] or 0
        target["weight_kg"] += row["weight_kg"] or 0.0
        target["calculated_weight_kg"] += row["calculated_weight_kg"] or 0.0
        target["n_stations_with_catch"] = max(
            target["n_stations_with_catch"],
            row["n_stations_with_catch"] or 0,
        )

    total_n = sum(item["n"] for item in combined.values())
    total_weight = sum(item["weight_kg"] for item in combined.values())
    for item in combined.values():
        item["raw_names"] = sorted(set(item["raw_names"]))
        item["pct_n"] = item["n"] / total_n * 100 if total_n else None
        item["pct_weight"] = (
            item["weight_kg"] / total_weight * 100 if total_weight else None
        )
        item["cpue"] = item["n"] / effort_value if effort_value else None
        item["bpue"] = (
            item["weight_kg"] / effort_value if effort_value else None
        )

    return {
        "location": {
            "lokal_id": location["lokal_id"],
            "name": location["name"],
        },
        "query": {"fiske": fiske, "year": year, "species": canonical},
        "effort": {
            "n_stations": n_stations,
            "n_dates": n_dates,
            "effort": effort_value,
        },
        "total": {"n": total_n, "weight_kg": total_weight},
        "count": len(combined),
        "species": sorted(
            combined.values(), key=lambda row: (-row["n"], row["species"])
        ),
        "cache": _cache_rows(connection, lokal_id),
        "data_version": data_version(connection),
    }


def fangst_rows(
    connection: sqlite3.Connection,
    *,
    lokal_id: int,
    fiske: str,
    year: int | None = None,
    species: str | None = None,
    stationsnr: str | None = None,
    obsid: str | None = None,
    djupstratum: str | None = None,
    fangsttyp: str | None = None,
    fields: Iterable[str] | None = None,
    limit: int | None = DEFAULT_LIMIT,
    offset: int = 0,
) -> dict[str, Any]:
    """Raw per-station catch rows, bounded and field-selectable."""
    location = _location_row(connection, lokal_id=lokal_id)
    _fishing_type_row(connection, lokal_id, fiske)
    _require_detail(connection, lokal_id, fiske, "fangst")
    chosen = _resolve_fields(
        fields, FANGST_FIELDS, "fangst", default=DEFAULT_FANGST_FIELDS
    )

    where, params = _detail_where(lokal_id=lokal_id, fiske=fiske, year=year)
    if species:
        canonical = _canonical_species(connection, species)
        names = _species_names(connection, canonical)
        placeholders = []
        for index, value in enumerate(names):
            key = f"sp{index}"
            placeholders.append(f":{key}")
            params[key] = value
        where += f" AND art IN ({', '.join(placeholders)})"
    if stationsnr:
        where += " AND stationsnr = :stationsnr"
        params["stationsnr"] = stationsnr
    if obsid:
        where += " AND obsid = :obsid"
        params["obsid"] = obsid
    if djupstratum:
        where += " AND djupstratum = :djupstratum"
        params["djupstratum"] = djupstratum
    if fangsttyp:
        where += " AND fangsttyp = :fangsttyp"
        params["fangsttyp"] = fangsttyp

    total = connection.execute(
        f"SELECT COUNT(*) FROM fangst WHERE {where}", params
    ).fetchone()[0]
    limit = _clamp(limit)
    offset = max(0, offset)
    rows = _rows(
        connection.execute(
            f"SELECT {', '.join(chosen)} FROM fangst WHERE {where} "
            "ORDER BY fiskedatum, stationsnr, art LIMIT :limit OFFSET :offset",
            {**params, "limit": limit, "offset": offset},
        )
    )
    return {
        "location": {
            "lokal_id": location["lokal_id"],
            "name": location["name"],
        },
        "query": {"fiske": fiske, "year": year, "species": species},
        "total": total,
        "count": len(rows),
        "offset": offset,
        "truncated": offset + len(rows) < total,
        "fields": list(chosen),
        "rows": rows,
        "cache": _cache_rows(connection, lokal_id),
        "data_version": data_version(connection),
    }


def length_distribution(
    connection: sqlite3.Connection,
    *,
    lokal_id: int,
    fiske: str,
    species: str,
    year: int | None = None,
    source: str = "langd",
) -> dict[str, Any]:
    """Length distribution from aggregated classes (default) or individuals."""
    location = _location_row(connection, lokal_id=lokal_id)
    _fishing_type_row(connection, lokal_id, fiske)
    canonical = _canonical_species(connection, species)
    raw_names = _species_names(connection, canonical)
    source = source.strip().lower()
    if source not in {"langd", "individ"}:
        raise KulInvalidFilter(
            f"unknown source: {source!r}", hint="use one of: langd, individ"
        )

    if source == "langd":
        _require_detail(connection, lokal_id, fiske, "langd")
        where, params = _detail_where(
            lokal_id=lokal_id, fiske=fiske, year=year
        )
        placeholders = []
        for index, value in enumerate(raw_names):
            key = f"sp{index}"
            placeholders.append(f":{key}")
            params[key] = value
        where += f" AND art IN ({', '.join(placeholders)})"
        rows = _rows(
            connection.execute(
                f"""
                SELECT langd_cm, langd_intervall, SUM(antal) AS n
                FROM langd
                WHERE {where}
                GROUP BY langd_cm, langd_intervall
                ORDER BY langd_cm
                """,
                params,
            )
        )
        bins = [
            {
                "from_cm": (row["langd_cm"] - 0.5)
                if row["langd_cm"] is not None
                else None,
                "to_cm": (row["langd_cm"] + 0.5)
                if row["langd_cm"] is not None
                else None,
                "interval": row["langd_intervall"],
                "n": row["n"],
            }
            for row in rows
        ]
        total = sum(row["n"] for row in rows if row["n"])
        mean = (
            sum(row["langd_cm"] * row["n"] for row in rows if row["langd_cm"] and row["n"])
            / total
            if total
            else None
        )
        geometric = (
            math.exp(
                sum(
                    row["n"] * math.log(row["langd_cm"])
                    for row in rows
                    if row["langd_cm"] and row["langd_cm"] > 0 and row["n"]
                )
                / total
            )
            if total
            else None
        )
        for item in bins:
            item["pct"] = item["n"] / total * 100 if total else None
        return {
            "location": {
                "lokal_id": location["lokal_id"],
                "name": location["name"],
            },
            "query": {
                "fiske": fiske,
                "species": canonical,
                "raw_names": raw_names,
                "year": year,
                "source": "langd",
            },
            "n": total,
            "stats": {
                "mean_cm": mean,
                "geometric_mean_cm": geometric,
            },
            "bins": bins,
            "cache": _cache_rows(connection, lokal_id),
            "data_version": data_version(connection),
        }

    _require_detail(connection, lokal_id, fiske, "individ")
    where, params = _detail_where(lokal_id=lokal_id, fiske=fiske, year=year)
    placeholders = []
    for index, value in enumerate(raw_names):
        key = f"sp{index}"
        placeholders.append(f":{key}")
        params[key] = value
    where += f" AND art IN ({', '.join(placeholders)})"
    values = [
        float(row[0])
        for row in connection.execute(
            f"SELECT slutlangd_mm FROM individ WHERE {where} "
            "AND slutlangd_mm IS NOT NULL",
            params,
        )
        if row[0] is not None and float(row[0]) > 0
    ]
    if not values:
        raise KulNotFound(
            f"no individual lengths for {canonical!r} in this location/fiske",
            "check the year/species filter or hydrate with include_individ=True",
        )
    width = 10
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
    return {
        "location": {
            "lokal_id": location["lokal_id"],
            "name": location["name"],
        },
        "query": {
            "fiske": fiske,
            "species": canonical,
            "raw_names": raw_names,
            "year": year,
            "source": "individ",
        },
        "n": len(values),
        "stats": {
            "min_mm": min(values),
            "max_mm": max(values),
            "mean_mm": statistics.mean(values),
            "median_mm": statistics.median(values),
            "geometric_mean_mm": math.exp(
                sum(math.log(value) for value in values) / len(values)
            ),
        },
        "bins": bins,
        "cache": _cache_rows(connection, lokal_id),
        "data_version": data_version(connection),
    }


def individ_summary(
    connection: sqlite3.Connection,
    *,
    lokal_id: int,
    fiske: str,
    year: int | None = None,
    species: str | None = None,
) -> dict[str, Any]:
    """Age, sex, length and weight summary from sampled individual fish."""
    location = _location_row(connection, lokal_id=lokal_id)
    _fishing_type_row(connection, lokal_id, fiske)
    _require_detail(connection, lokal_id, fiske, "individ")
    canonical = _canonical_species(connection, species) if species else None
    raw_names = _species_names(connection, canonical) if canonical else None

    where, params = _detail_where(lokal_id=lokal_id, fiske=fiske, year=year)
    species_clause = ""
    if raw_names:
        placeholders = []
        for index, value in enumerate(raw_names):
            key = f"sp{index}"
            placeholders.append(f":{key}")
            params[key] = value
        species_clause = f" AND art IN ({', '.join(placeholders)})"
    rows = _rows(
        connection.execute(
            f"""
            SELECT art, slutlangd_mm, kon, alder, somatisk_vikt_g,
                   totalvikt_g
            FROM individ
            WHERE {where}{species_clause}
            """,
            params,
        )
    )
    by_species: dict[str, dict[str, Any]] = {}
    for row in rows:
        name = canonical_species(row["art"])
        target = by_species.setdefault(
            name,
            {
                "species": name,
                "n": 0,
                "lengths": [],
                "weights": [],
                "ages": {},
                "sex": {},
            },
        )
        target["n"] += 1
        if row["slutlangd_mm"] is not None:
            target["lengths"].append(float(row["slutlangd_mm"]))
        weight = row["somatisk_vikt_g"] or row["totalvikt_g"]
        if weight is not None:
            target["weights"].append(float(weight))
        age = row["alder"]
        if age is not None:
            key = str(int(age)) if float(age).is_integer() else str(age)
            target["ages"][key] = target["ages"].get(key, 0) + 1
        sex = row["kon"] or "Obestämd"
        target["sex"][sex] = target["sex"].get(sex, 0) + 1

    result_rows = []
    for name, item in sorted(by_species.items(), key=lambda kv: (-kv[1]["n"], kv[0])):
        lengths = item["lengths"]
        weights = item["weights"]
        result_rows.append(
            {
                "species": name,
                "n": item["n"],
                "n_lengths": len(lengths),
                "mean_length_mm": statistics.mean(lengths) if lengths else None,
                "median_length_mm": statistics.median(lengths) if lengths else None,
                "n_weights": len(weights),
                "mean_somatic_weight_g": statistics.mean(weights) if weights else None,
                "ages": dict(sorted(item["ages"].items(), key=lambda kv: float(kv[0]))),
                "sex": item["sex"],
            }
        )
    return {
        "location": {
            "lokal_id": location["lokal_id"],
            "name": location["name"],
        },
        "query": {"fiske": fiske, "year": year, "species": canonical},
        "n": sum(row["n"] for row in result_rows),
        "count": len(result_rows),
        "species": result_rows,
        "cache": _cache_rows(connection, lokal_id),
        "data_version": data_version(connection),
    }


def depth_summary(
    connection: sqlite3.Connection,
    *,
    lokal_id: int,
    fiske: str,
    year: int | None = None,
    species: str | None = None,
) -> dict[str, Any]:
    """Catch by depth stratum for one hydrated location/fiske."""
    location = _location_row(connection, lokal_id=lokal_id)
    _fishing_type_row(connection, lokal_id, fiske)
    _require_detail(connection, lokal_id, fiske, "fangst")
    canonical = _canonical_species(connection, species) if species else None
    raw_names = _species_names(connection, canonical) if canonical else None

    where, params = _detail_where(lokal_id=lokal_id, fiske=fiske, year=year)
    effort = _rows(
        connection.execute(
            f"""
            SELECT djupstratum,
                   COUNT(*) AS n_stations,
                   SUM(anstrangning) AS effort
            FROM (
                SELECT djupstratum,
                       COALESCE(obsid, fiskedatum || '|' || stationsnr)
                           AS station_key,
                       MAX(anstrangning) AS anstrangning
                FROM fangst
                WHERE {where}
                GROUP BY djupstratum, station_key
            )
            GROUP BY djupstratum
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
        species_clause = f" AND art IN ({', '.join(placeholders)})"
    catch = _rows(
        connection.execute(
            f"""
            SELECT djupstratum,
                   SUM(antal)   AS n,
                   SUM(vikt_kg) AS weight_kg,
                   COUNT(DISTINCT CASE WHEN antal > 0 THEN art END) AS n_species
            FROM fangst
            WHERE {where}{species_clause}
            GROUP BY djupstratum
            """,
            species_params,
        )
    )
    catch_by = {row["djupstratum"]: row for row in catch}
    zones = []
    for row in effort:
        item = catch_by.get(row["djupstratum"])
        n = item["n"] if item else None
        weight = item["weight_kg"] if item else None
        effort_value = row["effort"] or 0.0
        zones.append(
            {
                "djupstratum": row["djupstratum"],
                "n_stations": row["n_stations"],
                "n": n,
                "weight_kg": weight,
                "cpue": n / effort_value if n is not None and effort_value else None,
                "bpue": weight / effort_value
                if weight is not None and effort_value
                else None,
                "n_species": item["n_species"] if item else None,
            }
        )

    def _sort_key(item: dict[str, Any]) -> tuple:
        text = str(item["djupstratum"] or "")
        digits = ""
        for char in text:
            if char.isdigit() or char == ",":
                digits += char
            elif digits:
                break
        try:
            value = float(digits.replace(",", ".")) if digits else 9999.0
        except ValueError:
            value = 9999.0
        return (value, text)

    zones.sort(key=_sort_key)
    return {
        "location": {
            "lokal_id": location["lokal_id"],
            "name": location["name"],
        },
        "query": {"fiske": fiske, "year": year, "species": canonical},
        "count": len(zones),
        "zones": zones,
        "cache": _cache_rows(connection, lokal_id),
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
        raise KulInvalidFilter(
            f"unknown {kind} field(s): {', '.join(unknown)}",
            f"{hint}use list_fields(scope='{kind}') for available names",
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
    """Describe the KUL catalog and detail columns."""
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
            for row in connection.execute("SELECT DISTINCT scope FROM kul_field")
        }
        if scope not in known:
            raise KulInvalidFilter(
                f"unknown scope: {scope!r}",
                hint="use one of: " + ", ".join(sorted(known)),
            )
        where.append("scope = :scope")
        params["scope"] = scope

    clause = " AND ".join(where)
    total = connection.execute(
        f"SELECT COUNT(*) FROM kul_field WHERE {clause}", params
    ).fetchone()[0]
    limit = _clamp(limit)
    offset = max(0, offset)
    rows = _rows(
        connection.execute(
            f"""
            SELECT name, scope, sql_type, label_sv, label_en, unit, note
            FROM kul_field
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
            "find_locations": list(DEFAULT_LOCATION_FIELDS),
            "fangst": list(DEFAULT_FANGST_FIELDS),
            "langd": list(DEFAULT_LANGD_FIELDS),
            "individ": list(DEFAULT_INDIVID_FIELDS),
        },
        "data_version": data_version(connection),
    }


# ---------------------------------------------------------------------------
# Catalog refresh (admin)
# ---------------------------------------------------------------------------


def refresh_catalog(
    db_path: Path | None = None, *, timeout: float = 900.0
) -> dict[str, Any]:
    """Recrawl the KUL catalog and rebuild the database."""
    root = repo_root()
    environment = dict(os.environ)
    target = Path(db_path).expanduser() if db_path else default_db_path()
    environment["KUL_DB"] = str(target)
    environment["PYTHONPATH"] = os.pathsep.join(
        filter(None, [str(root), environment.get("PYTHONPATH")])
    )

    build = [
        sys.executable,
        "-m",
        "datasets.kul.build_db",
        "--rebuild",
        "--db",
        str(target),
    ]
    steps = [
        ("fetch", [sys.executable, "-m", "datasets.kul.fetch_kul", "--force"]),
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
            raise KulError(
                f"{name} failed (exit {result.returncode}): "
                f"{result.stderr.strip()[:500]}"
            )
    return {"status": "ok", "output": "\n".join(output).strip()}
