# SERS database

`data_raw/sers.sqlite3` is a local index of the **Swedish Electrofishing
Register (SERS)** aggregated data from the SLU DVFisk API. It is built from a
JSON snapshot and is not the system of record — the API is.

The index exists to make further API calls cheap. The VIX detail endpoint has
no site or stream filter, so the smallest useful slice is a drainage basin:
one basin is roughly 165 KB / 0.2 s, while the full report is roughly 360 MB /
100 s. Query the index to choose `haroNr` values, then fetch only those.

- **Database file:** `data_raw/sers.sqlite3` (gitignored, ~20 MB)
- **Schema version:** 1
- **Built from:** `data_raw/sers_aggregerad_rapport.json`
- **Upstream endpoint:** `GET https://dvfisk.slu.se/api/V1/sers/data-aggregerad/rapport`

## Quick start

```bash
python3 importer/fetch_sers.py          # snapshot -> data_raw/*.json
python3 importer/build_db.py            # snapshot -> data_raw/sers.sqlite3

python3 importer/sers_index.py summary
python3 importer/sers_index.py plan --min-year 2025 --limit 10
```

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

## Grain

The API aggregates **all sampling occasions for one site into one row**. That
gives three tables at different grains:

| Table | Grain | Rows |
|---|---|---|
| `site` | one row per site (`lokal_id`) | 24,967 |
| `site_year` | one row per site **and sampled year** | 89,496 |
| `site_species` | one row per site **and recorded species** | 78,438 |

```
county 1──n site 1──n site_year
               1──n site_species
drainage_basin 1──n site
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
| `schema_version` | `1` |
| `source` | `DVFisk API sers_aggregerad_rapport.json` |
| `source_sha256` | `14b8f699…` |
| `built_at` | `2026-11-14T19:17:51Z` |
| `site_count` | `24967` |
| `site_year_count` | `89496` |
| `site_species_count` | `78438` |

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
per-year VIX, fetch `sers/data-vix/rapport` by `haroNr` and join on
`provplatsID = site.provplats_id`.

**`n_occasions` is not `n_years`.** 655 sites were visited more than once in
a year. `antalFisken` counts occasions and is always ≥ `n_years`.

**916 sites have no `provplats_id`.** They cannot be joined to VIX detail.
They are not the same set as the 1,123 sites without a VIX value: 562 sites
have an ID but no VIX value, and 561 have neither.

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

## Planned extension: VIX detail

The per-occasion dataset is not loaded. When it is, it should arrive as a
separate table joined on `provplats_id`, keeping this database rebuildable
from two independent snapshots:

```
site 1──n vix_sampling      (provplats_id, year, month, vix, vix_class, …)
```

Fetch it per basin with `sers_index.py plan`, never as the full 360 MB dump.
