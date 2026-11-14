#!/usr/bin/env python3
"""Fetch the aggregated SERS report from DVFisk into ``data_raw/`` as JSON.

JSON is the source of truth: the API already speaks JSON, so the snapshot is a
lossless copy (no BOM, numeric types preserved, comma-delimited ``fiskeår`` /
``arter`` / ``allaVIX`` left intact). A CSV export is available with ``--csv``
for eyeballing, but ``build_db.py`` reads the JSON.

Usage:
    python importer/fetch_sers.py            # skip if snapshot exists
    python importer/fetch_sers.py --force    # always refetch
    python importer/fetch_sers.py --csv      # also write a readable CSV
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from dvfisk import DVFiskClient, DVFiskError

REPORT_NAME = "sers_aggregerad_rapport.json"
META_NAME = "sers_aggregerad_rapport.meta.json"
CSV_NAME = "sers_aggregerad_rapport.csv"
COUNTIES_NAME = "sers_lan.json"
BASINS_NAME = "sers_huvudavrinningsomraden.json"

ENDPOINT = "/sers/data-aggregerad/rapport"


def repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def utc_now() -> str:
    return (
        datetime.now(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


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
    records = client.get_sers_aggregated_report()
    if not records:
        raise DVFiskError("API returned an empty SERS report")

    schemas = {frozenset(r) for r in records}
    if len(schemas) != 1:
        raise DVFiskError(
            "SERS report records do not share a schema; refusing to write a "
            "snapshot with inconsistent columns"
        )
    return records


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=repo_root() / "data_raw",
        help="Output directory (default: <repo>/data_raw)",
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
    args = parser.parse_args(argv)

    out_dir = args.out_dir
    report_path = out_dir / REPORT_NAME
    meta_path = out_dir / META_NAME

    try:
        with DVFiskClient() as client:
            counties = client.get_sers_aggregated_counties()
            basins = client.get_sers_aggregated_basins()

            write_atomic(out_dir / COUNTIES_NAME, dump_json(counties))
            write_atomic(out_dir / BASINS_NAME, dump_json(basins))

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
    except DVFiskError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    report = json.loads(report_bytes)

    if args.csv:
        write_csv(out_dir / CSV_NAME, report)
        print(f"Wrote CSV export to {out_dir / CSV_NAME}")

    previous = {}
    if meta_path.exists():
        try:
            previous = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            previous = {}

    data_sha = sha256(report_bytes)
    unchanged = previous.get("sha256") == data_sha

    meta = {
        "source": "DVFisk API",
        "base_url": DVFiskClient.DEFAULT_BASE_URL,
        "endpoint": ENDPOINT,
        "params": {},
        "fetched_at": previous.get("fetched_at") if unchanged else utc_now(),
        "row_count": len(report),
        "sha256": data_sha,
        "references": {
            COUNTIES_NAME: {
                "row_count": len(json.loads((out_dir / COUNTIES_NAME).read_bytes())),
                "sha256": sha256((out_dir / COUNTIES_NAME).read_bytes()),
            },
            BASINS_NAME: {
                "row_count": len(json.loads((out_dir / BASINS_NAME).read_bytes())),
                "sha256": sha256((out_dir / BASINS_NAME).read_bytes()),
            },
        },
    }
    write_atomic(meta_path, dump_json(meta))

    print(f"Report: {len(report):,} rows, sha256 {data_sha[:12]}")
    print(f"Meta:   {meta_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
