#!/usr/bin/env python3
"""Build a queryable SQLite catalog from the KUL crawl.

Input:  data/kul/kul_catalog.json  (from fetch_kul.py)
Output: data/kul/kul.sqlite3

The catalog is small: counties, locations, fishing types, and years. The
detail tables (per-station catch, length classes, sampled fish) are filled on
demand by ``kul_core.hydrate_kul``.

Usage:
    python3 -m datasets.kul.build_db
    python3 -m datasets.kul.build_db --rebuild
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import sys
from pathlib import Path
from typing import Any

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from dvfisk.db import dataset_data_dir, utc_now
from datasets.kul.kul_labels import FIELD_ROWS

CATALOG_NAME = "kul_catalog.json"
META_NAME = "kul_catalog.meta.json"
DB_NAME = "kul.sqlite3"
SCHEMA_VERSION = "1"

SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE county (
    lan TEXT PRIMARY KEY
);

CREATE TABLE location (
    lokal_id    INTEGER PRIMARY KEY,
    name        TEXT NOT NULL,
    name_folded TEXT NOT NULL,
    api_lan     TEXT NOT NULL REFERENCES county(lan),
    n_counties  INTEGER NOT NULL
);

CREATE TABLE location_county (
    lokal_id INTEGER NOT NULL REFERENCES location(lokal_id) ON DELETE CASCADE,
    lan      TEXT    NOT NULL REFERENCES county(lan),
    PRIMARY KEY (lokal_id, lan)
) WITHOUT ROWID;

CREATE TABLE fishing_type (
    lokal_id  INTEGER NOT NULL REFERENCES location(lokal_id) ON DELETE CASCADE,
    fiske     TEXT    NOT NULL,
    n_years   INTEGER NOT NULL,
    first_year INTEGER,
    last_year  INTEGER,
    PRIMARY KEY (lokal_id, fiske)
) WITHOUT ROWID;

CREATE TABLE location_year (
    lokal_id INTEGER NOT NULL,
    fiske    TEXT    NOT NULL,
    year     INTEGER NOT NULL,
    PRIMARY KEY (lokal_id, fiske, year),
    FOREIGN KEY (lokal_id, fiske)
        REFERENCES fishing_type(lokal_id, fiske) ON DELETE CASCADE
) WITHOUT ROWID;

CREATE TABLE location_species (
    lokal_id INTEGER NOT NULL,
    fiske    TEXT    NOT NULL,
    species  TEXT    NOT NULL,
    PRIMARY KEY (lokal_id, fiske, species),
    FOREIGN KEY (lokal_id, fiske)
        REFERENCES fishing_type(lokal_id, fiske) ON DELETE CASCADE
) WITHOUT ROWID;

CREATE TABLE kul_cache (
    lokal_id   INTEGER NOT NULL REFERENCES location(lokal_id) ON DELETE CASCADE,
    fiske      TEXT    NOT NULL,
    kind       TEXT    NOT NULL,
    lan        TEXT,
    lokal      TEXT,
    fetched_at TEXT    NOT NULL,
    status     TEXT    NOT NULL,
    n_rows     INTEGER NOT NULL,
    min_year   INTEGER,
    max_year   INTEGER,
    sha256     TEXT,
    PRIMARY KEY (lokal_id, fiske, kind)
) WITHOUT ROWID;

-- ---------------------------------------------------------------------------
-- Per-station catch detail, hydrated per location and fishing type.
-- One row per station observation and species. Zero catches are possible.
-- ---------------------------------------------------------------------------

CREATE TABLE fangst (
    row_id             INTEGER PRIMARY KEY,
    lokal_id           INTEGER NOT NULL REFERENCES location(lokal_id) ON DELETE CASCADE,
    lan                TEXT,
    lokal              TEXT,
    fiske              TEXT,
    year               INTEGER,
    fiskedatum         TEXT,
    fangstomrade       TEXT,
    djupstratum        TEXT,
    stationsnr         TEXT,
    obsid              TEXT,
    lat                REAL,
    long               REAL,
    storning           TEXT,
    fangsttyp          TEXT,
    art                TEXT,
    anstrangning       REAL,
    anstrangning_enhet TEXT,
    antal              INTEGER,
    vikt_kg            REAL,
    beraknad_vikt_kg   REAL,
    antal_per_anstr    REAL,
    fisketid           REAL,
    fisketid_enhet     TEXT,
    antal_redskap      REAL,
    redskap_enhet      TEXT,
    information        TEXT,
    content_hash       TEXT
);

CREATE INDEX idx_fangst_location ON fangst(lokal_id, fiske);
CREATE INDEX idx_fangst_year     ON fangst(lokal_id, fiske, year);
CREATE INDEX idx_fangst_species  ON fangst(art);

-- ---------------------------------------------------------------------------
-- Aggregated length classes, hydrated per location and fishing type.
-- ``langd_cm`` is the class midpoint; ``langd_intervall`` is the display band.
-- ---------------------------------------------------------------------------

CREATE TABLE langd (
    row_id          INTEGER PRIMARY KEY,
    lokal_id        INTEGER NOT NULL REFERENCES location(lokal_id) ON DELETE CASCADE,
    lan             TEXT,
    lokal           TEXT,
    fangstomrade    TEXT,
    fiske           TEXT,
    year            INTEGER,
    art             TEXT,
    langdstandard   TEXT,
    langd_cm        REAL,
    langd_intervall TEXT,
    antal           INTEGER,
    redskap         TEXT,
    content_hash    TEXT
);

CREATE INDEX idx_langd_location ON langd(lokal_id, fiske);
CREATE INDEX idx_langd_year     ON langd(lokal_id, fiske, year);
CREATE INDEX idx_langd_species  ON langd(art);

-- ---------------------------------------------------------------------------
-- Individual sampled fish, hydrated per location and fishing type.
-- One row per fish. Identical measurements can be legitimate separate fish.
-- ---------------------------------------------------------------------------

CREATE TABLE individ (
    row_id              INTEGER PRIMARY KEY,
    lokal_id            INTEGER NOT NULL REFERENCES location(lokal_id) ON DELETE CASCADE,
    lan                 TEXT,
    lokal               TEXT,
    fiske               TEXT,
    year                INTEGER,
    art                 TEXT,
    lopnr               TEXT,
    slutlangd_mm        REAL,
    kon                 TEXT,
    alder               REAL,
    totalvikt_g         REAL,
    somatisk_vikt_g     REAL,
    somatisk_vikt_typ   TEXT,
    undersokningsplan   TEXT,
    redskap_kod         TEXT,
    godkant_prov        TEXT,
    godkand_alderslasning TEXT,
    content_hash        TEXT
);

CREATE INDEX idx_individ_location ON individ(lokal_id, fiske);
CREATE INDEX idx_individ_year     ON individ(lokal_id, fiske, year);
CREATE INDEX idx_individ_species  ON individ(art);

CREATE TABLE kul_field (
    name     TEXT NOT NULL,
    scope    TEXT NOT NULL,
    sql_type TEXT NOT NULL,
    label_sv TEXT,
    label_en TEXT,
    unit     TEXT,
    note     TEXT,
    PRIMARY KEY (name, scope)
);

CREATE INDEX idx_location_name  ON location(name_folded);
CREATE INDEX idx_location_county ON location(api_lan);
CREATE INDEX idx_fishing_type   ON fishing_type(fiske);
CREATE INDEX idx_year_year      ON location_year(year);

CREATE VIEW v_location_overview AS
SELECT l.lokal_id,
       l.name,
       l.api_lan,
       l.n_counties,
       COUNT(DISTINCT ft.fiske) AS n_fishing_types,
       MIN(ly.year)              AS first_year,
       MAX(ly.year)              AS last_year
FROM location l
LEFT JOIN fishing_type ft ON ft.lokal_id = l.lokal_id
LEFT JOIN location_year ly
       ON ly.lokal_id = l.lokal_id AND ly.fiske = ft.fiske
GROUP BY l.lokal_id;

CREATE VIEW v_species AS
SELECT species,
       COUNT(DISTINCT lokal_id) AS n_locations
FROM location_species
GROUP BY species;
"""


def as_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(float(str(value).replace(",", ".")))
    except (TypeError, ValueError):
        return None


def build_database(
    catalog: dict[str, Any],
    db_path: Path,
    source_sha: str,
    *,
    snapshot_fetched_at: str | None = None,
) -> None:
    locations = catalog.get("locations") or []
    if not locations:
        raise ValueError("the KUL catalog has no locations")

    counties = sorted(
        {str(name) for name in catalog.get("counties") or [] if str(name).strip()}
        | {
            str(lan)
            for entry in locations
            for lan in (entry.get("counties") or [entry.get("lan")])
            if lan
        }
    )
    if not counties:
        raise ValueError("the KUL catalog has no counties")

    location_rows = []
    county_rows = []
    fishing_rows = []
    year_rows = []

    for entry in locations:
        lokal_id = as_int(entry.get("id"))
        if lokal_id is None:
            raise ValueError(f"location without id: {entry!r}")
        name = str(entry.get("namn") or "").strip()
        entry_counties = sorted(
            {str(lan) for lan in entry.get("counties") or [] if lan}
        )
        # Keep the exact county string: the API has a pseudo-county " -"
        # whose leading space matters to the detail endpoint.
        api_lan = str(entry.get("lan") or "")
        if not api_lan:
            api_lan = entry_counties[0] if entry_counties else ""
        if api_lan not in counties:
            counties.append(api_lan)
        if not entry_counties:
            entry_counties = [api_lan]
        for lan in entry_counties:
            if lan not in counties:
                counties.append(lan)
            county_rows.append((lokal_id, lan))

        location_rows.append((
            lokal_id,
            name,
            name.casefold(),
            api_lan,
            len(entry_counties),
        ))

        for item in entry.get("fisken") or []:
            fiske = str(item.get("fiske") or "").strip()
            if not fiske:
                continue
            years = sorted(
                {
                    int(year)
                    for year in item.get("years") or []
                    if str(year).strip().lstrip("-").isdigit()
                }
            )
            fishing_rows.append((
                lokal_id,
                fiske,
                len(years),
                years[0] if years else None,
                years[-1] if years else None,
            ))
            year_rows.extend((lokal_id, fiske, year) for year in years)

    # Defensive de-duplication: the API occasionally returns the same fiske
    # string with different trailing whitespace.
    deduped_fishing: dict[tuple[int, str], tuple] = {}
    for row in fishing_rows:
        deduped_fishing[(row[0], row[1])] = row
    fishing_rows = list(deduped_fishing.values())
    year_rows = sorted(set(year_rows))
    counties = sorted(set(counties))

    tmp_path = db_path.with_name(db_path.name + ".tmp")
    if tmp_path.exists():
        tmp_path.unlink()

    connection = sqlite3.connect(tmp_path)
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.executescript(SCHEMA)

        connection.executemany(
            "INSERT INTO county(lan) VALUES (?)", [(name,) for name in counties]
        )
        connection.executemany(
            "INSERT INTO location(lokal_id, name, name_folded, api_lan, n_counties) "
            "VALUES (?, ?, ?, ?, ?)",
            location_rows,
        )
        connection.executemany(
            "INSERT INTO location_county(lokal_id, lan) VALUES (?, ?)",
            sorted(set(county_rows)),
        )
        connection.executemany(
            "INSERT INTO fishing_type(lokal_id, fiske, n_years, first_year, last_year) "
            "VALUES (?, ?, ?, ?, ?)",
            fishing_rows,
        )
        connection.executemany(
            "INSERT INTO location_year(lokal_id, fiske, year) VALUES (?, ?, ?)",
            year_rows,
        )
        connection.executemany(
            "INSERT INTO kul_field(name, scope, sql_type, label_sv, label_en, unit, note) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            FIELD_ROWS,
        )
        connection.executemany(
            "INSERT INTO meta(key, value) VALUES (?, ?)",
            [
                ("schema_version", SCHEMA_VERSION),
                ("source", f"DVFisk API {CATALOG_NAME}"),
                ("source_sha256", source_sha),
                ("snapshot_fetched_at", snapshot_fetched_at or ""),
                ("built_at", utc_now()),
                ("county_count", str(len(counties))),
                ("location_count", str(len(location_rows))),
                ("fishing_count", str(len(fishing_rows))),
                ("year_count", str(len(year_rows))),
                ("species_count", "0"),
            ],
        )
        connection.commit()

        checks = {
            "county": len(counties),
            "location": len(location_rows),
            "location_county": len(set(county_rows)),
            "fishing_type": len(fishing_rows),
            "location_year": len(year_rows),
            "location_species": 0,
            "kul_field": len(FIELD_ROWS),
            "kul_cache": 0,
            "fangst": 0,
            "langd": 0,
            "individ": 0,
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

    connection = sqlite3.connect(db_path)
    try:
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        connection.close()


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def verify_catalog(path: Path, meta_path: Path) -> str:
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=dataset_data_dir("kul"),
        help="Directory holding the catalog (default: data/kul)",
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
    catalog_path = data_dir / CATALOG_NAME
    meta_path = data_dir / META_NAME

    if not catalog_path.exists():
        print(
            f"error: {catalog_path} not found; run "
            "'python3 -m datasets.kul.fetch_kul' first",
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
        source_sha = verify_catalog(catalog_path, meta_path)
        catalog = load_json(catalog_path)
        snapshot_fetched_at = None
        if meta_path.exists():
            snapshot_fetched_at = json.loads(
                meta_path.read_text(encoding="utf-8")
            ).get("fetched_at")
        build_database(
            catalog,
            db_path,
            source_sha,
            snapshot_fetched_at=snapshot_fetched_at,
        )
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    print(f"Built {db_path}")
    connection = sqlite3.connect(db_path)
    try:
        for table in ("county", "location", "fishing_type", "location_year"):
            count = connection.execute(
                f"SELECT COUNT(*) FROM {table}"
            ).fetchone()[0]
            print(f"  {table:<15} {count:,}")
    finally:
        connection.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
