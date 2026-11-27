#!/usr/bin/env python3
"""Query the local NORS index from a shell.

A thin CLI over :mod:`nors_core`, which is also what the MCP server
(``mcp_server.py``) exposes to agents. Same queries, same JSON, so a shell
answer and an agent answer cannot disagree.

Every command accepts ``--json``, which prints the exact response the MCP
tools return instead of tab-separated text.

Usage:
    dvfisk nors info
    dvfisk nors counties
    dvfisk nors basins --min-year 2020
    dvfisk nors species
    dvfisk nors resolve Allgunnen
    dvfisk nors find --county Kalmar --min-year 2020
    dvfisk nors find --species Gärs --eqr8-class D
    dvfisk nors lake --key 631706-151419
    dvfisk nors series --key 631706-151419
    dvfisk nors hydrate 631706-151419
    dvfisk nors hydrate 631706-151419 --individ
    dvfisk nors hydrate-county Kalmar
    dvfisk nors species-summary --key 631706-151419 --year 2022
    dvfisk nors depth --key 631706-151419 --year 2022
    dvfisk nors length --key 631706-151419 --species Abborre --year 2022
    dvfisk nors catch --key 631706-151419 --level fish --limit 50
    dvfisk nors status --county Kalmar --index eqr8
    dvfisk nors compare 631706-151419 625881-143651 --year 2022
    dvfisk nors fields --match npue

    (equivalently: python3 -m datasets.nors.nors_index ...)

Environment:
    NORS_DB        database path (default: data/nors/nors.sqlite3)
    NORS_OFFLINE=1 refuse network fetches in ``hydrate``
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from datasets.nors import nors_core as core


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


def _error(exc: core.NorsError) -> dict[str, Any]:
    return {
        "error": {
            "code": exc.code,
            "message": str(exc),
            **({"hint": exc.hint} if exc.hint else {}),
        }
    }


def main(argv: list[str] | None = None) -> int:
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
    cmd("species", "Canonical species and aliases")

    status = cmd("status", "Count lakes by EQR8/Aindex/Eindex class")
    status.add_argument("--county", default=None)
    status.add_argument("--basin", type=int, default=None, dest="basin_nr")
    status.add_argument("--min-year", type=int, default=None)
    status.add_argument("--max-year", type=int, default=None)
    status.add_argument(
        "--index", choices=("eqr8", "aindex", "eindex"), default="eqr8"
    )
    status.add_argument("--method", default=None)

    compare = cmd("compare", "Compare several lakes side by side")
    compare.add_argument("lake_keys", nargs="+")
    compare.add_argument("--year", type=int, default=None)
    compare.add_argument("--net-type", default="B", dest="net_type")

    basins = cmd("basins", "Drainage basins with data")
    basins.add_argument("--min-year", type=int, default=None)

    resolve = cmd("resolve", "Resolve a name to exact values")
    resolve.add_argument("text")
    resolve.add_argument(
        "--kind", choices=core.RESOLVE_KINDS, default=None,
        help="Only resolve one kind of thing",
    )
    resolve.add_argument("--limit", type=int, default=20)

    find = cmd("find", "Lakes and sub-sites matching a filter")
    find.add_argument("--county", default=None)
    find.add_argument("--basin", type=int, default=None, dest="basin_nr")
    find.add_argument("--species", default=None)
    find.add_argument("--name", default=None)
    find.add_argument("--min-year", type=int, default=None)
    find.add_argument("--max-year", type=int, default=None)
    find.add_argument("--eqr8-class", default=None, dest="eqr8_class")
    find.add_argument("--method", default=None)
    find.add_argument("--municipality", default=None)
    eqr8_filter = find.add_mutually_exclusive_group()
    eqr8_filter.add_argument(
        "--has-eqr8", dest="has_eqr8", action="store_true", default=None,
        help="Only sites with a latest EQR8",
    )
    eqr8_filter.add_argument(
        "--no-eqr8", dest="has_eqr8", action="store_false",
        help="Only sites without a latest EQR8",
    )
    find.add_argument("--limit", type=int, default=core.DEFAULT_LIMIT)
    find.add_argument("--offset", type=int, default=0)

    lake = cmd("lake", "One lake in full, including sub-sites")
    lake.add_argument("--key", default=None, dest="lake_key")
    lake.add_argument("--name", default=None)
    lake.add_argument("--county", default=None)

    series = cmd("series", "Per-year EQR8 and detail metrics for one lake")
    series.add_argument("--key", default=None, dest="lake_key")
    series.add_argument("--name", default=None)
    series.add_argument("--lokal", default=None)
    series.add_argument("--from-year", type=int, default=None, dest="min_year")
    series.add_argument("--to-year", type=int, default=None, dest="max_year")
    series.add_argument("--net-type", default="B", dest="net_type")

    hydrate = cmd("hydrate", "Fetch one lake's catch detail")
    hydrate.add_argument("lake_key", nargs="?", default=None)
    hydrate.add_argument("--name", default=None)
    hydrate.add_argument("--county", default=None)
    hydrate.add_argument(
        "--individ", action="store_true", help="Also fetch individual lengths"
    )
    hydrate.add_argument(
        "--force", action="store_true", help="Refetch even if cache is fresh"
    )

    hydrate_county = cmd(
        "hydrate-county", "Fetch one county's catch detail in one request"
    )
    hydrate_county.add_argument("county")
    hydrate_county.add_argument(
        "--individ", action="store_true", help="Also fetch individual lengths"
    )
    hydrate_county.add_argument(
        "--force", action="store_true", help="Refetch even if cache is fresh"
    )

    species_summary = cmd(
        "species-summary", "Per-species catch summary for one hydrated lake"
    )
    species_summary.add_argument("--key", default=None, dest="lake_key")
    species_summary.add_argument("--name", default=None)
    species_summary.add_argument("--lokal", default=None)
    species_summary.add_argument("--year", type=int, default=None)
    species_summary.add_argument("--net-type", default="B", dest="net_type")
    species_summary.add_argument("--species", default=None)

    depth = cmd("depth", "Catch per depth zone for one hydrated lake")
    depth.add_argument("--key", default=None, dest="lake_key")
    depth.add_argument("--name", default=None)
    depth.add_argument("--lokal", default=None)
    depth.add_argument("--year", type=int, default=None)
    depth.add_argument("--net-type", default="B", dest="net_type")
    depth.add_argument("--species", default=None)

    length = cmd("length", "Length distribution from individual fish")
    length.add_argument("--key", default=None, dest="lake_key")
    length.add_argument("--name", default=None)
    length.add_argument("--species", required=True)
    length.add_argument("--lokal", default=None)
    length.add_argument("--year", type=int, default=None)
    length.add_argument("--class-width", type=int, default=10, dest="class_width")
    length.add_argument("--min-length", type=float, default=None, dest="min_length")
    length.add_argument("--max-length", type=float, default=None, dest="max_length")

    catch = cmd("catch", "Raw net or fish detail rows")
    catch.add_argument("--key", default=None, dest="lake_key")
    catch.add_argument("--name", default=None)
    catch.add_argument("--level", choices=core.CATCH_LEVELS, default="net")
    catch.add_argument("--lokal", default=None)
    catch.add_argument("--year", type=int, default=None)
    catch.add_argument("--species", default=None)
    catch.add_argument("--depth-zone", default=None, dest="depth_zone")
    catch.add_argument("--net-type", default=None, dest="net_type")
    catch.add_argument("--min-length", type=float, default=None, dest="min_length")
    catch.add_argument("--max-length", type=float, default=None, dest="max_length")
    catch.add_argument("--fields", default=None)
    catch.add_argument("--limit", type=int, default=core.DEFAULT_LIMIT)
    catch.add_argument("--offset", type=int, default=0)

    fields = cmd("fields", "Describe the NORS columns")
    fields.add_argument("--match", default=None)
    fields.add_argument("--scope", default=None)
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
        except core.NorsError as exc:
            _emit(_error(exc), as_json=as_json, key=None)
            return 1
        _emit(payload, as_json=as_json, key=key)
        return 0

    if args.command in {"info", "summary"}:
        return read(core.snapshot_info, key=None)
    if args.command == "counties":
        return read(core.list_counties, key="counties")
    if args.command == "basins":
        return read(core.list_basins, min_year=args.min_year, key="basins")
    if args.command == "species":
        return read(core.list_species, key="species")
    if args.command == "status":
        return read(
            core.status_summary,
            county=args.county,
            basin_nr=args.basin_nr,
            min_year=args.min_year,
            max_year=args.max_year,
            index=args.index,
            method=args.method,
            key="classes",
        )
    if args.command == "compare":
        try:
            with core.open_db(args.db) as connection:
                payload = core.compare_lakes(
                    connection,
                    lake_keys=args.lake_keys,
                    year=args.year,
                    net_type=args.net_type,
                )
        except core.NorsError as exc:
            _emit(_error(exc), as_json=as_json, key=None)
            return 1
        _emit(payload, as_json=as_json, key="lakes")
        return 0
    if args.command == "resolve":
        try:
            with core.open_db(args.db) as connection:
                payload = core.resolve_name(
                    connection, args.text, kind=args.kind, limit=args.limit
                )
        except core.NorsError as exc:
            _emit(_error(exc), as_json=as_json, key=None)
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
    if args.command == "find":
        return read(
            core.find_lakes,
            county=args.county,
            basin_nr=args.basin_nr,
            species=args.species,
            name=args.name,
            min_year=args.min_year,
            max_year=args.max_year,
            eqr8_class=args.eqr8_class,
            method=args.method,
            municipality=args.municipality,
            has_eqr8=args.has_eqr8,
            limit=args.limit,
            offset=args.offset,
            key="lakes",
        )
    if args.command == "lake":
        lake_key = args.lake_key
        if not lake_key and not args.name:
            parser.error("lake requires --key or --name")
        return read(
            core.get_lake,
            lake_key=lake_key,
            name=args.name,
            county=args.county,
            key=None,
        )
    if args.command == "series":
        if not args.lake_key and not args.name:
            parser.error("series requires --key or --name")
        if not args.lake_key:
            try:
                with core.open_db(args.db) as connection:
                    lake = core.get_lake(
                        connection, name=args.name, county=None
                    )["lake"]
                    args.lake_key = lake["lake_key"]
            except core.NorsError as exc:
                _emit(_error(exc), as_json=as_json, key=None)
                return 1
        return read(
            core.lake_series,
            lake_key=args.lake_key,
            lokal=args.lokal,
            min_year=args.min_year,
            max_year=args.max_year,
            net_type=args.net_type,
            key="rows",
        )
    if args.command == "hydrate":
        if not args.lake_key and not args.name:
            parser.error("hydrate requires a lake key or --name")
        try:
            payload = core.hydrate_lake(
                args.lake_key,
                name=args.name,
                county=args.county,
                include_individ=args.individ,
                force=args.force,
                db_path=args.db,
            )
        except core.NorsError as exc:
            _emit(_error(exc), as_json=as_json, key=None)
            return 1
        _emit(payload, as_json=as_json, key=None)
        return 0
    if args.command == "hydrate-county":
        try:
            payload = core.hydrate_county(
                args.county,
                include_individ=args.individ,
                force=args.force,
                db_path=args.db,
            )
        except core.NorsError as exc:
            _emit(_error(exc), as_json=as_json, key=None)
            return 1
        _emit(payload, as_json=as_json, key=None)
        return 0
    if args.command == "species-summary":
        if not args.lake_key and not args.name:
            parser.error("species-summary requires --key or --name")
        if not args.lake_key:
            try:
                with core.open_db(args.db) as connection:
                    args.lake_key = core.get_lake(
                        connection, name=args.name
                    )["lake"]["lake_key"]
            except core.NorsError as exc:
                _emit(_error(exc), as_json=as_json, key=None)
                return 1
        return read(
            core.species_summary,
            lake_key=args.lake_key,
            lokal=args.lokal,
            year=args.year,
            net_type=args.net_type,
            species=args.species,
            key="species",
        )
    if args.command == "depth":
        if not args.lake_key and not args.name:
            parser.error("depth requires --key or --name")
        if not args.lake_key:
            try:
                with core.open_db(args.db) as connection:
                    args.lake_key = core.get_lake(
                        connection, name=args.name
                    )["lake"]["lake_key"]
            except core.NorsError as exc:
                _emit(_error(exc), as_json=as_json, key=None)
                return 1
        return read(
            core.depth_summary,
            lake_key=args.lake_key,
            lokal=args.lokal,
            year=args.year,
            net_type=args.net_type,
            species=args.species,
            key="zones",
        )
    if args.command == "length":
        if not args.lake_key and not args.name:
            parser.error("length requires --key or --name")
        if not args.lake_key:
            try:
                with core.open_db(args.db) as connection:
                    args.lake_key = core.get_lake(
                        connection, name=args.name
                    )["lake"]["lake_key"]
            except core.NorsError as exc:
                _emit(_error(exc), as_json=as_json, key=None)
                return 1
        return read(
            core.length_distribution,
            lake_key=args.lake_key,
            species=args.species,
            lokal=args.lokal,
            year=args.year,
            class_width=args.class_width,
            min_length=args.min_length,
            max_length=args.max_length,
            key="bins",
        )
    if args.command == "catch":
        if not args.lake_key and not args.name:
            parser.error("catch requires --key or --name")
        if not args.lake_key:
            try:
                with core.open_db(args.db) as connection:
                    args.lake_key = core.get_lake(
                        connection, name=args.name
                    )["lake"]["lake_key"]
            except core.NorsError as exc:
                _emit(_error(exc), as_json=as_json, key=None)
                return 1
        return read(
            core.catch_rows,
            lake_key=args.lake_key,
            level=args.level,
            lokal=args.lokal,
            year=args.year,
            species=args.species,
            depth_zone=args.depth_zone,
            net_type=args.net_type,
            min_length=args.min_length,
            max_length=args.max_length,
            fields=args.fields.split(",") if args.fields else None,
            limit=args.limit,
            offset=args.offset,
            key="rows",
        )
    if args.command == "fields":
        return read(
            core.list_fields,
            match=args.match,
            scope=args.scope,
            limit=args.limit,
            offset=args.offset,
            key="fields",
        )

    parser.error(f"unknown command {args.command!r}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
