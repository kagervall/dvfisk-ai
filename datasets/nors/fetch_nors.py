#!/usr/bin/env python3
"""Fetch the aggregated NORS report and reference lists into ``data/nors/``.

NORS is small at the aggregate level: the whole report is roughly 4 MB and one
request. That makes the local index complete for lake-level questions. The two
detail endpoints (catch per net, individual fish lengths) are fetched per lake
on demand by ``nors_core.hydrate_lake()``.

Municipality mapping is optional because the aggregated endpoint has no
``kommun`` field. With ``--municipalities`` the script asks the detail
endpoint's ``vatten`` lists for every county and municipality, which answers
"which lakes are in X kommun" at the cost of a few hundred small requests.

Usage:
    python3 -m datasets.nors.fetch_nors
    python3 -m datasets.nors.fetch_nors --force
    python3 -m datasets.nors.fetch_nors --no-municipalities
    python3 -m datasets.nors.fetch_nors --csv
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import sys
from pathlib import Path

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from dvfisk import DVFiskClient, DVFiskError
from dvfisk.db import dataset_data_dir, utc_now

REPORT_NAME = "nors_aggregerad_rapport.json"
META_NAME = "nors_aggregerad_rapport.meta.json"
CSV_NAME = "nors_aggregerad_rapport.csv"
COUNTIES_NAME = "nors_lan.json"
BASINS_NAME = "nors_huvudavrinningsomraden.json"
DETAIL_COUNTIES_NAME = "nors_detalj_lan.json"
MUNICIPALITIES_NAME = "nors_municipalities.json"

ENDPOINT = "/nors/data-aggregerad/rapport"


def sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def dump_json(obj: object) -> bytes:
    return (
        json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n"
    ).encode("utf-8")


def write_atomic(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(payload)
    os.replace(tmp, path)


def write_csv(path: Path, records: list[dict]) -> None:
    if not records:
        return
    fieldnames = list(records[0].keys())
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=fieldnames,
            extrasaction="raise",
        )
        writer.writeheader()
        writer.writerows(records)


def fetch_report(client: DVFiskClient) -> list[dict]:
    records = client.get_nors_aggregated_report()
    if not records:
        raise DVFiskError("API returned an empty NORS report")
    schemas = {frozenset(record) for record in records}
    if len(schemas) != 1:
        raise DVFiskError(
            "NORS report records do not share a schema; refusing to write a "
            "snapshot with inconsistent columns"
        )
    return records


def fetch_municipalities(client: DVFiskClient) -> dict[str, dict[str, list[str]]]:
    """Return ``{detail county: {kommun: [vatten, ...]}}``.

    Per-request failures are reported but do not abort the snapshot: without
    the mapping the rest of the index still works, only municipality filters
    are unavailable.
    """
    result: dict[str, dict[str, list[str]]] = {}
    counties = client.get_nors_fangst_counties()
    for county in counties:
        try:
            kommuner = client.get_nors_fangst_municipalities(county=county)
        except DVFiskError as exc:
            print(f"warning: municipalities for {county}: {exc}", file=sys.stderr)
            continue
        result[county] = {}
        for kommun in kommuner:
            try:
                waters = client.get_nors_fangst_waters(
                    county=county, municipality=kommun
                )
            except DVFiskError as exc:
                print(
                    f"warning: waters for {county} / {kommun}: {exc}",
                    file=sys.stderr,
                )
                continue
            result[county][kommun] = waters
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=dataset_data_dir("nors"),
        help="Output directory (default: data/nors)",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Refetch even if a snapshot already exists",
    )
    parser.add_argument(
        "--csv",
        action="store_true",
        help="Also write a human-readable CSV export",
    )
    parser.add_argument(
        "--no-municipalities",
        action="store_true",
        help="Skip the optional county -> kommun -> vatten mapping",
    )
    args = parser.parse_args(argv)

    out_dir = args.out_dir
    report_path = out_dir / REPORT_NAME
    meta_path = out_dir / META_NAME

    try:
        with DVFiskClient() as client:
            counties = client.get_nors_aggregated_counties()
            basins = client.get_nors_aggregated_basins()
            detail_counties = client.get_nors_fangst_counties()

            write_atomic(out_dir / COUNTIES_NAME, dump_json(counties))
            write_atomic(out_dir / BASINS_NAME, dump_json(basins))
            write_atomic(out_dir / DETAIL_COUNTIES_NAME, dump_json(detail_counties))

            if report_path.exists() and not args.force:
                print(f"Snapshot exists, skipping fetch: {report_path}")
                print("Use --force to refetch.")
                report_bytes = report_path.read_bytes()
            else:
                print(f"Fetching {ENDPOINT} ...")
                records = fetch_report(client)
                report_bytes = dump_json(records)
                write_atomic(report_path, report_bytes)
                print(f"Wrote {len(records):,} records to {report_path}")

            municipalities_path = out_dir / MUNICIPALITIES_NAME
            if not args.no_municipalities:
                if municipalities_path.exists() and not args.force:
                    print(f"Municipality map exists, skipping fetch: {municipalities_path}")
                else:
                    print("Fetching municipality -> vatten mapping ...")
                    municipalities = fetch_municipalities(client)
                    write_atomic(
                        municipalities_path,
                        dump_json(municipalities),
                    )
                    n_kommuner = sum(len(v) for v in municipalities.values())
                    print(
                        f"Wrote {n_kommuner:,} municipalities in "
                        f"{len(municipalities):,} counties to {municipalities_path}"
                    )
    except DVFiskError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    report = json.loads(report_bytes)

    if args.csv:
        write_csv(out_dir / CSV_NAME, report)
        print(f"Wrote CSV export to {out_dir / CSV_NAME}")

    previous: dict = {}
    if meta_path.exists():
        try:
            previous = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            previous = {}

    data_sha = sha256(report_bytes)
    unchanged = previous.get("sha256") == data_sha

    references = {}
    for name in (
        COUNTIES_NAME,
        BASINS_NAME,
        DETAIL_COUNTIES_NAME,
        MUNICIPALITIES_NAME,
    ):
        path = out_dir / name
        if path.exists():
            payload = path.read_bytes()
            loaded = json.loads(payload)
            if name == MUNICIPALITIES_NAME and isinstance(loaded, dict):
                row_count = sum(len(value) for value in loaded.values())
            else:
                row_count = len(loaded)
            references[name] = {
                "row_count": row_count,
                "sha256": sha256(payload),
            }

    meta = {
        "source": "DVFisk API",
        "base_url": DVFiskClient.DEFAULT_BASE_URL,
        "endpoint": ENDPOINT,
        "params": {},
        "fetched_at": previous.get("fetched_at") if unchanged else utc_now(),
        "row_count": len(report),
        "sha256": data_sha,
        "references": references,
    }
    write_atomic(meta_path, dump_json(meta))

    print(f"Report: {len(report):,} rows, sha256 {data_sha[:12]}")
    print(f"Meta:   {meta_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
