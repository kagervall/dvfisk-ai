# Using NORS from an AI agent

> Windows: use WSL2 and follow the Linux instructions. See
> [windows.md](../windows.md); native Windows and Git Bash alone are not
> supported.

The NORS index is exposed two ways over the same code path
(`datasets/nors/nors_core.py`):

| Surface | For | Entry point |
|---|---|---|
| MCP server (stdio) | Hermes, opencode, any MCP client | `dvfisk-mcp nors` |
| CLI | Humans, and agents that can only run shell commands | `dvfisk nors` |

They return the same JSON, so an answer produced through MCP and an answer
produced through the CLI cannot disagree.

## The one idea: aggregate first, hydrate one lake

```
user question
   │
   ├─ resolve_name("Allgunnen")        → county / basin / lake, exactly spelled
   ├─ find_lakes / get_lake            → metadata, years, species, latest EQR8
   ├─ lake_series                      → trend; local, no download
   ├─ hydrate_lake(key)                → one API fetch, catch detail
   ├─ species_summary / depth_summary
   ├─ hydrate_county(county)           → only for cross-lake analysis
   └─ hydrate_lake(key, individ=True)  → only for length questions
        └─ length_distribution
```

Four rules follow from this:

1. **Never guess a name.** County spellings differ between endpoints
   (`Kalmar` vs `Kalmar Län`), lake names repeat (`Stensjön` exists 23 times),
   and species have aliases (`Gers`/`Gärs`, `Benlöja`/`Löja`). `resolve_name`
   returns what exists, including the `lake_key` the other tools need.
2. **An unambiguous answer or a question.** If `resolve_name` reports
   `ambiguous: true`, or `exact: false`, show the candidates and ask which one
   the user meant. Do not pick one, and do not hydrate a lake before the choice
   is made.
3. **Answer lake-level questions locally.** The complete aggregate is indexed.
   `find_lakes`, `get_lake` and `lake_series` need no network call. Only
   per-year, per-net or per-fish detail requires `hydrate_lake`.
4. **Hydrate the smallest slice that answers the question.** One lake for a
   lake question; one county only when the question spans many lakes. The
   detail endpoint has no year filter. Individual fish are 4–6× larger than
   catch detail; fetch them only for length questions.

## Tools

| Tool | Use it when |
|---|---|
| `snapshot_info()` | You need to know how old the data is, or which lakes are hydrated. |
| `resolve_name(text, kind?)` | The user names a county, basin, lake, species, or sub-site. |
| `list_counties()` | The county name is uncertain. |
| `list_basins(min_year?)` | You need valid `haro_nr` values. |
| `list_species()` | You need canonical species names and aliases. |
| `find_lakes(...)` | **The lake lookup.** One row per site row, with `lake_total` for distinct lakes. |
| `get_lake(lake_key? / name?)` | Everything about one lake, including all sub-sites, years and species. |
| `lake_series(lake_key, lokal?, ...)` | **The trend.** Years + EQR8 + detail metrics if hydrated. |
| `hydrate_lake(lake_key, include_individ?, force?)` | You need within-lake detail and it is not local. |
| `hydrate_county(county, include_individ?, force?)` | **Cross-lake analysis.** One request for every lake in a county. |
| `species_summary(lake_key, year?, net_type?)` | **Species composition and CPUE.** Requires lake or county detail. |
| `depth_summary(lake_key, year?, net_type?)` | Catch per depth zone. Requires lake or county detail. |
| `length_distribution(lake_key, species, ...)` | Length histogram. Requires `include_individ=True`. |
| `catch_rows(lake_key, level="net" or "fish", ...)` | Raw detail rows; the escape hatch. |
| `status_summary(county?, basin_nr?, index?)` | **Status-class counts.** EQR8/Aindex/Eindex per H/G/M/O/D plus missing. |
| `compare_lakes(lake_keys, year?)` | Side-by-side metadata, latest indices, CPUE and detail status. |
| `list_fields(match?, scope?)` | **The column dictionary.** Find `npue_3`, `nMört131_140`, `b_P`, etc. |
| `refresh_snapshot()` | Administrative; disabled unless the server sets `NORS_ALLOW_REFRESH=1`. |

Resources, for the schema and conventions rather than tool output:

- `nors://snapshot` — current metadata as JSON
- `nors://schema` — `docs/nors/database.md`
- `nors://guide` — this document
- `nors://fields` — the full field dictionary as JSON

## Lake or county hydration

Use `hydrate_lake` for a question about one lake. It is the smallest useful
slice: a few KB to a few MB, cached for 168 h.

Use `hydrate_county` when the question spans many lakes in one county:
"compare NPUE for all lakes in Kalmar", "which lakes in Kronoberg have a
declining trend", "length distribution for perch across the county". One
request covers every lake in the county:

- catch detail is 0.4–30 MB per county;
- individual fish can be much larger, so `include_individ=False` is the
  default and `True` is an explicit choice;
- rows are distributed to their `lake_key` using the API's `vatten`;
- analysis tools then use the county cache for every lake without an
  individual cache;
- `find_lakes` reports `has_fangst: true` for all covered lakes.

Do not use county hydration for a single-lake question. It downloads data you
do not need and makes the answer slower.

## Status and comparison

`status_summary` answers "how many lakes are in each status class" without
listing every lake:

```
status_summary(county="Kalmar", index="eqr8")
  → H 6, G 87, M 38, O 13, D 1, missing 65
```

`compare_lakes` puts two to ten lakes side by side:

```
compare_lakes(
  lake_keys=["631706-151419", "625881-143651"],
  year=2022,
)
  → area, depth, latest EQR8/Aindex/Eindex, NPUE/WPUE,
    dominant species, detail source, and per-year metrics
```

For a multi-site lake, `latest_eqr8` is `null` and `n_sites_with_eqr8` counts
the sub-sites; pass `lokal=` to `lake_series` for a site-specific value.

## Response shape

Every successful response ends with a provenance block:

```json
"data_version": {
  "built_at": "2026-11-27T12:31:30Z",
  "source_sha256": "c9c0bf8aef54",
  "schema_version": "1"
}
```

Lists carry `total`, `count`, `offset`, and `truncated`. `find_lakes` also
carries `lake_total`, the number of distinct water bodies, because one lake can
have several `lokal` rows. When `truncated` is true, page with `offset` — do not
raise `limit` until the result stops being truncated, because `limit` is capped
at 1000.

`resolve_name` is not a list, and has its own shape:

```json
{
  "query": "Stensjön",
  "kind": null,
  "exact": true,
  "exact_total": 23,
  "kinds": { "county": 0, "basin": 0, "lake": 23, "site": 0, "species": 0 },
  "exact_matches": [
    {
      "kind": "lake",
      "name": "Stensjön",
      "lake_key": "625881-143651",
      "full_name": "625881-143651 Stensjön",
      "county": "Kronoberg",
      "basin_nr": 85000,
      "basin_name": "Mieån",
      "n_sites": 1,
      "first_year": 2003,
      "last_year": 2026,
      "area_ha": 30.0,
      "max_depth_m": 4.0,
      "latest_eqr8": 0.5,
      "eqr8_class": "G"
    }
  ],
  "suggestions": [],
  "truncated": true,
  "ambiguous": true
}
```

`exact_matches` is capped at `limit`; `exact_total` counts everything, and
`truncated` says whether the two differ. `suggestions` is populated only when
nothing matched exactly (`exact: false`) — a typo (`Allgunn`) or a partial name
(`Stensjö`).

Failures return an error envelope instead of throwing:

```json
{
  "error": {
    "code": "invalid_filter",
    "message": "lake name is ambiguous: 'Stensjön'",
    "hint": "use lake_key; candidates: 625881-143651 Stensjön (Kronoberg), ..."
  }
}
```

Codes: `invalid_filter`, `not_found`, `unavailable`, `schema_mismatch`,
`api_unavailable`, `forbidden`, `internal_error`. `schema_mismatch` means the
database was built by a different version of the importer; rebuild it with
`python3 -m datasets.nors.build_db --rebuild`, then rehydrate the lakes you
need. A `hint` is present when the server knows a better value to try.

## When a name resolves to several places

`ambiguous` is computed by collapsing matches onto the place they name: a lake
by `lake_key`, a sub-site by `(lake_key, lokal)`, a county by `lan`, a basin by
`haro_nr`, and a species by canonical name. Two lakes named `Stensjön` are
ambiguous; a lake and its `Hela sjön` sub-site are not two competing answers.

| Response | Meaning | Action |
|---|---|---|
| `exact: true`, `ambiguous: false` | One place | Proceed; repeat the name and `lake_key` in the reply. |
| `exact: true`, `ambiguous: true` | Several different places share the name | Present the candidates as a numbered list (max 5) and ask. |
| `exact: false` with `suggestions` | No exact hit, but near names exist | Offer the spellings and ask which is meant. |
| `exact: false`, no suggestions | The name is not in the data | Say so; suggest `list_species` / `list_counties` or a broader `find_lakes`. |

Asking means a numbered list of at most five rows, each with the fields that
distinguish the candidates — name, county, `basin_name`, `lake_key`, year range
or area. Do not call `hydrate_lake` before the choice is made: it is a network
fetch per lake, and the wrong lake costs time and produces a wrong answer.

**The one allowed assumption.** An agent may proceed without asking only when
every candidate yields the same value in everything the answer depends on — for
example two names for the same `lake_key`. It must then state the assumption
in the reply: "I read X as Y (lake_key Z); tell me if you meant the other."

Two traps worth knowing, both real:

- `Stensjön` exists 23 times across 13 counties. An answer without a county,
  basin, or `lake_key` is not an answer.
- `Hela sjön` is the `lokal` name of over four thousand lakes. Do not search
  `kind="site"` for it; the default resolve omits site for this reason.

## Worked example

"Which species were caught in Allgunnen in 2022, and how did the catch vary
with depth?"

```
resolve_name("Allgunnen")
  → ambiguous: true; two lakes are named Allgunnen
      631706-151419 Allgunnen, Kalmar, basin 75000 Alsterån
      634690-142635 Allgunnen, Jönköping, basin 98000 Lagan
  → ask which one is meant; the rest of this example uses the Kalmar lake,
    lake_key 631706-151419

get_lake(lake_key="631706-151419")
  → area 1,310 ha, max depth 16 m, 6 years, latest EQR8 0.39 (M)

lake_series(lake_key="631706-151419")
  → 1996 … 2022; eqr8_mapping = complete; no detail yet

hydrate_lake("631706-151419")
  → fangst 2,612 rows, 1996-07-31 … 2022-07-03        (~0.2 s)

species_summary(lake_key="631706-151419", year=2022)
  → Abborre 313 (NPUE 7.83), Mört 70 (1.75), Gärs 56 (1.40), …

depth_summary(lake_key="631706-151419", year=2022)
  → <3 m NPUE 25.8, 3-5.9 m 19.6, 6-11.9 m 1.5, 12-19.9 m 0.5

length_distribution(
  lake_key="631706-151419", species="Abborre", year=2022,
  after hydrate_lake(..., include_individ=True)
)
  → n=497, mean 118.3 mm, median 110 mm, geometric mean 114.1 mm
```

The last call is the one that would be impossible against the aggregate alone:
it is one row per fish, and the detail endpoint has no year filter, so the lake
is the smallest useful slice.

## EQR8 and the other indices

Two encodings for the same five Water Framework Directive classes:

| `eqr8_class` / `aindex_class` / `eindex_class` | Label |
|---|---|
| `H` | Hög |
| `G` | God |
| `M` | Måttlig |
| `O` | Otillräcklig |
| `D` | Dålig |

Only standardized surveys (`method = Stand`) have the indices. 2,029 of 4,328
site rows have a latest EQR8; 2,299 do not. Check `latest_eqr8` rather than
assuming a missing value is a zero.

`eqr8_mapping` says whether the per-year series is knowable:

| Value | Meaning | Action |
|---|---|---|
| `complete` | Every sampled year has exactly one value | Use `lake_series` rows. |
| `unknown` | The source has fewer values than years | Report only the latest `eqR8`; do not invent a trend. |
| `mixed` | Sub-sites map differently | Pass `lokal=` and use that site's mapping. |

## NPUE, WPUE, and depth

`npue_total` and `wpue_total` are **benthic-net** figures. Pelagic nets are
excluded. This is not a rounding detail: in Allgunnen 2022 the benthic catch is
474 fish over 40 nets = 11.85, exactly the official `npueTot`; adding the four
pelagic nets would give 15.4.

Use `net_type="B"` (the default) for the official comparison. Use `"P"` for
pelagic only or `"all"` for both, and label the result as computed.

`npue_0_3` … `npue_75_plus` are benthic NPUE per depth zone, matching the
"Fångst per djupzon" table in NORS reports. They are not length classes.

## Species aliases

The aggregate endpoint says `Gers` and `Benlöja`; the detail endpoint says
`Gärs` and `Löja`. `species_summary`, `length_distribution`, `catch_rows` and
`find_lakes` accept either spelling and return the canonical name. The raw
name is preserved in `raw_names` on summary rows.

## Registration

Two launchers on `PATH` are the only thing an MCP client or a shell needs:

```sh
dvfisk nors …       # CLI
dvfisk-mcp nors     # MCP server on stdio
```

They live in `bin/` and find the repository from their own location, so no
config needs a repository path, a `cwd`, or a virtualenv path. Install them
once per machine:

```sh
ln -sfn "$PWD/bin/dvfisk" ~/.local/bin/dvfisk
ln -sfn "$PWD/bin/dvfisk-mcp" ~/.local/bin/dvfisk-mcp
```

### opencode

```sh
opencode mcp add nors --global -- dvfisk-mcp nors
opencode mcp list
```

The equivalent config:

```jsonc
{
  "mcp": {
    "servers": {
      "nors": {
        "type": "local",
        "command": ["dvfisk-mcp", "nors"]
      }
    }
  }
}
```

This repository ships `.opencode/opencode.json` with `sers`, `nors`, and
`kul` registered and `skills` pointing at `./skills`, so opening the
repository is enough. The project entry for NORS uses
`bash ./datasets/nors/run_mcp.sh` so it also works on a machine where the
launchers are not installed yet.

### Hermes

Add this to `~/.hermes/config.yaml`:

```yaml
mcp_servers:
  nors:
    command: "dvfisk-mcp"
    args: ["nors"]
    timeout: 120
    supports_parallel_tool_calls: true
```

- `dvfisk-mcp` must be on `PATH`; `~/.local/bin` already is.
- The database default is `data/nors/nors.sqlite3`; set `NORS_DB` only if it
  lives elsewhere. Add `NORS_OFFLINE: "1"` to make network fetches impossible
  for the agent.
- `timeout: 120` leaves room for `hydrate_lake` (one or two API requests per
  lake). `supports_parallel_tool_calls` is safe: reads are read-only per call,
  and hydration is serialized per lake by a file lock.

Point Hermes at the skill:

```yaml
skills:
  external_dirs:
    - /path/to/dvfisk-ai/skills
```

or symlink the single skill:

```sh
ln -s /path/to/dvfisk-ai/skills/nors ~/.hermes/skills/nors
```

Verify:

```sh
hermes mcp test nors
hermes mcp list
```

Then start a session (or `/reload-mcp` in a running one) and ask "Vilka arter
fångades i Allgunnen 2022?". Hermes prefixes MCP tools with the server name, so
they appear as `mcp_nors_resolve_name`, `mcp_nors_find_lakes`, and so on.

Without MCP, the CLI is a complete substitute:

```bash
dvfisk nors resolve "Allgunnen" --json
dvfisk nors find --county Kalmar --min-year 2020 --json
dvfisk nors hydrate 631706-151419 --json
dvfisk nors species-summary --key 631706-151419 --year 2022 --json
```

## Environment

| Variable | Default | Meaning |
|---|---|---|
| `NORS_DB` | `data/nors/nors.sqlite3` | Database path. Set it if the database lives outside the repository. |
| `NORS_OFFLINE` | unset | `1` refuses network fetches. `hydrate_lake` then serves cache or returns `api_unavailable`. Local queries always work. |
| `NORS_ALLOW_REFRESH` | unset | `1` enables `refresh_snapshot`. Leave unset so an agent cannot rebuild the index mid-analysis. |

## Multiple agents at once

The server is stateless and safe to run once per agent:

- **Reads** open the database read-only, per call. A rebuild by `build_db.py`
  becomes visible on the next query, not on the next restart.
- **Writes** (hydration) are serialized per lake and per county by a file lock
  in `data/nors/locks/` plus `BEGIN IMMEDIATE`. Two agents hydrating Allgunnen
  at the same time produce one download; the second waits and reads.
- **Cache freshness** is 168 hours per lake or county, so agents share
  hydration work instead of repeating it. A normal call can therefore answer
  with detail up to 7 days old; `force=True` refetches immediately.
- **Concurrency limit** is the API's, not ours: hydration is one or two
  requests per lake, a fraction of a second for a typical lake.

## Limits worth remembering

- `fångadeArter` in the aggregate is a union across all years, so species
  questions are "ever recorded here" unless answered from `fangst`.
- EQR8 only exists for standardized surveys, and per-year EQR8 only when
  `eqr8_mapping = 'complete'`.
- NPUE/WPUE are benthic-net figures.
- `nMört_*` stops at 150 mm; use `individ` for a full length distribution.
- `NORGE` has no detail endpoint.
- County hydration replaces the catch/individual rows for every lake in the
  county. It is a bulk operation; do not use it for a single-lake question.
- 2026 data may be provisional.
- The database is a derived artifact. If a number has to be defensible, cite
  the snapshot hash from `snapshot_info()` and the lake's `fetched_at` from
  `nors_cache`.
