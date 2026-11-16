# Using SERS from an AI agent

The SERS index is exposed two ways over the same code path
(`importer/sers_core.py`):

| Surface | For | Entry point |
|---|---|---|
| MCP server (stdio) | Hermes, opencode, any MCP client | `importer/mcp_server.py` |
| CLI | Humans, and agents that can only run shell commands | `importer/sers_index.py` |

They return the same JSON, so an answer produced through MCP and an answer
produced through the CLI cannot disagree.

## The one idea: resolve locally, hydrate once, query locally

```
user question
   │
   ├─ resolve_name("Rickleån")          → county / basin / stream / site, exactly spelled
   ├─ find_sites(vattendrag="Rickleån") → lokal_id + provplats_id + has_detail
   ├─ hydrate_basin(24000)              → one API fetch, cached forever (per basin)
   └─ vix_series(lokal_id=…)            → per-year VIX, from SQLite, milliseconds
```

Four rules follow from this:

1. **Never guess a name.** County spellings, watercourse names, and basin codes
   must match the database. `resolve_name` returns what exists, plus the
   `haro_nr` the other tools need. A misspelling comes back as suggestions, not
   as an empty result.
2. **An unambiguous answer or a question.** If `resolve_name` reports
   `ambiguous: true`, or `exact: false`, the agent must show the candidates and
   ask which one the user meant. It must not pick one, and must not hydrate a
   basin before the choice is made. See
   [When a name resolves to several places](#when-a-name-resolves-to-several-places).
3. **Never ask the API for a whole county or the whole country.** The VIX
   detail endpoint's smallest slice is a basin. Hydrate that basin, then query
   locally as often as you like.
4. **Never re-download to answer a new question.** If `find_sites` reports
   `has_detail: 1`, the data is already local.

## Tools

| Tool | Use it when |
|---|---|
| `snapshot_info()` | You need to know how old the data is, or which basins are hydrated. |
| `resolve_name(text, kind?)` | The user names a county, watercourse, basin, or site. |
| `list_counties()` | The county name is uncertain and you want the full list. |
| `list_basins(min_year?)` | You want valid `haro_nr` values with data coverage. |
| `list_streams(lan?, haro_nr?, min_year?)` | You need the exact spelling of a watercourse. |
| `find_sites(lan?, haro_nr?, vattendrag?, species?, min_year?)` | **The lokal_id / provplats_id lookup.** |
| `get_site(lokal_id? / provplats_id?)` | Everything about one site, including any hydrated detail. |
| `hydrate_basin(haro_nr, force?)` | You need per-year VIX and the basin is not hydrated. Without `force`, cached data can be up to 7 days old. |
| `list_vix_fields(match?)` | **The detail-column lookup.** Find a field name before widening a query. |
| `vix_series(..., fields?)` | You have hydrated data and want the per-occasion rows. |
| `refresh_snapshot()` | Administrative; disabled unless the server sets `SERS_ALLOW_REFRESH=1`. |

Resources, for the schema and conventions rather than tool output:

- `sers://snapshot` — current metadata as JSON
- `sers://schema` — `docs/database.md`
- `sers://guide` — this document

## Response shape

Every successful response ends with a provenance block:

```json
"data_version": {
  "built_at": "2026-11-15T14:09:35Z",
  "source_sha256": "ec6500816d1b",
  "schema_version": "3"
}
```

Lists carry `total`, `count`, `offset`, and `truncated`. When `truncated` is
true, page with `offset` — do not raise `limit` until the result stops being
truncated, because `limit` is capped at 1000.

`resolve_name` is not a list, and has its own shape:

```json
{
  "query": "Fräkenbäcken",
  "kind": null,
  "exact": true,
  "exact_total": 2,
  "kinds": { "county": 0, "basin": 0, "stream": 0, "site": 2 },
  "exact_matches": [
    { "kind": "site", "name": "Fräkenbäcken", "lan": "Värmland", "haro_nr": 108000, "lokal_id": "666120-139471" },
    { "kind": "site", "name": "Fräkenbäcken", "lan": "Västerbotten", "haro_nr": 24000, "lokal_id": "713615-174020" }
  ],
  "suggestions": [],
  "truncated": false,
  "ambiguous": true
}
```

`exact_matches` is capped at `limit`; `exact_total` counts everything, and
`truncated` says whether the two differ. `suggestions` is populated only when
nothing matched exactly (`exact: false`) — a typo (`Rickleåm`) or a partial
name (`Fräkenbäck`).

Failures return an error envelope instead of throwing:

```json
{
  "error": {
    "code": "invalid_filter",
    "message": "unknown county: 'Blekninge'",
    "hint": "try one of: Blekinge"
  }
}
```

Codes: `invalid_filter`, `not_found`, `unavailable`, `schema_mismatch`,
`api_unavailable`, `forbidden`, `internal_error`. `schema_mismatch` means the
database was built by a different version of the importer; rebuild it with
`python3 importer/build_db.py --rebuild`, then rehydrate the basins you need. A `hint` is present when the server knows a
better value to try.

## When a name resolves to several places

`ambiguous` is computed by collapsing matches onto the place they name:
sites by `lokal_id`, and a basin plus a watercourse with the same name and the
same `haro_nr` onto one watercourse. So `Rickleån` (basin + stream, haro 24000)
is not ambiguous, while `Fräkenbäcken` (two sites, two basins) is.

| Response | Meaning | Action |
|---|---|---|
| `exact: true`, `ambiguous: false` | One place | Proceed; repeat the name and `haro_nr`/`lokal_id` in the reply. |
| `exact: true`, `ambiguous: true` | Several different places share the name | Present the candidates as a numbered list (max 5) and ask. |
| `exact: false` with `suggestions` | No exact hit, but near names exist | Offer the spellings and ask which is meant. |
| `exact: false`, no suggestions | The name is not in the data | Say so; suggest `list_streams` / `list_counties` or a broader `find_sites`. |

Asking means a numbered list of at most five rows, each with the fields that
distinguish the candidates — name, kind, county, `haro_nr`,
`lokal_id`/`provplats_id`, year range or site count. Do not call
`hydrate_basin` before the choice is made: it is a network fetch per basin, and
the wrong basin costs time and produces a wrong answer.

When `truncated` is true the list is capped, not complete. Say that more exist
and narrow the search with `kind` (`county`/`basin`/`stream`/`site`) or another
filter, rather than listing all of them.

**The one allowed assumption.** An agent may proceed without asking only when
every candidate yields the same value in everything the answer depends on —
for example two rows with the same `haro_nr`, or two names for the same
`lokal_id`. It must then state the assumption in the reply: "I read X as Y
(haro_nr Z); tell me if you meant the other."

Two traps worth knowing, both real:

- `Fräkenbäcken` exists only as a *site*, in two basins (Klammaälven/Värmland
  and Tryssjöbäcken/Västerbotten). No watercourse has that name, so
  `resolve_name("Fräkenbäcken", kind="stream")` returns `exact: false`.
- `Mynningen` is a very common site name (over a hundred sites). An answer
  without a county or watercourse is not an answer.

## Worked example

"Which sites in Rickleån have VIX data, and what did the VIX look like after
2015?"

```
resolve_name("Rickleån")
  → stream Rickleån, Västerbotten, haro_nr 24000, 19 sites

find_sites(vattendrag="Rickleån")
  → 19 sites, each with lokal_id, provplats_id, last_year, has_detail

hydrate_basin(24000)
  → n_rows, min_year, max_year, cached: false      (~1–2 s)

vix_series(vattendrag="Rickleån", min_year=2016)
  → per-occasion rows: år, fiskedatum, vix, viX_klass, öring0, öring, …
```

The default row is 27 stable fields. The detail table actually has 244:
`fields` replaces the default selection with exactly the columns you name,
after looking them up:

```
list_vix_fields(match="täthet")
  → nölax, pred_nölax, … with label_sv/label_en, unit, note

vix_series(vattendrag="Rickleån", min_year=2016, fields=["abbor", "viXh"])
  → same rows plus those two columns; response "fields" lists the selection
```

Unknown names are rejected with suggestions, not silently ignored, so a typo
never produces a column of nulls.

The fourth call is the one that would be impossible against the API alone: it
filters by watercourse across the whole basin, which the detail endpoint does
not support.

## VIX classes

Two encodings for the same five Water Framework Directive classes:

| Detail (`viX_klass`) | Aggregated (`latest_vix_class`) | Label |
|---:|---|---|
| 1 | `H` | Hög |
| 2 | `G` | God |
| 3 | `M` | Måttlig |
| 4 | `O` | Otillräcklig |
| 5 | `D` | Dålig |

`vix_series` adds `vix_class_label` when `viX_klass` is selected (it is in the
default field set). The column itself keeps the API's name and value; an
unknown class code is stored verbatim and reported in the hydration response's
`warnings`, rather than failing the whole basin.

## Registration

### opencode

V2 puts servers under `mcp.servers`. Use the CLI so existing config is
preserved:

```sh
opencode mcp add sers --global -- /home/anders/Private/Hermes/SERS/importer/run_mcp.sh
opencode mcp list
```

The equivalent config, if you prefer to edit it:

```jsonc
{
  "mcp": {
    "servers": {
      "sers": {
        "type": "local",
        "command": ["bash", "/home/anders/Private/Hermes/SERS/importer/run_mcp.sh"],
        "cwd": "/home/anders/Private/Hermes/SERS",
        "environment": { "SERS_DB": "/home/anders/Private/Hermes/SERS/data_raw/sers.sqlite3" }
      }
    }
  }
}
```

`command[0]` must be an executable opencode can find — a relative path such as
`./importer/run_mcp.sh` is not resolved and fails with `PermissionDenied`. Either
use `bash` plus a path, as above, or an absolute path to the script.

For a project-local registration, drop `--global` and run it inside the
project; the server is then written to that project's `opencode.json`. This
repository ships `.opencode/opencode.json` with `sers` already registered and
`skills` pointing at `./skills`, so opening the repository is enough.

### Hermes

Hermes reads MCP servers from `mcp_servers` in `~/.hermes/config.yaml`, and
skills from `~/.hermes/skills/` plus any `skills.external_dirs`. It does not
read `.opencode/opencode.json`, so SERS needs one registration and one skill
entry of its own.

**1. Build the virtualenv once** (the MCP server imports the `mcp` package,
which is not in the system Python):

```sh
cd /home/anders/Private/Hermes/SERS
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

**2. Register the MCP server.** Add this to `~/.hermes/config.yaml`:

```yaml
mcp_servers:
  sers:
    command: "bash"
    args: ["/home/anders/Private/Hermes/SERS/importer/run_mcp.sh"]
    env:
      SERS_DB: "/home/anders/Private/Hermes/SERS/data_raw/sers.sqlite3"
    timeout: 120
    supports_parallel_tool_calls: true
```

- `command` must be an executable on `PATH` (`bash`, `python3`, or an absolute
  path). A bare relative script such as `./importer/run_mcp.sh` is not resolved
  and fails at startup — the same trap as opencode.
- Absolute paths in `args` keep the entry independent of the session's working
  directory. `run_mcp.sh` finds the repository from its own location, so no
  `cwd` is needed.
- Hermes passes only this `env` block plus a safe baseline to a stdio server, so
  an exported `SERS_DB` in your shell never arrives. Put it here if the database
  lives outside the repository; the default is already correct. Add
  `SERS_OFFLINE: "1"` to make network fetches impossible for the agent.
- `timeout: 120` leaves room for `hydrate_basin` (one API request per basin,
  ~7 s worst case). `supports_parallel_tool_calls` is safe: reads are read-only
  per call, and hydration is serialized per basin by a file lock.

The CLI equivalent writes the same entry, but only `command`/`args`:

```sh
hermes mcp add sers --command bash --args /home/anders/Private/Hermes/SERS/importer/run_mcp.sh
```

**3. Point Hermes at the skill.** Either add the repository's skill directory
to the config (keeps `git pull` as the only update step):

```yaml
skills:
  external_dirs:
    - /home/anders/Private/Hermes/SERS/skills
```

or symlink the single skill into the profile:

```sh
ln -s /home/anders/Private/Hermes/SERS/skills/sers ~/.hermes/skills/sers
```

Do not copy `SKILL.md`: the copy will drift from the repository.

**4. Verify.**

```sh
hermes mcp test sers     # connects and lists the tools
hermes mcp list          # shows sers as configured
```

Then start a session (or `/reload-mcp` in a running one) and ask "Vilka lokaler
finns i Rickleån?". Hermes prefixes MCP tools with the server name, so they
appear as `mcp_sers_resolve_name`, `mcp_sers_find_sites`, and so on. A one-shot
check from the shell works too:

```sh
hermes -s sers -q "Vilka lokaler finns i Rickleån?"
```

Skill changes are picked up by the next session; the MCP server is spawned per
session, and a rebuilt database is visible on the next tool call.

Without MCP, the CLI is a complete substitute:

```sh
python3 importer/sers_index.py resolve "Rickleån" --json
python3 importer/sers_index.py sites --vattendrag "Rickleån" --json
python3 importer/sers_index.py hydrate 24000 --json
python3 importer/sers_index.py vix --vattendrag "Rickleån" --from-year 2016 --json
```

Every CLI command accepts `--json` and prints exactly the MCP response.

## Environment

| Variable | Default | Meaning |
|---|---|---|
| `SERS_DB` | `<repo>/data_raw/sers.sqlite3` | Database path. Set it if the server runs outside the repo. |
| `SERS_OFFLINE` | unset | `1` refuses network fetches. `hydrate_basin` then serves cache or returns `api_unavailable`. Local queries always work. |
| `SERS_ALLOW_REFRESH` | unset | `1` enables `refresh_snapshot`. Leave unset so an agent cannot rebuild the index mid-analysis. |

## Multiple agents at once

The server is stateless and safe to run once per agent:

- **Reads** open the database read-only, per call. A rebuild by
  `build_db.py` becomes visible on the next query, not on the next restart.
- **Writes** (hydration) are serialized per basin by a file lock in
  `data_raw/locks/` plus `BEGIN IMMEDIATE`. Two agents hydrating Göta älv at
  the same time produce one download; the second waits and reads.
- **Cache freshness** is 168 hours per basin, so agents share hydration work
  instead of repeating it. A normal call can therefore answer with data up to
  7 days old; `force=True` refetches immediately when the answer must include
  the latest sampling season.
- **Concurrency limit** is the API's, not ours: hydration is one request per
  basin, ~7 s worst case. There is no polling loop to tune.

## Limits worth remembering

- `arter` in the snapshot is a union across all years, so species questions are
  "ever recorded here" unless answered from `vix_sampling`.
- 916 sites have no `provplats_id` and cannot be joined to VIX detail; 162
  detail rows in the largest basin have no `provplats_id` and cannot be joined
  to a site. Both are documented in [`database.md`](database.md).
- `lokal_id` is coordinate-derived and can change if a site is re-surveyed with
  corrected coordinates. Prefer `provplats_id` for a stable identity.
- The database is a derived artifact. If a number has to be defensible, cite
  the snapshot hash from `snapshot_info()` and the basin's `fetched_at` from
  `vix_cache`.
