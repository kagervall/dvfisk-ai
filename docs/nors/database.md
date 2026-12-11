# NORS database

`data/nors/nors.sqlite3` is a local index of the **Nationellt Register över
Sjöprovfisken (NORS)** from the SLU DVFisk API. It is built from the aggregated
JSON snapshot and is not the system of record — the API is.

The index exists for a different reason than SERS. The whole aggregated NORS
report is only about **4 MB and 4,328 rows**, so it is fetched and indexed in
full. Lake-level questions — which lakes exist, when they were sampled, what
species were recorded, the latest EQR8/Aindex/Eindex, area, depth — are
answered locally without any network call. The detail endpoints (catch per net
and individual fish lengths) are fetched per lake on demand, because they have
no year filter and one lake is the smallest useful slice.

- **Database file:** `data/nors/nors.sqlite3` (gitignored, a few MB plus
  hydrated detail)
- **Schema version:** 1
- **Built from:** `data/nors/nors_aggregerad_rapport.json`
- **Upstream endpoints:**
  - `GET /api/V1/nors/data-aggregerad/rapport` — aggregated snapshot
  - `GET /api/V1/nors/fangst/rapport` — per-net catch detail (on demand)
  - `GET /api/V1/nors/individ/rapport` — individual fish lengths (on demand)
- **Journal mode:** WAL, so readers keep working while hydration writes

## Quick start

```bash
python3 -m datasets.nors.fetch_nors          # snapshot + reference lists
python3 -m datasets.nors.build_db            # -> data/nors/nors.sqlite3

dvfisk nors info
dvfisk nors resolve Allgunnen
dvfisk nors find --county Kalmar --min-year 2020
dvfisk nors lake --key 631706-151419
dvfisk nors series --key 631706-151419

dvfisk nors hydrate 631706-151419            # catch detail, one lake
dvfisk nors species-summary --key 631706-151419 --year 2022
dvfisk nors depth --key 631706-151419 --year 2022

dvfisk nors hydrate 631706-151419 --individ  # individual lengths
dvfisk nors length --key 631706-151419 --species Abborre --year 2022

dvfisk nors hydrate-county Kalmar            # one request for all lakes
dvfisk nors status --county Kalmar --index eqr8
dvfisk nors compare 631706-151419 625881-143651 --year 2022
```

Agents use the same queries through the MCP server; see
[`agents.md`](agents.md).

Any SQLite client works:

```bash
sqlite3 -header -column data/nors/nors.sqlite3 \
  "select county, count(*) as n_lakes from lake group by county order by n_lakes desc;"
```

## Lineage and rebuild

```text
DVFisk API
  ├─ nors/data-aggregerad/rapport         (~4 MB, one JSON array)
  │    └─ data/nors/nors_aggregerad_rapport.json   source of truth
  │         └─ data/nors/nors.sqlite3              derived, rebuildable
  └─ nors/fangst|individ/rapport          per lake, on demand
       └─ data/nors/nors.sqlite3          + fangst / individ
```

`fetch_nors.py` writes a SHA-256 into
`nors_aggregerad_rapport.meta.json`; `build_db.py` verifies it before loading,
so a hand-edited snapshot is rejected. The database is built into a temporary
file and swapped in only after every row count check passes; a failed build
leaves no partial database.

| Rebuild step | Command |
|---|---|
| Refresh the snapshot (needs network) | `python3 -m datasets.nors.fetch_nors --force` |
| Rebuild an existing database | `python3 -m datasets.nors.build_db --rebuild` |
| Build from a different snapshot | `python3 -m datasets.nors.build_db --data-dir <dir> --db <path>` |
| Skip the optional municipality mapping | `python3 -m datasets.nors.fetch_nors --no-municipalities` |

A rebuild replaces the whole file, so hydrated detail is dropped and is
refetched per lake on demand. Rebuilding while a server is running is safe:
readers open the database per call and therefore see the new file on their next
query.

### Municipality mapping

The aggregated endpoint has no `kommun` field. With the default
`fetch_nors.py` behaviour, the script asks the detail endpoint's `vatten` lists
for every county and municipality and writes
`data/nors/nors_municipalities.json`. The build turns that into
`lake_municipality`, which answers "sjöar i Nybro kommun". The mapping is a few
hundred small requests (~30 s) and can be skipped with `--no-municipalities`;
municipality filters then return `unavailable` with a hint.

## Grain

| Table | Grain | Rows (2026-11-27) |
|---|---|---|
| `lake` | one row per water body (`lake_key`) | 4,099 |
| `lake_site` | one row per aggregate record (`lake_key` + `lokal`) | 4,328 |
| `lake_year` | one row per site and sampled year | 10,454 |
| `lake_species` | one row per site and recorded species | 20,644 |
| `species` | canonical species plus raw alias rows | 56 |
| `county` | counties, including `NORGE` | 22 |
| `drainage_basin` | main drainage basins | 161 |
| `lake_municipality` | lake × municipality | 4,097 |
| `fangst` | per net × species × depth segment, hydrated | 0 until hydrated |
| `individ` | per fish, hydrated | 0 until hydrated |
| `nors_field` | field dictionary | 92 |

Most lakes have one row called `Hela sjön`. Large lakes have several named
sub-sites: Vättern has 36, Mälaren 28, Vänern 20, and Göta älv 25.

```text
county 1──n lake 1──n lake_site 1──n lake_year
                        1──n lake_species
                        └── lake_key ── nors_cache
drainage_basin 1──n lake
lake 1──n lake_municipality
lake 1──n fangst
lake 1──n individ
```

`lake_key` is the leading coordinate id of the API's `sjö` field, e.g.
`631706-151419` for `631706-151419 Allgunnen`. It is the stable identity used
everywhere; the human name is not unique (`Stensjön` exists 23 times).

## Tables

### `lake`

One row per water body. Metadata that is constant across sub-sites.

| Column | Type | Meaning |
|---|---|---|
| `lake_key` | TEXT **PK** | Coordinate id from `sjö`, e.g. `631706-151419`. |
| `name` | TEXT | Name after the id, e.g. `Allgunnen`. |
| `name_folded` | TEXT | Case-folded name for search. |
| `full_name` | TEXT **UNIQUE** | API identity, e.g. `631706-151419 Allgunnen`. |
| `county` | TEXT → `county.lan` | Short county name, e.g. `Kalmar`. |
| `basin_nr` | INTEGER → `drainage_basin` | `haroNr`. |
| `basin_name` | TEXT | `haro`. |
| `eu_cd` | TEXT | EU water body code; blank for some lakes. |
| `area_ha` | REAL | Lake area in hectares. |
| `max_depth_m` | REAL | Maximum depth in metres. |
| `elevation_m` | REAL | Elevation above sea level in metres. |
| `n_sites` | INTEGER | Number of sub-sites (`lokal` rows). |
| `first_year`, `last_year` | INTEGER | Survey coverage across all sub-sites. |
| `url` | TEXT | Link to the NORS report page. |

### `lake_site`

One row per aggregate record (one `lokal`). Statistics are per site.

| Column | Type | Meaning |
|---|---|---|
| `lake_key`, `lokal` | TEXT **PK** | Site identity. `lokal` is `Hela sjön` for most lakes. |
| `station_id` | INTEGER | `nationelltÖvervakningsstationsID`; not unique. |
| `sweref99_n`, `sweref99_e` | INTEGER | Coordinates, SWEREF99 TM. |
| `n_years`, `n_occasions` | INTEGER | Sampled years and survey occasions. |
| `first_year`, `last_year` | INTEGER | Coverage. |
| `latest_eqr8`, `eqr8_class` | REAL, TEXT | Latest `eqR8`, e.g. `0.39` and `M`. |
| `latest_aindex`, `aindex_class` | REAL, TEXT | Latest `AindexW5`. |
| `latest_eindex`, `eindex_class` | REAL, TEXT | Latest `EindexW3`. |
| `npue_total`, `wpue_total` | REAL | Official **benthic-net** CPUE. |
| `npue_0_3` … `npue_75_plus` | REAL | Benthic NPUE per depth zone. |
| `dominant_species`, `dominant_species_pct` | TEXT, REAL | `vanlArt`, share in percent. |
| `second_species`, `second_species_pct` | TEXT, REAL | Second most common species. |
| `n_species` | INTEGER | Union across all sampled years. |
| `no_catch` | INTEGER 0/1 | `fångadeArter` was exactly `Ingen fångst`. |
| `roach_lt_100` … `roach_141_150` | INTEGER | Roach counts in 10 mm classes below 150 mm. |
| `method` | TEXT | `Stand`, `Oklas`, or `Inven`. Only `Stand` has indices. |
| `net_type` | TEXT | Latest `bNätTyp`, e.g. `Bnord12`. |
| `years_raw`, `eqr8_raw` | TEXT | Raw comma-separated `allaFiskeår` / `allaEQR8`. |
| `n_eqr8` | INTEGER | Number of values in `eqr8_raw`. |
| `eqr8_mapping` | TEXT | `complete` when `n_eqr8 == n_years`, else `unknown`. |
| `url` | TEXT | Report link. |

### `lake_year`

| Column | Type | Meaning |
|---|---|---|
| `lake_key`, `lokal`, `year` | **PK** | Site and sampled year. |
| `eqr8` | REAL | Only filled when `eqr8_mapping = 'complete'`; otherwise NULL. |

This table records **that** a year was sampled. It deliberately does not map
`allaEQR8` positionally when the counts differ; see
[Known limitations](#known-limitations).

### `lake_species`

| Column | Type | Meaning |
|---|---|---|
| `lake_key`, `lokal`, `species` | **PK** | Recorded species, using the aggregate endpoint's spelling. |

The aggregate's `fångadeArter` is a union across all years. Use
`species_alias` / `list_species()` to match `Gers` and `Gärs`.

### `county`

| Column | Type | Meaning |
|---|---|---|
| `lan` | TEXT **PK** | Aggregated endpoint's short name, e.g. `Kalmar`. |
| `api_lan` | TEXT | Detail endpoint's name, e.g. `Kalmar Län`; NULL for `NORGE`. |
| `has_detail` | INTEGER 0/1 | Whether the detail endpoint covers the county. |

### `drainage_basin`

`haro_nr` **PK**, `name`. 161 basins with NORS data.

### `status_class`

The five Water Framework Directive classes: `H` Hög, `G` God, `M` Måttlig,
`O` Otillräcklig, `D` Dålig. `lake_site` references it for EQR8, Aindex and
Eindex.

### `species` and `species_alias`

`species(name, canonical, n_lakes)` contains canonical names plus raw alias
rows; `species_alias(alias, canonical)` maps `Gers` → `Gärs` and `Benlöja` →
`Löja`. `list_species()` returns one row per canonical name with its aliases.

### `lake_municipality`

`lake_key`, `kommun`, `lan`. Optional, built from the municipality mapping
that `fetch_nors.py` writes by default; `--no-municipalities` skips it. A lake
can belong to more than one municipality.

### `nors_cache`

One row per hydrated lake or county and detail kind.

| Column | Meaning |
|---|---|
| `scope`, `scope_key` | `lake` + `lake_key`, or `county` + short county name (`Kalmar`). |
| `kind` | `fangst` or `individ`. |
| `lan`, `vatten` | Detail endpoint parameters used for the fetch. `vatten` is NULL for a county fetch. |
| `fetched_at` | UTC ISO 8601. |
| `status` | `ok`, `empty`, or an error status. |
| `n_rows`, `min_date`, `max_date` | Coverage of the stored rows. |
| `sha256` | Digest of the sorted catch-row content hashes, for comparing fetches. |

Cache reuse depends on `fetched_at`: a lake or county younger than 168 h is
served without a network call unless `force` is set. **Without `force`, a
hydration can therefore return data up to 7 days old.**

There are two hydration paths:

- **Lake** (`hydrate_lake`): one lake, the smallest useful slice. Stored as
  `scope='lake'`, `scope_key=lake_key`.
- **County** (`hydrate_county`): one request for the whole county, stored as
  `scope='county'`, `scope_key=lan`. Rows are distributed to `lake_key` by
  matching the API's `vatten` to `lake.full_name`. A county fetch replaces the
  `fangst` or `individ` rows for every lake in that county, so it is the bulk
  alternative for cross-lake analyses.

Query tools use the lake cache first, then the county cache. `find_lakes`
reports `has_fangst` / `has_individ` true when either covers the lake.
`get_lake`, `lake_series`, `species_summary`, `depth_summary`,
`length_distribution` and `catch_rows` all work from the county cache without
a lake-level fetch.

A county catch fetch is 0.4–30 MB (274 MB for the whole country); a county
individual fetch is much larger. Keep `include_individ=False` unless length
distributions are needed for many lakes.

### `fangst`

Per-net catch detail, the per-year data the aggregate cannot provide.
Populated for individually hydrated lakes and for counties hydrated in bulk.

| Column | Type | Meaning |
|---|---|---|
| `row_id` | INTEGER **PK** | Synthetic id. |
| `lake_key` | TEXT → `lake` | Water body. |
| `lan`, `vatten`, `lokal` | TEXT | Detail endpoint identity. |
| `datum` | TEXT | Survey date, ISO. |
| `year` | INTEGER | Extracted year. |
| `net_number`, `net_number_int` | TEXT, INTEGER | Net number, raw and numeric. |
| `net_type` | TEXT | `B` benthic, `P` pelagic. |
| `net_code` | TEXT | E.g. `Bnord12`, `Pnord11`. |
| `species` | TEXT | Detail spelling, e.g. `Gärs`. |
| `depth_from`, `depth_to`, `depth_zone` | REAL, REAL, TEXT | Depth segment. |
| `count`, `weight_g` | REAL | Catch count and weight. Zero rows are real. |
| `content_hash` | TEXT | SHA-256 of the full API row (for comparison only). |

There is **no natural key**: a pelagic net is split into several depth
segments, so the same `(lake, datum, net_number, species)` can appear more than
once with different depths. All rows are stored. A refresh deletes and
reinserts the lake's rows inside one `BEGIN IMMEDIATE` transaction.

### `individ`

Per-fish lengths. One row per fish, hydrated on demand.

| Column | Type | Meaning |
|---|---|---|
| `row_id` | INTEGER **PK** | Synthetic id. |
| `lake_key` | TEXT → `lake` | Water body. |
| `datum`, `year`, `lokal` | | Survey identity. |
| `net_number` | INTEGER | Net number. |
| `species` | TEXT | Detail spelling. |
| `length_mm` | REAL | Fish length in millimetres. |

Identical lengths on the same net are **legitimate separate fish** and are
never deduplicated.

### `nors_field`

The dictionary behind `list_fields()`: one row per column and scope, with
Swedish/English labels, unit, and notes. It explains cryptic names such as
`npue_3`, `nMört131_140`, `b_P`, and `eqr8_mapping`.

## Views

### `v_lake_overview`

One row per lake with first/last year, number of site rows, and how many sites
have an EQR8.

### `v_species`

Canonical species with lake counts and a comma-separated alias list.

### `v_lake_year`

`lake_key`, `lake_name`, `lokal`, `year`, `eqr8`, `eqr8_mapping`.

## API field → column mapping

| API field | Column |
|---|---|
| `sjö` | `lake.full_name` + `lake.lake_key` + `lake.name` |
| `län` | `lake.county` / `county.lan` |
| `haroNr` | `lake.basin_nr` |
| `haro` | `lake.basin_name` |
| `eU_CD` | `lake.eu_cd` |
| `area` | `lake.area_ha` |
| `maxDjup` | `lake.max_depth_m` |
| `höH` | `lake.elevation_m` |
| `lokal` | `lake_site.lokal` |
| `nationelltÖvervakningsstationsID` | `lake_site.station_id` |
| `sweref99N` / `sweref99E` | `lake_site.sweref99_n` / `sweref99_e` |
| `antalFisken` | `lake_site.n_occasions` |
| `förstaFiskeår` / `senasteFiskeår` | first/last year |
| `allaFiskeår` | `lake_year.year` |
| `fångadeArter` | `lake_species.species`, or `no_catch` |
| `allaEQR8` | `lake_site.eqr8_raw` + `lake_year.eqr8` when complete |
| `eqR8` | `lake_site.latest_eqr8` + `eqr8_class` |
| `aindexW5` | `lake_site.latest_aindex` + `aindex_class` |
| `eindexW3` | `lake_site.latest_eindex` + `eindex_class` |
| `npueTot` / `wpueTot` | `lake_site.npue_total` / `wpue_total` (benthic) |
| `npue_3` … `npue75_` | `lake_site.npue_0_3` … `npue_75_plus` |
| `vanlArt` / `vanlArtWProc` | `dominant_species` / `dominant_species_pct` |
| `nästVanlArt` / `nästVanlArtWProc` | `second_species` / `second_species_pct` |
| `nMört_100` … `nMört141_150` | `roach_lt_100` … `roach_141_150` |
| `senasteMetod` | `lake_site.method` |
| `bNätTyp` | `lake_site.net_type` |
| `url` | `lake.url` / `lake_site.url` |
| detail `datum` | `fangst.datum` / `individ.datum` |
| detail `nätnummer` | `net_number` + `net_number_int` |
| detail `b_P` | `net_type` |
| detail `nätkod` | `net_code` |
| detail `art` | `species` |
| detail `djup1` / `djup2` / `djupzon` | `depth_from` / `depth_to` / `depth_zone` |
| detail `antal` / `vikt` | `count` / `weight_g` |
| detail `längd` | `individ.length_mm` |

## Measured sizes

| Slice | Size | Rows | Time |
|---|---:|---:|---:|
| Aggregated report | 4.1 MB | 4,328 | 0.2 s |
| Catch detail, whole country | 274 MB | 1.16 M | 2–15 s per county |
| Catch detail, one large lake | 0.56 MB | 2,300 | 0.1 s |
| Individual fish, one large lake | 3.6 MB | 22,396 | 0.4 s |
| Individual fish, whole country (estimate) | 1–1.5 GB | 7–10 M | — |

The per-lake numbers are from Västra Skälsjön, which has 48 survey dates. A
typical lake is far smaller, which is why one lake is the hydration unit.

## Known limitations

**EQR8 is only for standardized surveys.** `senasteMetod` is `Stand`, `Oklas`,
or `Inven`; only `Stand` rows have EQR8/Aindex/Eindex. 2,029 of 4,328 site rows
have a latest EQR8; 2,299 do not.

**Per-year EQR8 is not always knowable.** `allaEQR8` is a comma-separated
series with no year labels. It can be mapped only when its value count equals
the year count; then every year has exactly one value. When the counts differ,
the missing values could belong to any year, so `lake_year.eqr8` stays NULL and
`lake_site.eqr8_mapping` says `unknown`. Only the latest `eqR8` is reliable.

**Species are not attributable to a year in the aggregate.** `fångadeArter` is
the union across all years. Per-year species exist only in `fangst`, which
requires hydration.

**NPUE/WPUE are benthic-net figures.** `npueTot` and `wpueTot` use the benthic
nets only; pelagic catches are excluded. This was verified against a lake
where 474 benthic fish over 40 nets gives exactly 11.85, the official
`npueTot`. `npue_3` … `npue75_` are benthic NPUE per depth zone, not a
length distribution.

**Roach length classes stop at 150 mm.** `nMört_100` is the count below 100
mm; `nMört141_150` is 141–150 mm. There is no class above 150 mm in the
aggregate; use `individ` for a complete length distribution.

**Species names differ between endpoints.** The aggregate says `Gers` and
`Benlöja`; the detail says `Gärs` and `Löja`. The species table maps them, but
the raw values are preserved.

**County names differ between endpoints.** The aggregate uses `Kalmar`; the
detail requires `Kalmar Län`. `county.api_lan` holds the mapping. `NORGE` exists
only in the aggregate and cannot be hydrated.

**Unknown filters return an empty list, not an error.** The detail API returns
HTTP 200 with `[]` for an unknown county, municipality, or lake. The core
validates names against the index before fetching; an empty detail result for a
valid lake means the lake has no detail rows, not that the name was wrong.

**There is no year filter on the detail endpoints.** `ar` is accepted but
ignored. Hydrate one lake and filter locally.

**2026 data may be provisional.** The snapshot already contains 100 rows with
`last_year = 2026`. Say so when presenting the latest season.

**Lake names are highly ambiguous.** 342 names map to more than one lake;
`Stensjön` exists 23 times. Always resolve to `lake_key`.

**A lake can have several sub-sites.** Vättern has 36 `lokal` rows. Lake-level
metadata is shared, but years and indices are per `lokal`.

## Example queries

Lakes per county:

```sql
select county, count(*) as n_lakes
from lake
group by county
order by n_lakes desc;
```

Lakes with bad EQR8 status in Kalmar:

```sql
select lake_key, name, latest_eqr8, eqr8_class
from lake l
join lake_site s using (lake_key)
where l.county = 'Kalmar' and s.eqr8_class = 'D'
order by latest_eqr8;
```

Lakes sampled in 2025 or later:

```sql
select distinct l.lake_key, l.name, l.county, s.last_year
from lake l
join lake_site s using (lake_key)
where s.last_year >= 2025
order by s.last_year desc, l.county, l.name;
```

Years and EQR8 for one lake:

```sql
select year, eqr8
from lake_year
where lake_key = '631706-151419'
order by year;
```

Species ever recorded in one lake, with the canonical mapping:

```sql
select ls.species, coalesce(sa.canonical, ls.species) as canonical
from lake_species ls
left join species_alias sa on sa.alias = ls.species
where ls.lake_key = '631706-151419'
order by ls.species;
```

Per-species catch in one hydrated lake and year:

```sql
select species, sum(count) as n, sum(weight_g) as weight_g
from fangst
where lake_key = '631706-151419' and year = 2022 and net_type = 'B'
group by species
order by n desc;
```

Per-depth-zone catch, matching the NORS report table:

```sql
select depth_zone,
       count(distinct datum || '|' || net_number) as n_nets,
       sum(count) as n_fish,
       sum(weight_g) as weight_g
from fangst
where lake_key = '631706-151419' and year = 2022 and net_type = 'B'
group by depth_zone
order by depth_zone;
```

Which lakes are hydrated:

```sql
select scope_key as lake_key, kind, fetched_at, n_rows, min_date, max_date
from nors_cache
where status = 'ok'
order by fetched_at desc;
```
