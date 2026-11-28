# Using KUL from an AI agent

> Windows: use WSL2 and follow the Linux instructions. See
> [windows.md](../windows.md); native Windows and Git Bash alone are not
> supported.

KUL is exposed two ways over the same code path (`datasets/kul/kul_core.py`):

| Surface | For | Entry point |
|---|---|---|
| MCP server (stdio) | Hermes, opencode, any MCP client | `dvfisk-mcp kul` |
| CLI | Humans, and agents that can only run shell commands | `dvfisk kul` |

They return the same JSON, so an answer produced through MCP and an answer
produced through the CLI cannot disagree.

## The one idea: catalog first, hydrate one combination

```
user question
   │
   ├─ resolve_name("Askrikefjärden")     → county / location / fiske, exactly spelled
   ├─ find_locations / get_location      → locations, fishing types, years
   ├─ list_fishing_types / list_years    → the exact fiske string and coverage
   ├─ hydrate_kul(lokal_id, fiske)       → one API slice, all years
   ├─ fangst_summary / depth_summary     → species composition, CPUE, depth
   ├─ length_distribution                → 1 cm classes or individual lengths
   └─ hydrate_kul(..., include_individ=True)
        └─ individ_summary              → age, sex, weight
```

Four rules:

1. **Never guess a name.** County strings are irregular, location names can
   repeat, and `fiske` is a long programme name. Resolve first; use the exact
   `fiske` string.
2. **An unambiguous answer or a question.** If `resolve_name` reports
   `ambiguous: true` or `exact: false`, show the candidates and ask.
3. **Catalog first.** `find_locations`, `get_location`,
   `list_fishing_types`, and `list_years` are local and need no download.
4. **Hydrate one location and fishing type.** That is the smallest slice the
   API offers, and all years arrive in one request. Only add individual fish
   when age, sex, or individual weights are needed.

## Tools

| Tool | Use it when |
|---|---|
| `snapshot_info()` | Catalog age, counts, hydrated combinations. |
| `resolve_name(text, kind?)` | County, location, or fishing-type name. |
| `list_counties()` | County strings and coverage. |
| `find_locations(...)` | **The location lookup.** County, name, `fiske`, year range, species. |
| `get_location(lokal_id? / name?)` | One location with counties, fishing types, years, species. |
| `list_fishing_types(lokal_id)` | Exact `fiske` strings for one location. |
| `list_years(lokal_id, fiske)` | Years available for one combination. |
| `hydrate_kul(lokal_id, fiske, include_individ?, include_langd?)` | Fetch one combination, all years. |
| `fangst_summary(lokal_id, fiske, year?, species?)` | **Species composition, CPUE, BPUE.** |
| `fangst_rows(...)` | Raw per-station rows; the escape hatch. |
| `length_distribution(lokal_id, fiske, species, year?, source?)` | 1 cm classes or individual lengths. |
| `individ_summary(lokal_id, fiske, year?, species?)` | Age, sex, length, weight. |
| `depth_summary(lokal_id, fiske, year?, species?)` | Catch and CPUE by depth stratum. |
| `list_species()` | Species seen in hydrated detail. |
| `list_fields(match?, scope?)` | Column dictionary and units. |
| `refresh_catalog()` | Administrative; disabled unless `KUL_ALLOW_REFRESH=1`. |

Resources:

- `kul://snapshot` — current catalog metadata
- `kul://schema` — `docs/kul/database.md`
- `kul://guide` — this document
- `kul://fields` — full field dictionary

## Response shape

Every successful response ends with:

```json
"data_version": {
  "built_at": "2026-11-27T17:13:00Z",
  "source_sha256": "7b3a9d1fc89f",
  "schema_version": "1"
}
```

Lists carry `total`, `count`, `offset`, and `truncated`. `resolve_name` has its
own shape (`exact`, `exact_total`, `kinds`, `ambiguous`, `suggestions`), like
SERS and NORS.

Failures return an error envelope:

```json
{
  "error": {
    "code": "invalid_filter",
    "message": "unknown fishing type for location 203: 'Nordiska nät'",
    "hint": "try one of: Nordiska nät augusti"
  }
}
```

Codes: `invalid_filter`, `not_found`, `unavailable`, `schema_mismatch`,
`api_unavailable`, `forbidden`, `internal_error`.

## When a name resolves to several places

`ambiguous` is true when more than one distinct location shares a name. County
names and fishing-type names are grouped by their exact string, so one
programme is not ambiguous merely because many locations use it.

| Response | Meaning | Action |
|---|---|---|
| `exact: true`, `ambiguous: false` | One place | Proceed; repeat the exact string and id. |
| `exact: true`, `ambiguous: true` | Several locations share the name | Show candidates and ask. |
| `exact: false` with `suggestions` | Near names exist | Offer the spellings and ask. |
| `exact: false`, no suggestions | Not in the catalog | Broaden the search or check the county. |

## Worked example

"Which species were caught in Askrikefjärden in 2022, and how did the catch
vary with depth?"

```
resolve_name("Askrikefjärden")
  → location 203, Stockholms län

get_location(lokal_id=203)
  → fishing type "Nordiska nät augusti", years 2016–2026

hydrate_kul(203, "Nordiska nät augusti")
  → fangst 2,003 rows, langd 1,768 rows, 2016–2026

fangst_summary(lokal_id=203, fiske="Nordiska nät augusti", year=2022)
  → Mört 1,310, Abborre 1,264, Gärs 314, …
  → CPUE per station observation

depth_summary(lokal_id=203, fiske="Nordiska nät augusti", year=2022)
  → 0,1-3 m: CPUE 162.7; 3-6 m: 102.3; 6-10 m: 112.7; 10-20 m: 76.8

length_distribution(
  lokal_id=203, fiske="Nordiska nät augusti",
  species="Abborre", year=2022, source="langd"
)
  → 1 cm bins, weighted mean and geometric mean
```

For age and sex, hydrate the individual view as well:

```
hydrate_kul(203, "Nordiska nät augusti", include_individ=True)
individ_summary(lokal_id=203, fiske="Nordiska nät augusti", year=2022)
  → Abborre: n=255, mean 205 mm, ages 0–11, Hona/Obestämd
```

## Units and effort

| Quantity | Unit | Field |
|---|---|---|
| Catch count | fish | `fangst.antal` |
| Catch weight | **kg** | `fangst.vikt_kg`, `beraknad_vikt_kg` |
| Effort | net × night | `fangst.anstrangning` |
| CPUE | fish / effort | derived |
| BPUE | kg / effort | derived |
| Length class | **cm** | `langd.langd_cm` |
| Individual length | **mm** | `individ.slutlangd_mm` |
| Individual weight | **g** | `individ.somatisk_vikt_g`, `totalvikt_g` |

Effort is counted **once per station observation** (`obsid`), not once per
species row. Summing `anstrangning` across species rows would overcount.

## Catch type and disturbance

`fangsttyp` is usually `Provfiskad`, but some rows are
`Skadad fångst ospecificerat`. `störning` records disturbance. Filter these
explicitly when only standardized catches should be used.

## Registration

```sh
dvfisk kul …       # CLI
dvfisk-mcp kul     # MCP server on stdio
```

Install the launchers once:

```sh
ln -sfn "$PWD/bin/dvfisk" ~/.local/bin/dvfisk
ln -sfn "$PWD/bin/dvfisk-mcp" ~/.local/bin/dvfisk-mcp
```

### opencode

```sh
opencode mcp add kul --global -- dvfisk-mcp kul
opencode mcp list
```

This repository ships `.opencode/opencode.json` with `sers`, `nors`, and `kul`
registered and `skills` pointing at `./skills`.

### Hermes

```yaml
mcp_servers:
  kul:
    command: "dvfisk-mcp"
    args: ["kul"]
    timeout: 120
    supports_parallel_tool_calls: true

skills:
  external_dirs:
    - /path/to/dvfisk-ai/skills
```

## Environment

| Variable | Default | Meaning |
|---|---|---|
| `KUL_DB` | `data/kul/kul.sqlite3` | Database path. |
| `KUL_OFFLINE` | unset | `1` refuses network fetches; serves cache or fails. |
| `KUL_ALLOW_REFRESH` | unset | `1` enables `refresh_catalog`. |

## Multiple agents at once

- **Reads** open the database read-only per call.
- **Writes** (hydration) are serialized per location/fiske by a file lock in
  `data/kul/locks/` plus `BEGIN IMMEDIATE`.
- **Cache freshness** is 168 hours per combination.
- Concurrent calls for one combination produce one download.

## Limits worth remembering

- County strings can span several counties; the exact `api_lan` is required.
- `fiske` is an exact programme name, not a gear category.
- KUL has no EQR8/Aindex/Eindex; those are NORS.
- Catch weight is kg, individual weight is g, length is cm in `langd` and mm
  in `individ`.
- `langd` is aggregated; `individ` is sampled fish, not the full catch.
- 2026 data may be provisional.
- The database is derived. Cite the catalog hash from `snapshot_info()` and
  the combination's `fetched_at` from `kul_cache`.
