#!/usr/bin/env python3
"""Query the local KUL catalog from a shell.

A thin CLI over :mod:`kul_core`, shared with the MCP server. Every command
accepts ``--json`` and then prints the same response the MCP tools return.

Usage:
    dvfisk kul info
    dvfisk kul counties
    dvfisk kul resolve Askrikefjärden
    dvfisk kul locations --county "Stockholms län" --min-year 2020
    dvfisk kul location --id 203
    dvfisk kul fishing --location-id 203
    dvfisk kul years --location-id 203 --fiske "Nordiska nät augusti"
    dvfisk kul hydrate 203 "Nordiska nät augusti"
    dvfisk kul hydrate 203 "Nordiska nät augusti" --individ
    dvfisk kul fangst-summary --location-id 203 --fiske "Nordiska nät augusti" --year 2022
    dvfisk kul length --location-id 203 --fiske "Nordiska nät augusti" --species Abborre --year 2022
    dvfisk kul individ-summary --location-id 203 --fiske "Nordiska nät augusti" --year 2022
    dvfisk kul depth --location-id 203 --fiske "Nordiska nät augusti" --year 2022
    dvfisk kul fields --match anstrangning

Environment:
    KUL_DB        database path (default: data/kul/kul.sqlite3)
    KUL_OFFLINE=1 refuse network fetches in ``hydrate``
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from datasets.kul import kul_core as core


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


def print_rows(rows: list[Any]) -> None:
    if not rows:
        print("(no rows)")
        return
    if not isinstance(rows[0], dict):
        for row in rows:
            print(row)
        return
    columns = list(rows[0].keys())
    print("\t".join(columns))
    for row in rows:
        print("\t".join(str(row.get(column)) for column in columns))


def _error(exc: core.KulError) -> dict[str, Any]:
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

    cmd("info", "Catalog age, hash, and row counts")
    cmd("summary", "Alias for info")
    cmd("counties", "Counties and their locations")
    cmd("species", "Species seen in hydrated detail")

    locations = cmd("locations", "Find locations in the catalog")
    locations.add_argument("--county", default=None)
    locations.add_argument("--name", default=None)
    locations.add_argument("--fishing-type", default=None, dest="fishing_type")
    locations.add_argument("--species", default=None)
    locations.add_argument("--min-year", type=int, default=None)
    locations.add_argument("--max-year", type=int, default=None)
    locations.add_argument("--limit", type=int, default=core.DEFAULT_LIMIT)
    locations.add_argument("--offset", type=int, default=0)

    location = cmd("location", "One location with fishing types and years")
    location.add_argument("--id", type=int, default=None, dest="lokal_id")
    location.add_argument("--name", default=None)
    location.add_argument("--county", default=None)

    fishing = cmd("fishing", "Fishing types for one location")
    fishing.add_argument("--location-id", type=int, required=True, dest="lokal_id")

    years = cmd("years", "Years available for one location/fiske")
    years.add_argument("--location-id", type=int, required=True, dest="lokal_id")
    years.add_argument("--fiske", required=True)

    resolve = cmd("resolve", "Resolve a county, location, or fiske name")
    resolve.add_argument("text")
    resolve.add_argument(
        "--kind", choices=core.RESOLVE_KINDS, default=None
    )
    resolve.add_argument("--limit", type=int, default=20)

    hydrate = cmd("hydrate", "Fetch one location/fiske detail")
    hydrate.add_argument("lokal_id", type=int)
    hydrate.add_argument("fiske")
    hydrate.add_argument(
        "--individ", action="store_true", help="Also fetch sampled fish"
    )
    hydrate.add_argument(
        "--no-langd", action="store_true", help="Skip aggregated length classes"
    )
    hydrate.add_argument(
        "--force", action="store_true", help="Refetch even if cache is fresh"
    )

    summary = cmd("fangst-summary", "Per-species catch summary")
    summary.add_argument("--location-id", type=int, required=True, dest="lokal_id")
    summary.add_argument("--fiske", required=True)
    summary.add_argument("--year", type=int, default=None)
    summary.add_argument("--species", default=None)

    rows = cmd("fangst", "Raw per-station catch rows")
    rows.add_argument("--location-id", type=int, required=True, dest="lokal_id")
    rows.add_argument("--fiske", required=True)
    rows.add_argument("--year", type=int, default=None)
    rows.add_argument("--species", default=None)
    rows.add_argument("--station", default=None, dest="stationsnr")
    rows.add_argument("--obsid", default=None)
    rows.add_argument("--depth", default=None, dest="djupstratum")
    rows.add_argument("--fangsttyp", default=None)
    rows.add_argument("--fields", default=None)
    rows.add_argument("--limit", type=int, default=core.DEFAULT_LIMIT)
    rows.add_argument("--offset", type=int, default=0)

    length = cmd("length", "Length distribution")
    length.add_argument("--location-id", type=int, required=True, dest="lokal_id")
    length.add_argument("--fiske", required=True)
    length.add_argument("--species", required=True)
    length.add_argument("--year", type=int, default=None)
    length.add_argument(
        "--source", choices=("langd", "individ"), default="langd"
    )

    individ = cmd("individ-summary", "Age, sex, length and weight summary")
    individ.add_argument("--location-id", type=int, required=True, dest="lokal_id")
    individ.add_argument("--fiske", required=True)
    individ.add_argument("--year", type=int, default=None)
    individ.add_argument("--species", default=None)

    depth = cmd("depth", "Catch by depth stratum")
    depth.add_argument("--location-id", type=int, required=True, dest="lokal_id")
    depth.add_argument("--fiske", required=True)
    depth.add_argument("--year", type=int, default=None)
    depth.add_argument("--species", default=None)

    fields = cmd("fields", "Describe the KUL columns")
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
        except core.KulError as exc:
            _emit(_error(exc), as_json=as_json, key=None)
            return 1
        _emit(payload, as_json=as_json, key=key)
        return 0

    if args.command in {"info", "summary"}:
        return read(core.snapshot_info, key=None)
    if args.command == "counties":
        return read(core.list_counties, key="counties")
    if args.command == "species":
        return read(core.list_species, key="species")
    if args.command == "locations":
        return read(
            core.find_locations,
            county=args.county,
            name=args.name,
            fishing_type=args.fishing_type,
            species=args.species,
            min_year=args.min_year,
            max_year=args.max_year,
            limit=args.limit,
            offset=args.offset,
            key="locations",
        )
    if args.command == "location":
        if args.lokal_id is None and not args.name:
            parser.error("location requires --id or --name")
        return read(
            core.get_location,
            lokal_id=args.lokal_id,
            name=args.name,
            county=args.county,
            key=None,
        )
    if args.command == "fishing":
        return read(
            core.list_fishing_types,
            lokal_id=args.lokal_id,
            key="fishing_types",
        )
    if args.command == "years":
        return read(
            core.list_years,
            lokal_id=args.lokal_id,
            fiske=args.fiske,
            key="years",
        )
    if args.command == "resolve":
        try:
            with core.open_db(args.db) as connection:
                payload = core.resolve_name(
                    connection, args.text, kind=args.kind, limit=args.limit
                )
        except core.KulError as exc:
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
    if args.command == "hydrate":
        try:
            payload = core.hydrate_kul(
                args.lokal_id,
                args.fiske,
                include_individ=args.individ,
                include_langd=not args.no_langd,
                force=args.force,
                db_path=args.db,
            )
        except core.KulError as exc:
            _emit(_error(exc), as_json=as_json, key=None)
            return 1
        _emit(payload, as_json=as_json, key=None)
        return 0
    if args.command == "fangst-summary":
        return read(
            core.fangst_summary,
            lokal_id=args.lokal_id,
            fiske=args.fiske,
            year=args.year,
            species=args.species,
            key="species",
        )
    if args.command == "fangst":
        return read(
            core.fangst_rows,
            lokal_id=args.lokal_id,
            fiske=args.fiske,
            year=args.year,
            species=args.species,
            stationsnr=args.stationsnr,
            obsid=args.obsid,
            djupstratum=args.djupstratum,
            fangsttyp=args.fangsttyp,
            fields=args.fields.split(",") if args.fields else None,
            limit=args.limit,
            offset=args.offset,
            key="rows",
        )
    if args.command == "length":
        return read(
            core.length_distribution,
            lokal_id=args.lokal_id,
            fiske=args.fiske,
            species=args.species,
            year=args.year,
            source=args.source,
            key="bins",
        )
    if args.command == "individ-summary":
        return read(
            core.individ_summary,
            lokal_id=args.lokal_id,
            fiske=args.fiske,
            year=args.year,
            species=args.species,
            key="species",
        )
    if args.command == "depth":
        return read(
            core.depth_summary,
            lokal_id=args.lokal_id,
            fiske=args.fiske,
            year=args.year,
            species=args.species,
            key="zones",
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
