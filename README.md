# SERS

Tools for pulling the **Swedish Electrofishing Register (SERS)** from the SLU
DVFisk API into a local JSON snapshot and a queryable SQLite index.

The index is not a copy of the register for its own sake: the VIX detail
endpoint has no site or stream filter, so the smallest useful request is a
drainage basin. Querying locally to choose `haroNr` values turns a ~360 MB /
100 s download into ~165 KB / 0.2 s per basin.

```
DVFisk API
  ├─ sers/data-aggregerad/rapport          one JSON array, ~20 MB
  │    └─ data_raw/sers_aggregerad_rapport.json
  │         └─ data_raw/sers.sqlite3       site, site_year, site_species
  └─ sers/data-vix/rapport                 per basin, on demand
       └─ data_raw/sers.sqlite3            + vix_sampling, vix_cache
```

## Requirements

Python 3.10+ with `requests` and, for the MCP server, the MCP SDK:

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

`data_raw/` is gitignored; every file in it is rebuilt by the scripts below.

## Usage

```bash
# 1. Snapshot the aggregated report (one API request, ~5 s)
python3 importer/fetch_sers.py

# 2. Build the SQLite index
python3 importer/build_db.py

# 3. Query it
python3 importer/sers_index.py info
python3 importer/sers_index.py counties
python3 importer/sers_index.py basins --min-year 2020
python3 importer/sers_index.py streams --lan Blekinge
python3 importer/sers_index.py sites --basin 79080
python3 importer/sers_index.py plan --limit 10

# 4. Fetch per-year VIX detail for one basin, then query it locally
python3 importer/sers_index.py hydrate 79080
python3 importer/sers_index.py vix --basin 79080 --from-year 2020
python3 importer/sers_index.py vix --basin 79080 --fields abbor,viXh
python3 importer/sers_index.py fields --match täthet
```

`fetch_sers.py` skips an existing snapshot unless you pass `--force`. Add
`--csv` if you also want a human-readable `data_raw/*.csv` export.
`build_db.py` refuses to replace an existing database unless you pass
`--rebuild`. Every command accepts `--json` and then prints the same response
the MCP tools return.

Any SQLite client works too:

```bash
sqlite3 -header -column data_raw/sers.sqlite3 \
  "select lan, count(*) as n_sites from site group by lan order by n_sites desc;"
```

## Use from an AI agent

`importer/mcp_server.py` exposes the index over MCP (stdio) so Hermes,
opencode, and other agents get the `lokal_id` lookup and VIX hydration as
typed tools instead of shell calls.

```sh
# opencode: register once, globally
opencode mcp add sers --global -- /home/anders/Private/Hermes/SERS/importer/run_mcp.sh
opencode mcp list

# Hermes: add the mcp_servers block from docs/agents.md to ~/.hermes/config.yaml
# (and skills.external_dirs or a symlink so the skill is found), then:
hermes mcp test sers
```

Within this repository the server is already registered in
`.opencode/opencode.json`, and `skills/sers/SKILL.md` is discovered as a skill.
Both agents get the same workflow:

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

Registration detail, environment variables (`SERS_DB`, `SERS_OFFLINE`,
`SERS_ALLOW_REFRESH`), response shapes, and multi-agent concurrency are in
[docs/agents.md](docs/agents.md).

## Layout

| Path | Purpose |
|---|---|
| `importer/dvfisk.py` | DVFisk API client (aggregated + VIX endpoints, retries, streaming) |
| `importer/fetch_sers.py` | Fetches the JSON snapshot and reference lists into `data_raw/` |
| `importer/build_db.py` | Builds `data_raw/sers.sqlite3` from the snapshot |
| `importer/vix_columns.py` | Generated manifest: the 244 VIX fields and their SQLite types |
| `importer/vix_labels.py` | Swedish/English labels, units, and code notes for the fields |
| `importer/regen_vix_columns.py` | Regenerates the manifest from the DVFisk OpenAPI spec |
| `importer/sers_core.py` | Query and hydration layer shared by the CLI and MCP server |
| `importer/sers_index.py` | CLI over `sers_core` for humans and shell-only agents |
| `importer/mcp_server.py` | MCP server (stdio) for Hermes, opencode, and other agents |
| `importer/run_mcp.sh` | Launcher that picks the venv interpreter |
| `skills/sers/SKILL.md` | Agent skill: when and how to use the tools |
| `docs/agents.md` | Agent integration guide and registration |
| `docs/database.md` | Schema reference, limitations, and example queries |
| `tests/test_sers_core.py` | Core-layer tests, including a two-writer hydration test |

## Tests

```bash
python3 -m unittest discover -s tests -v
```

The hydration tests stub the DVFisk client and use a temporary database, so
they need no network. The snapshot tests run against `data_raw/sers.sqlite3`
and skip when it has not been built.

## Data notes

- The aggregated endpoint returns **one row per site**, not per year. `fiskeår`,
  `arter`, and `allaVIX` are comma-separated lists that the database explodes
  into `site_year` and `site_species`.
- Species cannot be attributed to a year from this endpoint, and the `allaVIX`
  series cannot be mapped to years. Both are documented in
  [docs/database.md](docs/database.md#known-limitations). Per-year data comes
  from `hydrate_basin` → `vix_sampling`.
- The VIX detail table stores all 244 API fields under their own names;
  `vix_series` returns a stable 27-field default, and `fields=[...]` (after
  `list_vix_fields`) adds any other column.
- The API does not declare units for density or area fields; `vix_field` fills
  in the units and code notes from SLU's data description.
- Dates do **not** filter the aggregated endpoint; they only work on the VIX
  detail endpoint — and even there, a basin is the smallest filter that returns
  a usable amount.

See [docs/database.md](docs/database.md) for the full schema, column
definitions, and provenance.
