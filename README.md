# SERS

Tools for pulling the **Swedish Electrofishing Register (SERS)** from the SLU
DVFisk API into a local JSON snapshot and a queryable SQLite index.

The index is not a copy of the register for its own sake: the VIX detail
endpoint has no site or stream filter, so the smallest useful request is a
drainage basin. Querying locally to choose `haroNr` values turns a ~360 MB /
100 s download into ~165 KB / 0.2 s per basin.

```
DVFisk API
  └─ sers/data-aggregerad/rapport          one JSON array, ~20 MB
       └─ data_raw/sers_aggregerad_rapport.json
            └─ data_raw/sers.sqlite3       site, site_year, site_species
```

## Requirements

Python 3.10+ and `requests`:

```bash
python3 -m pip install -r requirements.txt
```

`data_raw/` is gitignored; every file in it is rebuilt by the scripts below.

## Usage

```bash
# 1. Snapshot the aggregated report (one API request, ~5 s)
python3 importer/fetch_sers.py

# 2. Build the SQLite index
python3 importer/build_db.py

# 3. Query it
python3 importer/sers_index.py summary
python3 importer/sers_index.py counties
python3 importer/sers_index.py basins --min-year 2020
python3 importer/sers_index.py streams --lan Blekinge
python3 importer/sers_index.py sites --basin 79080
python3 importer/sers_index.py plan --min-year 2025 --limit 10
```

`fetch_sers.py` skips an existing snapshot unless you pass `--force`. Add
`--csv` if you also want a human-readable `data_raw/*.csv` export.
`build_db.py` refuses to replace an existing database unless you pass
`--rebuild`.

Any SQLite client works too:

```bash
sqlite3 -header -column data_raw/sers.sqlite3 \
  "select lan, count(*) as n_sites from site group by lan order by n_sites desc;"
```

## Layout

| Path | Purpose |
|---|---|
| `importer/dvfisk.py` | DVFisk API client (aggregated + VIX endpoints, retries, streaming) |
| `importer/fetch_sers.py` | Fetches the JSON snapshot and reference lists into `data_raw/` |
| `importer/build_db.py` | Builds `data_raw/sers.sqlite3` from the snapshot |
| `importer/sers_index.py` | Queries the index and ranks basins for API fetches |
| `docs/database.md` | Schema reference, limitations, and example queries |

## Data notes

- The aggregated endpoint returns **one row per site**, not per year. `fiskeår`,
  `arter`, and `allaVIX` are comma-separated lists that the database explodes
  into `site_year` and `site_species`.
- Species cannot be attributed to a year from this endpoint, and the `allaVIX`
  series cannot be mapped to years. Both are documented in
  [docs/database.md](docs/database.md#known-limitations).
- The API does not declare units for density or area fields.
- Dates do **not** filter the aggregated endpoint; they only work on the VIX
  detail endpoint.

See [docs/database.md](docs/database.md) for the full schema, column
definitions, and provenance.
