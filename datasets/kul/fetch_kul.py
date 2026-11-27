#!/usr/bin/env python3
"""Fetch the KUL catalog (county -> location -> fishing type -> year).

KUL has no single aggregated report. The catalog is discovered by walking the
API's hierarchy:

    counties
      -> locations for each county
      -> fishing types for each location
      -> years for each location and fishing type

That is a few hundred small requests and produces a catalog of about 100
locations and a few hundred location/fishing combinations. Detail data is
fetched per location and fishing type on demand by ``kul_core.hydrate_kul``.

Usage:
    python3 -m datasets.kul.fetch_kul
    python3 -m datasets.kul.fetch_kul --force
    python3 -m datasets.kul.fetch_kul --county "Stockholms län"
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from dvfisk import DVFiskClient, DVFiskError
from dvfisk.db import dataset_data_dir, utc_now

CATALOG_NAME = "kul_catalog.json"
META_NAME = "kul_catalog.meta.json"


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


def fetch_catalog(
    client: DVFiskClient,
    *,
    county_filter: str | None = None,
    location_limit: int | None = None,
) -> dict:
    counties = client.get_kul_fangst_counties()
    if county_filter:
        wanted = county_filter.casefold()
        counties = [name for name in counties if name.casefold() == wanted]
        if not counties:
            raise DVFiskError(f"unknown KUL county: {county_filter!r}")

    locations: dict[int, dict] = {}
    for county in counties:
        try:
            rows = client.get_kul_fangst_locations(county=county)
        except DVFiskError as exc:
            print(f"warning: locations for {county!r}: {exc}", file=sys.stderr)
            continue
        for row in rows:
            location_id = int(row["id"])
            entry = locations.setdefault(
                location_id,
                {
                    "id": location_id,
                    "namn": row.get("namn") or "",
                    "lan": county,
                    "counties": [],
                    "fisken": [],
                },
            )
            if county not in entry["counties"]:
                entry["counties"].append(county)

    if location_limit is not None:
        locations = dict(list(sorted(locations.items()))[:location_limit])

    for index, entry in enumerate(sorted(locations.values(), key=lambda x: x["namn"]), 1):
        fishing: list[str] = []
        used_lan = entry["lan"]
        for lan in entry["counties"]:
            try:
                fishing = client.get_kul_fangst_fishing_types(
                    county=lan, location_id=entry["id"]
                )
            except DVFiskError as exc:
                print(
                    f"warning: fishing types for {entry['namn']!r} / {lan!r}: {exc}",
                    file=sys.stderr,
                )
                continue
            if fishing:
                used_lan = lan
                break
        entry["lan"] = used_lan
        entry["fisken"] = []
        for fiske in sorted({str(value).strip() for value in fishing if str(value).strip()}):
            try:
                years = client.get_kul_fangst_years(
                    county=used_lan,
                    location_id=entry["id"],
                    fishing=fiske,
                )
            except DVFiskError as exc:
                print(
                    f"warning: years for {entry['namn']!r} / {fiske!r}: {exc}",
                    file=sys.stderr,
                )
                years = []
            entry["fisken"].append(
                {"fiske": fiske, "years": sorted(set(years))}
            )
        entry["fisken"].sort(key=lambda item: item["fiske"])
        if index % 20 == 0:
            print(f"  ... {index} locations", file=sys.stderr)

    catalog_locations = sorted(locations.values(), key=lambda x: (x["namn"], x["id"]))
    for entry in catalog_locations:
        entry["counties"] = sorted(set(entry["counties"]))
    return {"counties": counties, "locations": catalog_locations}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=dataset_data_dir("kul"),
        help="Output directory (default: data/kul)",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Refetch even if a catalog already exists",
    )
    parser.add_argument(
        "--county",
        default=None,
        help="Fetch only one county string, for testing",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Fetch at most this many locations, for testing",
    )
    args = parser.parse_args(argv)

    out_dir = args.out_dir
    catalog_path = out_dir / CATALOG_NAME
    meta_path = out_dir / META_NAME

    if catalog_path.exists() and not args.force:
        print(f"Catalog exists, skipping fetch: {catalog_path}")
        print("Use --force to refetch.")
        payload = catalog_path.read_bytes()
    else:
        try:
            with DVFiskClient() as client:
                print("Walking KUL catalog (county -> location -> fiske -> year) ...")
                catalog = fetch_catalog(
                    client,
                    county_filter=args.county,
                    location_limit=args.limit,
                )
        except DVFiskError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        payload = dump_json(catalog)
        write_atomic(catalog_path, payload)
        print(f"Wrote catalog to {catalog_path}")

    catalog = json.loads(payload)
    n_fisken = sum(len(entry["fisken"]) for entry in catalog["locations"])
    n_years = sum(
        len(item["years"])
        for entry in catalog["locations"]
        for item in entry["fisken"]
    )

    previous: dict = {}
    if meta_path.exists():
        try:
            previous = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            previous = {}

    data_sha = sha256(payload)
    meta = {
        "source": "DVFisk API",
        "base_url": DVFiskClient.DEFAULT_BASE_URL,
        "endpoint": "/kul/fangst/{lan,lokaler,fisken,ar}",
        "fetched_at": previous.get("fetched_at")
        if previous.get("sha256") == data_sha
        else utc_now(),
        "county_count": len(catalog["counties"]),
        "location_count": len(catalog["locations"]),
        "fishing_count": n_fisken,
        "year_count": n_years,
        "sha256": data_sha,
    }
    write_atomic(meta_path, dump_json(meta))

    print(f"Counties:  {meta['county_count']:,}")
    print(f"Locations: {meta['location_count']:,}")
    print(f"Fishing:   {meta['fishing_count']:,}")
    print(f"Year rows: {meta['year_count']:,}")
    print(f"Meta:      {meta_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
