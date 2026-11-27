"""Tests for the NORS core layer and the schema it depends on.

Run with:

    python3 -m unittest discover -s tests -v

The hydration tests use a stubbed DVFisk client and a temporary database, so
they need no network and do not touch ``data/``. The snapshot tests run
against the real database and skip when it has not been built.
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from datasets.nors import build_db  # noqa: E402
from datasets.nors import nors_core as core  # noqa: E402

REAL_DB = REPO / "data" / "nors" / "nors.sqlite3"

COUNTIES = ["Kalmar", "Kronoberg", "Värmland", "Västra Götaland", "NORGE"]
BASINS = [
    {"haroNr": 75000, "haro": "Alsterån"},
    {"haroNr": 85000, "haro": "Mieån"},
    {"haroNr": 108000, "haro": "Göta älv"},
    {"haroNr": 1000, "haro": "Torneälven"},
]
DETAIL_COUNTIES = [
    "Kalmar Län",
    "Kronobergs Län",
    "Värmlands Län",
    "Västra Götalands Län",
]


def _record(
    *,
    lake: str,
    county: str,
    basin: int,
    basin_name: str,
    years: str,
    eqr8: str,
    latest_eqr8: str,
    species: str,
    lokal: str = "Hela sjön",
    method: str = "Stand",
    area: float = 100.0,
    depth: float = 10.0,
    npue: float = 11.85,
    wpue: float = 666.98,
    station: int = 1,
    north: int = 1000,
    east: int = 2000,
) -> dict:
    return {
        "län": county,
        "haroNr": basin,
        "haro": basin_name,
        "nationelltÖvervakningsstationsID": station,
        "eU_CD": f"SE{lake.split()[0]}",
        "sjö": lake,
        "lokal": lokal,
        "sweref99N": north,
        "sweref99E": east,
        "area": area,
        "maxDjup": depth,
        "höH": 50,
        "antalFisken": len([item for item in years.split(",") if item.strip()]),
        "fångadeArter": species,
        "förstaFiskeår": int(years.split(",")[0]),
        "senasteFiskeår": int(years.split(",")[-1]),
        "allaFiskeår": years,
        "allaEQR8": eqr8,
        "senasteMetod": method,
        "bNätTyp": "Bnord12",
        "npueTot": npue,
        "wpueTot": wpue,
        "vanlArt": "Abborre",
        "vanlArtWProc": 39.5,
        "nästVanlArt": "Mört",
        "nästVanlArtWProc": 19.8,
        "eqR8": latest_eqr8,
        "aindexW5": "0,37 (H)",
        "eindexW3": "0,52 (H)",
        "nMört_100": 3,
        "nMört101_110": 1,
        "nMört111_120": 1,
        "nMört121_130": 2,
        "nMört131_140": 3,
        "nMört141_150": 1,
        "npue_3": 25.8,
        "npue3_6": 19.6,
        "npue6_12": 1.5,
        "npue12_20": 0.5,
        "npue20_35": 0.0,
        "npue35_50": 0.0,
        "npue50_75": 0.0,
        "npue75_": 0.0,
        "url": f"http://example/{lake.split()[0]}",
    }


REPORT = [
    _record(
        lake="631706-151419 Allgunnen",
        county="Kalmar",
        basin=75000,
        basin_name="Alsterån",
        years="1996,1999,2003,2010,2016,2022",
        eqr8="0.48,0.56,0.40,0.47,0.45,0.39",
        latest_eqr8="0,39 (M)",
        species="Abborre,Gers,Benlöja,Mört",
    ),
    _record(
        lake="625881-143651 Stensjön",
        county="Kronoberg",
        basin=85000,
        basin_name="Mieån",
        years="2003,2010,2026",
        eqr8="0.60",
        latest_eqr8="0,60 (G)",
        species="Abborre,Gädda",
        station=2,
    ),
    _record(
        lake="660000-140000 Stensjön",
        county="Värmland",
        basin=108000,
        basin_name="Göta älv",
        years="1980,1998",
        eqr8=" ",
        latest_eqr8=" ",
        species="Mört",
        method="Oklas",
        station=3,
    ),
    _record(
        lake="649029-145550 Vättern",
        county="Västra Götaland",
        basin=108000,
        basin_name="Göta älv",
        years="2005,2026",
        eqr8="0.50,0.51",
        latest_eqr8="0,51 (G)",
        species="Abborre,Siklöja",
        lokal="Fingals",
        station=4,
        north=1000,
        east=2000,
    ),
    _record(
        lake="649029-145550 Vättern",
        county="Västra Götaland",
        basin=108000,
        basin_name="Göta älv",
        years="2005,2026",
        eqr8="0.50,0.51",
        latest_eqr8="0,51 (G)",
        species="Abborre,Siklöja",
        lokal="Norrgrundet",
        station=5,
        north=1100,
        east=2100,
    ),
    _record(
        lake="653700-125254 Hosjö",
        county="NORGE",
        basin=1000,
        basin_name="Torneälven",
        years="2020",
        eqr8=" ",
        latest_eqr8=" ",
        species="Abborre",
        station=6,
    ),
]

MUNICIPALITIES = {
    "Kalmar Län": {"Nybro": ["631706-151419 Allgunnen"]},
    "Kronobergs Län": {"Växjö": ["625881-143651 Stensjön"]},
}


def make_database(
    directory: Path, *, municipalities: dict | None = None
) -> Path:
    path = directory / "test.sqlite3"
    build_db.build_database(
        REPORT,
        COUNTIES,
        BASINS,
        path,
        "test-sha",
        detail_counties=DETAIL_COUNTIES,
        municipalities=municipalities,
        snapshot_fetched_at="2026-01-01T00:00:00Z",
    )
    return path


# ---------------------------------------------------------------------------
# Stub detail client
# ---------------------------------------------------------------------------

FANGST_ROWS = [
    # Two benthic nets. Every species appears on every net, including zeros.
    {
        "län": "Kalmar Län",
        "vatten": "631706-151419 Allgunnen",
        "datum": "2022-07-03",
        "lokal": "Hela sjön",
        "nätnummer": "1",
        "b_P": "B",
        "nätkod": "Bnord12",
        "art": "Abborre",
        "djup1": 1.0,
        "djup2": 2.0,
        "djupzon": "<3 m",
        "antal": 10,
        "vikt": 500.0,
    },
    {
        "län": "Kalmar Län",
        "vatten": "631706-151419 Allgunnen",
        "datum": "2022-07-03",
        "lokal": "Hela sjön",
        "nätnummer": "1",
        "b_P": "B",
        "nätkod": "Bnord12",
        "art": "Mört",
        "djup1": 1.0,
        "djup2": 2.0,
        "djupzon": "<3 m",
        "antal": 5,
        "vikt": 250.0,
    },
    {
        "län": "Kalmar Län",
        "vatten": "631706-151419 Allgunnen",
        "datum": "2022-07-03",
        "lokal": "Hela sjön",
        "nätnummer": "1",
        "b_P": "B",
        "nätkod": "Bnord12",
        "art": "Gärs",
        "djup1": 1.0,
        "djup2": 2.0,
        "djupzon": "<3 m",
        "antal": 2,
        "vikt": 20.0,
    },
    {
        "län": "Kalmar Län",
        "vatten": "631706-151419 Allgunnen",
        "datum": "2022-07-03",
        "lokal": "Hela sjön",
        "nätnummer": "2",
        "b_P": "B",
        "nätkod": "Bnord12",
        "art": "Abborre",
        "djup1": 2.0,
        "djup2": 3.0,
        "djupzon": "<3 m",
        "antal": 5,
        "vikt": 250.0,
    },
    {
        "län": "Kalmar Län",
        "vatten": "631706-151419 Allgunnen",
        "datum": "2022-07-03",
        "lokal": "Hela sjön",
        "nätnummer": "2",
        "b_P": "B",
        "nätkod": "Bnord12",
        "art": "Mört",
        "djup1": 2.0,
        "djup2": 3.0,
        "djupzon": "<3 m",
        "antal": 0,
        "vikt": 0.0,
    },
    {
        "län": "Kalmar Län",
        "vatten": "631706-151419 Allgunnen",
        "datum": "2022-07-03",
        "lokal": "Hela sjön",
        "nätnummer": "2",
        "b_P": "B",
        "nätkod": "Bnord12",
        "art": "Gärs",
        "djup1": 2.0,
        "djup2": 3.0,
        "djupzon": "<3 m",
        "antal": 0,
        "vikt": 0.0,
    },
    # One pelagic net split into two depth segments: same net number and
    # species, different depth. Both rows must be kept.
    {
        "län": "Kalmar Län",
        "vatten": "631706-151419 Allgunnen",
        "datum": "2022-07-03",
        "lokal": "Hela sjön",
        "nätnummer": "201",
        "b_P": "P",
        "nätkod": "Pnord11",
        "art": "Abborre",
        "djup1": 0.0,
        "djup2": 3.0,
        "djupzon": "0-6 m",
        "antal": 3,
        "vikt": 150.0,
    },
    {
        "län": "Kalmar Län",
        "vatten": "631706-151419 Allgunnen",
        "datum": "2022-07-03",
        "lokal": "Hela sjön",
        "nätnummer": "201",
        "b_P": "P",
        "nätkod": "Pnord11",
        "art": "Abborre",
        "djup1": 3.0,
        "djup2": 6.0,
        "djupzon": "0-6 m",
        "antal": 2,
        "vikt": 100.0,
    },
]

INDIVID_ROWS = [
    {
        "län": "Kalmar Län",
        "vatten": "631706-151419 Allgunnen",
        "datum": "2022-07-03",
        "lokal": "Hela sjön",
        "nätnummer": 1,
        "art": "Abborre",
        "längd": 100,
    },
    {
        "län": "Kalmar Län",
        "vatten": "631706-151419 Allgunnen",
        "datum": "2022-07-03",
        "lokal": "Hela sjön",
        "nätnummer": 1,
        "art": "Abborre",
        "längd": 110,
    },
    {
        "län": "Kalmar Län",
        "vatten": "631706-151419 Allgunnen",
        "datum": "2022-07-03",
        "lokal": "Hela sjön",
        "nätnummer": 1,
        "art": "Abborre",
        "längd": 120,
    },
    # Identical length on the same net is a second real fish, not a duplicate.
    {
        "län": "Kalmar Län",
        "vatten": "631706-151419 Allgunnen",
        "datum": "2022-07-03",
        "lokal": "Hela sjön",
        "nätnummer": 1,
        "art": "Abborre",
        "längd": 120,
    },
    {
        "län": "Kalmar Län",
        "vatten": "631706-151419 Allgunnen",
        "datum": "2022-07-03",
        "lokal": "Hela sjön",
        "nätnummer": 2,
        "art": "Abborre",
        "längd": 90,
    },
    {
        "län": "Kalmar Län",
        "vatten": "631706-151419 Allgunnen",
        "datum": "2022-07-03",
        "lokal": "Hela sjön",
        "nätnummer": 1,
        "art": "Mört",
        "längd": 150,
    },
    {
        "län": "Kalmar Län",
        "vatten": "631706-151419 Allgunnen",
        "datum": "2022-07-03",
        "lokal": "Hela sjön",
        "nätnummer": 2,
        "art": "Mört",
        "längd": 160,
    },
    {
        "län": "Kalmar Län",
        "vatten": "631706-151419 Allgunnen",
        "datum": "2022-07-03",
        "lokal": "Hela sjön",
        "nätnummer": 1,
        "art": "Gärs",
        "längd": 70,
    },
]


class StubClient:
    """Stands in for DVFiskClient: counts downloads, never touches the network."""

    calls: list[tuple[str, str, str | None]] = []
    fangst_payload: list[dict] = FANGST_ROWS
    individ_payload: list[dict] = INDIVID_ROWS
    delay: float = 0.0

    def __init__(self, *args, **kwargs) -> None:
        pass

    def __enter__(self) -> "StubClient":
        return self

    def __exit__(self, *exc: object) -> bool:
        return False

    def get_nors_fangst_report(self, *, county=None, municipality=None, lake=None):
        StubClient.calls.append(("fangst", county, lake))
        if StubClient.delay:
            time.sleep(StubClient.delay)
        return [dict(row) for row in StubClient.fangst_payload]

    def get_nors_individ_report(self, *, county=None, municipality=None, lake=None):
        StubClient.calls.append(("individ", county, lake))
        if StubClient.delay:
            time.sleep(StubClient.delay)
        return [dict(row) for row in StubClient.individ_payload]


class TempDatabaseTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.db = make_database(self.dir, municipalities=MUNICIPALITIES)
        self.original_client = core.DVFiskClient
        core.DVFiskClient = StubClient  # type: ignore[assignment]
        StubClient.calls = []
        StubClient.delay = 0.0
        StubClient.fangst_payload = FANGST_ROWS
        StubClient.individ_payload = INDIVID_ROWS

    def tearDown(self) -> None:
        core.DVFiskClient = self.original_client  # type: ignore[assignment]
        StubClient.delay = 0.0
        self.tmp.cleanup()


class BuildTests(TempDatabaseTest):
    def test_counts_and_grain(self) -> None:
        with core.open_db(self.db) as connection:
            info = core.snapshot_info(connection)
            self.assertEqual(info["row_counts"]["lake"], 5)
            self.assertEqual(info["row_counts"]["lake_site"], 6)
            self.assertEqual(info["row_counts"]["county"], 5)
            self.assertEqual(info["row_counts"]["drainage_basin"], 4)
            self.assertEqual(info["eqr8"]["with_latest"], 4)
            self.assertEqual(info["row_counts"]["lake_municipality"], 2)

    def test_multi_site_lake_has_several_rows(self) -> None:
        with core.open_db(self.db) as connection:
            lake = core.get_lake(connection, lake_key="649029-145550")
        self.assertEqual(lake["lake"]["n_sites"], 2)
        self.assertEqual({site["lokal"] for site in lake["sites"]}, {
            "Fingals",
            "Norrgrundet",
        })

    def test_unknown_schema_is_refused(self) -> None:
        connection = sqlite3.connect(self.db)
        connection.execute(
            "UPDATE meta SET value = '99' WHERE key = 'schema_version'"
        )
        connection.commit()
        connection.close()
        with self.assertRaises(core.NorsSchemaMismatch):
            core.open_db(self.db).__enter__()


class ResolveTests(TempDatabaseTest):
    def test_ambiguous_lake_name(self) -> None:
        with core.open_db(self.db) as connection:
            result = core.resolve_name(connection, "Stensjön")
        self.assertTrue(result["exact"])
        self.assertTrue(result["ambiguous"])
        self.assertEqual(result["kinds"]["lake"], 2)
        self.assertEqual(
            {match["county"] for match in result["exact_matches"]},
            {"Kronoberg", "Värmland"},
        )

    def test_species_alias_resolves_to_canonical(self) -> None:
        with core.open_db(self.db) as connection:
            result = core.resolve_name(connection, "Gers")
        self.assertTrue(result["exact"])
        self.assertEqual(result["exact_matches"][0]["name"], "Gärs")

    def test_county_accepts_detail_spelling(self) -> None:
        with core.open_db(self.db) as connection:
            result = core.resolve_name(connection, "Kalmar Län")
        self.assertTrue(result["exact"])
        self.assertEqual(result["exact_matches"][0]["name"], "Kalmar")

    def test_near_name_is_suggested(self) -> None:
        with core.open_db(self.db) as connection:
            result = core.resolve_name(connection, "Allgunn")
        self.assertFalse(result["exact"])
        self.assertIn(
            "Allgunnen",
            {suggestion.get("name") for suggestion in result["suggestions"]},
        )

    def test_site_kind_is_explicit(self) -> None:
        with core.open_db(self.db) as connection:
            result = core.resolve_name(connection, "Fingals", kind="site")
        self.assertTrue(result["exact"])
        self.assertEqual(result["exact_matches"][0]["lake_key"], "649029-145550")


class QueryTests(TempDatabaseTest):
    def test_find_lakes_by_county(self) -> None:
        with core.open_db(self.db) as connection:
            result = core.find_lakes(connection, county="Kalmar")
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["lakes"][0]["name"], "Allgunnen")

    def test_find_lakes_by_species_alias(self) -> None:
        with core.open_db(self.db) as connection:
            by_canonical = core.find_lakes(connection, species="Gärs")
            by_alias = core.find_lakes(connection, species="Gers")
        self.assertEqual(by_canonical["total"], 1)
        self.assertEqual(by_alias["total"], 1)
        self.assertEqual(by_canonical["lakes"][0]["lake_key"], "631706-151419")

    def test_find_lakes_by_municipality(self) -> None:
        with core.open_db(self.db) as connection:
            result = core.find_lakes(connection, municipality="Nybro")
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["lakes"][0]["name"], "Allgunnen")

    def test_municipality_without_mapping_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            db = make_database(Path(directory))
            with core.open_db(db) as connection:
                with self.assertRaises(core.NorsUnavailable):
                    core.find_lakes(connection, municipality="Nybro")

    def test_find_lakes_without_eqr8(self) -> None:
        with core.open_db(self.db) as connection:
            result = core.find_lakes(connection, has_eqr8=False)
        self.assertEqual(result["lake_total"], 2)  # Stensjön (Värmland) and Hosjö

    def test_get_lake_returns_years_and_species(self) -> None:
        with core.open_db(self.db) as connection:
            lake = core.get_lake(connection, lake_key="631706-151419")
        site = lake["sites"][0]
        self.assertEqual(site["years"], [1996, 1999, 2003, 2010, 2016, 2022])
        self.assertIn("Abborre", site["species"])
        self.assertEqual(site["eqr8_mapping"], "complete")

    def test_lake_series_maps_complete_eqr8(self) -> None:
        with core.open_db(self.db) as connection:
            series = core.lake_series(connection, lake_key="631706-151419")
        self.assertEqual(series["eqr8_mapping"], "complete")
        self.assertEqual(len(series["rows"]), 6)
        self.assertEqual(series["rows"][-1]["eqr8"], 0.39)
        self.assertTrue(series["rows"][-1]["eqr8_available"])

    def test_lake_series_does_not_invent_incomplete_eqr8(self) -> None:
        with core.open_db(self.db) as connection:
            series = core.lake_series(connection, lake_key="625881-143651")
        self.assertEqual(series["eqr8_mapping"], "unknown")
        self.assertTrue(all(row["eqr8"] is None for row in series["rows"]))
        self.assertIsNotNone(series["eqr8_note"])

    def test_multi_site_series_does_not_pick_one_eqr8(self) -> None:
        with core.open_db(self.db) as connection:
            series = core.lake_series(connection, lake_key="649029-145550")
        self.assertTrue(all(row["eqr8"] is None for row in series["rows"]))
        self.assertEqual(series["rows"][0]["n_eqr8_sites"], 2)
        self.assertIn("sub-sites", series["eqr8_note"])


class HydrationTests(TempDatabaseTest):
    def test_hydrate_stores_fangst_and_individ(self) -> None:
        result = core.hydrate_lake(
            "631706-151419", include_individ=True, db_path=self.db
        )
        self.assertFalse(result["cached"])
        self.assertEqual(result["fangst"]["n_rows"], len(FANGST_ROWS))
        self.assertEqual(result["individ"]["n_rows"], len(INDIVID_ROWS))
        self.assertEqual(StubClient.calls[0][1], "Kalmar Län")
        with core.open_db(self.db) as connection:
            self.assertEqual(
                connection.execute(
                    "SELECT COUNT(*) FROM fangst WHERE lake_key = ?",
                    ("631706-151419",),
                ).fetchone()[0],
                len(FANGST_ROWS),
            )
            self.assertEqual(
                connection.execute(
                    "SELECT COUNT(*) FROM individ WHERE lake_key = ?",
                    ("631706-151419",),
                ).fetchone()[0],
                len(INDIVID_ROWS),
            )

    def test_zero_rows_and_depth_segments_are_kept(self) -> None:
        core.hydrate_lake("631706-151419", db_path=self.db)
        with core.open_db(self.db) as connection:
            zero = connection.execute(
                "SELECT COUNT(*) FROM fangst WHERE lake_key = ? AND count = 0",
                ("631706-151419",),
            ).fetchone()[0]
            pelagic = connection.execute(
                "SELECT COUNT(*) FROM fangst WHERE lake_key = ? "
                "AND net_number = '201' AND net_type = 'P'",
                ("631706-151419",),
            ).fetchone()[0]
        self.assertGreater(zero, 0)
        self.assertEqual(pelagic, 2)

    def test_second_hydrate_is_cached(self) -> None:
        core.hydrate_lake("631706-151419", db_path=self.db)
        second = core.hydrate_lake("631706-151419", db_path=self.db)
        self.assertTrue(second["cached"])
        self.assertEqual(len(StubClient.calls), 1)

    def test_force_refetches(self) -> None:
        core.hydrate_lake("631706-151419", db_path=self.db)
        core.hydrate_lake("631706-151419", force=True, db_path=self.db)
        self.assertEqual(len(StubClient.calls), 2)

    def test_empty_detail_is_cached(self) -> None:
        StubClient.fangst_payload = []
        result = core.hydrate_lake("631706-151419", db_path=self.db)
        self.assertEqual(result["fangst"]["status"], "empty")
        self.assertTrue(result["warnings"])
        second = core.hydrate_lake("631706-151419", db_path=self.db)
        self.assertTrue(second["cached"])
        self.assertEqual(len(StubClient.calls), 1)

    def test_unknown_lake_is_rejected_before_download(self) -> None:
        with self.assertRaises(core.NorsNotFound):
            core.hydrate_lake(name="Nope", db_path=self.db)
        self.assertEqual(StubClient.calls, [])

    def test_norge_lake_has_no_detail_endpoint(self) -> None:
        with self.assertRaises(core.NorsUnavailable):
            core.hydrate_lake("653700-125254", db_path=self.db)
        self.assertEqual(StubClient.calls, [])

    def test_offline_without_cache_fails(self) -> None:
        os.environ["NORS_OFFLINE"] = "1"
        try:
            with self.assertRaises(core.NorsApiError):
                core.hydrate_lake("631706-151419", db_path=self.db)
        finally:
            del os.environ["NORS_OFFLINE"]
        self.assertEqual(StubClient.calls, [])

    def test_offline_with_cache_serves_stale_copy(self) -> None:
        core.hydrate_lake("631706-151419", db_path=self.db)
        connection = sqlite3.connect(self.db)
        connection.execute(
            "UPDATE nors_cache SET fetched_at = ? WHERE scope_key = ?",
            ("2020-01-01T00:00:00Z", "631706-151419"),
        )
        connection.commit()
        connection.close()

        os.environ["NORS_OFFLINE"] = "1"
        try:
            result = core.hydrate_lake("631706-151419", db_path=self.db)
        finally:
            del os.environ["NORS_OFFLINE"]
        self.assertTrue(result["cached"])
        self.assertTrue(result["stale"])
        self.assertEqual(len(StubClient.calls), 1)


class CountyHydrationTests(TempDatabaseTest):
    def test_hydrate_county_stores_rows_and_cache(self) -> None:
        result = core.hydrate_county("Kalmar", db_path=self.db)
        self.assertEqual(result["county"], "Kalmar")
        self.assertEqual(result["api_lan"], "Kalmar Län")
        self.assertEqual(result["fangst"]["n_rows"], len(FANGST_ROWS))
        self.assertEqual(result["fangst"]["n_lakes"], 1)
        self.assertEqual(result["fangst"]["n_unmatched"], 0)
        self.assertEqual(
            StubClient.calls[0], ("fangst", "Kalmar Län", None)
        )

        with core.open_db(self.db) as connection:
            cache = connection.execute(
                "SELECT scope, scope_key, kind, n_rows FROM nors_cache"
            ).fetchall()
            self.assertEqual(
                [(row["scope"], row["scope_key"], row["kind"]) for row in cache],
                [("county", "Kalmar", "fangst")],
            )
            self.assertEqual(
                connection.execute(
                    "SELECT COUNT(*) FROM fangst WHERE lake_key = ?",
                    ("631706-151419",),
                ).fetchone()[0],
                len(FANGST_ROWS),
            )

    def test_county_cache_is_used_by_analysis(self) -> None:
        core.hydrate_county("Kalmar", db_path=self.db)
        with core.open_db(self.db) as connection:
            found = core.find_lakes(connection, county="Kalmar")
            self.assertTrue(found["lakes"][0]["has_fangst"])
            summary = core.species_summary(
                connection, lake_key="631706-151419", year=2022
            )
            self.assertEqual(summary["effort"]["n_nets"], 2)
            series = core.lake_series(connection, lake_key="631706-151419")
            self.assertTrue(series["detail"]["fangst"])
            rows = core.catch_rows(
                connection, lake_key="631706-151419", level="net"
            )
            self.assertEqual(rows["total"], len(FANGST_ROWS))

    def test_second_hydrate_county_is_cached(self) -> None:
        core.hydrate_county("Kalmar", db_path=self.db)
        second = core.hydrate_county("Kalmar", db_path=self.db)
        self.assertTrue(second["cached"])
        self.assertEqual(second["fangst"]["n_rows"], len(FANGST_ROWS))
        self.assertEqual(len(StubClient.calls), 1)

    def test_force_refetches_county(self) -> None:
        core.hydrate_county("Kalmar", db_path=self.db)
        core.hydrate_county("Kalmar", force=True, db_path=self.db)
        self.assertEqual(len(StubClient.calls), 2)

    def test_hydrate_lake_uses_county_cache(self) -> None:
        core.hydrate_county("Kalmar", db_path=self.db)
        StubClient.calls = []
        result = core.hydrate_lake("631706-151419", db_path=self.db)
        self.assertTrue(result["cached"])
        self.assertEqual(result["fangst"]["source"], "county")
        self.assertEqual(result["fangst"]["n_rows"], len(FANGST_ROWS))
        self.assertEqual(StubClient.calls, [])

    def test_county_individ_cache_enables_lengths(self) -> None:
        core.hydrate_county(
            "Kalmar", include_individ=True, db_path=self.db
        )
        with core.open_db(self.db) as connection:
            result = core.length_distribution(
                connection,
                lake_key="631706-151419",
                species="Abborre",
                year=2022,
            )
        self.assertEqual(result["n"], 5)

    def test_norge_county_has_no_detail_endpoint(self) -> None:
        with self.assertRaises(core.NorsUnavailable):
            core.hydrate_county("NORGE", db_path=self.db)
        self.assertEqual(StubClient.calls, [])

    def test_unknown_county_is_rejected(self) -> None:
        with self.assertRaises(core.NorsInvalidFilter):
            core.hydrate_county("Blekninge", db_path=self.db)
        self.assertEqual(StubClient.calls, [])

    def test_offline_without_county_cache_fails(self) -> None:
        os.environ["NORS_OFFLINE"] = "1"
        try:
            with self.assertRaises(core.NorsApiError):
                core.hydrate_county("Kalmar", db_path=self.db)
        finally:
            del os.environ["NORS_OFFLINE"]
        self.assertEqual(StubClient.calls, [])


class StatusTests(TempDatabaseTest):
    def test_eqr8_class_counts(self) -> None:
        with core.open_db(self.db) as connection:
            result = core.status_summary(connection, index="eqr8")
        classes = {row["code"]: row for row in result["classes"]}
        self.assertEqual(classes["M"]["n_sites"], 1)
        self.assertEqual(classes["G"]["n_sites"], 3)
        self.assertEqual(classes["H"]["n_sites"], 0)
        self.assertEqual(result["missing"]["n_sites"], 2)
        self.assertEqual(result["total"]["n_sites"], 6)
        self.assertEqual(result["total"]["n_sites_with_index"], 4)
        self.assertIn("multi-site", result["note"])

    def test_county_filter(self) -> None:
        with core.open_db(self.db) as connection:
            result = core.status_summary(connection, county="Kalmar")
        classes = {row["code"]: row for row in result["classes"]}
        self.assertEqual(classes["M"]["n_sites"], 1)
        self.assertEqual(result["total"]["n_sites"], 1)

    def test_aindex_counts_every_site(self) -> None:
        with core.open_db(self.db) as connection:
            result = core.status_summary(connection, index="aindex")
        classes = {row["code"]: row for row in result["classes"]}
        self.assertEqual(classes["H"]["n_sites"], 6)
        self.assertEqual(result["missing"]["n_sites"], 0)

    def test_unknown_index_is_rejected(self) -> None:
        with core.open_db(self.db) as connection:
            with self.assertRaises(core.NorsInvalidFilter):
                core.status_summary(connection, index="bogus")


class CompareTests(TempDatabaseTest):
    def test_compare_two_lakes(self) -> None:
        with core.open_db(self.db) as connection:
            result = core.compare_lakes(
                connection,
                lake_keys=["631706-151419", "625881-143651"],
            )
        self.assertEqual(result["count"], 2)
        lakes = {row["lake_key"]: row for row in result["lakes"]}
        self.assertEqual(lakes["631706-151419"]["latest_eqr8"], 0.39)
        self.assertEqual(lakes["625881-143651"]["latest_eqr8"], 0.60)
        self.assertEqual(lakes["631706-151419"]["n_species"], 4)

    def test_multi_site_lake_has_no_single_index(self) -> None:
        with core.open_db(self.db) as connection:
            result = core.compare_lakes(
                connection, lake_keys=["631706-151419", "649029-145550"]
            )
        lake = next(
            row for row in result["lakes"] if row["lake_key"] == "649029-145550"
        )
        self.assertIsNone(lake["latest_eqr8"])
        self.assertEqual(lake["n_sites"], 2)
        self.assertEqual(lake["n_sites_with_eqr8"], 2)

    def test_year_detail_after_county_hydration(self) -> None:
        core.hydrate_county("Kalmar", db_path=self.db)
        with core.open_db(self.db) as connection:
            result = core.compare_lakes(
                connection,
                lake_keys=["631706-151419", "625881-143651"],
                year=2022,
            )
        allgunnen = result["lakes"][0]
        self.assertEqual(allgunnen["year_detail"]["n_nets"], 2)
        self.assertEqual(allgunnen["year_detail"]["n_fish"], 22)

    def test_compare_requires_two_lakes(self) -> None:
        with core.open_db(self.db) as connection:
            with self.assertRaises(core.NorsInvalidFilter):
                core.compare_lakes(connection, lake_keys=["631706-151419"])

    def test_compare_unknown_lake(self) -> None:
        with core.open_db(self.db) as connection:
            with self.assertRaises(core.NorsNotFound):
                core.compare_lakes(
                    connection,
                    lake_keys=["631706-151419", "999999-999999"],
                )


class AnalysisTests(TempDatabaseTest):
    def setUp(self) -> None:
        super().setUp()
        core.hydrate_lake(
            "631706-151419", include_individ=True, db_path=self.db
        )

    def test_species_summary_uses_benthic_effort(self) -> None:
        with core.open_db(self.db) as connection:
            result = core.species_summary(
                connection, lake_key="631706-151419", year=2022
            )
        self.assertEqual(result["effort"]["n_nets"], 2)
        self.assertEqual(result["total"]["n"], 22)
        species = {row["species"]: row for row in result["species"]}
        self.assertEqual(species["Abborre"]["n"], 15)
        self.assertAlmostEqual(species["Abborre"]["npue"], 7.5)
        self.assertEqual(species["Mört"]["n"], 5)
        self.assertAlmostEqual(species["Mört"]["npue"], 2.5)

    def test_species_summary_resolves_alias(self) -> None:
        with core.open_db(self.db) as connection:
            result = core.species_summary(
                connection,
                lake_key="631706-151419",
                year=2022,
                species="Gers",
            )
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["species"][0]["species"], "Gärs")

    def test_depth_summary(self) -> None:
        with core.open_db(self.db) as connection:
            result = core.depth_summary(
                connection,
                lake_key="631706-151419",
                year=2022,
                net_type="all",
            )
        zones = {row["depth_zone"]: row for row in result["zones"]}
        self.assertEqual(zones["<3 m"]["n_nets"], 2)
        self.assertEqual(zones["<3 m"]["n_fish"], 22)
        self.assertAlmostEqual(zones["<3 m"]["npue"], 11.0)
        self.assertEqual(zones["0-6 m"]["n_nets"], 1)
        self.assertEqual(zones["0-6 m"]["n_fish"], 5)

    def test_length_distribution(self) -> None:
        with core.open_db(self.db) as connection:
            result = core.length_distribution(
                connection,
                lake_key="631706-151419",
                species="Abborre",
                year=2022,
            )
        self.assertEqual(result["n"], 5)
        self.assertEqual(result["stats"]["min_mm"], 90)
        self.assertEqual(result["stats"]["max_mm"], 120)
        self.assertAlmostEqual(result["stats"]["mean_mm"], 108.0)
        bins = {(row["from_mm"], row["to_mm"]): row["n"] for row in result["bins"]}
        self.assertEqual(bins[(90, 100)], 1)
        self.assertEqual(bins[(120, 130)], 2)

    def test_catch_rows_fish(self) -> None:
        with core.open_db(self.db) as connection:
            result = core.catch_rows(
                connection,
                lake_key="631706-151419",
                level="fish",
                species="Gärs",
            )
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["rows"][0]["length_mm"], 70)

    def test_lake_series_gets_detail_metrics(self) -> None:
        with core.open_db(self.db) as connection:
            series = core.lake_series(connection, lake_key="631706-151419")
        row = next(item for item in series["rows"] if item["year"] == 2022)
        self.assertEqual(row["n_nets"], 2)
        self.assertEqual(row["n_fish"], 22)
        self.assertAlmostEqual(row["npue"], 11.0)

    def test_detail_required_for_analysis(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            db = make_database(Path(directory))
            with core.open_db(db) as connection:
                with self.assertRaises(core.NorsUnavailable):
                    core.species_summary(connection, lake_key="631706-151419")


class ConcurrencyTests(unittest.TestCase):
    """Two processes hydrating one lake must produce one download."""

    def test_two_writers_download_once(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            db = make_database(Path(directory))
            counter = Path(directory) / "downloads.txt"
            worker = Path(directory) / "worker.py"
            worker.write_text(
                "import sys\n"
                f"sys.path.insert(0, {str(REPO)!r})\n"
                f"sys.path.insert(0, {str(REPO / 'tests')!r})\n"
                "from datasets.nors import nors_core as core\n"
                "from test_nors_core import StubClient, FANGST_ROWS\n"
                "core.DVFiskClient = StubClient\n"
                "StubClient.delay = 0.5\n"
                f"counter = {str(counter)!r}\n"
                "class Counting(StubClient):\n"
                "    def get_nors_fangst_report(self, **kw):\n"
                "        with open(counter, 'a') as handle:\n"
                "            handle.write('x')\n"
                "        return super().get_nors_fangst_report(**kw)\n"
                "core.DVFiskClient = Counting\n"
                "result = core.hydrate_lake('631706-151419', db_path=sys.argv[1])\n"
                "print('cached' if result['cached'] else 'downloaded')\n",
                encoding="utf-8",
            )

            processes = [
                subprocess.Popen(
                    [sys.executable, str(worker), str(db)],
                    stdout=subprocess.PIPE,
                    text=True,
                )
                for _ in range(2)
            ]
            outcomes = []
            for process in processes:
                stdout, _ = process.communicate(timeout=60)
                self.assertEqual(process.returncode, 0)
                outcomes.append(stdout.strip())

            self.assertEqual(sorted(outcomes), ["cached", "downloaded"])
            self.assertEqual(counter.read_text().count("x"), 1)


@unittest.skipUnless(REAL_DB.exists(), "data/nors/nors.sqlite3 not built")
class SnapshotTests(unittest.TestCase):
    """Golden queries against the real index."""

    def setUp(self) -> None:
        self._context = core.open_db()
        self.connection = self._context.__enter__()

    def tearDown(self) -> None:
        self._context.__exit__(None, None, None)

    def test_schema_and_counts(self) -> None:
        info = core.snapshot_info(self.connection)
        self.assertEqual(info["schema_version"], "1")
        self.assertEqual(info["row_counts"]["lake"], 4099)
        self.assertEqual(info["row_counts"]["lake_site"], 4328)
        self.assertEqual(info["row_counts"]["drainage_basin"], 161)
        self.assertEqual(info["row_counts"]["species"], 52)
        self.assertEqual(info["years"]["first"], 1952)
        self.assertEqual(info["years"]["last"], 2026)
        self.assertEqual(info["eqr8"]["with_latest"], 2029)

    def test_stensjon_is_ambiguous(self) -> None:
        result = core.resolve_name(self.connection, "Stensjön")
        self.assertTrue(result["exact"])
        self.assertTrue(result["ambiguous"])
        self.assertEqual(result["kinds"]["lake"], 23)

    def test_allgunnen_metadata(self) -> None:
        lake = core.get_lake(self.connection, lake_key="631706-151419")
        self.assertEqual(lake["lake"]["name"], "Allgunnen")
        self.assertEqual(lake["lake"]["area_ha"], 1310.0)
        self.assertEqual(lake["sites"][0]["latest_eqr8"], 0.39)
        self.assertEqual(lake["sites"][0]["eqr8_mapping"], "complete")

    def test_vattern_has_many_sub_sites(self) -> None:
        lake = core.get_lake(self.connection, lake_key="649029-145550")
        self.assertEqual(lake["lake"]["n_sites"], 36)

    def test_county_filter_is_endpoint_aware(self) -> None:
        result = core.find_lakes(self.connection, county="Kalmar Län", limit=1)
        self.assertGreater(result["total"], 0)
        self.assertEqual(result["lakes"][0]["county"], "Kalmar")

    def test_fields_dictionary_has_depth_metrics(self) -> None:
        result = core.list_fields(self.connection, match="npue")
        names = {row["name"] for row in result["fields"]}
        self.assertIn("npue_total", names)
        self.assertIn("npue_3_6", names)


if __name__ == "__main__":
    unittest.main()
