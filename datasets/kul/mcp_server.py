#!/usr/bin/env python3
"""MCP server exposing the KUL coastal catalog and detail to agents.

All logic lives in :mod:`kul_core`, which the CLI (:mod:`kul_index`) uses too,
so the two surfaces cannot drift.

Design rules:

* **Catalog first.** County -> location -> fishing type -> year is local and
  answers "where/when" questions without a download.
* **One location/fiske is the hydration unit.** The API requires both; all
  years come back in one request.
* **Length classes by default, sampled fish on request.** ``langd`` is small
  and powers length distributions; ``individ`` is larger and gives age/sex.
* **CPUE uses station observations.** Effort is counted once per ``obsid``.
* **stdout is the protocol.** Log to stderr only.

Environment:
    KUL_DB               database path (default: data/kul/kul.sqlite3)
    KUL_OFFLINE=1        refuse network fetches; serve cache or fail
    KUL_ALLOW_REFRESH=1  enable the refresh_catalog tool

Run:
    dvfisk-mcp kul
"""
from __future__ import annotations

import json
import logging
import os
import sys
from pathlib import Path
from typing import Any

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from datasets.kul import kul_core as core

try:
    from mcp.server.mcpserver import MCPServer
except ImportError as exc:  # pragma: no cover
    raise SystemExit(
        "The MCP SDK is required: pip install 'mcp>=2.3' "
        f"(import error: {exc})"
    ) from exc

LOG = logging.getLogger("kul")


def _configure_logging() -> None:
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter("kul-mcp %(levelname)s %(message)s"))
    LOG.addHandler(handler)
    LOG.setLevel(logging.INFO)
    LOG.propagate = False


def _envelope(exc: BaseException, code: str | None = None) -> dict[str, Any]:
    hint = getattr(exc, "hint", None)
    payload: dict[str, Any] = {
        "error": {
            "code": code or getattr(exc, "code", "internal_error"),
            "message": str(exc),
        }
    }
    if hint:
        payload["error"]["hint"] = hint
    return payload


def _call(function, *args, **kwargs) -> dict[str, Any]:
    try:
        return function(*args, **kwargs)
    except core.KulError as exc:
        LOG.warning("%s failed: %s", function.__name__, exc)
        return _envelope(exc)
    except Exception as exc:  # pragma: no cover
        LOG.exception("unexpected failure in %s", function.__name__)
        return _envelope(exc, code="internal_error")


def _read(function, *args, **kwargs) -> dict[str, Any]:
    try:
        with core.open_db() as connection:
            return _call(function, connection, *args, **kwargs)
    except core.KulError as exc:
        LOG.warning("cannot open database: %s", exc)
        return _envelope(exc)


server = MCPServer(
    name="kul",
    title="KUL coastal fish index",
    version="1.0.0",
    instructions=(
        "Swedish coastal fish monitoring (KUL) from SLU DVFisk. The local "
        "catalog covers county -> location -> fishing type -> year. Start with "
        "resolve_name() and find_locations()/get_location(), then use "
        "list_fishing_types() and list_years() to get the exact strings. "
        "Hydrate one location/fishing combination with hydrate_kul(): all "
        "years are fetched in one request and cached for 168 h. Aggregated "
        "length classes are included by default; include_individ=True adds "
        "sampled fish (length, age, sex, weight) and is larger. Use "
        "fangst_summary() for species composition, length_distribution() for "
        "lengths, individ_summary() for age/sex, and depth_summary() for "
        "depth strata. CPUE is per station observation (obsid), not per "
        "species row. Read kul://guide before a multi-step analysis."
    ),
)


@server.tool()
def snapshot_info() -> dict[str, Any]:
    """Catalog age, hash, row counts, and which location/fiske combinations
    have hydrated detail."""
    return _read(core.snapshot_info)


@server.tool()
def resolve_name(
    text: str, kind: str | None = None, limit: int = 20
) -> dict[str, Any]:
    """Resolve a county, location, or fishing-type name to exact values.

    KUL county strings are irregular (``Stockholms län``, multi-county strings,
    ``Utsjögrund``), location names can repeat, and fishing-type names are
    long monitoring programme names. Use this before filters and hydration.
    ``kind`` narrows to county, location, or fiske.
    """
    return _read(core.resolve_name, text, kind=kind, limit=limit)


@server.tool()
def list_counties() -> dict[str, Any]:
    """Counties with location and fishing-type counts and year ranges."""
    return _read(core.list_counties)


@server.tool()
def list_species() -> dict[str, Any]:
    """Species seen in already hydrated KUL detail. The catalog has no species
    field, so this list grows as location/fiske combinations are hydrated."""
    return _read(core.list_species)


@server.tool()
def find_locations(
    county: str | None = None,
    name: str | None = None,
    fishing_type: str | None = None,
    species: str | None = None,
    min_year: int | None = None,
    max_year: int | None = None,
    limit: int = 200,
    offset: int = 0,
) -> dict[str, Any]:
    """Find KUL locations in the local catalog.

    ``fishing_type`` is an exact API string; use resolve_name(kind="fiske") or
    list_fishing_types() first. ``species`` works only for species already seen
    in hydrated detail. Each row includes its fishing types with year ranges
    and whether catch, length, and individual detail are already local.
    """
    return _read(
        core.find_locations,
        county=county,
        name=name,
        fishing_type=fishing_type,
        species=species,
        min_year=min_year,
        max_year=max_year,
        limit=limit,
        offset=offset,
    )


@server.tool()
def get_location(
    lokal_id: int | None = None,
    name: str | None = None,
    county: str | None = None,
) -> dict[str, Any]:
    """Everything in the catalog for one location: county strings, fishing
    types with years, species seen, and hydration status."""
    return _read(
        core.get_location, lokal_id=lokal_id, name=name, county=county
    )


@server.tool()
def list_fishing_types(lokal_id: int) -> dict[str, Any]:
    """Fishing types for one location, with year ranges. The ``fiske`` string
    is what hydrate_kul() and the analysis tools require exactly."""
    return _read(core.list_fishing_types, lokal_id=lokal_id)


@server.tool()
def list_years(lokal_id: int, fiske: str) -> dict[str, Any]:
    """Years available for one location and fishing type."""
    return _read(core.list_years, lokal_id=lokal_id, fiske=fiske)


@server.tool()
def hydrate_kul(
    lokal_id: int,
    fiske: str,
    include_individ: bool = False,
    include_langd: bool = True,
    force: bool = False,
) -> dict[str, Any]:
    """Fetch all years for one KUL location and fishing type.

    Catch detail is always fetched. Aggregated length classes are included by
    default because they are small; sampled individual fish are opt-in because
    they are the largest view. Cached for 168 h unless force=True. Returns row
    counts and year ranges, not the rows themselves.
    """
    return _call(
        core.hydrate_kul,
        lokal_id,
        fiske,
        include_individ=include_individ,
        include_langd=include_langd,
        force=force,
    )


@server.tool()
def fangst_summary(
    lokal_id: int,
    fiske: str,
    year: int | None = None,
    species: str | None = None,
) -> dict[str, Any]:
    """Per-species catch summary for one hydrated location/fiske.

    Returns count, weight (kg), CPUE, BPUE, share of count and weight, and the
    number of stations with catch. Effort is counted once per station
    observation (``obsid``), not once per species row.
    """
    return _read(
        core.fangst_summary,
        lokal_id=lokal_id,
        fiske=fiske,
        year=year,
        species=species,
    )


@server.tool()
def fangst_rows(
    lokal_id: int,
    fiske: str,
    year: int | None = None,
    species: str | None = None,
    stationsnr: str | None = None,
    obsid: str | None = None,
    djupstratum: str | None = None,
    fangsttyp: str | None = None,
    fields: list[str] | None = None,
    limit: int = 200,
    offset: int = 0,
) -> dict[str, Any]:
    """Raw per-station catch rows for one hydrated location/fiske.

    Use the summary tools first; this is the escape hatch for custom queries.
    ``fields`` selects exactly the columns returned; find names with
    list_fields(scope='fangst'). Results are bounded; page with offset.
    """
    return _read(
        core.fangst_rows,
        lokal_id=lokal_id,
        fiske=fiske,
        year=year,
        species=species,
        stationsnr=stationsnr,
        obsid=obsid,
        djupstratum=djupstratum,
        fangsttyp=fangsttyp,
        fields=fields,
        limit=limit,
        offset=offset,
    )


@server.tool()
def length_distribution(
    lokal_id: int,
    fiske: str,
    species: str,
    year: int | None = None,
    source: str = "langd",
) -> dict[str, Any]:
    """Length distribution for one species.

    ``source='langd'`` (default) uses the aggregated 1 cm classes and requires
    hydrate_kul() with include_langd=True. ``source='individ'`` uses sampled
    fish lengths and requires include_individ=True.
    """
    return _read(
        core.length_distribution,
        lokal_id=lokal_id,
        fiske=fiske,
        species=species,
        year=year,
        source=source,
    )


@server.tool()
def individ_summary(
    lokal_id: int,
    fiske: str,
    year: int | None = None,
    species: str | None = None,
) -> dict[str, Any]:
    """Age, sex, length and weight summary from sampled individual fish.
    Requires hydrate_kul(include_individ=True)."""
    return _read(
        core.individ_summary,
        lokal_id=lokal_id,
        fiske=fiske,
        year=year,
        species=species,
    )


@server.tool()
def depth_summary(
    lokal_id: int,
    fiske: str,
    year: int | None = None,
    species: str | None = None,
) -> dict[str, Any]:
    """Catch, CPUE and BPUE by depth stratum for one hydrated location/fiske."""
    return _read(
        core.depth_summary,
        lokal_id=lokal_id,
        fiske=fiske,
        year=year,
        species=species,
    )


@server.tool()
def list_fields(
    match: str | None = None,
    scope: str | None = None,
    limit: int = 300,
    offset: int = 0,
) -> dict[str, Any]:
    """Describe the KUL columns: name, scope, type, Swedish/English label,
    unit, and notes. Scopes: county, location, fishing_type, fangst, langd,
    individ, derived."""
    return _read(
        core.list_fields, match=match, scope=scope, limit=limit, offset=offset
    )


@server.tool()
def refresh_catalog() -> dict[str, Any]:
    """Recrawl the KUL catalog and rebuild the database. Administrative and
    disabled unless KUL_ALLOW_REFRESH=1 is set. Hydrated detail is dropped by
    a rebuild."""
    if os.environ.get("KUL_ALLOW_REFRESH", "").lower() not in {
        "1",
        "true",
        "yes",
        "on",
    }:
        return {
            "error": {
                "code": "forbidden",
                "message": "refresh_catalog is disabled in this server",
                "hint": "start the server with KUL_ALLOW_REFRESH=1, or run "
                "python3 -m datasets.kul.fetch_kul && "
                "python3 -m datasets.kul.build_db --rebuild",
            }
        }
    return _call(core.refresh_catalog)


@server.resource("kul://snapshot", mime_type="application/json")
def snapshot_resource() -> str:
    """Current catalog metadata as JSON."""
    return json.dumps(_read(core.snapshot_info), ensure_ascii=False, indent=2)


@server.resource("kul://schema", mime_type="text/markdown")
def schema_resource() -> str:
    """Table and column reference for the local catalog."""
    path = core.repo_root() / "docs" / "kul" / "database.md"
    if path.exists():
        return path.read_text(encoding="utf-8")
    return "# KUL schema\n\nSee docs/kul/database.md in the repository.\n"


@server.resource("kul://guide", mime_type="text/markdown")
def guide_resource() -> str:
    """Workflow guide for KUL."""
    path = core.repo_root() / "docs" / "kul" / "agents.md"
    if path.exists():
        return path.read_text(encoding="utf-8")
    return "# KUL agent guide\n\nSee docs/kul/agents.md in the repository.\n"


@server.resource("kul://fields", mime_type="application/json")
def fields_resource() -> str:
    """The full field dictionary as JSON."""
    return json.dumps(
        _read(core.list_fields, limit=1000), ensure_ascii=False, indent=2
    )


def main() -> int:
    _configure_logging()
    LOG.info(
        "starting; db=%s offline=%s",
        core.default_db_path(),
        core.offline(),
    )
    try:
        server.run(transport="stdio")
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
