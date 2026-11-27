#!/usr/bin/env python3
"""MCP server exposing the NORS lake index and detail hydration to agents.

One stdio server, shared by Hermes, opencode, and anything else that speaks
MCP. All logic lives in :mod:`nors_core`, which the CLI (:mod:`nors_index`)
uses too, so the two surfaces cannot drift.

Design rules that matter for NORS:

* **Aggregate first.** The full aggregated report is only about 4 MB and
  covers every lake, so lake-level questions need no network call.
* **Hydrate one lake.** The catch detail endpoint has no year filter; the
  smallest useful slice is one lake. Individual fish lengths are opt-in
  because they are 4-6x larger.
* **Never invent per-year EQR8.** ``lake_series`` fills per-year EQR8 only
  when the source series maps 1:1 to years.
* **Benthic means benthic.** Official NPUE/WPUE use ``net_type='B'`` only.
* **Stateless.** No session state; every argument arrives with the call.
* **Connection per call.** A long-lived handle would keep reading the old
  inode after ``build_db.py`` replaces the database file.
* **Bounded output.** Every list carries ``total`` and ``truncated``.
* **stdout is the protocol.** Log to stderr only.

Environment:
    NORS_DB              database path (default: data/nors/nors.sqlite3)
    NORS_OFFLINE=1       refuse network fetches; serve cache or fail
    NORS_ALLOW_REFRESH=1 enable the refresh_snapshot tool

Run:
    dvfisk-mcp nors
    # or: python3 -m datasets.nors.mcp_server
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

from datasets.nors import nors_core as core

try:
    from mcp.server.mcpserver import MCPServer
except ImportError as exc:  # pragma: no cover - dependency hint
    raise SystemExit(
        "The MCP SDK is required: pip install 'mcp>=2.3' "
        f"(import error: {exc})"
    ) from exc

LOG = logging.getLogger("nors")


def _configure_logging() -> None:
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter("nors-mcp %(levelname)s %(message)s"))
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
    except core.NorsError as exc:
        LOG.warning("%s failed: %s", function.__name__, exc)
        return _envelope(exc)
    except Exception as exc:  # pragma: no cover - defensive
        LOG.exception("unexpected failure in %s", function.__name__)
        return _envelope(exc, code="internal_error")


def _read(function, *args, **kwargs) -> dict[str, Any]:
    try:
        with core.open_db() as connection:
            return _call(function, connection, *args, **kwargs)
    except core.NorsError as exc:
        LOG.warning("cannot open database: %s", exc)
        return _envelope(exc)


server = MCPServer(
    name="nors",
    title="NORS lake survey index",
    version="1.0.0",
    instructions=(
        "Swedish lake survey data (NORS) from SLU DVFisk. The aggregated "
        "report is indexed completely, so start with resolve_name() and "
        "find_lakes()/get_lake() for lake metadata, sampled years, species "
        "and the latest EQR8/Aindex/Eindex. Call lake_series() for a trend; "
        "it is local and needs no download. Only when the question needs "
        "per-net or per-fish detail should you call hydrate_lake(): one lake, "
        "cache reused for 168 h. Add include_individ=True only for length "
        "questions, because individual fish are 4-6x larger. EQR8 is only "
        "available for standardized surveys (method='Stand'), and per-year "
        "EQR8 only when lake_series reports eqr8_mapping='complete'. Official "
        "NPUE/WPUE are benthic-net only; use net_type='B' (the default). For "
        "cross-lake analyses use hydrate_county() once, not hydrate_lake() per "
        "lake; status_summary() counts status classes and compare_lakes() "
        "puts several lakes side by side. Read the nors://guide resource "
        "before building a multi-step analysis."
    ),
)


@server.tool()
def snapshot_info() -> dict[str, Any]:
    """Age, hash, row counts, and which lakes have hydrated detail. Call this
    first when the user asks whether the data is current."""
    return _read(core.snapshot_info)


@server.tool()
def resolve_name(
    text: str, kind: str | None = None, limit: int = 20
) -> dict[str, Any]:
    """Resolve a name the user typed to exact database values.

    Matches counties, drainage basins, lakes, species, and (when asked)
    sub-site names. Use this before any other filter: county spellings differ
    between endpoints (``Kalmar`` vs ``Kalmar Län``), lake names repeat
    (``Stensjön`` exists 23 times), and species have aliases (``Gers`` /
    ``Gärs``, ``Benlöja`` / ``Löja``).

    The response separates an answer from a question:

    - ``exact`` / ``exact_total`` / ``exact_matches``: what matched, and how
      many exist (``exact_matches`` may be capped by ``limit``).
    - ``kinds``: exact hits per kind -- county, basin, lake, species, site.
    - ``ambiguous``: more than one distinct place matched.
    - ``suggestions``: near names, only when nothing matched exactly.

    If ``ambiguous`` is true or ``exact`` is false, stop and ask the user to
    choose. Do not pick a lake, and do not hydrate it before the choice is
    made. Use ``kind='site'`` only when the user names a sub-site; the default
    omits site so that ``Hela sjön`` does not flood the answer.
    """
    return _read(core.resolve_name, text, kind=kind, limit=limit)


@server.tool()
def list_counties() -> dict[str, Any]:
    """All counties with lake counts, the detail endpoint's spelling
    (``api_lan``), and year ranges. Cheap; safe to call first."""
    return _read(core.list_counties)


@server.tool()
def list_basins(min_year: int | None = None) -> dict[str, Any]:
    """All main drainage basins with lake counts, optionally only those with
    data at or after min_year."""
    return _read(core.list_basins, min_year=min_year)


@server.tool()
def list_species() -> dict[str, Any]:
    """Canonical species names with aliases and lake counts. Use this before
    filtering on a species so ``Gärs`` also finds lakes recorded as ``Gers``."""
    return _read(core.list_species)


@server.tool()
def find_lakes(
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
    limit: int = 200,
    offset: int = 0,
) -> dict[str, Any]:
    """Find lakes and sub-sites in the local index.

    This is the entry point for "which lakes in X", "which lakes have EQR8
    class D", "which lakes were sampled after 2020". One row per
    ``lake_site``; most lakes have one row called ``Hela sjön``, while large
    lakes return several rows. ``lake_total`` counts distinct water bodies and
    ``total`` counts rows, so check both.

    Filters:
    - ``county`` accepts either ``Kalmar`` or ``Kalmar Län``.
    - ``species`` accepts aliases; ``Gärs`` matches ``Gers``.
    - ``eqr8_class`` is H/G/M/O/D.
    - ``method`` is Stand, Oklas, or Inven; only Stand has EQR8.
    - ``municipality`` requires the optional municipality mapping.
    - ``has_eqr8=False`` finds lakes without an EQR8 (2,299 of 4,328 rows).

    ``has_fangst`` / ``has_individ`` say whether detail is already local, so
    you know whether hydrate_lake() can answer without a network call.
    """
    return _read(
        core.find_lakes,
        county=county,
        basin_nr=basin_nr,
        species=species,
        name=name,
        min_year=min_year,
        max_year=max_year,
        eqr8_class=eqr8_class,
        method=method,
        municipality=municipality,
        has_eqr8=has_eqr8,
        limit=limit,
        offset=offset,
    )


@server.tool()
def get_lake(
    lake_key: str | None = None,
    name: str | None = None,
    county: str | None = None,
) -> dict[str, Any]:
    """Everything recorded for one lake: identity, area, depth, elevation,
    county, basin, all sub-sites with coordinates and years, species ever
    recorded, latest EQR8/Aindex/Eindex, NPUE/WPUE, and hydration status.

    Prefer ``lake_key``. ``name`` is a convenience for an unambiguous name;
    an ambiguous name returns an error with candidates, so resolve first.
    """
    return _read(core.get_lake, lake_key=lake_key, name=name, county=county)


@server.tool()
def lake_series(
    lake_key: str,
    lokal: str | None = None,
    min_year: int | None = None,
    max_year: int | None = None,
    net_type: str = "B",
) -> dict[str, Any]:
    """Per-year series for one lake: sampled years, EQR8 where the source
    series is unambiguous, and -- if catch detail is hydrated -- per-year
    number of nets, fish, species richness, NPUE and WPUE.

    ``eqr8_mapping`` is the field that matters. ``complete`` means every
    sampled year has an EQR8 value. ``unknown`` means the source series has
    fewer values than years and cannot be attributed; only the latest eqR8 is
    reliable, so say that instead of inventing a trend.

    ``net_type='B'`` (default) matches the official benthic-net NPUE/WPUE.
    Use ``'P'`` for pelagic or ``'all'`` for both.
    """
    return _read(
        core.lake_series,
        lake_key=lake_key,
        lokal=lokal,
        min_year=min_year,
        max_year=max_year,
        net_type=net_type,
    )


@server.tool()
def hydrate_lake(
    lake_key: str | None = None,
    name: str | None = None,
    county: str | None = None,
    include_individ: bool = False,
    force: bool = False,
) -> dict[str, Any]:
    """Fetch one lake's catch detail, and optionally individual fish lengths.

    One lake is the smallest useful slice: the catch endpoint is a few KB to a
    few MB, cached for 168 h. Without ``force=True`` a cached lake can be up
    to 7 days old. ``include_individ=True`` also fetches one row per fish,
    which is 4-6x larger; use it only for length questions. Returns row counts
    and date ranges, not the rows themselves -- query them with
    species_summary(), depth_summary(), length_distribution() or catch_rows().

    Safe to call repeatedly. Concurrent calls for one lake wait on a lock
    instead of downloading twice.
    """
    return _call(
        core.hydrate_lake,
        lake_key,
        name=name,
        county=county,
        include_individ=include_individ,
        force=force,
    )


@server.tool()
def hydrate_county(
    county: str,
    include_individ: bool = False,
    force: bool = False,
) -> dict[str, Any]:
    """Fetch one county's catch detail in one request and distribute it to
    its lakes.

    Use this for cross-lake analyses ("all lakes in Kalmar") instead of
    calling hydrate_lake() once per lake. One request is 0.4-30 MB and is
    cached for 168 h. Analysis tools then use the county cache for every lake
    that has no individual cache. Individual fish are opt-in and can be very
    large, so leave include_individ=False unless length distributions are
    needed for many lakes.
    """
    return _call(
        core.hydrate_county,
        county,
        include_individ=include_individ,
        force=force,
    )


@server.tool()
def status_summary(
    county: str | None = None,
    basin_nr: int | None = None,
    min_year: int | None = None,
    max_year: int | None = None,
    index: str = "eqr8",
    method: str | None = None,
) -> dict[str, Any]:
    """Count lakes by status class for EQR8, AindexW5 or EindexW3.

    Returns counts and percentages per H/G/M/O/D class, plus a separate
    ``missing`` block for sites without a value. A missing index is not a bad
    class: only standardized surveys (method='Stand') have the indices.

    ``n_lakes`` counts lakes with at least one site in the class, so a
    multi-site lake can appear in more than one class. ``total`` carries the
    distinct lake and site counts.
    """
    return _read(
        core.status_summary,
        county=county,
        basin_nr=basin_nr,
        min_year=min_year,
        max_year=max_year,
        index=index,
        method=method,
    )


@server.tool()
def compare_lakes(
    lake_keys: list[str],
    year: int | None = None,
    net_type: str = "B",
) -> dict[str, Any]:
    """Compare two to ten lakes side by side.

    Each row has identity, county, basin, area, depth, year range, species
    count, latest EQR8/Aindex/Eindex (only when the lake has one sub-site),
    official benthic NPUE/WPUE, dominant species, and whether detail is local
    from the lake or its county. With ``year``, per-year detail metrics are
    added when the lake's catch detail is hydrated. ``net_type='B'`` (default)
    matches the official NPUE/WPUE.
    """
    return _read(
        core.compare_lakes,
        lake_keys=lake_keys,
        year=year,
        net_type=net_type,
    )


@server.tool()
def species_summary(
    lake_key: str,
    lokal: str | None = None,
    year: int | None = None,
    net_type: str = "B",
    species: str | None = None,
) -> dict[str, Any]:
    """Per-species catch summary for one hydrated lake: count, weight, share
    of count and weight, per-net CPUE, and mean/median length if individual
    fish are hydrated.

    Requires hydrate_lake() for the lake. ``net_type='B'`` (default) matches
    the official benthic NPUE/WPUE; use ``'all'`` to include pelagic nets and
    ``'P'`` for pelagic only. The ``effort`` block says how many nets and
    dates the CPUE is based on.
    """
    return _read(
        core.species_summary,
        lake_key=lake_key,
        lokal=lokal,
        year=year,
        net_type=net_type,
        species=species,
    )


@server.tool()
def depth_summary(
    lake_key: str,
    lokal: str | None = None,
    year: int | None = None,
    net_type: str = "B",
    species: str | None = None,
) -> dict[str, Any]:
    """Catch per depth zone for one hydrated lake, mirroring the NORS
    "Fångst per djupzon" table: nets, fish, weight, NPUE, WPUE, species count,
    and the top three species in each zone.

    Requires hydrate_lake(). ``net_type='B'`` uses benthic zones (<3 m,
    3-5.9 m, ...); ``'P'`` uses pelagic zones (0-6 m, 6-12 m, ...).
    """
    return _read(
        core.depth_summary,
        lake_key=lake_key,
        lokal=lokal,
        year=year,
        net_type=net_type,
        species=species,
    )


@server.tool()
def length_distribution(
    lake_key: str,
    species: str,
    lokal: str | None = None,
    year: int | None = None,
    class_width: int = 10,
    min_length: float | None = None,
    max_length: float | None = None,
) -> dict[str, Any]:
    """Length histogram for one species from individual fish lengths:
    bins, min, max, mean, median, and geometric mean.

    Requires hydrate_lake(include_individ=True). ``species`` accepts aliases.
    ``class_width`` is in mm (default 10). The geometric mean is the metric
    NORS uses for perch and roach in its indices.
    """
    return _read(
        core.length_distribution,
        lake_key=lake_key,
        species=species,
        lokal=lokal,
        year=year,
        class_width=class_width,
        min_length=min_length,
        max_length=max_length,
    )


@server.tool()
def catch_rows(
    lake_key: str,
    level: str = "net",
    lokal: str | None = None,
    year: int | None = None,
    species: str | None = None,
    depth_zone: str | None = None,
    net_type: str | None = None,
    min_length: float | None = None,
    max_length: float | None = None,
    fields: list[str] | None = None,
    limit: int = 200,
    offset: int = 0,
) -> dict[str, Any]:
    """Raw detail rows from one hydrated lake.

    ``level='net'`` returns one row per net, species and depth segment (the
    catch endpoint). ``level='fish'`` returns one row per fish (the individual
    endpoint, requires include_individ=True). Zero-count rows are real.

    Use the summary tools first; this is the escape hatch for custom queries.
    ``fields`` selects exactly the columns returned; find names with
    list_fields(scope='fangst'|'individ'). Results are bounded; page with
    ``offset`` when ``truncated`` is true.
    """
    return _read(
        core.catch_rows,
        lake_key=lake_key,
        level=level,
        lokal=lokal,
        year=year,
        species=species,
        depth_zone=depth_zone,
        net_type=net_type,
        min_length=min_length,
        max_length=max_length,
        fields=fields,
        limit=limit,
        offset=offset,
    )


@server.tool()
def list_fields(
    match: str | None = None,
    scope: str | None = None,
    limit: int = 300,
    offset: int = 0,
) -> dict[str, Any]:
    """Describe the NORS columns: name, scope, SQLite type, Swedish/English
    label, unit, and a note that explains codes and caveats.

    Search with ``match`` (name or any label/note), e.g. "npue", "djup",
    "mört", "eqr8". Scopes are lake, lake_site, lake_year, fangst, individ,
    derived. Call this before catch_rows(fields=[...]) or when a user asks
    what a column means. ``default_fields`` lists what find_lakes and
    catch_rows return unasked.
    """
    return _read(
        core.list_fields, match=match, scope=scope, limit=limit, offset=offset
    )


@server.tool()
def refresh_snapshot() -> dict[str, Any]:
    """Refetch the aggregated snapshot and rebuild the local index.
    Administrative and therefore disabled unless NORS_ALLOW_REFRESH=1 is set
    in the server environment. Hydrated detail is dropped by a rebuild; it is
    refetched per lake on demand."""
    if os.environ.get("NORS_ALLOW_REFRESH", "").lower() not in {
        "1",
        "true",
        "yes",
        "on",
    }:
        return {
            "error": {
                "code": "forbidden",
                "message": "refresh_snapshot is disabled in this server",
                "hint": "start the server with NORS_ALLOW_REFRESH=1, or run "
                "python3 -m datasets.nors.fetch_nors && "
                "python3 -m datasets.nors.build_db --rebuild",
            }
        }
    return _call(core.refresh_snapshot)


# ---------------------------------------------------------------------------
# Resources
# ---------------------------------------------------------------------------


@server.resource("nors://snapshot", mime_type="application/json")
def snapshot_resource() -> str:
    """Current snapshot metadata as JSON."""
    return json.dumps(_read(core.snapshot_info), ensure_ascii=False, indent=2)


@server.resource("nors://schema", mime_type="text/markdown")
def schema_resource() -> str:
    """Table and column reference for the local index."""
    path = core.repo_root() / "docs" / "nors" / "database.md"
    if path.exists():
        return path.read_text(encoding="utf-8")
    return "# NORS schema\n\nSee docs/nors/database.md in the repository.\n"


@server.resource("nors://guide", mime_type="text/markdown")
def guide_resource() -> str:
    """Workflow guide: aggregate first, hydrate one lake, then analyse."""
    path = core.repo_root() / "docs" / "nors" / "agents.md"
    if path.exists():
        return path.read_text(encoding="utf-8")
    return "# NORS agent guide\n\nSee docs/nors/agents.md in the repository.\n"


@server.resource("nors://fields", mime_type="application/json")
def fields_resource() -> str:
    """The full field dictionary as JSON."""
    return json.dumps(_read(core.list_fields, limit=1000), ensure_ascii=False, indent=2)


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
