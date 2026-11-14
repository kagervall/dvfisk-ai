#!/usr/bin/env python3
"""Query the local SERS SQLite index built by ``build_db.py``.

The index exists to make further API calls cheap. The VIX detail endpoint has
no site or stream filter, so the smallest useful slice is a drainage basin:
one basin is ~165 KB / 0.2 s, while the full report is ~360 MB / 100 s. Use
``plan`` to pick basins, then fetch only those from the API.

Usage:
    python importer/sers_index.py summary
    python importer/sers_index.py counties
    python importer/sers_index.py basins --min-year 2020
    python importer/sers_index.py streams --lan Blekinge
    python importer/sers_index.py sites --basin 79080
    python importer/sers_index.py plan --min-year 2020
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

DB_NAME = "sers.sqlite3"


def repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def default_db() -> Path:
    return repo_root() / "data_raw" / DB_NAME


def connect(db_path: Path | None = None) -> sqlite3.Connection:
    path = Path(db_path) if db_path else default_db()
    if not path.exists():
        raise FileNotFoundError(
            f"{path} not found; run importer/fetch_sers.py and "
            "importer/build_db.py first"
        )
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only = ON")
    return connection


def summary(connection: sqlite3.Connection) -> dict[str, object]:
    one = connection.execute(
        """
        SELECT COUNT(*)                  AS n_sites,
               MIN(first_year)           AS first_year,
               MAX(last_year)            AS last_year,
               COUNT(DISTINCT lan)       AS n_counties,
               COUNT(DISTINCT haro_nr)   AS n_basins,
               COUNT(DISTINCT vattendrag) AS n_streams,
               SUM(no_catch)             AS n_no_catch,
               SUM(n_occasions)          AS n_occasions
        FROM site
        """
    ).fetchone()
    return {
        **dict(one),
        "n_species": connection.execute(
            "SELECT COUNT(DISTINCT species) FROM site_species"
        ).fetchone()[0],
        "n_site_years": connection.execute(
            "SELECT COUNT(*) FROM site_year"
        ).fetchone()[0],
    }


def counties(connection: sqlite3.Connection) -> list[sqlite3.Row]:
    return connection.execute(
        """
        SELECT s.lan,
               COUNT(*)                AS n_sites,
               COUNT(DISTINCT s.vattendrag) AS n_streams,
               MIN(s.first_year)       AS first_year,
               MAX(s.last_year)        AS last_year
        FROM site s
        GROUP BY s.lan
        ORDER BY s.lan
        """
    ).fetchall()


def basins(
    connection: sqlite3.Connection,
    min_year: int | None = None,
) -> list[sqlite3.Row]:
    return connection.execute(
        """
        SELECT haro_nr, basin_name, n_sites, n_streams, first_year, last_year
        FROM v_basin_summary
        WHERE (:min_year IS NULL OR last_year >= :min_year)
        ORDER BY basin_name
        """,
        {"min_year": min_year},
    ).fetchall()


def streams(
    connection: sqlite3.Connection,
    lan: str | None = None,
) -> list[sqlite3.Row]:
    return connection.execute(
        """
        SELECT lan,
               vattendrag,
               COUNT(*)                 AS n_sites,
               MIN(first_year)          AS first_year,
               MAX(last_year)           AS last_year
        FROM site
        WHERE (:lan IS NULL OR lan = :lan)
        GROUP BY lan, vattendrag
        ORDER BY lan, vattendrag
        """,
        {"lan": lan},
    ).fetchall()


def sites_for_basin(
    connection: sqlite3.Connection,
    haro_nr: int,
) -> list[sqlite3.Row]:
    return connection.execute(
        """
        SELECT lokal_id, provplats_id, stations_id, vattendrag, lokal,
               first_year, last_year, n_occasions, latest_vix_value,
               latest_vix_class
        FROM site
        WHERE haro_nr = ?
        ORDER BY vattendrag, lokal, lokal_id
        """,
        (haro_nr,),
    ).fetchall()


def fetch_plan(
    connection: sqlite3.Connection,
    min_year: int | None = None,
    limit: int | None = None,
) -> list[sqlite3.Row]:
    """Basins worth fetching, largest first, with an estimated row count."""
    return connection.execute(
        """
        SELECT s.haro_nr,
               b.name                    AS basin_name,
               COUNT(*)                  AS n_sites,
               SUM(s.n_occasions)        AS est_detail_rows,
               MAX(s.last_year)          AS last_year
        FROM site s
        JOIN drainage_basin b ON b.haro_nr = s.haro_nr
        WHERE (:min_year IS NULL OR s.last_year >= :min_year)
        GROUP BY s.haro_nr, b.name
        ORDER BY est_detail_rows DESC, n_sites DESC
        LIMIT :limit
        """,
        {"min_year": min_year, "limit": limit or -1},
    ).fetchall()


def print_rows(rows: list[sqlite3.Row]) -> None:
    if not rows:
        print("(no rows)")
        return
    columns = list(rows[0].keys())
    print("\t".join(columns))
    for row in rows:
        print("\t".join(str(row[column]) for column in columns))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=None, help="Database path")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("summary", help="Row counts and coverage")
    sub.add_parser("counties", help="Counties with data")
    sub.add_parser("basins", help="Drainage basins with data").add_argument(
        "--min-year", type=int, default=None
    )
    streams_parser = sub.add_parser("streams", help="Watercourses")
    streams_parser.add_argument("--lan", default=None)
    sites_parser = sub.add_parser("sites", help="Sites within a basin")
    sites_parser.add_argument("--basin", type=int, required=True, help="haroNr")
    plan_parser = sub.add_parser(
        "plan", help="Basins to fetch from the VIX detail endpoint"
    )
    plan_parser.add_argument("--min-year", type=int, default=None)
    plan_parser.add_argument("--limit", type=int, default=None)

    args = parser.parse_args(argv)

    try:
        connection = connect(args.db)
    except (OSError, sqlite3.Error) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    try:
        if args.command == "summary":
            for key, value in summary(connection).items():
                print(f"{key}\t{value}")
        elif args.command == "counties":
            print_rows(counties(connection))
        elif args.command == "basins":
            print_rows(basins(connection, args.min_year))
        elif args.command == "streams":
            print_rows(streams(connection, args.lan))
        elif args.command == "sites":
            print_rows(sites_for_basin(connection, args.basin))
        elif args.command == "plan":
            print_rows(fetch_plan(connection, args.min_year, args.limit))
    finally:
        connection.close()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
