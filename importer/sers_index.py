#!/usr/bin/env python3
"""Query the local SERS index from a shell.

A thin CLI over :mod:`sers_core`, which is also what the MCP server
(``mcp_server.py``) exposes to agents. Same queries, same JSON, so a shell
answer and an agent answer cannot disagree.

Every command accepts ``--json``, which prints the exact response the MCP
tools return instead of tab-separated text. That is the escape hatch for an
agent that can run commands but has no MCP connection.

Usage:
    python importer/sers_index.py info
    python importer/sers_index.py counties
    python importer/sers_index.py basins --min-year 2020
    python importer/sers_index.py streams --lan Blekinge
    python importer/sers_index.py resolve Rickleån
    python importer/sers_index.py sites --basin 79080 --min-year 2020
    python importer/sers_index.py site --lokal-id 712567-174556
    python importer/sers_index.py plan --min-year 2020
    python importer/sers_index.py hydrate 79080
    python importer/sers_index.py vix --basin 79080 --from-year 2000 --json
    python importer/sers_index.py vix --basin 79080 --fields abbor,viXh
    python importer/sers_index.py fields --match täthet

Environment:
    SERS_DB        database path (default: <repo>/data_raw/sers.sqlite3)
    SERS_OFFLINE=1 refuse network fetches in ``hydrate``
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import sers_core as core


def _emit(payload: dict[str, Any], *, as_json: bool, key: str | None) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return
    if "error" in payload:
        error = payload["error"]
        print(f"error: {error['message']}", file=sys.stderr)
        if error.get("hint"):
            print(f"hint:  {error['hint']}", file=sys.stderr)
        return
    rows = payload.get(key) if key else None
    if isinstance(rows, list):
        print_rows(rows)
        if payload.get("truncated"):
            # Keep the note after the rows even when stdout is a pipe.
            sys.stdout.flush()
            total = payload.get("total", payload.get("exact_total"))
            shown = payload.get("count", len(rows))
            print(
                f"\n{shown} of {total} rows "
                f"(use --limit/--offset, or --json)",
                file=sys.stderr,
            )
        return
    for field, value in payload.items():
        if isinstance(value, (dict, list)):
            print(f"{field}\t{json.dumps(value, ensure_ascii=False)}")
        else:
            print(f"{field}\t{value}")


def print_rows(rows: list[dict[str, Any]]) -> None:
    if not rows:
        print("(no rows)")
        return
    columns = list(rows[0].keys())
    print("\t".join(columns))
    for row in rows:
        print("\t".join(str(row.get(column)) for column in columns))


def main(argv: list[str] | None = None) -> int:
    # Shared by the top level and every subcommand so `--json` works on either
    # side of the command word. SUPPRESS means the subcommand does not reset a
    # value already parsed at the top level.
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--db", type=Path, default=argparse.SUPPRESS, help="Database path"
    )
    common.add_argument(
        "--json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Print the same JSON envelope the MCP tools return",
    )

    parser = argparse.ArgumentParser(description=__doc__, parents=[common])
    sub = parser.add_subparsers(dest="command", required=True)

    def cmd(name: str, help_text: str) -> argparse.ArgumentParser:
        return sub.add_parser(name, help=help_text, parents=[common])

    cmd("info", "Snapshot age, hash, and row counts")
    cmd("summary", "Alias for info")
    cmd("counties", "Counties with data")

    basins = cmd("basins", "Drainage basins with data")
    basins.add_argument("--min-year", type=int, default=None)

    streams = cmd("streams", "Watercourses")
    streams.add_argument("--lan", default=None)
    streams.add_argument("--basin", type=int, default=None, dest="haro_nr")
    streams.add_argument("--min-year", type=int, default=None)
    streams.add_argument("--limit", type=int, default=core.DEFAULT_LIMIT)
    streams.add_argument("--offset", type=int, default=0)

    resolve = cmd("resolve", "Resolve a name to exact values")
    resolve.add_argument("text")
    resolve.add_argument(
        "--kind",
        choices=core.RESOLVE_KINDS,
        default=None,
        help="Only resolve one kind of thing",
    )
    resolve.add_argument("--limit", type=int, default=20)

    sites = cmd("sites", "Sites matching a filter")
    sites.add_argument("--lan", default=None)
    sites.add_argument("--basin", type=int, default=None, dest="haro_nr")
    sites.add_argument("--vattendrag", default=None)
    sites.add_argument("--species", default=None)
    sites.add_argument("--min-year", type=int, default=None)
    sites.add_argument("--limit", type=int, default=core.DEFAULT_LIMIT)
    sites.add_argument("--offset", type=int, default=0)

    site = cmd("site", "One site in full")
    site.add_argument("--lokal-id", default=None)
    site.add_argument("--provplats-id", type=int, default=None)

    plan = cmd("plan", "Basins ranked by detail size")
    plan.add_argument("--min-year", type=int, default=None)
    plan.add_argument("--limit", type=int, default=None)

    hydrate = cmd("hydrate", "Fetch one basin's VIX detail")
    hydrate.add_argument("haro_nr", type=int)
    hydrate.add_argument(
        "--force",
        action="store_true",
        help="Refetch even if the cached copy is younger than 168 h",
    )

    vix = cmd("vix", "Per-occasion VIX detail (local)")
    vix.add_argument("--basin", type=int, default=None, dest="haro_nr")
    vix.add_argument("--vattendrag", default=None)
    vix.add_argument("--lokal-id", default=None)
    vix.add_argument("--provplats-id", type=int, default=None)
    vix.add_argument("--from-year", type=int, default=None, dest="min_year")
    vix.add_argument("--to-year", type=int, default=None, dest="max_year")
    vix.add_argument(
        "--fields",
        default=None,
        help="Comma-separated extra columns, e.g. abbor,viXh",
    )
    vix.add_argument("--limit", type=int, default=core.DEFAULT_LIMIT)
    vix.add_argument("--offset", type=int, default=0)

    fields = cmd("fields", "Describe the VIX detail columns")
    fields.add_argument(
        "--match", default=None, help="Search names, labels and notes"
    )
    fields.add_argument("--limit", type=int, default=300)
    fields.add_argument("--offset", type=int, default=0)

    args = parser.parse_args(argv)
    args.json = getattr(args, "json", False)
    args.db = getattr(args, "db", None)
    as_json = args.json

    def read(function, *call_args, key: str | None, **kwargs) -> int:
        try:
            with core.open_db(args.db) as connection:
                payload = function(connection, *call_args, **kwargs)
        except core.SersError as exc:
            _emit(
                {
                    "error": {
                        "code": exc.code,
                        "message": str(exc),
                        **({"hint": exc.hint} if exc.hint else {}),
                    }
                },
                as_json=as_json,
                key=None,
            )
            return 1
        _emit(payload, as_json=as_json, key=key)
        return 0

    if args.command in {"info", "summary"}:
        return read(core.snapshot_info, key=None)
    if args.command == "counties":
        return read(core.list_counties, key="counties")
    if args.command == "basins":
        return read(core.list_basins, min_year=args.min_year, key="basins")
    if args.command == "streams":
        return read(
            core.list_streams,
            lan=args.lan,
            haro_nr=args.haro_nr,
            min_year=args.min_year,
            limit=args.limit,
            offset=args.offset,
            key="streams",
        )
    if args.command == "resolve":
        try:
            with core.open_db(args.db) as connection:
                payload = core.resolve_name(
                    connection, args.text, kind=args.kind, limit=args.limit
                )
        except core.SersError as exc:
            _emit(
                {
                    "error": {
                        "code": exc.code,
                        "message": str(exc),
                        **({"hint": exc.hint} if exc.hint else {}),
                    }
                },
                as_json=as_json,
                key=None,
            )
            return 1
        if as_json:
            _emit(payload, as_json=True, key=None)
            return 0
        kinds = " ".join(
            f"{name}={count}" for name, count in payload["kinds"].items() if count
        )
        note = (
            f"exact={payload['exact']}  "
            f"ambiguous={payload['ambiguous']}  "
            f"kind={payload['kind'] or 'any'}  "
            f"{kinds or 'no exact hits'}"
        )
        if payload["truncated"]:
            note += (
                f"  (showing {len(payload['exact_matches'])}"
                f" of {payload['exact_total']})"
            )
        print(note, file=sys.stderr)
        print_rows(payload["exact_matches"])
        if payload["suggestions"]:
            print("\nsuggestions:")
            print_rows(payload["suggestions"])
        return 0
    if args.command == "sites":
        return read(
            core.find_sites,
            lan=args.lan,
            haro_nr=args.haro_nr,
            vattendrag=args.vattendrag,
            species=args.species,
            min_year=args.min_year,
            limit=args.limit,
            offset=args.offset,
            key="sites",
        )
    if args.command == "site":
        return read(
            core.get_site,
            lokal_id=args.lokal_id,
            provplats_id=args.provplats_id,
            key=None,
        )
    if args.command == "plan":
        return read(
            core.fetch_plan,
            min_year=args.min_year,
            limit=args.limit,
            key="basins",
        )
    if args.command == "vix":
        return read(
            core.vix_series,
            provplats_id=args.provplats_id,
            lokal_id=args.lokal_id,
            vattendrag=args.vattendrag,
            haro_nr=args.haro_nr,
            min_year=args.min_year,
            max_year=args.max_year,
            fields=args.fields.split(",") if args.fields else None,
            limit=args.limit,
            offset=args.offset,
            key="rows",
        )
    if args.command == "fields":
        return read(
            core.list_vix_fields,
            match=args.match,
            limit=args.limit,
            offset=args.offset,
            key="fields",
        )
    if args.command == "hydrate":
        try:
            payload = core.hydrate_basin(
                args.haro_nr, force=args.force, db_path=args.db
            )
        except core.SersError as exc:
            _emit(
                {
                    "error": {
                        "code": exc.code,
                        "message": str(exc),
                        **({"hint": exc.hint} if exc.hint else {}),
                    }
                },
                as_json=as_json,
                key=None,
            )
            return 1
        _emit(payload, as_json=as_json, key=None)
        return 0

    parser.error(f"unknown command {args.command!r}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
