# SERS database

`data_raw/sers.sqlite3` is a local index of the **Swedish Electrofishing
Register (SERS)** aggregated data from the SLU DVFisk API. It is built from a
JSON snapshot and is not the system of record — the API is.

The index exists to make further API calls cheap. The VIX detail endpoint has
no site or stream filter, so the smallest useful slice is a drainage basin:
the smallest basin is roughly 165 KB / 0.2 s, the largest 42 MB / 7 s, while
the full report is roughly 360 MB / 100 s. Query the index to choose `haroNr`
values, then hydrate only those into `vix_sampling` (see
[`agents.md`](agents.md)).

- **Database file:** `data_raw/sers.sqlite3` (gitignored, ~20 MB, plus
  hydrated VIX detail)
- **Schema version:** 2
- **Built from:** `data_raw/sers_aggregerad_rapport.json`
- **Upstream endpoints:**
  `GET https://dvfisk.slu.se/api/V1/sers/data-aggregerad/rapport` (aggregated
  snapshot) and `GET https://dvfisk.slu.se/api/V1/sers/data-vix/rapport` (per
  basin VIX detail, hydrated on demand)
- **Journal mode:** WAL, so readers keep working while hydration writes

## Quick start

```bash
python3 importer/fetch_sers.py          # snapshot -> data_raw/*.json
python3 importer/build_db.py            # snapshot -> data_raw/sers.sqlite3

python3 importer/sers_index.py info
python3 importer/sers_index.py plan --limit 10
python3 importer/sers_index.py hydrate 79080      # fetch one basin's VIX detail
python3 importer/sers_index.py vix --basin 79080 --from-year 2020
```

Agents use the same queries through the MCP server; see
[`agents.md`](agents.md).

Any SQLite client works:

```bash
sqlite3 -header -column data_raw/sers.sqlite3 \
  "select lan, count(*) as n_sites from site group by lan order by n_sites desc;"
```

## Lineage and rebuild

```
DVFisk API
  └─ sers/data-aggregerad/rapport      (one JSON array, ~20 MB)
       └─ data_raw/sers_aggregerad_rapport.json   source of truth
            └─ data_raw/sers.sqlite3              derived, rebuildable
```

`fetch_sers.py` writes a SHA-256 into `sers_aggregerad_rapport.meta.json`;
`build_db.py` verifies it before loading, so a hand-edited snapshot is
rejected. The database is built into a temporary file and swapped in only
after every row count check passes; a failed build leaves no partial database.

| Rebuild step | Command |
|---|---|
| Refresh the snapshot (needs network) | `python3 importer/fetch_sers.py --force` |
| Rebuild an existing database | `python3 importer/build_db.py --rebuild` |
| Build from a different snapshot | `python3 importer/build_db.py --data-dir <dir> --db <path>` |

`build_db.py` refuses to overwrite an existing database without `--rebuild`.
A rebuild replaces the whole file, so hydrated VIX detail is dropped and is
refetched per basin on demand. Rebuilding while a server is running is safe:
readers open the database per call and therefore see the new file on their next
query.

## Grain

The API aggregates **all sampling occasions for one site into one row**. That
gives three tables at different grains:

| Table | Grain | Rows |
|---|---|---|
| `site` | one row per site (`lokal_id`) | 24,967 |
| `site_year` | one row per site **and sampled year** | 89,496 |
| `site_species` | one row per site **and recorded species** | 78,438 |
| `vix_sampling` | one row per sampling occasion, per hydrated basin | 0 until hydrated |

```
county 1──n site 1──n site_year
               1──n site_species
drainage_basin 1──n site
              1──n vix_sampling ── (provplats_id) ── site
vix_class 1──n site            (latest_vix_class)
```

`site.lokal_id` is the primary key. `site.provplats_id` is `UNIQUE` and is the
join key to the VIX detail endpoint's `provplatsID`. `site.stations_id` groups
sites (38 station IDs are shared by more than one site) and is **not** unique.

## Tables

### `site`

One row per site. 31 columns.

| Column | Type | Nulls | Meaning |
|---|---|---:|---|
| `lokal_id` | TEXT **PK** | 0 | Site record ID, e.g. `624135-151205`. Coordinate-derived, unique per site row. |
| `provplats_id` | INTEGER **UNIQUE** | 916 | National sampling-site ID (`nationelltProvplatsID`). Joins to VIX `provplatsID`. |
| `stations_id` | INTEGER | 4 | National monitoring-station ID. Parent grouping, not unique. |
| `lan` | TEXT → `county.lan` | 0 | County (län). |
| `haro_nr` | INTEGER → `drainage_basin.haro_nr` | 0 | Main drainage basin code (`hflodomr`), e.g. `79080`. |
| `vattendrag` | TEXT | 0 | Watercourse name. |
| `lokal` | TEXT | 1,669 | Site name within the watercourse. |
| `eu_cd` | TEXT | 5,224 | EU surface-water body code. |
| `ms_cd` | TEXT | 3,017 | Member-state water body code. |
| `svar_ver` | TEXT | 5,224 | Water-body reporting version (e.g. `SVAR2016`). |
| `sweref99_n` | INTEGER | 0 | Northing, SWEREF99 TM. |
| `sweref99_e` | INTEGER | 0 | Easting, SWEREF99 TM. |
| `n_occasions` | INTEGER | 0 | Number of sampling occasions (`antalFisken`). **Not** the number of years — repeat visits are counted. |
| `n_years` | INTEGER | 0 | Derived: number of distinct sampled years. |
| `n_vix_values` | INTEGER | 0 | Derived: number of VIX values reported for the site. |
| `first_year` | INTEGER | 0 | First sampling year. |
| `last_year` | INTEGER | 0 | Most recent sampling year. |
| `fished_area` | REAL | 85 | Fished area (`avfiskadYta`). Unit not declared by the API (SERS uses m²). |
| `no_catch` | INTEGER 0/1 | 0 | Derived: 1 when `arter` was exactly `Ingen fångst`. |
| `trout_min_density` | REAL | 35 | Trout density, lower bound. Unit not declared by the API. |
| `trout_max_density` | REAL | 35 | Trout density, upper bound. |
| `trout0_min_density` | REAL | 96 | Trout age-0 density, lower bound. |
| `trout0_max_density` | REAL | 96 | Trout age-0 density, upper bound. |
| `predicted_salmonid_density` | REAL | 1,080 | Predicted salmonid density for the site. |
| `trout0_share` | REAL | 96 | Share of samples containing age-0 trout, 0–1. |
| `trout_large_share` | REAL | 35 | Share of samples containing trout larger than age 0, 0–1. |
| `water_velocity` | TEXT | 405 | Velocity class: `Ström`, `Stråk/For`, `Lugn`, `Ström/Str`, `Lugn/Strö`. |
| `latest_vix_value` | REAL | 1,123 | Parsed from `senasteVIX`, e.g. `0,28 (M)` → `0.28`. |
| `latest_vix_class` | TEXT → `vix_class.code` | 1,123 | Status class letter from `senasteVIX`. |
| `alla_vix_raw` | TEXT | 1,002 | Raw comma-separated VIX series. See [Limitations](#known-limitations). |
| `url` | TEXT | 0 | Link to the SERS report page for the site. |

### `site_year`

| Column | Type | Meaning |
|---|---|---|
| `lokal_id` | TEXT → `site.lokal_id` | Site. |
| `year` | INTEGER | Sampled year, exploded from `fiskeår`. |

Primary key `(lokal_id, year)`. `fiskeår` is a comma-separated list at the API
(`2017,2025`); sites were sampled in 1–59 distinct years, 10,392 sites in more
than one year.

This table records **that** a year was sampled. It deliberately carries no
species or VIX columns; see below.

### `site_species`

| Column | Type | Meaning |
|---|---|---|
| `lokal_id` | TEXT → `site.lokal_id` | Site. |
| `species` | TEXT | Species name, exploded from `arter`. |

Primary key `(lokal_id, species)`. 57 distinct species; `Ingen fångst` is not a
species row, it is `site.no_catch = 1`. Top species: Öring (16,556 sites),
Elritsa (8,115), Gädda (6,897), Lake (6,682), Stensimpa (5,987).

### `county`

| Column | Type | Meaning |
|---|---|---|
| `lan` | TEXT **PK** | County name. 21 rows. |

### `drainage_basin`

| Column | Type | Meaning |
|---|---|---|
| `haro_nr` | INTEGER **PK** | Main drainage basin code. |
| `name` | TEXT | Basin name, e.g. `79080` → `Mellan Bruatorpsån och Lyckebyån`. |

192 rows. The reference basin list and the codes present in `site` cover
exactly the same set, so every basin in the table has electrofishing data.

### `vix_class`

| Code | Label | Sites |
|---|---|---:|
| `H` | Hög | 959 |
| `G` | God | 9,944 |
| `M` | Måttlig | 5,901 |
| `O` | Otillräcklig | 2,363 |
| `D` | Dålig | 4,677 |

The five Water Framework Directive status classes. Stored as a table so a
correction is one `UPDATE`; `site.latest_vix_class` references it. 1,123 sites
have no VIX value.

### `meta`

Key/value provenance for the build.

| Key | Example |
|---|---|
| `schema_version` | `2` |
| `source` | `DVFisk API sers_aggregerad_rapport.json` |
| `source_sha256` | `14b8f699…` |
| `snapshot_fetched_at` | `2026-11-14T19:17:50Z` |
| `built_at` | `2026-11-15T13:57:20Z` |
| `site_count` | `24967` |
| `site_year_count` | `89496` |
| `site_species_count` | `78438` |

`snapshot_fetched_at` is copied from the fetch sidecar and answers "how old is
the data?" without inspecting the JSON file. `built_at` answers "when was this
database last written?" — they differ when a snapshot is rebuilt unchanged.

### `vix_cache`

One row per drainage basin whose VIX detail has been hydrated. Written by
`sers_core.hydrate_basin()`; empty in a fresh build.

| Column | Type | Meaning |
|---|---|---|
| `haro_nr` | INTEGER **PK** → `drainage_basin.haro_nr` | Basin. |
| `fetched_at` | TEXT | When the detail payload was retrieved (UTC, ISO 8601). |
| `status` | TEXT | `ok` on success. |
| `n_rows` | INTEGER | Rows stored for the basin. |
| `min_year`, `max_year` | INTEGER | Coverage of the stored rows. |
| `sha256` | TEXT | Digest of the sorted per-row content hashes, so two hydrations of the same basin are comparable. |

Cache reuse depends on `fetched_at`: a basin younger than
`DEFAULT_VIX_MAX_AGE_HOURS` (168 h) is served without a network call unless
`force` is set.

### `vix_sampling`

Per-occasion VIX detail, the per-year data the aggregated snapshot cannot
provide. Populated only for hydrated basins.

| Column | Type | Meaning |
|---|---|---|
| `row_id` | INTEGER **PK** | Synthetic id. |
| `haro_nr` | INTEGER → `drainage_basin.haro_nr` | Basin the row was fetched under. |
| `content_hash` | TEXT | SHA-256 of the full API row. |
| `provplats_id` | INTEGER | `provplatsID`; joins to `site.provplats_id`. **Null for 162 of 10,484 rows in the largest basin.** |
| `fiskedatum` | TEXT `YYYYMMDD` | Sampling date, as the API sends it. |
| `year`, `month` | INTEGER | Derived from `fiskedatum`. |
| `lokalnr` | TEXT | Local site number within the watercourse. Often empty. |
| `vattendrag`, `lokal`, `kommun`, `lan` | TEXT | Names as reported at sampling time. |
| `vix` | REAL | VIX index. |
| `vix_klass` | INTEGER 1–5 | Detail endpoint's status class: 1 Hög, 2 God, 3 Måttlig, 4 Otillräcklig, 5 Dålig. |
| `artantal` | REAL | Number of species caught. |
| `trout0`, `trout`, `trout_total` | REAL | Trout densities: age 0, older, total. From `öring0`, `öring`, `öringtot`. |
| `salmon0`, `salmon`, `salmon_total` | REAL | Salmon, same three. |
| `grayling0`, `grayling`, `grayling_total` | REAL | Grayling, same three. |
| `method` | TEXT | `Kvant`, `Kval` … (`metod`). |
| `purpose` | TEXT | `Rmö`, `Rmo`, … (`syfte`). |
| `area`, `width`, `length`, `water_temp` | REAL | `area`, `bredd`, `langd`, `vattente`. |

Unique on `(haro_nr, content_hash)`. There is **no natural key**: across the
10,484 rows of basin 108000, even
`(provplats_id, fiskedatum, lokalnr, metod, syfte)` leaves 15 duplicates, while
every full row is distinct. A natural-key upsert would silently drop rows, so
duplicates are rejected by the content hash instead.

Refresh replaces the basin atomically: `DELETE WHERE haro_nr = ?` then insert,
in one `BEGIN IMMEDIATE` transaction, behind a per-basin file lock
(`data_raw/locks/vix-<haro_nr>.lock`). Two processes hydrating the same basin
produce one download; the second waits and then reads the cache.

## Views

### `v_basin_summary`

Basins that have data, with site/stream counts and year span. Use this to pick
a `haroNr` before fetching VIX detail.

| Column | Meaning |
|---|---|
| `haro_nr`, `basin_name` | Basin identity. |
| `n_sites` | Sites in the basin. |
| `n_streams` | Distinct watercourses. |
| `first_year`, `last_year` | Coverage. |

```sql
select * from v_basin_summary order by n_sites desc limit 10;
```

### `v_species_by_stream`

`lan`, `vattendrag`, `species`, `n_sites` — species richness per watercourse.

```sql
select vattendrag, count(*) as n_species
from v_species_by_stream
where lan = 'Blekinge'
group by vattendrag
order by n_species desc
limit 5;
```

## API field → column mapping

| API field | Column |
|---|---|
| `län` | `site.lan` |
| `hflodomr` | `site.haro_nr` |
| `huvudflodområde` | `drainage_basin.name` |
| `vattendrag` | `site.vattendrag` |
| `lokal` | `site.lokal` |
| `lokalID` | `site.lokal_id` |
| `nationelltProvplatsID` | `site.provplats_id` |
| `nationelltÖvervakningsstationsID` | `site.stations_id` |
| `eU_CD` / `mS_CD` / `svaR_Ver` | `site.eu_cd` / `ms_cd` / `svar_ver` |
| `sweref99N` / `sweref99E` | `site.sweref99_n` / `sweref99_e` |
| `antalFisken` | `site.n_occasions` |
| `förstaFiskeår` / `senasteFiskeår` | `site.first_year` / `last_year` |
| `fiskeår` | `site_year.year` |
| `avfiskadYta` | `site.fished_area` |
| `arter` | `site_species.species`, or `site.no_catch` |
| `öringLägstaTäthet` / `öringHögstaTäthet` | `site.trout_min_density` / `trout_max_density` |
| `öring0LägstaTäthet` / `öring0HögstaTäthet` | `site.trout0_min_density` / `trout0_max_density` |
| `predikteradTäthetLaxfisk` | `site.predicted_salmonid_density` |
| `andelMedÖring0Proc` | `site.trout0_share` |
| `andelMedÖringStörreProc` | `site.trout_large_share` |
| `vattenhastighet` | `site.water_velocity` |
| `senasteVIX` | `site.latest_vix_value` + `latest_vix_class` |
| `allaVIX` | `site.alla_vix_raw` + `n_vix_values` |
| `url` | `site.url` |

## VIX detail versus the aggregated snapshot

The two sources overlap but are not interchangeable:

| Question | Answer from |
|---|---|
| Which sites exist, their coordinates, species, density bounds | `site` (snapshot) |
| Which years were sampled at a site | `site_year` (snapshot) |
| The site's most recent VIX value and class | `site.latest_vix_value` (snapshot) |
| VIX, class, species count, and fish densities **per year** | `vix_sampling` (hydrated detail) |

`vix_sampling.vix_klass` is an integer 1–5 while `site.latest_vix_class` is a
letter. They were verified against overlapping sites: `2` ↔ `G` (God),
`5` ↔ `D` (Dålig). Never join the two on the class column; translate first.

`hydrate_basin()` fetches one basin and stores the curated columns only — 29 of
the endpoint's 244. The rest of the row is stable and refetchable, and storing
it would roughly double the database for data no query needs.

Measured payload sizes, for planning:

| Basin | JSON | Rows | Fetch time |
|---|---:|---:|---:|
| 79080 (Mellan Bruatorpsån och Lyckebyån) | 165 KB | 41 | 0.2 s |
| 32000 (Lögdeälven) | 8.8 MB | 2,193 | 0.7 s |
| 108000 (Göta älv) | 42 MB | 10,484 | 6.6 s |

## Known limitations

These are properties of the source endpoint, not of the build.

**Species are not attributable to a year.** `arter` is the union of every
species recorded at the site across all its sampling years. `site_species`
therefore answers "was species X ever recorded here", not "in which year".
Per-year species exist only in the VIX detail endpoint.

**VIX series cannot be mapped to years.** `allaVIX` has one value per
computed VIX index, but the count does not match the year count for 1,748
sites (and is never larger than the occasion count). Positional attribution
would invent data, so only the raw string and its length are stored. For
per-year VIX, hydrate the basin and read `vix_sampling`, which carries the
date for every occasion.

**`n_occasions` is not `n_years`.** 655 sites were visited more than once in
a year. `antalFisken` counts occasions and is always ≥ `n_years`.

**916 sites have no `provplats_id`.** They cannot be joined to VIX detail.
They are not the same set as the 1,123 sites without a VIX value: 562 sites
have an ID but no VIX value, and 561 have neither.

**Some VIX detail rows cannot be joined to a site.** 162 of the 10,484 rows in
basin 108000 have no `provplatsID`. They are stored — dropping them would lose
real sampling occasions — and can be reached by basin, watercourse, or year,
but not by `lokal_id`.

**A site can appear under more than one basin.** `site.haro_nr` is the main
drainage basin (`hflodomr`); `vix_sampling.haro_nr` is the basin a row was
fetched under. They agree for the same site, but a watercourse that crosses a
basin boundary is split across `haroNr` values, so a name lookup can return
several basins. `resolve_name()` shows all of them.

**`lokal_id` is a record ID, not a permanent physical identity.** It is
coordinate-derived. If a site is re-surveyed with corrected coordinates, a new
ID can appear in a future snapshot. Use `provplats_id` where you need a stable
identity, and treat `vattendrag` + `lokal` as the human-readable site.

**Units are not declared by the API.** Density and area fields have no unit in
the OpenAPI schema. SERS normally reports densities per 100 m² and area in m²;
confirm before publishing derived figures.

**The `…Proc` fields are fractions, not percentages.** `andelMedÖring0Proc`
and `andelMedÖringStörreProc` hold values from 0 to 1 despite the name. They
are stored unchanged as `trout0_share` and `trout_large_share`; multiply by 100
only when displaying a percentage.

## Example queries

Sites per county with year coverage:

```sql
select lan, count(*) as n_sites, min(first_year) as first, max(last_year) as last
from site
group by lan
order by n_sites desc;
```

The oldest continuously monitored sites:

```sql
select lokal_id, vattendrag, lokal, first_year, last_year, n_years, n_occasions
from site
where n_years >= 40
order by first_year;
```

Trout density and latest VIX class for one basin:

```sql
select s.vattendrag, s.lokal, s.trout_min_density, s.trout_max_density,
       s.latest_vix_value, vc.label as vix_class
from site s
left join vix_class vc on vc.code = s.latest_vix_class
where s.haro_nr = 79080
order by s.vattendrag, s.lokal;
```

Which basins to fetch from the VIX endpoint, biggest first:

```sql
select s.haro_nr, b.name, count(*) as n_sites,
       sum(s.n_occasions) as est_detail_rows
from site s
join drainage_basin b on b.haro_nr = s.haro_nr
where s.last_year >= 2025
group by s.haro_nr, b.name
order by est_detail_rows desc;
```

`est_detail_rows` sums each site's total occasions, so it overestimates if the
fetch is bounded with `startdatum`. Use it for ranking, not for byte counts.

Sites that can be joined to VIX detail:

```sql
select count(*) from site where provplats_id is not null;  -- 24,051
```

Per-year VIX for one site, after `hydrate_basin`:

```sql
select v.year, v.fiskedatum, v.vix, v.vix_klass, v.artantal,
       v.trout0, v.trout, v.trout_total
from vix_sampling v
join site s on s.provplats_id = v.provplats_id
where s.lokal_id = '624377-151450'
order by v.year, v.fiskedatum;
```

Which basins are hydrated:

```sql
select v.haro_nr, b.name, v.fetched_at, v.n_rows, v.min_year, v.max_year
from vix_cache v
join drainage_basin b using (haro_nr)
order by v.fetched_at desc;
```
