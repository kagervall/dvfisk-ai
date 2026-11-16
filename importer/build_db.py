#!/usr/bin/env python3
"""Build a queryable SQLite database from the aggregated SERS JSON snapshot.

Input:  data_raw/sers_aggregerad_rapport.json  (from fetch_sers.py)
Output: data_raw/sers.sqlite3

Grain, as returned by the API:

* ``site``         one row per site (``lokalID``). The API aggregates every
                   sampling occasion at a site into a single row.
* ``site_year``    one row per sampled year, exploded from ``fiskeår``.
* ``site_species`` one row per species recorded at the site, exploded from
                   ``arter``.

Two limitations are deliberate and documented in the schema:

* ``arter`` is the union of species across all years at the site. It cannot be
  attributed to a specific year; that requires the VIX detail endpoint.
* ``allaVIX`` cannot be mapped to years positionally. The number of VIX values
  is often smaller than the number of years (and never larger than
  ``antalFisken``, the number of sampling occasions), so the raw string and its
  value count are stored, and only ``senasteVIX`` is parsed into a value/class.

Usage:
    python importer/build_db.py
    python importer/build_db.py --rebuild
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

from vix_columns import SCHEMA_VERSION, VIX_FIELDS, quote
from vix_labels import field_label

REPORT_NAME = "sers_aggregerad_rapport.json"
META_NAME = "sers_aggregerad_rapport.meta.json"
COUNTIES_NAME = "sers_lan.json"
BASINS_NAME = "sers_huvudavrinningsomraden.json"
DB_NAME = "sers.sqlite3"

#: One row per API field: name, SQLite type, and the labels from vix_labels.
VIX_FIELD_ROWS = [
    (name, sql_type, *field_label(name))
    for name, sql_type in VIX_FIELDS
]

# The five VIX status classes used by SERS, corresponding to the Water
# Framework Directive status classes. Kept as a table so a correction is a
# single UPDATE rather than a code change.
VIX_CLASSES = (
    ("H", "Hög"),
    ("G", "God"),
    ("M", "Måttlig"),
    ("O", "Otillräcklig"),
    ("D", "Dålig"),
)
VIX_CLASS_CODES = {code for code, _ in VIX_CLASSES}

LATEST_VIX_RE = re.compile(r"^(\d+)[,.](\d+)\s*\(([A-Z])\)$")

SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE county (
    lan TEXT PRIMARY KEY
);

CREATE TABLE drainage_basin (
    haro_nr INTEGER PRIMARY KEY,
    name    TEXT NOT NULL
);

CREATE TABLE vix_class (
    code  TEXT PRIMARY KEY,
    label TEXT NOT NULL
);

CREATE TABLE site (
    lokal_id                   TEXT PRIMARY KEY,
    provplats_id               INTEGER UNIQUE,
    stations_id                INTEGER,
    lan                        TEXT NOT NULL REFERENCES county(lan),
    haro_nr                    INTEGER NOT NULL REFERENCES drainage_basin(haro_nr),
    vattendrag                 TEXT NOT NULL,
    lokal                      TEXT,
    eu_cd                      TEXT,
    ms_cd                      TEXT,
    svar_ver                   TEXT,
    sweref99_n                 INTEGER,
    sweref99_e                 INTEGER,
    n_occasions                INTEGER,
    n_years                    INTEGER NOT NULL,
    n_vix_values               INTEGER NOT NULL,
    first_year                 INTEGER,
    last_year                  INTEGER,
    fished_area                REAL,
    no_catch                   INTEGER NOT NULL,
    trout_min_density          REAL,
    trout_max_density          REAL,
    trout0_min_density         REAL,
    trout0_max_density         REAL,
    predicted_salmonid_density REAL,
    trout0_share           REAL,
    trout_large_share      REAL,
    water_velocity             TEXT,
    latest_vix_value           REAL,
    latest_vix_class           TEXT REFERENCES vix_class(code),
    alla_vix_raw               TEXT,
    url                        TEXT
);

CREATE TABLE site_year (
    lokal_id TEXT    NOT NULL REFERENCES site(lokal_id) ON DELETE CASCADE,
    year     INTEGER NOT NULL,
    PRIMARY KEY (lokal_id, year)
) WITHOUT ROWID;

CREATE TABLE site_species (
    lokal_id TEXT NOT NULL REFERENCES site(lokal_id) ON DELETE CASCADE,
    species  TEXT NOT NULL,
    PRIMARY KEY (lokal_id, species)
) WITHOUT ROWID;

CREATE INDEX idx_site_lan        ON site(lan);
CREATE INDEX idx_site_haro       ON site(haro_nr);
CREATE INDEX idx_site_vattendrag ON site(vattendrag);
CREATE INDEX idx_site_last_year  ON site(last_year);
CREATE INDEX idx_site_provplats  ON site(provplats_id);
CREATE INDEX idx_site_year_year  ON site_year(year);
CREATE INDEX idx_species         ON site_species(species);

CREATE VIEW v_basin_summary AS
SELECT b.haro_nr,
       b.name                          AS basin_name,
       COUNT(s.lokal_id)               AS n_sites,
       COUNT(DISTINCT s.vattendrag)    AS n_streams,
       MIN(s.first_year)               AS first_year,
       MAX(s.last_year)                AS last_year
FROM drainage_basin b
JOIN site s ON s.haro_nr = b.haro_nr
GROUP BY b.haro_nr, b.name;

CREATE VIEW v_species_by_stream AS
SELECT s.lan, s.vattendrag, sp.species, COUNT(*) AS n_sites
FROM site_species sp
JOIN site s ON s.lokal_id = sp.lokal_id
GROUP BY s.lan, s.vattendrag, sp.species;

-- ---------------------------------------------------------------------------
-- Per-basin VIX detail, hydrated on demand by sers_core.hydrate_basin().
--
-- The aggregated snapshot above knows only one VIX value per site, the latest
-- one. The detail endpoint reports every sampling occasion, which is what
-- time-series questions need, and it returns 244 fields. The table mirrors
-- those fields one for one, under the API's own names and types, so a new
-- question about the detail data never needs a schema change -- and a field
-- that is unknown to us is kept in extra_json instead of being dropped.
--
-- The rows have no natural key: across the 10,484 rows of the largest basin,
-- (provplatsID, fiskedatum, lokalnr, metod, syfte) still repeats 15 times,
-- and 162 rows have no provplatsID at all. So rows get a synthetic id plus a
-- content hash of the full API row, and duplicates are rejected rather than
-- silently merged.
-- ---------------------------------------------------------------------------

CREATE TABLE vix_cache (
    haro_nr    INTEGER PRIMARY KEY REFERENCES drainage_basin(haro_nr),
    fetched_at TEXT    NOT NULL,
    status     TEXT    NOT NULL,
    n_rows     INTEGER NOT NULL,
    min_year   INTEGER,
    max_year   INTEGER,
    sha256     TEXT    NOT NULL
);

--: Dictionary of the detail columns, so an agent can find a field before
--: writing a query. Filled from importer/vix_columns.py and vix_labels.py.
CREATE TABLE vix_field (
    name     TEXT PRIMARY KEY,
    sql_type TEXT NOT NULL,
    label_sv TEXT,
    label_en TEXT,
    unit     TEXT,
    note     TEXT
);
"""


def vix_sampling_schema() -> str:
    """DDL for ``vix_sampling``, generated from the API field manifest.

    Quoting matters: the API mixes Swedish characters (``län``, ``år``) with
    CamelCase (``provplatsID``), and SQLite's identifiers are case-insensitive
    for ASCII but not for the rest.
    """
    columns = [
        "CREATE TABLE vix_sampling (",
        "    row_id         INTEGER PRIMARY KEY,",
        "    basin_haro_nr  INTEGER NOT NULL REFERENCES drainage_basin(haro_nr),",
        "    content_hash   TEXT    NOT NULL,",
    ]
    columns.extend(
        f"    {quote(name):<24} {sql_type},"
        for name, sql_type in VIX_FIELDS
    )
    columns.extend(
        [
            "    extra_json   TEXT,",
            "    UNIQUE (basin_haro_nr, content_hash)",
            ");",
            "",
            f'CREATE INDEX idx_vix_provplats ON vix_sampling({quote("provplatsID")});',
            f'CREATE INDEX idx_vix_year      ON vix_sampling({quote("år")});',
            "CREATE INDEX idx_vix_stream    ON vix_sampling(vattendrag);",
        ]
    )
    return "\n".join(columns) + "\n"


SCHEMA = SCHEMA + vix_sampling_schema()


def repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def utc_now() -> str:
    return (
        datetime.now(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def as_int(value: object) -> int | None:
    if value is None or value == "":
        return None
    return int(value)


def as_float(value: object) -> float | None:
    if value is None or value == "":
        return None
    return float(value)


def split_list(raw: object) -> list[str]:
    if not raw:
        return []
    return [part.strip() for part in str(raw).split(",") if part.strip()]


def parse_latest_vix(raw: object) -> tuple[float | None, str | None]:
    text = str(raw or "").strip()
    if not text:
        return None, None

    match = LATEST_VIX_RE.match(text)
    if not match:
        raise ValueError(f"unrecognized senasteVIX value: {text!r}")

    code = match.group(3)
    if code not in VIX_CLASS_CODES:
        raise ValueError(f"unknown VIX class {code!r} in {text!r}")

    return float(f"{match.group(1)}.{match.group(2)}"), code


def load_json(path: Path) -> object:
    return json.loads(path.read_text(encoding="utf-8"))


def verify_snapshot(path: Path, meta_path: Path) -> str:
    payload = path.read_bytes()
    digest = hashlib.sha256(payload).hexdigest()

    if meta_path.exists():
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        expected = meta.get("sha256")
        if expected and expected != digest:
            raise ValueError(
                f"{path.name} does not match {meta_path.name} "
                f"(expected {expected[:12]}, got {digest[:12]})"
            )
    return digest


def load_reference(path: Path, fallback: list) -> list:
    if path.exists():
        return load_json(path)
    return fallback


def build_rows(report: list[dict]) -> tuple[list, list, list]:
    sites: list[tuple] = []
    years: list[tuple] = []
    species: list[tuple] = []

    seen_lokal: set[str] = set()
    seen_provplats: set[int] = set()

    for record in report:
        lokal_id = str(record.get("lokalID") or "").strip()
        if not lokal_id:
            raise ValueError("record without lokalID")
        if lokal_id in seen_lokal:
            raise ValueError(f"duplicate lokalID {lokal_id!r}")
        seen_lokal.add(lokal_id)

        provplats_id = as_int(record.get("nationelltProvplatsID"))
        if provplats_id is not None:
            if provplats_id in seen_provplats:
                raise ValueError(
                    f"duplicate nationelltProvplatsID {provplats_id!r} "
                    f"(site {lokal_id})"
                )
            seen_provplats.add(provplats_id)

        year_list = [int(year) for year in split_list(record.get("fiskeår"))]
        if not year_list:
            raise ValueError(f"site {lokal_id} has no fishing year")

        vix_values = [as_float(v) for v in split_list(record.get("allaVIX"))]
        n_occasions = as_int(record.get("antalFisken"))
        if n_occasions is not None and len(vix_values) > n_occasions:
            raise ValueError(
                f"site {lokal_id} has more VIX values ({len(vix_values)}) "
                f"than sampling occasions ({n_occasions})"
            )

        arter = split_list(record.get("arter"))
        no_catch = 1 if arter == ["Ingen fångst"] else 0
        species_names = [a for a in arter if a != "Ingen fångst"]

        latest_value, latest_class = parse_latest_vix(record.get("senasteVIX"))

        sites.append((
            lokal_id,
            provplats_id,
            as_int(record.get("nationelltÖvervakningsstationsID")),
            str(record.get("län") or "").strip(),
            int(record.get("hflodomr")),
            str(record.get("vattendrag") or "").strip(),
            (record.get("lokal") or "").strip() or None,
            (record.get("eU_CD") or "").strip() or None,
            (record.get("mS_CD") or "").strip() or None,
            (record.get("svaR_Ver") or "").strip() or None,
            as_int(record.get("sweref99N")),
            as_int(record.get("sweref99E")),
            n_occasions,
            len(year_list),
            len(vix_values),
            as_int(record.get("förstaFiskeår")),
            as_int(record.get("senasteFiskeår")),
            as_float(record.get("avfiskadYta")),
            no_catch,
            as_float(record.get("öringLägstaTäthet")),
            as_float(record.get("öringHögstaTäthet")),
            as_float(record.get("öring0LägstaTäthet")),
            as_float(record.get("öring0HögstaTäthet")),
            as_float(record.get("predikteradTäthetLaxfisk")),
            as_float(record.get("andelMedÖring0Proc")),
            as_float(record.get("andelMedÖringStörreProc")),
            (record.get("vattenhastighet") or "").strip() or None,
            latest_value,
            latest_class,
            (record.get("allaVIX") or "").strip() or None,
            (record.get("url") or "").strip() or None,
        ))

        years.extend((lokal_id, year) for year in year_list)
        species.extend((lokal_id, name) for name in species_names)

    return sites, years, species


def build_database(
    report: list[dict],
    counties: list[str],
    basins: list[dict],
    db_path: Path,
    source_sha: str,
    snapshot_fetched_at: str | None = None,
) -> None:
    sites, years, species = build_rows(report)

    county_names = sorted(
        {lan for lan in counties}
        | {site[3] for site in sites}
    )
    if any(not name for name in county_names):
        raise ValueError("empty county name in source data")

    basin_names: dict[int, str] = {}
    for basin in basins:
        code = as_int(basin.get("hflodomr"))
        name = basin.get("huvudflodomrade") or basin.get("huvudflodområde")
        if code is not None and name:
            basin_names[code] = str(name).strip()
    for record in report:
        code = as_int(record.get("hflodomr"))
        name = str(record.get("huvudflodområde") or "").strip()
        if code is not None and code not in basin_names and name:
            basin_names[code] = name

    tmp_path = db_path.with_name(db_path.name + ".tmp")
    if tmp_path.exists():
        tmp_path.unlink()

    connection = sqlite3.connect(tmp_path)
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.executescript(SCHEMA)

        connection.executemany(
            "INSERT INTO vix_class(code, label) VALUES (?, ?)",
            VIX_CLASSES,
        )
        connection.executemany(
            "INSERT INTO county(lan) VALUES (?)",
            [(name,) for name in county_names],
        )
        connection.executemany(
            "INSERT INTO drainage_basin(haro_nr, name) VALUES (?, ?)",
            sorted(basin_names.items()),
        )
        connection.executemany(
            "INSERT INTO vix_field(name, sql_type, label_sv, label_en, unit, note) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            VIX_FIELD_ROWS,
        )

        insert_site = (
            "INSERT INTO site ("
            "lokal_id, provplats_id, stations_id, lan, haro_nr, vattendrag, "
            "lokal, eu_cd, ms_cd, svar_ver, sweref99_n, sweref99_e, "
            "n_occasions, n_years, n_vix_values, first_year, last_year, "
            "fished_area, no_catch, trout_min_density, trout_max_density, "
            "trout0_min_density, trout0_max_density, "
            "predicted_salmonid_density, trout0_share, "
            "trout_large_share, water_velocity, latest_vix_value, "
            "latest_vix_class, alla_vix_raw, url"
            ") VALUES (" + ",".join("?" * 31) + ")"
        )
        connection.executemany(insert_site, sites)
        connection.executemany(
            "INSERT INTO site_year(lokal_id, year) VALUES (?, ?)",
            years,
        )
        connection.executemany(
            "INSERT INTO site_species(lokal_id, species) VALUES (?, ?)",
            species,
        )

        connection.executemany(
            "INSERT INTO meta(key, value) VALUES (?, ?)",
            [
                ("schema_version", SCHEMA_VERSION),
                ("source", f"DVFisk API {REPORT_NAME}"),
                ("source_sha256", source_sha),
                ("snapshot_fetched_at", snapshot_fetched_at or ""),
                ("built_at", utc_now()),
                ("site_count", str(len(sites))),
                ("site_year_count", str(len(years))),
                ("site_species_count", str(len(species))),
            ],
        )

        connection.commit()

        checks = {
            "site": len(sites),
            "site_year": len(years),
            "site_species": len(species),
            "county": len(county_names),
            "drainage_basin": len(basin_names),
            "vix_class": len(VIX_CLASSES),
            "vix_field": len(VIX_FIELD_ROWS),
            # Hydrated on demand by sers_core.hydrate_basin(); a fresh build
            # starts empty and must say so rather than inherit a stale cache.
            "vix_cache": 0,
            "vix_sampling": 0,
        }
        for table, expected in checks.items():
            actual = connection.execute(
                f"SELECT COUNT(*) FROM {table}"
            ).fetchone()[0]
            if actual != expected:
                raise RuntimeError(
                    f"{table}: expected {expected} rows, found {actual}"
                )
    except BaseException:
        connection.close()
        tmp_path.unlink(missing_ok=True)
        for suffix in ("-journal", "-wal", "-shm"):
            Path(str(tmp_path) + suffix).unlink(missing_ok=True)
        raise
    else:
        connection.close()

    os.replace(tmp_path, db_path)

    # WAL lets readers keep working while hydrate_basin() writes. Set it on the
    # final file rather than the temp file: os.replace() would otherwise move
    # the mode away along with the temporary -wal/-shm companions.
    connection = sqlite3.connect(db_path)
    try:
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        connection.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=repo_root() / "data_raw",
        help="Directory holding the JSON snapshot (default: <repo>/data_raw)",
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=None,
        help=f"Output database path (default: <data-dir>/{DB_NAME})",
    )
    parser.add_argument(
        "--rebuild",
        action="store_true",
        help="Replace an existing database",
    )
    args = parser.parse_args(argv)

    data_dir = args.data_dir
    db_path = args.db or data_dir / DB_NAME
    report_path = data_dir / REPORT_NAME
    meta_path = data_dir / META_NAME

    if not report_path.exists():
        print(
            f"error: {report_path} not found; run importer/fetch_sers.py first",
            file=sys.stderr,
        )
        return 1

    if db_path.exists() and not args.rebuild:
        print(
            f"error: {db_path} already exists; pass --rebuild to replace it",
            file=sys.stderr,
        )
        return 1

    try:
        source_sha = verify_snapshot(report_path, meta_path)
        report = load_json(report_path)
        if not isinstance(report, list) or not report:
            raise ValueError(f"{report_path} does not contain a non-empty list")

        snapshot_fetched_at = None
        if meta_path.exists():
            snapshot_fetched_at = json.loads(
                meta_path.read_text(encoding="utf-8")
            ).get("fetched_at")

        counties = load_reference(
            data_dir / COUNTIES_NAME,
            sorted({str(r.get("län") or "").strip() for r in report}),
        )
        basins = load_reference(data_dir / BASINS_NAME, [])

        build_database(
            report,
            counties,
            basins,
            db_path,
            source_sha,
            snapshot_fetched_at,
        )
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    print(f"Built {db_path}")
    print(f"  sites   {len(report):,}")
    connection = sqlite3.connect(db_path)
    try:
        for table in ("site_year", "site_species", "county", "drainage_basin"):
            count = connection.execute(
                f"SELECT COUNT(*) FROM {table}"
            ).fetchone()[0]
            print(f"  {table:<15} {count:,}")
        no_catch = connection.execute(
            "SELECT COUNT(*) FROM site WHERE no_catch = 1"
        ).fetchone()[0]
        without_vix = connection.execute(
            "SELECT COUNT(*) FROM site WHERE latest_vix_value IS NULL"
        ).fetchone()[0]
        print(f"  no-catch sites  {no_catch:,}")
        print(f"  without VIX     {without_vix:,}")
    finally:
        connection.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
