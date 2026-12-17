# dvfisk-ai

Tools for the three **SLU DVFisk** monitoring datasets: the **Swedish
Electrofishing Register (SERS)**, **NORS** lake surveys, and coastal **KUL**.
One repository, one virtualenv, one shared library; one database and one MCP
server per dataset.

The tools let an AI agent search the three datasets and extract data from
them. Searching runs against a local index, and detail for one basin, lake or
coastal location is fetched only when a question needs it. An MCP server
and/or command line tools can query the APIs served by dvfisk.slu.se, and
SKILL.md files contain instructions on how your agent can use the tools.
Fetched data is cached locally for efficiency. Examples of plain language
questions that can be answered:

- **SERS:** Which sites in Rickleån have VIX data, and what did the VIX index
  look like after 2015?
- **NORS:** How many lakes in Kalmar are in each ecological status class
  (EQR8)?
- **KUL:** Which species were caught in Askrikefjärden in 2022, and how did
  the catch vary with depth?

| Dataset | Environment | Status |
|---|---|---|
| **SERS** | running water, electrofishing | implemented |
| **NORS** | lakes, net fishing | implemented |
| **KUL** | coast, fyke/net fishing | implemented |

Each dataset keeps its own schema, build script, and tool names. The shared
parts — API transport, SQLite plumbing, path resolution, error vocabulary —
live in [`dvfisk/`](dvfisk).

## Installation

Python 3.10+ on Linux or **WSL2**, with `requests` and, for the MCP server,
the MCP SDK:

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
source .venv/bin/activate
```

The `python3 -m …` commands in this README import `requests`, so they need
the virtualenv active in the shell that runs them. The `dvfisk` and
`dvfisk-mcp` launchers do not: each finds the repository's `.venv` on its own.

Install the two launchers once per machine, from the repository root. They
find the repository from their own location, so no config needs a repository
path, a `cwd`, or a virtualenv path:

```sh
mkdir -p ~/.local/bin
ln -sfn "$PWD/bin/dvfisk" ~/.local/bin/dvfisk
ln -sfn "$PWD/bin/dvfisk-mcp" ~/.local/bin/dvfisk-mcp
```

`data/` is gitignored; every file in it is rebuilt by the fetch and build
commands.

### Windows

Native Windows is **not supported yet**. The CLI and MCP launchers are POSIX
bash scripts, and the core modules use `fcntl` for hydration locks, which is
not available in Windows Python. Git Bash alone is not sufficient because
Python still runs as a native Windows process.

Use **WSL2 with Ubuntu** and follow the Linux instructions. WSL2 provides the
Linux Python, `fcntl`, bash, symlinks, and file-locking behavior the project
expects. See [docs/windows.md](docs/windows.md) for installation, MCP
registration from a Windows host, and filesystem notes.

## Command-line usage

The `dvfisk` launcher runs a dataset's CLI from anywhere. The steps are the
same for each dataset: fetch, build, query, then fetch detail for one slice
and analyse it locally.

### SERS

```bash
# 1. Snapshot the aggregated report (one API request, ~5 s)
python3 -m datasets.sers.fetch_sers

# 2. Build the SQLite index
python3 -m datasets.sers.build_db

# 3. Query it
dvfisk sers info
dvfisk sers counties
dvfisk sers basins --min-year 2020
dvfisk sers streams --lan Blekinge
dvfisk sers sites --basin 79080
dvfisk sers plan --limit 10

# 4. Fetch per-year VIX detail for one basin, then query it locally
dvfisk sers hydrate 79080
dvfisk sers vix --basin 79080 --from-year 2020
dvfisk sers vix --basin 79080 --fields abbor,viXh
dvfisk sers fields --match täthet
```

### NORS

```bash
# 1. Snapshot, reference lists, optional kommun -> sjö mapping
python3 -m datasets.nors.fetch_nors

# 2. Build the SQLite index
python3 -m datasets.nors.build_db

# 3. Query it
dvfisk nors info
dvfisk nors resolve Allgunnen
dvfisk nors find --county Kalmar --min-year 2020
dvfisk nors lake --key 631706-151419
dvfisk nors series --key 631706-151419

# 4. Fetch one lake's detail, then analyse locally
dvfisk nors hydrate 631706-151419
dvfisk nors species-summary --key 631706-151419 --year 2022
dvfisk nors depth --key 631706-151419 --year 2022
dvfisk nors hydrate 631706-151419 --individ
dvfisk nors length --key 631706-151419 --species Abborre --year 2022

# Cross-lake analysis: one request for every lake in a county
dvfisk nors hydrate-county Kalmar
dvfisk nors status --county Kalmar --index eqr8
dvfisk nors compare 631706-151419 625881-143651 --year 2022
dvfisk nors fields --match npue
```

`hydrate_lake` fetches one lake. `hydrate_county` fetches every lake in a
county in one request (0.4–30 MB of catch detail) for cross-lake analyses;
individual fish are opt-in. Analysis tools use the county cache for lakes that
have no individual cache.

### KUL

```bash
# 1. Crawl the catalog (~9 s), then build the index
python3 -m datasets.kul.fetch_kul
python3 -m datasets.kul.build_db

# 2. Query the catalog locally
dvfisk kul info
dvfisk kul resolve Askrikefjärden
dvfisk kul locations --county "Stockholms län" --min-year 2020
dvfisk kul location --id 203
dvfisk kul fishing --location-id 203
dvfisk kul years --location-id 203 --fiske "Nordiska nät augusti"

# 3. Fetch one location/fiske, then analyse locally
dvfisk kul hydrate 203 "Nordiska nät augusti"
dvfisk kul fangst-summary --location-id 203 --fiske "Nordiska nät augusti" --year 2022
dvfisk kul depth --location-id 203 --fiske "Nordiska nät augusti" --year 2022
dvfisk kul length --location-id 203 --fiske "Nordiska nät augusti" --species Abborre --year 2022

dvfisk kul hydrate 203 "Nordiska nät augusti" --individ
dvfisk kul individ-summary --location-id 203 --fiske "Nordiska nät augusti" --year 2022
```

`hydrate_kul` fetches catch detail and aggregated length classes by default;
individual sampled fish are opt-in because they are larger. All years for the
combination arrive in one request and are cached for 168 h.

### Common to all three datasets

The module forms work without the launcher, e.g.
`python3 -m datasets.sers.sers_index info`.

Every fetch script skips an existing snapshot or catalog unless you pass
`--force`, and every `build_db` refuses to replace an existing database unless
you pass `--rebuild`. Every CLI command accepts `--json` and then prints the
same response the MCP tools return.

`fetch_sers` and `fetch_nors` also take `--csv`, for a human-readable
`data/sers/*.csv` or `data/nors/*.csv` export. `fetch_nors` fetches the
municipality mapping by default; `--no-municipalities` skips it.

Any SQLite client works too:

```bash
sqlite3 -header -column data/sers/sers.sqlite3 \
  "select lan, count(*) as n_sites from site group by lan order by n_sites desc;"

sqlite3 -header -column data/nors/nors.sqlite3 \
  "select county, count(*) as n_lakes from lake group by county order by n_lakes desc;"
```

## Use from an AI agent

`datasets/sers/mcp_server.py`, `datasets/nors/mcp_server.py`, and
`datasets/kul/mcp_server.py` expose each index over MCP (stdio) so Hermes,
opencode, and other agents get the `lokal_id` lookup / VIX hydration, the
lake / EQR8 / detail queries, and the coastal location / fishing-type / catch
queries as typed tools instead of shell calls.

With the launchers from [Installation](#installation) in place, register each
server once per client. No client config needs a repository path:

```sh
# opencode: register once, globally
opencode mcp add sers --global -- dvfisk-mcp sers
opencode mcp add nors --global -- dvfisk-mcp nors
opencode mcp add kul --global -- dvfisk-mcp kul
opencode mcp list

# Hermes: add the mcp_servers blocks from docs/sers/agents.md,
# docs/nors/agents.md, and docs/kul/agents.md to ~/.hermes/config.yaml (and
# skills.external_dirs or a symlink so the skills are found), then:
hermes mcp test sers
hermes mcp test nors
hermes mcp test kul
```

Within this repository all three servers are already registered in
`.opencode/opencode.json`, and `skills/sers/SKILL.md`,
`skills/nors/SKILL.md`, plus `skills/kul/SKILL.md` are discovered as skills.
The tables below list the main tools of each server. SERS gets this workflow:

```
resolve_name("Rickleån") → find_sites(...) → hydrate_basin(24000) → vix_series(...)
```

| Tool | Purpose |
|---|---|
| `resolve_name` | Exact county, watercourse, basin, or site name; flags ambiguous names |
| `find_sites` | `lokal_id` + `provplats_id` for a län / haroNr / vattendrag |
| `hydrate_basin` | Fetch once per basin; cached 168 h, so without `force` the data can be up to 7 days old |
| `list_vix_fields` | Find any of the 244 VIX detail columns by name, label, or note |
| `vix_series` | Per-year VIX and fish densities, from SQLite; `fields` selects exactly the columns returned |
| `snapshot_info` | Data age, hash, hydrated basins |

NORS gets the lake-first workflow:

```
resolve_name("Allgunnen") → find_lakes / get_lake → lake_series
  → hydrate_lake(lake_key) → species_summary / depth_summary
  → hydrate_lake(lake_key, include_individ=True) → length_distribution
```

For cross-lake analysis, swap the lake step for `hydrate_county(county)` and
use `status_summary` / `compare_lakes`.

| NORS tool | Purpose |
|---|---|
| `resolve_name` | Exact county, basin, lake, species, or sub-site; flags ambiguity |
| `find_lakes` | **The lake lookup.** Metadata, years, latest EQR8, `has_fangst` |
| `get_lake` | One lake, all sub-sites, years, species, hydration status |
| `lake_series` | Per-year EQR8 and, after hydration, NPUE/WPUE/species richness |
| `hydrate_lake` | One lake; catch detail by default, individ opt-in |
| `hydrate_county` | One county in one request, for cross-lake analyses |
| `species_summary` | Per-species count, weight, share and CPUE |
| `depth_summary` | Catch per depth zone, matching the NORS report table |
| `length_distribution` | Histogram and geometric mean from individual fish |
| `catch_rows` | Raw net or fish rows, field-selectable |
| `status_summary` | Counts per EQR8/Aindex/Eindex class plus missing |
| `compare_lakes` | Two to ten lakes side by side |
| `list_fields` | The column dictionary for `npue_3`, `nMört131_140`, `b_P`, … |
| `snapshot_info` | Data age, hash, and hydrated lakes |

KUL gets the catalog-first workflow:

```
resolve_name("Askrikefjärden") → find_locations / get_location
  → list_fishing_types / list_years → hydrate_kul(lokal_id, fiske)
  → fangst_summary / depth_summary / length_distribution
  → hydrate_kul(..., include_individ=True) → individ_summary
```

| KUL tool | Purpose |
|---|---|
| `resolve_name` | Exact county, location, or fishing-type name |
| `find_locations` | **The catalog lookup.** County, name, fiske, years, species |
| `get_location` | One location with fishing types, years, species, detail status |
| `list_fishing_types` | Exact `fiske` strings for one location |
| `list_years` | Years available for one location/fiske |
| `hydrate_kul` | All years for one location/fiske; catch + length by default |
| `fangst_summary` | Per-species count, weight, CPUE, BPUE |
| `depth_summary` | Catch and CPUE by depth stratum |
| `length_distribution` | 1 cm classes or individual lengths |
| `individ_summary` | Age, sex, length, weight from sampled fish |
| `fangst_rows` | Raw per-station rows, field-selectable |
| `list_fields` | The KUL column dictionary and units |
| `snapshot_info` | Catalog age, hash, and hydrated combinations |

The full tool lists, registration detail, environment variables (`SERS_DB`,
`SERS_OFFLINE`, `SERS_ALLOW_REFRESH`, and the `NORS_*` / `KUL_*` equivalents),
response shapes, and multi-agent concurrency are in
[docs/sers/agents.md](docs/sers/agents.md),
[docs/nors/agents.md](docs/nors/agents.md), and
[docs/kul/agents.md](docs/kul/agents.md).

## Layout

| Path | Purpose |
|---|---|
| `dvfisk/client.py` | DVFisk API transport shared by every dataset (retries, streaming) |
| `dvfisk/db.py` | Shared SQLite, path, provenance, and error plumbing |
| `datasets/sers/fetch_sers.py` | Fetches the JSON snapshot and reference lists into `data/sers/` |
| `datasets/sers/build_db.py` | Builds `data/sers/sers.sqlite3` from the snapshot |
| `datasets/sers/vix_columns.py` | Generated manifest: the 244 VIX fields and their SQLite types |
| `datasets/sers/vix_labels.py` | Swedish/English labels, units, and code notes for the fields |
| `datasets/sers/regen_vix_columns.py` | Regenerates the manifest from the DVFisk OpenAPI spec |
| `datasets/sers/sers_core.py` | Query and hydration layer shared by the CLI and MCP server |
| `datasets/sers/sers_index.py` | CLI over `sers_core` for humans and shell-only agents |
| `datasets/sers/mcp_server.py` | SERS MCP server (stdio) |
| `datasets/sers/run_mcp.sh` | Dataset launcher used by `dvfisk-mcp` and the project config |
| `bin/dvfisk` | `PATH` launcher: `dvfisk <dataset> <command>` |
| `bin/dvfisk-mcp` | `PATH` launcher: `dvfisk-mcp <dataset>` |
| `skills/sers/SKILL.md` | Agent skill: when and how to use the tools |
| `docs/sers/agents.md` | SERS agent integration guide and registration |
| `docs/sers/database.md` | Schema reference, limitations, and example queries |
| `docs/windows.md` | Windows setup through WSL2 |
| `tests/test_sers_core.py` | Core-layer tests, including a two-writer hydration test |
| `datasets/nors/fetch_nors.py` | Fetches the aggregate snapshot, reference lists, and optional municipality map |
| `datasets/nors/build_db.py` | Builds `data/nors/nors.sqlite3` from the snapshot |
| `datasets/nors/nors_labels.py` | Field labels, units, notes, and species aliases |
| `datasets/nors/nors_core.py` | Lake query and detail-hydration layer shared by the CLI and MCP server |
| `datasets/nors/nors_index.py` | CLI over `nors_core` |
| `datasets/nors/mcp_server.py` | NORS MCP server (stdio) |
| `datasets/nors/run_mcp.sh` | Dataset launcher used by `dvfisk-mcp` and the project config |
| `skills/nors/SKILL.md` | NORS agent skill |
| `docs/nors/agents.md` | NORS agent integration guide and registration |
| `docs/nors/database.md` | NORS schema reference, limitations, and example queries |
| `tests/test_nors_core.py` | NORS core and hydration tests |
| `datasets/kul/fetch_kul.py` | Crawls the KUL catalog (county → location → fiske → year) |
| `datasets/kul/build_db.py` | Builds `data/kul/kul.sqlite3` from the catalog |
| `datasets/kul/kul_labels.py` | Field labels, units, notes, and species aliases |
| `datasets/kul/kul_core.py` | Catalog query and detail-hydration layer |
| `datasets/kul/kul_index.py` | CLI over `kul_core` |
| `datasets/kul/mcp_server.py` | KUL MCP server (stdio) |
| `datasets/kul/run_mcp.sh` | Dataset launcher used by `dvfisk-mcp` and the project config |
| `skills/kul/SKILL.md` | KUL agent skill |
| `docs/kul/agents.md` | KUL agent integration guide and registration |
| `docs/kul/database.md` | KUL catalog schema, limitations, and example queries |
| `tests/test_kul_core.py` | KUL catalog, hydration, and analysis tests |

One database per dataset (`data/sers/sers.sqlite3`,
`data/nors/nors.sqlite3`, `data/kul/kul.sqlite3`) keeps rebuilds and hydration
independent: a KUL catalog change must not drop hydrated SERS or NORS detail.

## Tests

```bash
python3 -m unittest discover -s tests -v
```

The hydration tests stub the DVFisk client and use a temporary database, so
they need no network. The snapshot tests run against `data/sers/sers.sqlite3`,
`data/nors/nors.sqlite3`, and `data/kul/kul.sqlite3` and skip when those
databases have not been built.

## How SERS works

The index is not a copy of the register for its own sake: the VIX detail
endpoint has no site or stream filter, so the smallest useful request is a
drainage basin. Querying locally to choose `haroNr` values turns a ~360 MB /
100 s download into ~165 KB / 0.2 s per basin.

```
DVFisk API
  ├─ sers/data-aggregerad/rapport          one JSON array, ~20 MB
  │    └─ data/sers/sers_aggregerad_rapport.json
  │         └─ data/sers/sers.sqlite3      site, site_year, site_species
  └─ sers/data-vix/rapport                 per basin, on demand
       └─ data/sers/sers.sqlite3           + vix_sampling, vix_cache
```

## How NORS works

NORS is small at the aggregate level: the whole report is about **4 MB and
4,328 rows**, so it is indexed completely. Lake metadata, sampled years,
species, the latest EQR8/Aindex/Eindex, area and depth are answered locally.
The detail endpoints are fetched per lake on demand, because they have no year
filter and one lake is the smallest useful slice.

```
DVFisk API
  ├─ nors/data-aggregerad/rapport       one JSON array, ~4 MB
  │    └─ data/nors/nors_aggregerad_rapport.json
  │         └─ data/nors/nors.sqlite3   lake, lake_site, lake_year, lake_species
  └─ nors/fangst|individ/rapport        per lake, on demand
       └─ data/nors/nors.sqlite3        + fangst, individ, nors_cache
```

## How KUL works

KUL has no single aggregated report. The catalog is a crawl of the API
hierarchy — county → location → fishing type → year — and is only about **101
locations, 274 location/fishing combinations, and 1,489 year rows**. Detail is
fetched for one location and fishing type, all years at once, and cached.

```
DVFisk API
  ├─ kul/fangst/{lan,lokaler,fisken,ar}       catalog crawl
  │    └─ data/kul/kul_catalog.json
  │         └─ data/kul/kul.sqlite3           county, location, fishing_type, year
  └─ kul/{fangst,langd,individprovtagningar}/rapport
       └─ data/kul/kul.sqlite3                detail, per location+fiske, on demand
```

## Data notes

- The aggregated endpoint returns **one row per site**, not per year. `fiskeår`,
  `arter`, and `allaVIX` are comma-separated lists that the database explodes
  into `site_year` and `site_species`.
- Species cannot be attributed to a year from this endpoint, and the `allaVIX`
  series cannot be mapped to years. Both are documented in
  [docs/sers/database.md](docs/sers/database.md#known-limitations). Per-year
  data comes from `hydrate_basin` → `vix_sampling`.
- The VIX detail table stores all 244 API fields under their own names;
  `vix_series` returns a stable 27-field default, and `fields=[...]` (after
  `list_vix_fields`) replaces that default with exactly the columns you name.
- The API does not declare units for density or area fields; `vix_field` fills
  in the units and code notes from SLU's data description.
- Dates do **not** filter the aggregated endpoint; they only work on the VIX
  detail endpoint — and even there, a basin is the smallest filter that returns
  a usable amount.

See [docs/sers/database.md](docs/sers/database.md) for the full schema, column
definitions, provenance, and limitations.

### NORS notes

- The aggregate returns **one row per lake and sub-site**, not per year.
  `allaFiskeår` is exploded into `lake_year`; `fångadeArter` into
  `lake_species`. Species are a union across years.
- `eqR8` is the latest value only. `allaEQR8` is mapped to years only when its
  value count equals the year count; otherwise `eqr8_mapping` says `unknown`.
- `npueTot`/`wpueTot` are **benthic-net** figures; pelagic nets are excluded.
- `npue_3` … `npue75_` are benthic NPUE per depth zone, not length classes.
- `nMört_*` counts roach in 10 mm classes below 150 mm.
- The aggregate says `Gers`/`Benlöja`; the detail says `Gärs`/`Löja`. A species
  alias table makes both spellings work.
- A lake can have many sub-sites (Vättern 36). Use `lake_key` and `lokal`.
- `hydrate_county` fetches every lake in a county in one request and the
  analysis tools reuse that cache; `hydrate_lake` stays the right choice for
  one lake.
- `NORGE` has no detail endpoint, and 2026 data may be provisional.

See [docs/nors/database.md](docs/nors/database.md) for the full NORS schema and
limitations.

### KUL notes

- The catalog is county → location → fishing type → year; detail is one
  location and one `fiske`, all years at once.
- County strings are irregular and can span several counties; detail calls
  need the exact `api_lan`.
- `fiske` is a monitoring programme name, not a gear category.
- Catch weight is **kg**, individual weight is **g**, length is **cm** in the
  aggregated length table and **mm** for individual fish.
- CPUE/BPUE count effort once per station observation (`obsid`), not per
  species row.
- `langd` is aggregated 1 cm classes; `individ` is a sample of fish, not the
  full catch.
- KUL has no EQR8/Aindex/Eindex; those belong to NORS.
- Non-standard catches (`Skadad fångst ospecificerat`) are present and should
  be filtered when only standardized catches are wanted.

See [docs/kul/database.md](docs/kul/database.md) for the full KUL schema and
limitations.
