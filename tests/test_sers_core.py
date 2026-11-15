"""Tests for the SERS core layer and the schema it depends on.

Run with:

    python3 -m unittest discover -s tests -v

The hydration tests use a stubbed DVFisk client and a temporary database, so
they need no network and do not touch ``data_raw/``. The snapshot tests run
against the real database and skip when it has not been built.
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
sys.path.insert(0, str(REPO / "importer"))

import build_db  # noqa: E402
import sers_core as core  # noqa: E402

REAL_DB = REPO / "data_raw" / "sers.sqlite3"

# One row in the shape the VIX detail endpoint returns. The real payload has
# 244 columns; only the curated ones matter here.
VIX_ROW = {
    "provplatsID": 107203,
    "fiskedatum": "20250807",
    "år": 2025,
    "månad": 8,
    "lokalnr": "4",
    "vattendrag": "Brömsebäcken",
    "lokal": "Nedstr bron",
    "kommun": "Torsås",
    "län": "Kalmar",
    "vix": 0.6508,
    "viX_klass": 2,
    "artantal": 2.0,
    "öring0": 17.0,
    "öring": 2.1,
    "öringtot": 19.1,
    "lax0": 0.0,
    "lax": 0.0,
    "laxtot": 0.0,
    "harr0": 0.0,
    "harr": 0.0,
    "harrtot": 0.0,
    "metod": "Kvant",
    "syfte": "Rmö",
    "area": 82.0,
    "bredd": 3.5,
    "langd": 26.0,
    "vattente": 17.8,
    # Not curated; proves unknown columns are ignored rather than fatal.
    "utförare": "Länsstyrelsen",
}

# A second row that differs only in one curated column, to prove the content
# hash distinguishes rows a natural key would merge.
VIX_ROW_TWIN = {**VIX_ROW, "vix": 0.6292}

# A third row with a null sampling-site id, as 162 real rows have.
VIX_ROW_NO_ID = {
    **VIX_ROW,
    "provplatsID": None,
    "fiskedatum": "20250825",
    "lokalnr": "",
}


class StubClient:
    """Stands in for DVFiskClient: counts downloads, never touches the network."""

    calls: list[int] = []
    payload: list[dict] = [VIX_ROW, VIX_ROW_TWIN, VIX_ROW_NO_ID]
    delay: float = 0.0

    def __init__(self, *args, **kwargs) -> None:
        pass

    def __enter__(self) -> "StubClient":
        return self

    def __exit__(self, *exc: object) -> bool:
        return False

    def get_sers_vix_report(self, *, drainage_basin: int | None = None, **kwargs):
        StubClient.calls.append(drainage_basin)
        if StubClient.delay:
            time.sleep(StubClient.delay)
        return [dict(row) for row in StubClient.payload]


def make_database(directory: Path, *, basins=((79080, "Testbasin"),)) -> Path:
    """Create a minimal database with the production schema."""
    path = directory / "test.sqlite3"
    connection = sqlite3.connect(path)
    try:
        connection.executescript(build_db.SCHEMA)
        connection.executemany(
            "INSERT INTO vix_class(code, label) VALUES (?, ?)",
            build_db.VIX_CLASSES,
        )
        connection.executemany(
            "INSERT INTO county(lan) VALUES (?)", [(name,) for name in ("Kalmar",)]
        )
        connection.executemany(
            "INSERT INTO drainage_basin(haro_nr, name) VALUES (?, ?)", basins
        )
        connection.executemany(
            "INSERT INTO meta(key, value) VALUES (?, ?)",
            [("schema_version", build_db.SCHEMA_VERSION)],
        )
        connection.execute(
            """
            INSERT INTO site (lokal_id, provplats_id, lan, haro_nr, vattendrag,
                              lokal, n_years, n_vix_values, no_catch)
            VALUES ('SITE-1', 107203, 'Kalmar', 79080, 'Brömsebäcken',
                    'Nedstr bron', 1, 1, 0)
            """
        )
        connection.commit()
    finally:
        connection.close()
    return path


class TempDatabaseTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.db = make_database(self.dir)
        self.original_client = core.DVFiskClient
        core.DVFiskClient = StubClient  # type: ignore[assignment]
        StubClient.calls = []
        StubClient.delay = 0.0

    def tearDown(self) -> None:
        core.DVFiskClient = self.original_client  # type: ignore[assignment]
        self.tmp.cleanup()


class HydrationTests(TempDatabaseTest):
    def test_hydrate_stores_curated_rows(self) -> None:
        result = core.hydrate_basin(79080, db_path=self.db)

        self.assertEqual(result["n_rows"], 3)
        self.assertFalse(result["cached"])
        self.assertEqual(result["min_year"], 2025)
        self.assertEqual(result["max_year"], 2025)
        self.assertEqual(result["status"], "ok")

        with core.open_db(self.db) as connection:
            rows = connection.execute(
                "SELECT provplats_id, vix, vix_klass, trout0, method, purpose "
                "FROM vix_sampling ORDER BY row_id"
            ).fetchall()
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0]["vix_klass"], 2)
        self.assertEqual(rows[0]["trout0"], 17.0)
        self.assertEqual(rows[0]["method"], "Kvant")
        self.assertIsNone(rows[2]["provplats_id"])

    def test_near_duplicate_rows_are_both_kept(self) -> None:
        """A natural key would merge these two; the content hash must not."""
        core.hydrate_basin(79080, db_path=self.db)
        with core.open_db(self.db) as connection:
            vix = [
                row[0]
                for row in connection.execute(
                    "SELECT vix FROM vix_sampling WHERE provplats_id = 107203 "
                    "ORDER BY vix"
                )
            ]
        self.assertEqual(vix, [0.6292, 0.6508])

    def test_second_hydrate_is_served_from_cache(self) -> None:
        core.hydrate_basin(79080, db_path=self.db)
        second = core.hydrate_basin(79080, db_path=self.db)

        self.assertTrue(second["cached"])
        self.assertEqual(len(StubClient.calls), 1)

    def test_force_refetches_and_replaces(self) -> None:
        core.hydrate_basin(79080, db_path=self.db)
        core.hydrate_basin(79080, db_path=self.db, force=True)

        self.assertEqual(len(StubClient.calls), 2)
        with core.open_db(self.db) as connection:
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM vix_sampling").fetchone()[0],
                3,
            )

    def test_unknown_basin_is_rejected_before_any_download(self) -> None:
        with self.assertRaises(core.SersInvalidFilter):
            core.hydrate_basin(999999, db_path=self.db)
        self.assertEqual(StubClient.calls, [])

    def test_offline_without_cache_fails_cleanly(self) -> None:
        os.environ["SERS_OFFLINE"] = "1"
        try:
            with self.assertRaises(core.SersApiError):
                core.hydrate_basin(79080, db_path=self.db)
        finally:
            del os.environ["SERS_OFFLINE"]
        self.assertEqual(StubClient.calls, [])

    def test_offline_with_cache_serves_stale_copy(self) -> None:
        core.hydrate_basin(79080, db_path=self.db)
        connection = sqlite3.connect(self.db)
        connection.execute(
            "UPDATE vix_cache SET fetched_at = ? WHERE haro_nr = 79080",
            ("2020-01-01T00:00:00Z",),
        )
        connection.commit()
        connection.close()

        os.environ["SERS_OFFLINE"] = "1"
        try:
            result = core.hydrate_basin(79080, db_path=self.db)
        finally:
            del os.environ["SERS_OFFLINE"]

        self.assertTrue(result["cached"])
        self.assertTrue(result["stale"])
        self.assertEqual(len(StubClient.calls), 1)

    def test_unexpected_class_code_is_rejected(self) -> None:
        with self.assertRaises(core.SersApiError):
            core._vix_klass(9)
        with self.assertRaises(core.SersApiError):
            core._vix_klass("G")
        self.assertEqual(core._vix_klass("3"), 3)
        self.assertIsNone(core._vix_klass(None))


class VixSeriesTests(TempDatabaseTest):
    def setUp(self) -> None:
        super().setUp()
        core.hydrate_basin(79080, db_path=self.db)

    def test_rows_are_bounded_and_carry_labels(self) -> None:
        with core.open_db(self.db) as connection:
            result = core.vix_series(connection, haro_nr=79080, limit=2)

        self.assertEqual(result["total"], 3)
        self.assertEqual(result["count"], 2)
        self.assertTrue(result["truncated"])
        self.assertEqual(result["rows"][0]["vix_class_label"], "God")

    def test_filter_by_site_uses_provplats_id(self) -> None:
        with core.open_db(self.db) as connection:
            result = core.vix_series(connection, lokal_id="SITE-1")

        self.assertEqual(result["total"], 2)

    def test_year_filter(self) -> None:
        with core.open_db(self.db) as connection:
            result = core.vix_series(
                connection, haro_nr=79080, min_year=2026
            )
        self.assertEqual(result["total"], 0)

    def test_no_filter_is_rejected(self) -> None:
        with core.open_db(self.db) as connection:
            with self.assertRaises(core.SersInvalidFilter):
                core.vix_series(connection)

    def test_unknown_site_is_not_found(self) -> None:
        with core.open_db(self.db) as connection:
            with self.assertRaises(core.SersNotFound):
                core.vix_series(connection, lokal_id="NOPE")


class ConcurrencyTests(unittest.TestCase):
    """Two processes hydrating one basin must produce one download."""

    def test_two_writers_download_once(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            db = make_database(Path(directory))
            counter = Path(directory) / "downloads.txt"
            worker = Path(directory) / "worker.py"
            worker.write_text(
                "import sys\n"
                f"sys.path.insert(0, {str(REPO / 'importer')!r})\n"
                f"sys.path.insert(0, {str(REPO / 'tests')!r})\n"
                "import sers_core as core\n"
                "from test_sers_core import StubClient\n"
                "core.DVFiskClient = StubClient\n"
                "StubClient.delay = 0.5\n"
                f"counter = {str(counter)!r}\n"
                "class Counting(StubClient):\n"
                "    def get_sers_vix_report(self, *, drainage_basin=None, **kw):\n"
                "        with open(counter, 'a') as handle:\n"
                "            handle.write('x')\n"
                "        return super().get_sers_vix_report(drainage_basin=drainage_basin)\n"
                "core.DVFiskClient = Counting\n"
                "result = core.hydrate_basin(79080, db_path=sys.argv[1])\n"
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

            with core.open_db(db) as connection:
                self.assertEqual(
                    connection.execute(
                        "SELECT COUNT(*) FROM vix_sampling"
                    ).fetchone()[0],
                    3,
                )


@unittest.skipUnless(REAL_DB.exists(), "data_raw/sers.sqlite3 not built")
class SnapshotTests(unittest.TestCase):
    """Golden queries against the real index."""

    def setUp(self) -> None:
        self._context = core.open_db()
        self.connection = self._context.__enter__()

    def tearDown(self) -> None:
        self._context.__exit__(None, None, None)

    def test_schema_and_counts(self) -> None:
        info = core.snapshot_info(self.connection)
        self.assertEqual(info["schema_version"], "2")
        self.assertEqual(info["row_counts"]["site"], 24967)
        self.assertEqual(info["row_counts"]["county"], 21)
        self.assertEqual(info["row_counts"]["drainage_basin"], 192)
        self.assertIsNotNone(info["snapshot_fetched_at"])
        self.assertEqual(info["years"]["first"], 1951)
        self.assertEqual(info["years"]["last"], 2025)

    def test_resolve_name_finds_basin_and_stream(self) -> None:
        resolved = core.resolve_name(self.connection, "Rickleån")
        self.assertTrue(resolved["exact"])
        self.assertEqual(resolved["exact_total"], 2)
        self.assertFalse(resolved["ambiguous"])  # basin + stream, same haro_nr
        kinds = {(m["kind"], m.get("haro_nr")) for m in resolved["exact_matches"]}
        self.assertIn(("basin", 24000), kinds)
        self.assertIn(("stream", 24000), kinds)

    def test_resolve_reports_two_sites_in_two_basins(self) -> None:
        resolved = core.resolve_name(self.connection, "Fräkenbäcken")
        self.assertTrue(resolved["exact"])
        self.assertTrue(resolved["ambiguous"])
        self.assertEqual(resolved["kinds"]["site"], 2)
        self.assertEqual(resolved["kinds"]["stream"], 0)
        self.assertEqual(
            {match["haro_nr"] for match in resolved["exact_matches"]}, {24000, 108000}
        )

    def test_resolve_kind_filter_can_empty_the_answer(self) -> None:
        resolved = core.resolve_name(self.connection, "Fräkenbäcken", kind="stream")
        self.assertFalse(resolved["exact"])
        self.assertEqual(resolved["exact_total"], 0)
        self.assertEqual(resolved["kind"], "stream")

    def test_resolve_truncates_common_site_names(self) -> None:
        resolved = core.resolve_name(self.connection, "Mynningen", limit=5)
        self.assertEqual(len(resolved["exact_matches"]), 5)
        self.assertGreater(resolved["exact_total"], 50)
        self.assertTrue(resolved["truncated"])
        self.assertTrue(resolved["ambiguous"])

    def test_resolve_mixed_kinds_are_ambiguous(self) -> None:
        resolved = core.resolve_name(self.connection, "Fräkentjärnbäcken")
        self.assertTrue(resolved["ambiguous"])
        self.assertGreater(resolved["kinds"]["stream"], 0)
        self.assertGreater(resolved["kinds"]["site"], 0)

    def test_resolve_suggests_near_name(self) -> None:
        resolved = core.resolve_name(self.connection, "Rickleåm")
        self.assertFalse(resolved["exact"])
        self.assertEqual(resolved["exact_total"], 0)
        self.assertEqual(resolved["exact_matches"], [])
        names = {suggestion["name"] for suggestion in resolved["suggestions"]}
        self.assertIn("Rickleån", names)

    def test_resolve_rejects_unknown_kind(self) -> None:
        with self.assertRaises(core.SersInvalidFilter):
            core.resolve_name(self.connection, "Rickleån", kind="river")

    def test_find_sites_returns_lokal_ids(self) -> None:
        result = core.find_sites(self.connection, vattendrag="Rickleån", limit=5)
        self.assertEqual(result["total"], 19)
        self.assertEqual(len(result["sites"]), 5)
        self.assertTrue(result["truncated"])
        first = result["sites"][0]
        self.assertIsNotNone(first["lokal_id"])
        self.assertIn("has_detail", first)

    def test_county_filter_is_case_insensitive(self) -> None:
        result = core.find_sites(self.connection, lan="blekinge", limit=1)
        self.assertEqual(result["sites"][0]["lan"], "Blekinge")

    def test_unknown_county_suggests_a_value(self) -> None:
        with self.assertRaises(core.SersInvalidFilter) as caught:
            core.find_sites(self.connection, lan="Blekninge")
        self.assertIn("Blekinge", caught.exception.hint or "")

    def test_missing_filter_is_not_silently_ignored(self) -> None:
        with self.assertRaises(core.SersInvalidFilter):
            core.get_site(self.connection)
        with self.assertRaises(core.SersInvalidFilter):
            core.get_site(self.connection, lokal_id="x", provplats_id=1)

    def test_basin_plan_matches_reality(self) -> None:
        plan = core.fetch_plan(self.connection, limit=3)
        self.assertEqual(plan["basins"][0]["haro_nr"], 108000)
        self.assertEqual(plan["basins"][0]["est_detail_rows"], 10484)
        self.assertGreaterEqual(plan["total"], 192 - 1)

    def test_site_detail_joins_years(self) -> None:
        site = core.get_site(self.connection, provplats_id=107203)
        self.assertEqual(site["site"]["lokal_id"], "624377-151450")
        self.assertIn(2025, site["years"])
        self.assertIn("Öring", site["species"])
        self.assertEqual(site["site"]["latest_vix_class_label"], "God")


if __name__ == "__main__":
    unittest.main()
