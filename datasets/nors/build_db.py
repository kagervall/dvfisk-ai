#!/usr/bin/env python3
"""Build a queryable SQLite database from the aggregated NORS JSON snapshot.

Input:  data/nors/nors_aggregerad_rapport.json  (from fetch_nors.py)
Output: data/nors/nors.sqlite3

Grain, as returned by the API:

* ``lake``        one row per water body (``sjö``, e.g. ``631706-151419``).
* ``lake_site``   one row per aggregate record (``sjö`` + ``lokal``). Most
                  lakes have one site called ``Hela sjön``; large lakes such as
                  Vättern and Mälaren have many named sub-sites.
* ``lake_year``   one row per site and sampled year, exploded from
                  ``allaFiskeår``.
* ``lake_species`` one row per site and recorded species, exploded from
                  ``fångadeArter``.

Two limitations are deliberate and documented in the schema:

* ``fångadeArter`` is a union across all years at the site. It cannot be
  attributed to a year; per-year species come from the catch detail endpoint.
* ``allaEQR8`` cannot be mapped positionally to years unless its value count
  equals the year count. When it does, the values are filled into
  ``lake_year.eqr8``; otherwise only the latest ``eqR8`` is trusted and
  ``lake_site.eqr8_mapping`` says ``unknown``.

Usage:
    python3 -m datasets.nors.build_db
    python3 -m datasets.nors.build_db --rebuild
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from dvfisk.db import dataset_data_dir, utc_now
from datasets.nors.nors_labels import (
    FIELD_ROWS,
    SPECIES_ALIASES,
    STATUS_CLASSES,
    canonical_species,
)

REPORT_NAME = "nors_aggregerad_rapport.json"
META_NAME = "nors_aggregerad_rapport.meta.json"
COUNTIES_NAME = "nors_lan.json"
BASINS_NAME = "nors_huvudavrinningsomraden.json"
DETAIL_COUNTIES_NAME = "nors_detalj_lan.json"
MUNICIPALITIES_NAME = "nors_municipalities.json"
DB_NAME = "nors.sqlite3"

SCHEMA_VERSION = "1"

#: Fallback mapping from the aggregated endpoint's short county name to the
#: detail endpoint's ``... Län`` spelling. fetch_nors.py writes the real list
#: to nors_detalj_lan.json; this table is only used when that file is missing.
FALLBACK_DETAIL_COUNTIES = {
    "Blekinge": "Blekinge Län",
    "Dalarna": "Dalarnas Län",
    "Gotland": "Gotlands Län",
    "Gävleborg": "Gävleborgs Län",
    "Halland": "Hallands Län",
    "Jämtland": "Jämtlands Län",
    "Jönköping": "Jönköpings Län",
    "Kalmar": "Kalmar Län",
    "Kronoberg": "Kronobergs Län",
    "Norrbotten": "Norrbottens Län",
    "Skåne": "Skåne Län",
    "Stockholm": "Stockholms Län",
    "Södermanland": "Södermanlands Län",
    "Uppsala": "Uppsala Län",
    "Värmland": "Värmlands Län",
    "Västerbotten": "Västerbottens Län",
    "Västernorrland": "Västernorrlands Län",
    "Västmanland": "Västmanlands Län",
    "Västra Götaland": "Västra Götalands Län",
    "Örebro": "Örebro Län",
    "Östergötland": "Östergötlands Län",
}

LAKE_ID_RE = re.compile(r"^(\d{6}-\d{6})\s+(.*)$")
INDEX_RE = re.compile(r"^\s*([\d.,]+)\s*(?:\(\s*([A-Z]?)\s*\))?\s*$")

SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE county (
    lan        TEXT PRIMARY KEY,
    api_lan    TEXT,
    has_detail INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE drainage_basin (
    haro_nr INTEGER PRIMARY KEY,
    name    TEXT NOT NULL
);

CREATE TABLE status_class (
    code  TEXT PRIMARY KEY,
    label TEXT NOT NULL
);

CREATE TABLE species (
    name      TEXT PRIMARY KEY,
    canonical TEXT NOT NULL,
    n_lakes   INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE species_alias (
    alias     TEXT PRIMARY KEY,
    canonical TEXT NOT NULL
);

CREATE TABLE lake (
    lake_key      TEXT PRIMARY KEY,
    name          TEXT NOT NULL,
    name_folded   TEXT NOT NULL,
    full_name     TEXT NOT NULL UNIQUE,
    county        TEXT NOT NULL REFERENCES county(lan),
    basin_nr      INTEGER NOT NULL REFERENCES drainage_basin(haro_nr),
    basin_name    TEXT NOT NULL,
    eu_cd         TEXT,
    area_ha       REAL,
    max_depth_m   REAL,
    elevation_m   REAL,
    n_sites       INTEGER NOT NULL,
    first_year    INTEGER,
    last_year     INTEGER,
    url           TEXT
);

CREATE TABLE lake_site (
    lake_key             TEXT NOT NULL REFERENCES lake(lake_key) ON DELETE CASCADE,
    lokal                TEXT NOT NULL,
    station_id           INTEGER,
    sweref99_n           INTEGER,
    sweref99_e           INTEGER,
    n_years              INTEGER NOT NULL,
    n_occasions          INTEGER,
    first_year           INTEGER,
    last_year            INTEGER,
    latest_eqr8          REAL,
    eqr8_class           TEXT REFERENCES status_class(code),
    latest_aindex        REAL,
    aindex_class         TEXT REFERENCES status_class(code),
    latest_eindex        REAL,
    eindex_class         TEXT REFERENCES status_class(code),
    npue_total           REAL,
    wpue_total           REAL,
    npue_0_3             REAL,
    npue_3_6             REAL,
    npue_6_12            REAL,
    npue_12_20           REAL,
    npue_20_35           REAL,
    npue_35_50           REAL,
    npue_50_75           REAL,
    npue_75_plus         REAL,
    dominant_species     TEXT,
    dominant_species_pct REAL,
    second_species       TEXT,
    second_species_pct   REAL,
    n_species            INTEGER NOT NULL,
    no_catch             INTEGER NOT NULL,
    roach_lt_100         INTEGER,
    roach_101_110        INTEGER,
    roach_111_120        INTEGER,
    roach_121_130        INTEGER,
    roach_131_140        INTEGER,
    roach_141_150        INTEGER,
    method               TEXT,
    net_type             TEXT,
    years_raw            TEXT,
    eqr8_raw             TEXT,
    n_eqr8               INTEGER NOT NULL,
    eqr8_mapping         TEXT NOT NULL,
    url                  TEXT,
    PRIMARY KEY (lake_key, lokal)
);

CREATE TABLE lake_year (
    lake_key TEXT    NOT NULL,
    lokal    TEXT    NOT NULL,
    year     INTEGER NOT NULL,
    eqr8     REAL,
    PRIMARY KEY (lake_key, lokal, year),
    FOREIGN KEY (lake_key, lokal)
        REFERENCES lake_site(lake_key, lokal) ON DELETE CASCADE
) WITHOUT ROWID;

CREATE TABLE lake_species (
    lake_key TEXT NOT NULL,
    lokal    TEXT NOT NULL,
    species  TEXT NOT NULL,
    PRIMARY KEY (lake_key, lokal, species),
    FOREIGN KEY (lake_key, lokal)
        REFERENCES lake_site(lake_key, lokal) ON DELETE CASCADE
) WITHOUT ROWID;

CREATE TABLE lake_municipality (
    lake_key TEXT NOT NULL REFERENCES lake(lake_key) ON DELETE CASCADE,
    kommun   TEXT NOT NULL,
    lan      TEXT NOT NULL,
    PRIMARY KEY (lake_key, kommun, lan)
) WITHOUT ROWID;

CREATE TABLE nors_cache (
    scope      TEXT NOT NULL,
    scope_key  TEXT NOT NULL,
    kind       TEXT NOT NULL,
    lan        TEXT,
    vatten     TEXT,
    fetched_at TEXT NOT NULL,
    status     TEXT NOT NULL,
    n_rows     INTEGER NOT NULL,
    min_date   TEXT,
    max_date   TEXT,
    sha256     TEXT,
    PRIMARY KEY (scope, scope_key, kind)
);

-- ---------------------------------------------------------------------------
-- Per-lake catch detail, hydrated on demand by nors_core.hydrate_lake().
--
-- One row per net, species, and depth segment. Zero-count rows are stored:
-- they are the evidence that a species was not caught on that net. A pelagic
-- net is split into several depth segments, so the same net number can appear
-- more than once for one species and date. That is data, not a duplicate.
-- ---------------------------------------------------------------------------

CREATE TABLE fangst (
    row_id          INTEGER PRIMARY KEY,
    lake_key        TEXT NOT NULL REFERENCES lake(lake_key) ON DELETE CASCADE,
    lan             TEXT,
    vatten          TEXT,
    lokal           TEXT,
    datum           TEXT,
    year            INTEGER,
    net_number      TEXT,
    net_number_int  INTEGER,
    net_type        TEXT,
    net_code        TEXT,
    species         TEXT,
    depth_from      REAL,
    depth_to        REAL,
    depth_zone      TEXT,
    count           REAL,
    weight_g        REAL,
    content_hash    TEXT
);

CREATE INDEX idx_fangst_lake      ON fangst(lake_key);
CREATE INDEX idx_fangst_year      ON fangst(lake_key, year);
CREATE INDEX idx_fangst_species   ON fangst(species);
CREATE INDEX idx_fangst_depth     ON fangst(depth_zone);
CREATE INDEX idx_fangst_net_type  ON fangst(net_type);

-- ---------------------------------------------------------------------------
-- Individual fish lengths, hydrated on demand. One row per fish. Identical
-- lengths on the same net are legitimate and must never be deduplicated.
-- ---------------------------------------------------------------------------

CREATE TABLE individ (
    row_id      INTEGER PRIMARY KEY,
    lake_key    TEXT NOT NULL REFERENCES lake(lake_key) ON DELETE CASCADE,
    lan         TEXT,
    vatten      TEXT,
    lokal       TEXT,
    datum       TEXT,
    year        INTEGER,
    net_number  INTEGER,
    species     TEXT,
    length_mm   REAL
);

CREATE INDEX idx_individ_lake    ON individ(lake_key);
CREATE INDEX idx_individ_year    ON individ(lake_key, year);
CREATE INDEX idx_individ_species ON individ(species);
CREATE INDEX idx_individ_length  ON individ(length_mm);

--: The field dictionary behind list_fields(). Same column names can exist in
--: more than one scope, so the key is (name, scope).
CREATE TABLE nors_field (
    name     TEXT NOT NULL,
    scope    TEXT NOT NULL,
    sql_type TEXT NOT NULL,
    label_sv TEXT,
    label_en TEXT,
    unit     TEXT,
    note     TEXT,
    PRIMARY KEY (name, scope)
);

CREATE INDEX idx_lake_name       ON lake(name_folded);
CREATE INDEX idx_lake_county     ON lake(county);
CREATE INDEX idx_lake_basin      ON lake(basin_nr);
CREATE INDEX idx_site_lake       ON lake_site(lake_key);
CREATE INDEX idx_site_eqr8       ON lake_site(eqr8_class);
CREATE INDEX idx_site_last_year  ON lake_site(last_year);
CREATE INDEX idx_year_year       ON lake_year(year);
CREATE INDEX idx_species_name    ON lake_species(species);
CREATE INDEX idx_municipality    ON lake_municipality(kommun);

CREATE VIEW v_lake_overview AS
SELECT l.lake_key,
       l.name,
       l.full_name,
       l.county,
       l.basin_nr,
       l.basin_name,
       l.area_ha,
       l.max_depth_m,
       l.elevation_m,
       l.n_sites,
       MIN(s.first_year) AS first_year,
       MAX(s.last_year)  AS last_year,
       COUNT(s.lokal)    AS n_site_rows,
       SUM(CASE WHEN s.latest_eqr8 IS NOT NULL THEN 1 ELSE 0 END) AS n_sites_with_eqr8
FROM lake l
JOIN lake_site s ON s.lake_key = l.lake_key
GROUP BY l.lake_key;

CREATE VIEW v_species AS
SELECT sp.name,
       sp.canonical,
       sp.n_lakes,
       (SELECT GROUP_CONCAT(sa.alias, ', ')
          FROM species_alias sa
         WHERE sa.canonical = sp.name) AS aliases
FROM species sp;

CREATE VIEW v_lake_year AS
SELECT y.lake_key,
       l.name AS lake_name,
       y.lokal,
       y.year,
       y.eqr8,
       s.eqr8_mapping
FROM lake_year y
JOIN lake l ON l.lake_key = y.lake_key
JOIN lake_site s ON s.lake_key = y.lake_key AND s.lokal = y.lokal;
"""


# ---------------------------------------------------------------------------
# Parsing helpers
# ---------------------------------------------------------------------------


def as_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(float(str(value).replace(",", ".")))
    except (TypeError, ValueError):
        return None


def as_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(str(value).replace(",", ".").strip())
    except (TypeError, ValueError):
        return None


def split_list(raw: Any) -> list[str]:
    if not raw:
        return []
    return [
        part.strip()
        for part in str(raw).replace(";", ",").split(",")
        if part.strip()
    ]


def parse_index(raw: Any) -> tuple[float | None, str | None]:
    """Parse ``0,39 (M)``, ``0.39``, or a blank into value and class."""
    text = str(raw or "").strip()
    if not text:
        return None, None
    match = INDEX_RE.match(text)
    if not match:
        raise ValueError(f"unrecognized index value: {text!r}")
    value = as_float(match.group(1))
    code = match.group(2) or None
    if code is not None and code not in {c for c, _ in STATUS_CLASSES}:
        raise ValueError(f"unknown status class {code!r} in {text!r}")
    return value, code


def parse_lake_identity(sjo: Any) -> tuple[str, str]:
    text = str(sjo or "").strip()
    match = LAKE_ID_RE.match(text)
    if not match:
        raise ValueError(f"lake name has no coordinate id: {text!r}")
    return match.group(1), match.group(2).strip()


def _row_value(record: dict[str, Any], *names: str) -> Any:
    for name in names:
        if name in record and record[name] not in (None, ""):
            return record[name]
    return None


def _basin_rows(basins: list[dict[str, Any]]) -> dict[int, str]:
    names: dict[int, str] = {}
    for basin in basins:
        code = as_int(_row_value(basin, "haroNr", "hflodomr"))
        name = _row_value(basin, "haro", "huvudflodomrade", "huvudflodområde")
        if code is not None and name:
            names[code] = str(name).strip()
    return names


def _detail_county_map(
    counties: list[str], detail_counties: list[str] | None
) -> dict[str, str | None]:
    """Map short aggregate county names to detail ``... Län`` names."""
    detail = list(detail_counties or [])
    mapping: dict[str, str | None] = {}
    for county in counties:
        if county == "NORGE":
            mapping[county] = None
            continue
        candidates = [name for name in detail if name.startswith(county)]
        if len(candidates) == 1:
            mapping[county] = candidates[0]
        else:
            mapping[county] = FALLBACK_DETAIL_COUNTIES.get(county)
    return mapping


# ---------------------------------------------------------------------------
# Build
# ---------------------------------------------------------------------------


def build_database(
    report: list[dict[str, Any]],
    counties: list[str],
    basins: list[dict[str, Any]],
    db_path: Path,
    source_sha: str,
    *,
    detail_counties: list[str] | None = None,
    municipalities: dict[str, dict[str, list[str]]] | None = None,
    snapshot_fetched_at: str | None = None,
) -> None:
    """Build the NORS database from one aggregated snapshot."""
    if not report:
        raise ValueError("the NORS report is empty")

    basin_names = _basin_rows(basins)
    for record in report:
        code = as_int(record.get("haroNr"))
        name = str(record.get("haro") or "").strip()
        if code is not None and code not in basin_names and name:
            basin_names[code] = name

    county_names = sorted(
        {str(name) for name in counties if str(name).strip()}
        | {str(record.get("län") or "").strip() for record in report}
    )
    if any(not name for name in county_names):
        raise ValueError("empty county name in source data")

    detail_map = _detail_county_map(county_names, detail_counties)

    # Group rows by water body so metadata can be checked once per lake.
    by_lake: dict[str, list[dict[str, Any]]] = {}
    for record in report:
        lake_key, _ = parse_lake_identity(record.get("sjö"))
        by_lake.setdefault(lake_key, []).append(record)

    # Validate metadata that must agree across a lake's sub-sites.
    for lake_key, records in by_lake.items():
        for field in ("län", "haroNr", "area", "maxDjup", "höH", "url"):
            values = {record.get(field) for record in records}
            if len(values) > 1:
                raise ValueError(
                    f"lake {lake_key} has inconsistent {field}: {values!r}"
                )

    sites: list[tuple] = []
    years: list[tuple] = []
    species_rows: list[tuple] = []
    lake_rows: list[tuple] = []
    raw_species_lakes: dict[str, set[str]] = {}

    for lake_key, records in sorted(by_lake.items()):
        first = records[0]
        _, lake_name = parse_lake_identity(first.get("sjö"))
        full_name = str(first.get("sjö")).strip()
        county = str(first.get("län") or "").strip()
        basin_nr = as_int(first.get("haroNr"))
        if basin_nr is None:
            raise ValueError(f"lake {lake_key} has no haroNr")
        basin_name = basin_names.get(basin_nr, "")
        if not basin_name:
            raise ValueError(f"lake {lake_key} has no basin name")

        site_first = min(
            as_int(record.get("förstaFiskeår")) or 9999 for record in records
        )
        site_last = max(
            as_int(record.get("senasteFiskeår")) or 0 for record in records
        )
        lake_rows.append((
            lake_key,
            lake_name,
            lake_name.casefold(),
            full_name,
            county,
            basin_nr,
            basin_name,
            str(first.get("eU_CD") or "").strip() or None,
            as_float(first.get("area")),
            as_float(first.get("maxDjup")),
            as_float(first.get("höH")),
            len(records),
            site_first if site_first != 9999 else None,
            site_last if site_last else None,
            str(first.get("url") or "").strip() or None,
        ))

        for record in records:
            lokal = str(record.get("lokal") or "").strip()
            year_list = [int(year) for year in split_list(record.get("allaFiskeår"))]
            if not year_list:
                raise ValueError(f"lake {lake_key} / {lokal!r} has no fishing year")

            eqr8_values = split_list(record.get("allaEQR8"))
            eqr8_numeric = [as_float(value) for value in eqr8_values]
            if any(value is None for value in eqr8_numeric):
                raise ValueError(
                    f"lake {lake_key} / {lokal!r} has an unparseable EQR8 value"
                )
            eqr8_complete = len(eqr8_numeric) == len(year_list)

            latest_eqr8, eqr8_class = parse_index(record.get("eqR8"))
            latest_aindex, aindex_class = parse_index(record.get("aindexW5"))
            latest_eindex, eindex_class = parse_index(record.get("eindexW3"))

            raw_species = split_list(record.get("fångadeArter"))
            no_catch = 1 if raw_species == ["Ingen fångst"] else 0
            species_names = [name for name in raw_species if name != "Ingen fångst"]

            for name in species_names:
                species_rows.append((lake_key, lokal, name))
                raw_species_lakes.setdefault(name, set()).add(lake_key)

            sites.append((
                lake_key,
                lokal,
                as_int(record.get("nationelltÖvervakningsstationsID")),
                as_int(record.get("sweref99N")),
                as_int(record.get("sweref99E")),
                len(year_list),
                as_int(record.get("antalFisken")),
                as_int(record.get("förstaFiskeår")),
                as_int(record.get("senasteFiskeår")),
                latest_eqr8,
                eqr8_class,
                latest_aindex,
                aindex_class,
                latest_eindex,
                eindex_class,
                as_float(record.get("npueTot")),
                as_float(record.get("wpueTot")),
                as_float(record.get("npue_3")),
                as_float(record.get("npue3_6")),
                as_float(record.get("npue6_12")),
                as_float(record.get("npue12_20")),
                as_float(record.get("npue20_35")),
                as_float(record.get("npue35_50")),
                as_float(record.get("npue50_75")),
                as_float(record.get("npue75_")),
                str(record.get("vanlArt") or "").strip() or None,
                as_float(record.get("vanlArtWProc")),
                str(record.get("nästVanlArt") or "").strip() or None,
                as_float(record.get("nästVanlArtWProc")),
                len(species_names),
                no_catch,
                as_int(record.get("nMört_100")),
                as_int(record.get("nMört101_110")),
                as_int(record.get("nMört111_120")),
                as_int(record.get("nMört121_130")),
                as_int(record.get("nMört131_140")),
                as_int(record.get("nMört141_150")),
                str(record.get("senasteMetod") or "").strip() or None,
                str(record.get("bNätTyp") or "").strip() or None,
                ", ".join(str(year) for year in year_list),
                ", ".join(str(value) for value in eqr8_values),
                len(eqr8_numeric),
                "complete" if eqr8_complete else "unknown",
                str(record.get("url") or "").strip() or None,
            ))

            for index, year in enumerate(year_list):
                years.append((
                    lake_key,
                    lokal,
                    year,
                    eqr8_numeric[index] if eqr8_complete else None,
                ))

    # Species dictionary: one canonical row per canonical name.
    canonical_lakes: dict[str, set[str]] = {}
    for raw, lake_keys in raw_species_lakes.items():
        canonical = canonical_species(raw)
        canonical_lakes.setdefault(canonical, set()).update(lake_keys)
    for raw, canonical in SPECIES_ALIASES.items():
        canonical_lakes.setdefault(canonical, set())

    species_dict = [
        (canonical, canonical, len(lake_keys))
        for canonical, lake_keys in sorted(canonical_lakes.items())
    ]
    for raw in raw_species_lakes:
        canonical = canonical_species(raw)
        if raw != canonical:
            species_dict.append((raw, canonical, len(raw_species_lakes[raw])))
    # Remove duplicate raw rows if a raw name is also a canonical name.
    deduped_species: dict[str, tuple] = {}
    for row in species_dict:
        deduped_species[row[0]] = row
    species_dict = sorted(deduped_species.values(), key=lambda row: row[0])

    alias_rows = [(raw, canonical) for raw, canonical in SPECIES_ALIASES.items()]
    for raw in raw_species_lakes:
        canonical = canonical_species(raw)
        if raw != canonical:
            alias_rows.append((raw, canonical))

    municipality_rows: list[tuple] = []
    if municipalities:
        full_to_key = {
            str(record.get("sjö")).strip(): parse_lake_identity(record.get("sjö"))[0]
            for record in report
        }
        api_to_lan = {api: lan for lan, api in detail_map.items() if api}
        for api_lan, kommuner in municipalities.items():
            lan = api_to_lan.get(api_lan, api_lan)
            for kommun, waters in kommuner.items():
                for water in waters:
                    lake_key = full_to_key.get(str(water).strip())
                    if lake_key:
                        municipality_rows.append((lake_key, str(kommun), lan))
        municipality_rows = sorted(set(municipality_rows))

    # ------------------------------------------------------------------
    # Write
    # ------------------------------------------------------------------
    tmp_path = db_path.with_name(db_path.name + ".tmp")
    if tmp_path.exists():
        tmp_path.unlink()

    connection = sqlite3.connect(tmp_path)
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.executescript(SCHEMA)

        connection.executemany(
            "INSERT INTO status_class(code, label) VALUES (?, ?)",
            STATUS_CLASSES,
        )
        connection.executemany(
            "INSERT INTO county(lan, api_lan, has_detail) VALUES (?, ?, ?)",
            [
                (lan, detail_map.get(lan), 1 if detail_map.get(lan) else 0)
                for lan in county_names
            ],
        )
        connection.executemany(
            "INSERT INTO drainage_basin(haro_nr, name) VALUES (?, ?)",
            sorted(basin_names.items()),
        )
        connection.executemany(
            "INSERT INTO species(name, canonical, n_lakes) VALUES (?, ?, ?)",
            species_dict,
        )
        connection.executemany(
            "INSERT OR IGNORE INTO species_alias(alias, canonical) VALUES (?, ?)",
            sorted(set(alias_rows)),
        )
        connection.executemany(
            "INSERT INTO nors_field(name, scope, sql_type, label_sv, label_en, "
            "unit, note) VALUES (?, ?, ?, ?, ?, ?, ?)",
            FIELD_ROWS,
        )

        connection.executemany(
            """
            INSERT INTO lake (
                lake_key, name, name_folded, full_name, county, basin_nr,
                basin_name, eu_cd, area_ha, max_depth_m, elevation_m, n_sites,
                first_year, last_year, url
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            lake_rows,
        )

        site_columns = (
            "lake_key, lokal, station_id, sweref99_n, sweref99_e, "
            "n_years, n_occasions, first_year, last_year, "
            "latest_eqr8, eqr8_class, latest_aindex, aindex_class, "
            "latest_eindex, eindex_class, npue_total, wpue_total, "
            "npue_0_3, npue_3_6, npue_6_12, npue_12_20, "
            "npue_20_35, npue_35_50, npue_50_75, npue_75_plus, "
            "dominant_species, dominant_species_pct, "
            "second_species, second_species_pct, n_species, no_catch, "
            "roach_lt_100, roach_101_110, roach_111_120, roach_121_130, "
            "roach_131_140, roach_141_150, method, net_type, "
            "years_raw, eqr8_raw, n_eqr8, eqr8_mapping, url"
        )
        site_placeholder_count = len(site_columns.split(","))
        connection.executemany(
            f"INSERT INTO lake_site ({site_columns}) VALUES "
            f"({','.join('?' * site_placeholder_count)})",
            sites,
        )
        connection.executemany(
            "INSERT INTO lake_year(lake_key, lokal, year, eqr8) "
            "VALUES (?, ?, ?, ?)",
            years,
        )
        connection.executemany(
            "INSERT INTO lake_species(lake_key, lokal, species) "
            "VALUES (?, ?, ?)",
            species_rows,
        )
        if municipality_rows:
            connection.executemany(
                "INSERT INTO lake_municipality(lake_key, kommun, lan) "
                "VALUES (?, ?, ?)",
                municipality_rows,
            )

        connection.executemany(
            "INSERT INTO meta(key, value) VALUES (?, ?)",
            [
                ("schema_version", SCHEMA_VERSION),
                ("source", f"DVFisk API {REPORT_NAME}"),
                ("source_sha256", source_sha),
                ("snapshot_fetched_at", snapshot_fetched_at or ""),
                ("built_at", utc_now()),
                ("lake_count", str(len(lake_rows))),
                ("lake_site_count", str(len(sites))),
                ("lake_year_count", str(len(years))),
                ("lake_species_count", str(len(species_rows))),
                ("species_count", str(len(species_dict))),
                ("county_count", str(len(county_names))),
                ("basin_count", str(len(basin_names))),
                ("municipality_count", str(len(municipality_rows))),
                (
                    "eqr8_count",
                    str(sum(1 for site in sites if site[9] is not None)),
                ),
            ],
        )

        connection.commit()

        checks = {
            "lake": len(lake_rows),
            "lake_site": len(sites),
            "lake_year": len(years),
            "lake_species": len(species_rows),
            "species": len(species_dict),
            "county": len(county_names),
            "drainage_basin": len(basin_names),
            "nors_field": len(FIELD_ROWS),
            "lake_municipality": len(municipality_rows),
            "nors_cache": 0,
            "fangst": 0,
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

    # WAL lets readers keep working while hydrate_lake() writes.
    connection = sqlite3.connect(db_path)
    try:
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        connection.close()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def load_json(path: Path) -> Any:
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


def load_reference(path: Path, fallback: Any) -> Any:
    return load_json(path) if path.exists() else fallback


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=dataset_data_dir("nors"),
        help="Directory holding the JSON snapshot (default: data/nors)",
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
            f"error: {report_path} not found; run "
            "'python3 -m datasets.nors.fetch_nors' first",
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
            sorted({str(record.get("län") or "").strip() for record in report}),
        )
        basins = load_reference(data_dir / BASINS_NAME, [])
        detail_counties = load_reference(data_dir / DETAIL_COUNTIES_NAME, None)
        municipalities = load_reference(data_dir / MUNICIPALITIES_NAME, None)

        build_database(
            report,
            counties,
            basins,
            db_path,
            source_sha,
            detail_counties=detail_counties,
            municipalities=municipalities,
            snapshot_fetched_at=snapshot_fetched_at,
        )
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    print(f"Built {db_path}")
    print(f"  lakes       {len({parse_lake_identity(r.get('sjö'))[0] for r in report}):,}")
    print(f"  sites       {len(report):,}")
    connection = sqlite3.connect(db_path)
    try:
        for table in ("lake_year", "lake_species", "species", "county", "drainage_basin"):
            count = connection.execute(
                f"SELECT COUNT(*) FROM {table}"
            ).fetchone()[0]
            print(f"  {table:<15} {count:,}")
        eqr8 = connection.execute(
            "SELECT COUNT(*) FROM lake_site WHERE latest_eqr8 IS NOT NULL"
        ).fetchone()[0]
        municipalities = connection.execute(
            "SELECT COUNT(*) FROM lake_municipality"
        ).fetchone()[0]
        print(f"  latest EQR8     {eqr8:,}")
        print(f"  municipality    {municipalities:,}")
    finally:
        connection.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
