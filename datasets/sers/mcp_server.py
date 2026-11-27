#!/usr/bin/env python3
"""MCP server exposing the SERS index and VIX hydration to AI agents.

One stdio server, shared by Hermes, opencode, and anything else that speaks
MCP. All logic lives in :mod:`sers_core`, which the CLI (:mod:`sers_index`)
uses too, so the two surfaces cannot drift.

Design rules that matter when several agents run at once:

* **Stateless.** No session state; every argument arrives with the call.
* **Connection per call.** A long-lived handle would keep reading the old
  inode after ``build_db.py`` replaces the database file.
* **Bounded output.** Every list carries ``total`` and ``truncated``.
* **Stable errors.** Failures return ``{"error": {code, message, hint}}``
  instead of raising, so an agent can recover without guessing.
* **stdout is the protocol.** Log to stderr only.

Environment:
    SERS_DB             database path (default: data/sers/sers.sqlite3)
    SERS_OFFLINE=1      refuse network fetches; serve cache or fail
    SERS_ALLOW_REFRESH=1  enable the refresh_snapshot tool

Run:
    dvfisk-mcp sers
    # or: python3 -m datasets.sers.mcp_server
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

from datasets.sers import sers_core as core

try:
    from mcp.server.mcpserver import MCPServer
except ImportError as exc:  # pragma: no cover - dependency hint
    raise SystemExit(
        "The MCP SDK is required: pip install 'mcp>=2.3' "
        f"(import error: {exc})"
    ) from exc

LOG = logging.getLogger("sers")


def _configure_logging() -> None:
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter("sers-mcp %(levelname)s %(message)s"))
    LOG.addHandler(handler)
    LOG.setLevel(logging.INFO)
    LOG.propagate = False


# ---------------------------------------------------------------------------
# Call plumbing
# ---------------------------------------------------------------------------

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
    """Run a core function, converting known failures into an error envelope."""
    try:
        return function(*args, **kwargs)
    except core.SersError as exc:
        LOG.warning("%s failed: %s", function.__name__, exc)
        return _envelope(exc)
    except Exception as exc:  # pragma: no cover - defensive
        LOG.exception("unexpected failure in %s", function.__name__)
        return _envelope(exc, code="internal_error")


def _read(function, *args, **kwargs) -> dict[str, Any]:
    """Run a read-only core function against a fresh connection."""
    try:
        with core.open_db() as connection:
            return _call(function, connection, *args, **kwargs)
    except core.SersError as exc:
        LOG.warning("cannot open database: %s", exc)
        return _envelope(exc)


# ---------------------------------------------------------------------------
# Server
# ---------------------------------------------------------------------------

server = MCPServer(
    name="sers",
    title="SERS elfish index",
    version="1.0.0",
    instructions=(
        "Swedish electrofishing (SERS) data from SLU DVFisk. Start with "
        "resolve_name() when the user names a county, watercourse, or basin, "
        "then find_sites() to get lokal_id/provplats_id values. VIX time "
        "series need hydrate_basin(haro_nr) once per basin; afterwards "
        "vix_series() answers from the local index without touching the "
        "network. The detail table has 244 fields: call list_vix_fields() to "
        "find a column name before widening vix_series(fields=[...]). Every "
        "response carries a data_version block so you can tell whether two "
        "answers came from the same snapshot. Read the sers://guide resource "
        "before building a multi-step analysis."
    ),
)


@server.tool()
def snapshot_info() -> dict[str, Any]:
    """Age, hash, and row counts of the local index, plus which basins have
    hydrated VIX detail. Call this first when the user asks whether the data is
    current."""
    return _read(core.snapshot_info)


@server.tool()
def resolve_name(
    text: str, kind: str | None = None, limit: int = 20
) -> dict[str, Any]:
    """Resolve a name the user typed to exact database values.

    Matches counties, drainage basins, watercourses, and sites. Use this
    before any other filter tool: county spellings and watercourse names must
    match the database exactly, and this returns the haro_nr codes that
    hydrate_basin() and find_sites() need.

    The response is built to separate an answer from a question:

    - ``exact`` / ``exact_total`` / ``exact_matches``: what matched, and how
      many there are in total (``exact_matches`` may be capped by ``limit``;
      ``truncated`` says so).
    - ``kinds``: exact hits per kind -- county, basin, stream, site.
    - ``ambiguous``: more than one distinct place matched.
    - ``suggestions``: near names, only when nothing matched exactly (a typo
      such as "Rickleåm" or a partial name such as "Fräkenbäck").

    If ``ambiguous`` is true or ``exact`` is false, stop and ask the user to
    choose among the candidates. Do not pick one, and do not call
    hydrate_basin() before the choice is made. If several plausible
    candidates are identical in every value the answer depends on, you may
    proceed, but say in the reply which assumption you made.

    ``kind`` narrows the search to one of: county, basin, stream, site. If a
    narrowed search returns nothing, resolve again without ``kind`` to see
    whether the name matched a different kind.
    """
    return _read(core.resolve_name, text, kind=kind, limit=limit)


@server.tool()
def list_counties() -> dict[str, Any]:
    """All counties with site counts and year ranges. Cheap; safe to call
    first when the user's county name is uncertain."""
    return _read(core.list_counties)


@server.tool()
def list_basins(min_year: int | None = None) -> dict[str, Any]:
    """All main drainage basins (haro_nr) with site counts, optionally only
    those with data at or after min_year. The haro_nr values are what
    hydrate_basin() takes."""
    return _read(core.list_basins, min_year=min_year)


@server.tool()
def list_streams(
    lan: str | None = None,
    haro_nr: int | None = None,
    min_year: int | None = None,
    limit: int = 200,
    offset: int = 0,
) -> dict[str, Any]:
    """Watercourses, optionally filtered by county and/or basin. Each row has
    the exact spelling to pass to find_sites(vattendrag=...)."""
    return _read(
        core.list_streams,
        lan=lan,
        haro_nr=haro_nr,
        min_year=min_year,
        limit=limit,
        offset=offset,
    )


@server.tool()
def find_sites(
    lan: str | None = None,
    haro_nr: int | None = None,
    vattendrag: str | None = None,
    species: str | None = None,
    min_year: int | None = None,
    limit: int = 200,
    offset: int = 0,
) -> dict[str, Any]:
    """Find sampling sites and return lokal_id plus provplats_id.

    This is the entry point for "which lokal_id applies to this county,
    watercourse, basin?". `has_detail` says whether hydrated VIX detail exists
    for the site, so you know whether vix_series() can answer without a
    hydrate_basin() call. Results are bounded; check `total` and `truncated`
    and page with `offset` rather than raising `limit` blindly.
    """
    return _read(
        core.find_sites,
        lan=lan,
        haro_nr=haro_nr,
        vattendrag=vattendrag,
        species=species,
        min_year=min_year,
        limit=limit,
        offset=offset,
    )


@server.tool()
def get_site(
    lokal_id: str | None = None,
    provplats_id: int | None = None,
) -> dict[str, Any]:
    """Everything recorded for one site: identity, coordinates, fishing years,
    species list, latest VIX value and class, and any hydrated per-occasion
    VIX detail. Pass exactly one of lokal_id or provplats_id."""
    return _read(core.get_site, lokal_id=lokal_id, provplats_id=provplats_id)


@server.tool()
def hydrate_basin(haro_nr: int, force: bool = False) -> dict[str, Any]:
    """Fetch every VIX sampling occasion for one drainage basin into the local
    index. Takes 0.2 s for a small basin and up to ~30 s for the largest, then
    is cached for 168 h. Without force=True a cached basin can therefore be up
    to 7 days old; force=True refetches now. Returns row counts and year range,
    never the rows themselves -- query them with vix_series(). Safe to call
    repeatedly; a fresh cache is returned without a network call unless
    force=True. Concurrent calls for the same basin wait on a lock instead of
    downloading twice."""
    return _call(core.hydrate_basin, haro_nr, force=force)


@server.tool()
def list_vix_fields(
    match: str | None = None,
    limit: int = 300,
    offset: int = 0,
) -> dict[str, Any]:
    """Describe the columns of the VIX detail table: name, SQLite type,
    Swedish and English label, unit, and a note that explains codes and
    scales. Search with `match` (matches the name or any label), e.g.
    "temperature", "abbor", "täthet", "klass". Call this before
    vix_series(fields=[...]) so you query real column names instead of
    guessing them; `default_fields` lists what vix_series returns unasked."""
    return _read(
        core.list_vix_fields,
        match=match,
        limit=limit,
        offset=offset,
    )


@server.tool()
def vix_series(
    provplats_id: int | None = None,
    lokal_id: str | None = None,
    vattendrag: str | None = None,
    haro_nr: int | None = None,
    min_year: int | None = None,
    max_year: int | None = None,
    fields: list[str] | None = None,
    limit: int = 200,
    offset: int = 0,
) -> dict[str, Any]:
    """Per-occasion VIX detail from the local index: one row per sampling
    event with VIX value, status class, fish counts, and physical variables.
    Filter by site (preferred), watercourse, or basin, optionally by year
    range. Requires hydrate_basin() for the basin first; the response's
    `cache` block shows what has been hydrated.

    The default output is 27 fields. `fields` replaces that selection with
    exactly the columns named, for example fields=["år", "lokal", "abbor",
    "viXh"]; find names with list_vix_fields(). The response repeats the
    resolved selection in `fields`."""
    return _read(
        core.vix_series,
        provplats_id=provplats_id,
        lokal_id=lokal_id,
        vattendrag=vattendrag,
        haro_nr=haro_nr,
        min_year=min_year,
        max_year=max_year,
        fields=fields,
        limit=limit,
        offset=offset,
    )


@server.tool()
def refresh_snapshot() -> dict[str, Any]:
    """Refetch the aggregated snapshot from DVFisk and rebuild the local index.
    Administrative and therefore disabled unless SERS_ALLOW_REFRESH=1 is set in
    the server environment. Hydrated VIX detail is dropped by a rebuild; it is
    refetched per basin on demand."""
    if os.environ.get("SERS_ALLOW_REFRESH", "").lower() not in {
        "1",
        "true",
        "yes",
        "on",
    }:
        return {
            "error": {
                "code": "forbidden",
                "message": "refresh_snapshot is disabled in this server",
                "hint": "start the server with SERS_ALLOW_REFRESH=1, or run "
                "python3 -m datasets.sers.fetch_sers && "
                "python3 -m datasets.sers.build_db --rebuild",
            }
        }
    return _call(core.refresh_snapshot)


# ---------------------------------------------------------------------------
# Resources: read on demand instead of bloating every tool description
# ---------------------------------------------------------------------------

@server.resource("sers://snapshot", mime_type="application/json")
def snapshot_resource() -> str:
    """Current snapshot metadata as JSON."""
    return json.dumps(_read(core.snapshot_info), ensure_ascii=False, indent=2)


@server.resource("sers://schema", mime_type="text/markdown")
def schema_resource() -> str:
    """Table and column reference for the local index."""
    path = core.repo_root() / "docs" / "sers" / "database.md"
    if path.exists():
        return path.read_text(encoding="utf-8")
    return "# SERS schema\n\nSee docs/sers/database.md in the repository.\n"


@server.resource("sers://guide", mime_type="text/markdown")
def guide_resource() -> str:
    """Workflow guide: how to combine the local index with VIX hydration."""
    path = core.repo_root() / "docs" / "sers" / "agents.md"
    if path.exists():
        return path.read_text(encoding="utf-8")
    return "# SERS agent guide\n\nSee docs/sers/agents.md in the repository.\n"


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
