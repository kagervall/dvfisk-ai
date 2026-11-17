# dvfisk-ai

Tools for the three **SLU DVFisk** monitoring datasets, starting with the
**Swedish Electrofishing Register (SERS)**. One repository, one virtualenv, one
shared library; one database and one MCP server per dataset.

| Dataset | Environment | Status |
|---|---|---|
| **SERS** | running water, electrofishing | implemented |
| **NORS** | lakes, net fishing | planned |
| **KUL** | coast, fyke/net fishing | planned |

Each dataset keeps its own schema, build script, and tool names. The shared
parts — API transport, SQLite plumbing, path resolution, error vocabulary —
live in [`dvfisk/`](dvfisk).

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

## Requirements

Python 3.10+ with `requests` and, for the MCP server, the MCP SDK:

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

`data/` is gitignored; every file in it is rebuilt by the commands below.

## Usage

The `dvfisk` launcher (see [Use from an AI agent](#use-from-an-ai-agent)) runs
the dataset CLI from anywhere:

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

The module forms work without the launcher, e.g.
`python3 -m datasets.sers.sers_index info`.

`fetch_sers` skips an existing snapshot unless you pass `--force`. Add `--csv`
if you also want a human-readable `data/sers/*.csv` export. `build_db` refuses
to replace an existing database unless you pass `--rebuild`. Every CLI command
accepts `--json` and then prints the same response the MCP tools return.

Any SQLite client works too:

```bash
sqlite3 -header -column data/sers/sers.sqlite3 \
  "select lan, count(*) as n_sites from site group by lan order by n_sites desc;"
```

## Use from an AI agent

`datasets/sers/mcp_server.py` exposes the index over MCP (stdio) so Hermes,
opencode, and other agents get the `lokal_id` lookup and VIX hydration as
typed tools instead of shell calls.

Two launchers in `bin/` remove the repository path from every client config:

```sh
ln -sfn "$PWD/bin/dvfisk" ~/.local/bin/dvfisk
ln -sfn "$PWD/bin/dvfisk-mcp" ~/.local/bin/dvfisk-mcp

# opencode: register once, globally
opencode mcp add sers --global -- dvfisk-mcp sers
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
| `docs/agents.md` | Agent integration guide and registration |
| `docs/sers/database.md` | Schema reference, limitations, and example queries |
| `tests/test_sers_core.py` | Core-layer tests, including a two-writer hydration test |

One database per dataset (`data/sers/sers.sqlite3`, later
`data/nors/nors.sqlite3` and `data/kul/kul.sqlite3`) keeps rebuilds and
hydration independent: a NORS schema change must not drop hydrated SERS detail.

## Tests

```bash
python3 -m unittest discover -s tests -v
```

The hydration tests stub the DVFisk client and use a temporary database, so
they need no network. The snapshot tests run against
`data/sers/sers.sqlite3` and skip when it has not been built.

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
