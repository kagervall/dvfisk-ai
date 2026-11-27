"""Tests for the KUL catalog, hydration, and analysis layer.

Run with:

    python3 -m unittest discover -s tests -v

Hydration tests use a stubbed DVFisk client and a temporary database. Golden
tests run against ``data/kul/kul.sqlite3`` and skip when it has not been built.
"""
from __future__ import annotations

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

from datasets.kul import build_db  # noqa: E402
from datasets.kul import kul_core as core  # noqa: E402

REAL_DB = REPO / "data" / "kul" / "kul.sqlite3"

CATALOG = {
    "counties": ["Testlän", "Annan län"],
    "locations": [
        {
            "id": 1,
            "namn": "Testviken",
            "lan": "Testlän",
            "counties": ["Testlän"],
            "fisken": [
                {"fiske": "Nordiska nät augusti", "years": [2020, 2021]},
                {"fiske": "Inventering", "years": [2019]},
            ],
        },
        {
            "id": 2,
            "namn": "Annan vik",
            "lan": "Annan län",
            "counties": ["Annan län"],
            "fisken": [
                {"fiske": "Nordiska nät augusti", "years": [2021]},
            ],
        },
        {
            "id": 3,
            "namn": "Testviken",
            "lan": "Annan län",
            "counties": ["Annan län"],
            "fisken": [
                {"fiske": "Höst", "years": [2022]},
            ],
        },
    ],
}


def make_database(directory: Path) -> Path:
    path = directory / "test.sqlite3"
    build_db.build_database(
        CATALOG,
        path,
        "test-sha",
        snapshot_fetched_at="2026-01-01T00:00:00Z",
    )
    return path


def _fangst(
    *,
    obs: str,
    station: str,
    datum: str,
    depth: str,
    species: str,
    count: int,
    weight: float,
) -> dict:
    return {
        "fångstområde": "Testområde",
        "djupstratum": depth,
        "xStratSort": "1",
        "stationsNr": station,
        "latGrader": "59.0",
        "longGrader": "18.0",
        "störning": "NEJ",
        "fiskedatum": datum,
        "obsId": obs,
        "information": None,
        "ansträngningEnhet": "översiktsnät * natt",
        "fångsttyp": "Provfiskad ",
        "artbestämning": species,
        "ansträngning": "1",
        "antal": str(count),
        "beräknadVikt": str(weight),
        "vikt": str(weight),
        "antalPerAnstr": str(count),
        "fisketid": "1",
        "fisketidEnhet": "natt",
        "antalRedskap": "1",
        "redskapEnhet": "översiktsnät",
    }


FANGST_ROWS = [
    _fangst(obs="o1", station="101", datum="2021-08-01", depth="0,1-3 m",
            species="Abborre", count=10, weight=2.0),
    _fangst(obs="o1", station="101", datum="2021-08-01", depth="0,1-3 m",
            species="Mört", count=5, weight=1.0),
    _fangst(obs="o1", station="101", datum="2021-08-01", depth="0,1-3 m",
            species="Gärs", count=0, weight=0.0),
    _fangst(obs="o2", station="102", datum="2021-08-02", depth="3-6 m",
            species="Abborre", count=5, weight=1.0),
    _fangst(obs="o2", station="102", datum="2021-08-02", depth="3-6 m",
            species="Mört", count=0, weight=0.0),
    _fangst(obs="o2", station="102", datum="2021-08-02", depth="3-6 m",
            species="Gärs", count=2, weight=0.1),
    _fangst(obs="o3", station="101", datum="2020-08-01", depth="0,1-3 m",
            species="Abborre", count=7, weight=1.5),
    _fangst(obs="o3", station="101", datum="2020-08-01", depth="0,1-3 m",
            species="Mört", count=3, weight=0.5),
]

LANGD_ROWS = [
    {
        "län": "Testlän",
        "lokal": "Testviken",
        "fångstområde": "Testområde",
        "år": "2021",
        "fiske": "Nordiska nät augusti",
        "artbestämning": "Abborre",
        "längdstandard": "3- LgrStd 3 - 1 cm klasser",
        "längd": "10.50",
        "längdIntervall": "10 - 11",
        "antal": "3",
        "redskap": "Nordiska kustöversiktsnät",
    },
    {
        "län": "Testlän",
        "lokal": "Testviken",
        "fångstområde": "Testområde",
        "år": "2021",
        "fiske": "Nordiska nät augusti",
        "artbestämning": "Abborre",
        "längdstandard": "3- LgrStd 3 - 1 cm klasser",
        "längd": "11.50",
        "längdIntervall": "11 - 12",
        "antal": "2",
        "redskap": "Nordiska kustöversiktsnät",
    },
    {
        "län": "Testlän",
        "lokal": "Testviken",
        "fångstområde": "Testområde",
        "år": "2021",
        "fiske": "Nordiska nät augusti",
        "artbestämning": "Mört",
        "längdstandard": "3- LgrStd 3 - 1 cm klasser",
        "längd": "15.50",
        "längdIntervall": "15 - 16",
        "antal": "4",
        "redskap": "Nordiska kustöversiktsnät",
    },
]

INDIVID_ROWS = [
    {
        "län": "Testlän",
        "lokal": "Testviken",
        "godkäntProv": "JA",
        "fiskeÅr": "2021",
        "artBestämning": "Abborre",
        "löpNr": "1",
        "slutlängdMm": "100",
        "kön": "Hona",
        "ålder": "2",
        "totalViktGram": None,
        "somatiskVikt": "10.00",
        "somatiskViktTyp": "Totalvikt exkl. mage,tarmar,gonad",
        "fiske": "Nordiska nät augusti",
        "undersökningsPlan": "Regionalt referensområde",
        "redskapKod": "K064",
        "godkändÅldersläsning": "JA",
    },
    {
        **{
            "län": "Testlän",
            "lokal": "Testviken",
            "godkäntProv": "JA",
            "fiskeÅr": "2021",
            "artBestämning": "Abborre",
            "löpNr": "2",
            "slutlängdMm": "110",
            "kön": "Hona",
            "ålder": "2",
            "totalViktGram": None,
            "somatiskVikt": "12.00",
            "somatiskViktTyp": "Totalvikt exkl. mage,tarmar,gonad",
            "fiske": "Nordiska nät augusti",
            "undersökningsPlan": "Regionalt referensområde",
            "redskapKod": "K064",
            "godkändÅldersläsning": "JA",
        }
    },
    {
        **{
            "län": "Testlän",
            "lokal": "Testviken",
            "godkäntProv": "JA",
            "fiskeÅr": "2021",
            "artBestämning": "Abborre",
            "löpNr": "3",
            "slutlängdMm": "120",
            "kön": "Hane",
            "ålder": "3",
            "totalViktGram": None,
            "somatiskVikt": "15.00",
            "somatiskViktTyp": "Totalvikt exkl. mage,tarmar,gonad",
            "fiske": "Nordiska nät augusti",
            "undersökningsPlan": "Regionalt referensområde",
            "redskapKod": "K064",
            "godkändÅldersläsning": "JA",
        }
    },
    {
        **{
            "län": "Testlän",
            "lokal": "Testviken",
            "godkäntProv": "JA",
            "fiskeÅr": "2021",
            "artBestämning": "Abborre",
            "löpNr": "4",
            "slutlängdMm": "120",
            "kön": "Hane",
            "ålder": "3",
            "totalViktGram": None,
            "somatiskVikt": "15.00",
            "somatiskViktTyp": "Totalvikt exkl. mage,tarmar,gonad",
            "fiske": "Nordiska nät augusti",
            "undersökningsPlan": "Regionalt referensområde",
            "redskapKod": "K064",
            "godkändÅldersläsning": "JA",
        }
    },
]


class StubClient:
    calls: list[tuple[str, int, str]] = []
    fangst_payload: list[dict] = FANGST_ROWS
    langd_payload: list[dict] = LANGD_ROWS
    individ_payload: list[dict] = INDIVID_ROWS
    delay: float = 0.0

    def __init__(self, *args, **kwargs) -> None:
        pass

    def __enter__(self) -> "StubClient":
        return self

    def __exit__(self, *exc: object) -> bool:
        return False

    def get_kul_fangst_report(self, *, county=None, location_id=None, fishing=None, years=None):
        StubClient.calls.append(("fangst", location_id, fishing))
        if StubClient.delay:
            time.sleep(StubClient.delay)
        return [dict(row) for row in StubClient.fangst_payload]

    def get_kul_langd_report(self, *, county=None, location_id=None, fishing=None, years=None, species=None):
        StubClient.calls.append(("langd", location_id, fishing))
        if StubClient.delay:
            time.sleep(StubClient.delay)
        return [dict(row) for row in StubClient.langd_payload]

    def get_kul_individ_report(self, *, county=None, location_id=None, fishing=None, years=None):
        StubClient.calls.append(("individ", location_id, fishing))
        if StubClient.delay:
            time.sleep(StubClient.delay)
        return [dict(row) for row in StubClient.individ_payload]


class TempDatabaseTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.db = make_database(self.dir)
        self.original_client = core.DVFiskClient
        core.DVFiskClient = StubClient  # type: ignore[assignment]
        StubClient.calls = []
        StubClient.delay = 0.0
        StubClient.fangst_payload = FANGST_ROWS
        StubClient.langd_payload = LANGD_ROWS
        StubClient.individ_payload = INDIVID_ROWS

    def tearDown(self) -> None:
        core.DVFiskClient = self.original_client  # type: ignore[assignment]
        StubClient.delay = 0.0
        self.tmp.cleanup()


class BuildTests(TempDatabaseTest):
    def test_catalog_counts(self) -> None:
        with core.open_db(self.db) as connection:
            info = core.snapshot_info(connection)
        self.assertEqual(info["row_counts"]["county"], 2)
        self.assertEqual(info["row_counts"]["location"], 3)
        self.assertEqual(info["row_counts"]["fishing_type"], 4)
        self.assertEqual(info["row_counts"]["location_year"], 5)
        self.assertEqual(info["years"], {"first": 2019, "last": 2022})

    def test_unknown_schema_is_refused(self) -> None:
        connection = sqlite3.connect(self.db)
        connection.execute(
            "UPDATE meta SET value = '99' WHERE key = 'schema_version'"
        )
        connection.commit()
        connection.close()
        with self.assertRaises(core.KulSchemaMismatch):
            core.open_db(self.db).__enter__()


class CatalogTests(TempDatabaseTest):
    def test_ambiguous_location_name(self) -> None:
        with core.open_db(self.db) as connection:
            result = core.resolve_name(connection, "Testviken")
        self.assertTrue(result["exact"])
        self.assertTrue(result["ambiguous"])
        self.assertEqual(result["kinds"]["location"], 2)

    def test_resolve_fishing_type(self) -> None:
        with core.open_db(self.db) as connection:
            result = core.resolve_name(
                connection, "Nordiska nät augusti", kind="fiske"
            )
        self.assertTrue(result["exact"])
        self.assertEqual(result["exact_matches"][0]["n_locations"], 2)

    def test_find_locations_by_county_and_year(self) -> None:
        with core.open_db(self.db) as connection:
            result = core.find_locations(
                connection, county="Testlän", min_year=2020
            )
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["locations"][0]["lokal_id"], 1)
        fishing = {
            item["fiske"]: item
            for item in result["locations"][0]["fishing_types"]
        }
        self.assertEqual(fishing["Nordiska nät augusti"]["n_years"], 2)

    def test_find_locations_by_fishing_type(self) -> None:
        with core.open_db(self.db) as connection:
            result = core.find_locations(
                connection, fishing_type="Nordiska nät augusti"
            )
        self.assertEqual(result["total"], 2)

    def test_get_location_and_years(self) -> None:
        with core.open_db(self.db) as connection:
            location = core.get_location(connection, lokal_id=1)
            years = core.list_years(
                connection, 1, "Nordiska nät augusti"
            )
        self.assertEqual(location["counties"], ["Testlän"])
        self.assertEqual(len(location["fishing_types"]), 2)
        self.assertEqual(years["years"], [2020, 2021])

    def test_species_are_empty_before_hydration(self) -> None:
        with core.open_db(self.db) as connection:
            result = core.list_species(connection)
        self.assertEqual(result["count"], 0)


class HydrationTests(TempDatabaseTest):
    def test_default_hydration_includes_fangst_and_langd(self) -> None:
        result = core.hydrate_kul(1, "Nordiska nät augusti", db_path=self.db)
        self.assertFalse(result["cached"])
        self.assertEqual(result["fangst"]["n_rows"], len(FANGST_ROWS))
        self.assertEqual(result["langd"]["n_rows"], len(LANGD_ROWS))
        self.assertEqual(result["individ"]["status"], "skipped")
        self.assertEqual(
            [call[0] for call in StubClient.calls], ["fangst", "langd"]
        )
        with core.open_db(self.db) as connection:
            species = core.list_species(connection)
            found = core.find_locations(connection, county="Testlän")
        self.assertGreater(species["count"], 0)
        self.assertTrue(found["locations"][0]["has_fangst"])
        self.assertTrue(found["locations"][0]["has_langd"])

    def test_individ_hydration(self) -> None:
        result = core.hydrate_kul(
            1,
            "Nordiska nät augusti",
            include_individ=True,
            db_path=self.db,
        )
        self.assertEqual(result["individ"]["n_rows"], len(INDIVID_ROWS))
        self.assertEqual(
            [call[0] for call in StubClient.calls],
            ["fangst", "langd", "individ"],
        )

    def test_second_hydration_is_cached(self) -> None:
        core.hydrate_kul(1, "Nordiska nät augusti", db_path=self.db)
        second = core.hydrate_kul(1, "Nordiska nät augusti", db_path=self.db)
        self.assertTrue(second["cached"])
        self.assertEqual(len(StubClient.calls), 2)

    def test_force_refetches(self) -> None:
        core.hydrate_kul(1, "Nordiska nät augusti", db_path=self.db)
        core.hydrate_kul(
            1, "Nordiska nät augusti", force=True, db_path=self.db
        )
        self.assertEqual(len(StubClient.calls), 4)

    def test_unknown_fishing_type_is_rejected(self) -> None:
        with self.assertRaises(core.KulInvalidFilter):
            core.hydrate_kul(1, "Okänt fiske", db_path=self.db)
        self.assertEqual(StubClient.calls, [])

    def test_offline_without_cache_fails(self) -> None:
        os.environ["KUL_OFFLINE"] = "1"
        try:
            with self.assertRaises(core.KulApiError):
                core.hydrate_kul(1, "Nordiska nät augusti", db_path=self.db)
        finally:
            del os.environ["KUL_OFFLINE"]
        self.assertEqual(StubClient.calls, [])

    def test_offline_with_cache_serves_stale(self) -> None:
        core.hydrate_kul(1, "Nordiska nät augusti", db_path=self.db)
        connection = sqlite3.connect(self.db)
        connection.execute(
            "UPDATE kul_cache SET fetched_at = ? WHERE lokal_id = 1",
            ("2020-01-01T00:00:00Z",),
        )
        connection.commit()
        connection.close()
        os.environ["KUL_OFFLINE"] = "1"
        try:
            result = core.hydrate_kul(
                1, "Nordiska nät augusti", db_path=self.db
            )
        finally:
            del os.environ["KUL_OFFLINE"]
        self.assertTrue(result["cached"])
        self.assertTrue(result["stale"])


class AnalysisTests(TempDatabaseTest):
    def setUp(self) -> None:
        super().setUp()
        core.hydrate_kul(
            1,
            "Nordiska nät augusti",
            include_individ=True,
            db_path=self.db,
        )

    def test_fangst_summary(self) -> None:
        with core.open_db(self.db) as connection:
            result = core.fangst_summary(
                connection,
                lokal_id=1,
                fiske="Nordiska nät augusti",
                year=2021,
            )
        self.assertEqual(result["effort"]["n_stations"], 2)
        self.assertEqual(result["total"]["n"], 22)
        species = {row["species"]: row for row in result["species"]}
        self.assertEqual(species["Abborre"]["n"], 15)
        self.assertAlmostEqual(species["Abborre"]["cpue"], 7.5)
        self.assertEqual(species["Gärs"]["n"], 2)

    def test_length_distribution_from_langd(self) -> None:
        with core.open_db(self.db) as connection:
            result = core.length_distribution(
                connection,
                lokal_id=1,
                fiske="Nordiska nät augusti",
                species="Abborre",
                year=2021,
            )
        self.assertEqual(result["n"], 5)
        self.assertAlmostEqual(result["stats"]["mean_cm"], 10.9)
        self.assertEqual(len(result["bins"]), 2)

    def test_length_distribution_from_individ(self) -> None:
        with core.open_db(self.db) as connection:
            result = core.length_distribution(
                connection,
                lokal_id=1,
                fiske="Nordiska nät augusti",
                species="Abborre",
                year=2021,
                source="individ",
            )
        self.assertEqual(result["n"], 4)
        self.assertAlmostEqual(result["stats"]["mean_mm"], 112.5)
        bins = {(row["from_mm"], row["to_mm"]): row["n"] for row in result["bins"]}
        self.assertEqual(bins[(120, 130)], 2)

    def test_individ_summary(self) -> None:
        with core.open_db(self.db) as connection:
            result = core.individ_summary(
                connection,
                lokal_id=1,
                fiske="Nordiska nät augusti",
                year=2021,
            )
        abborre = next(row for row in result["species"] if row["species"] == "Abborre")
        self.assertEqual(abborre["n"], 4)
        self.assertEqual(abborre["ages"], {"2": 2, "3": 2})
        self.assertEqual(abborre["sex"], {"Hona": 2, "Hane": 2})

    def test_depth_summary(self) -> None:
        with core.open_db(self.db) as connection:
            result = core.depth_summary(
                connection,
                lokal_id=1,
                fiske="Nordiska nät augusti",
                year=2021,
            )
        zones = {row["djupstratum"]: row for row in result["zones"]}
        self.assertEqual(zones["0,1-3 m"]["n_stations"], 1)
        self.assertEqual(zones["0,1-3 m"]["n"], 15)
        self.assertEqual(zones["3-6 m"]["n"], 7)

    def test_fangst_rows_filter(self) -> None:
        with core.open_db(self.db) as connection:
            result = core.fangst_rows(
                connection,
                lokal_id=1,
                fiske="Nordiska nät augusti",
                year=2021,
                species="Gärs",
            )
        self.assertEqual(result["total"], 2)
        self.assertEqual(result["rows"][0]["art"], "Gärs")


class ConcurrencyTests(unittest.TestCase):
    def test_two_writers_download_once(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            db = make_database(Path(directory))
            counter = Path(directory) / "downloads.txt"
            worker = Path(directory) / "worker.py"
            worker.write_text(
                "import sys\n"
                f"sys.path.insert(0, {str(REPO)!r})\n"
                f"sys.path.insert(0, {str(REPO / 'tests')!r})\n"
                "from datasets.kul import kul_core as core\n"
                "from test_kul_core import StubClient\n"
                "core.DVFiskClient = StubClient\n"
                "StubClient.delay = 0.5\n"
                f"counter = {str(counter)!r}\n"
                "class Counting(StubClient):\n"
                "    def get_kul_fangst_report(self, **kw):\n"
                "        with open(counter, 'a') as handle:\n"
                "            handle.write('x')\n"
                "        return super().get_kul_fangst_report(**kw)\n"
                "core.DVFiskClient = Counting\n"
                "result = core.hydrate_kul(1, 'Nordiska nät augusti', db_path=sys.argv[1])\n"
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


@unittest.skipUnless(REAL_DB.exists(), "data/kul/kul.sqlite3 not built")
class SnapshotTests(unittest.TestCase):
    def setUp(self) -> None:
        self._context = core.open_db()
        self.connection = self._context.__enter__()

    def tearDown(self) -> None:
        self._context.__exit__(None, None, None)

    def test_catalog_counts(self) -> None:
        info = core.snapshot_info(self.connection)
        self.assertEqual(info["schema_version"], "1")
        self.assertEqual(info["row_counts"]["location"], 101)
        self.assertEqual(info["row_counts"]["fishing_type"], 274)
        self.assertEqual(info["row_counts"]["location_year"], 1489)
        self.assertEqual(info["years"]["first"], 1988)
        self.assertEqual(info["years"]["last"], 2026)

    def test_askrikefjarden(self) -> None:
        result = core.resolve_name(
            self.connection, "Askrikefjärden", kind="location"
        )
        self.assertTrue(result["exact"])
        location = core.get_location(
            self.connection, lokal_id=203
        )
        self.assertEqual(location["location"]["name"], "Askrikefjärden")
        self.assertEqual(location["fishing_types"][0]["n_years"], 11)

    def test_stockholm_locations(self) -> None:
        result = core.find_locations(
            self.connection, county="Stockholms län", min_year=2022
        )
        self.assertGreater(result["total"], 0)
        self.assertTrue(all(row["first_year"] <= 2022 for row in result["locations"]))


if __name__ == "__main__":
    unittest.main()
