# KUL database

`data/kul/kul.sqlite3` is a local catalog of **KUL**, the SLU DVFisk coastal
fish monitoring dataset. It is built from a crawl of the API hierarchy and is
not the system of record — the API is.

KUL has no single aggregated report. The catalog is discovered by walking:

```text
county -> location -> fishing type -> year
```

That crawl is small: about **101 locations**, **274 location/fishing
combinations**, and **1,489 year rows**. It answers "where/when" questions
without downloading detail. Detail is fetched for one location and fishing
type, all years at once, and cached:

- **Catch** — one row per station observation and species.
- **Length** — aggregated 1 cm length classes per species and year.
- **Individual** — one row per sampled fish, with length, age, sex, and weight.

- **Database file:** `data/kul/kul.sqlite3` (gitignored, a few MB plus
  hydrated detail)
- **Schema version:** 1
- **Built from:** `data/kul/kul_catalog.json`
- **Upstream endpoints:**
  - `GET /api/V1/kul/fangst/{lan,lokaler,fisken,ar,rapport}`
  - `GET /api/V1/kul/individprovtagningar/{lan,lokaler,fisken,ar,rapport}`
  - `GET /api/V1/kul/langd/{lan,lokaler,fisken,ar,arter,rapport}`
- **Journal mode:** WAL, so readers keep working while hydration writes

## Quick start

```bash
python3 -m datasets.kul.fetch_kul          # crawl the catalog (~9 s)
python3 -m datasets.kul.build_db           # -> data/kul/kul.sqlite3

dvfisk kul info
dvfisk kul counties
dvfisk kul resolve Askrikefjärden
dvfisk kul locations --county "Stockholms län" --min-year 2020
dvfisk kul location --id 203
dvfisk kul fishing --location-id 203
dvfisk kul years --location-id 203 --fiske "Nordiska nät augusti"

dvfisk kul hydrate 203 "Nordiska nät augusti"          # catch + length
dvfisk kul fangst-summary --location-id 203 --fiske "Nordiska nät augusti" --year 2022
dvfisk kul depth --location-id 203 --fiske "Nordiska nät augusti" --year 2022
dvfisk kul length --location-id 203 --fiske "Nordiska nät augusti" --species Abborre --year 2022

dvfisk kul hydrate 203 "Nordiska nät augusti" --individ
dvfisk kul individ-summary --location-id 203 --fiske "Nordiska nät augusti" --year 2022
```

Agents use the same queries through the MCP server; see
[`agents.md`](agents.md).

Any SQLite client works:

```bash
sqlite3 -header -column data/kul/kul.sqlite3 \
  "select lan, count(*) as n_locations from location_county group by lan order by n_locations desc;"
```

## Lineage and rebuild

```text
DVFisk API
  └─ kul/fangst/{lan,lokaler,fisken,ar}       catalog crawl
       └─ data/kul/kul_catalog.json           source of truth
            └─ data/kul/kul.sqlite3           derived catalog
  └─ kul/{fangst,langd,individprovtagningar}/rapport
       └─ data/kul/kul.sqlite3                detail, per location+fiske, on demand
```

`fetch_kul.py` writes a SHA-256 into `kul_catalog.meta.json`; `build_db.py`
verifies it before loading, so a hand-edited catalog is rejected. The database
is built into a temporary file and swapped in only after every row count check
passes.

| Rebuild step | Command |
|---|---|
| Recrawl the catalog (needs network) | `python3 -m datasets.kul.fetch_kul --force` |
| Rebuild an existing database | `python3 -m datasets.kul.build_db --rebuild` |
| Crawl one county only | `python3 -m datasets.kul.fetch_kul --county "Stockholms län"` |

A rebuild replaces the whole file, so hydrated detail is dropped and is
refetched per location/fiske on demand.

## Grain

| Table | Grain | Rows (2026-11-27) |
|---|---|---|
| `county` | county string | 28 |
| `location` | one row per `lokal_id` | 101 |
| `location_county` | location × county string | 101 |
| `fishing_type` | location × `fiske` | 274 |
| `location_year` | location × `fiske` × year | 1,489 |
| `location_species` | location × `fiske` × species, after hydration | 0 until hydrated |
| `fangst` | station observation × species, hydrated | 0 until hydrated |
| `individ` | one sampled fish, hydrated | 0 until hydrated |
| `langd` | species × length class × year, hydrated | 0 until hydrated |
| `kul_field` | field dictionary | 57 |

A location can be listed under more than one county string (border areas). The
`location_county` table keeps all of them; `location.api_lan` is the exact
string used for detail calls.

```text
county 1──n location_county n──1 location
location 1──n fishing_type 1──n location_year
                      1──n location_species
                      1──n kul_cache
location 1──n fangst
         1──n langd
         1──n individ
```

## Tables

### `county`

`lan` **PK** — the API's county string. Values are irregular: `Stockholms län`,
`Blekinge län/Skåne län`, `Norrbottens/Västerbottens län`, `Utsjögrund`,
`Landskapet Åland`, `Ej svenskt vatten`, and the pseudo-county `" -"`.

### `location`

| Column | Type | Meaning |
|---|---|---|
| `lokal_id` | INTEGER **PK** | KUL location id. Pass it to `hydrate_kul()`. |
| `name` | TEXT | Location name. Not globally unique. |
| `name_folded` | TEXT | Case-folded name for search. |
| `api_lan` | TEXT → `county.lan` | Exact county string required by detail calls. |
| `n_counties` | INTEGER | Number of county strings the location appears under. |

### `location_county`

`lokal_id`, `lan` — many-to-many location/county associations.

### `fishing_type`

| Column | Type | Meaning |
|---|---|---|
| `lokal_id`, `fiske` | **PK** | Location and exact fishing-type string. |
| `n_years`, `first_year`, `last_year` | INTEGER | Year coverage. |

`fiske` is a monitoring programme / fishing-type name such as
`Nordiska nät augusti`, `Yngelinventering`, or `Inspire Hanöbukten`. The exact
string is required by the API.

### `location_year`

`lokal_id`, `fiske`, `year` — years available for the combination.

### `location_species`

`lokal_id`, `fiske`, `species` — species seen in hydrated detail. The catalog
itself has no species field, so this table grows as combinations are hydrated.
`find_locations(species=...)` uses it.

### `kul_cache`

One row per hydrated location/fishing combination and detail kind.

| Column | Meaning |
|---|---|
| `lokal_id`, `fiske`, `kind` | **PK**. `kind` is `fangst`, `langd`, or `individ`. |
| `lan`, `lokal` | Detail API identity. |
| `fetched_at` | UTC ISO 8601. |
| `status` | `ok`, `empty`, or an error status. |
| `n_rows`, `min_year`, `max_year` | Coverage of the stored rows. |
| `sha256` | Digest of the sorted row content hashes. |

Cache reuse depends on `fetched_at`: a combination younger than 168 h is served
without a network call unless `force` is set. **Without `force`, detail can
therefore be up to 7 days old.**

### `fangst`

Per-station catch detail. Populated for hydrated combinations.

| Column | Type | Meaning |
|---|---|---|
| `row_id` | INTEGER **PK** | Synthetic id. |
| `lokal_id` | INTEGER → `location` | Location. |
| `lan`, `lokal`, `fiske` | TEXT | Detail identity. |
| `year`, `fiskedatum` | INTEGER, TEXT | Survey year and ISO date. |
| `fangstomrade` | TEXT | Catch area, e.g. `Vaxholm`. |
| `djupstratum` | TEXT | Depth stratum, e.g. `0,1-3 m`. |
| `stationsnr` | TEXT | Station number. |
| `obsid` | TEXT | Station observation id; the effort key. |
| `lat`, `long` | REAL | Coordinates. |
| `storning` | TEXT | Disturbance flag. |
| `fangsttyp` | TEXT | `Provfiskad` or `Skadad fångst ospecificerat`. |
| `art` | TEXT | Species. |
| `anstrangning`, `anstrangning_enhet` | REAL, TEXT | Effort and unit (net × night). |
| `antal` | INTEGER | Catch count. |
| `vikt_kg` | REAL | Catch weight in kilograms. |
| `beraknad_vikt_kg` | REAL | Calculated weight in kilograms. |
| `antal_per_anstr` | REAL | Catch per unit effort as reported. |
| `fisketid`, `fisketid_enhet` | REAL, TEXT | Fishing time and unit. |
| `antal_redskap`, `redskap_enhet` | REAL, TEXT | Number of gears and unit. |
| `information` | TEXT | Free text. |
| `content_hash` | TEXT | SHA-256 of the full API row. |

There is no natural key; the same station can carry several species rows. A
refresh deletes and reinserts the combination inside `BEGIN IMMEDIATE`.

### `langd`

Aggregated length classes. Populated for hydrated combinations when
`include_langd=True` (the default).

| Column | Type | Meaning |
|---|---|---|
| `row_id` | INTEGER **PK** | Synthetic id. |
| `lokal_id`, `lan`, `lokal`, `fangstomrade`, `fiske` | | Identity. |
| `year` | INTEGER | Survey year. |
| `art` | TEXT | Species. |
| `langdstandard` | TEXT | Length standard, e.g. `3- LgrStd 3 - 1 cm klasser`. |
| `langd_cm` | REAL | Class midpoint in centimetres. |
| `langd_intervall` | TEXT | Display interval, e.g. `8 - 9`. |
| `antal` | INTEGER | Number of fish in the class. |
| `redskap` | TEXT | Gear. |
| `content_hash` | TEXT | SHA-256 of the full API row. |

### `individ`

One row per sampled fish. Populated only when `include_individ=True`.

| Column | Type | Meaning |
|---|---|---|
| `row_id` | INTEGER **PK** | Synthetic id. |
| `lokal_id`, `lan`, `lokal`, `fiske` | | Identity. |
| `year` | INTEGER | Sampling year. |
| `art` | TEXT | Species. |
| `lopnr` | TEXT | Sample number. |
| `slutlangd_mm` | REAL | Final length in millimetres. |
| `kon` | TEXT | `Hona`, `Hane`, or `Obestämd`. |
| `alder` | REAL | Age in years. |
| `totalvikt_g`, `somatisk_vikt_g` | REAL | Weight in grams. |
| `somatisk_vikt_typ` | TEXT | Weight definition. |
| `undersokningsplan` | TEXT | Monitoring plan. |
| `redskap_kod` | TEXT | Gear code. |
| `godkant_prov`, `godkand_alderslasning` | TEXT | Quality flags. |
| `content_hash` | TEXT | SHA-256 of the full API row. |

Individual rows are **sampled fish**, not the full catch. Identical
measurements can be legitimate separate fish; rows are never deduplicated.

### `kul_field`

The dictionary behind `list_fields()`: name, scope, SQLite type, Swedish and
English labels, unit, and notes. Scopes are `county`, `location`,
`fishing_type`, `fangst`, `langd`, `individ`, and `derived`.

## Views

- `v_location_overview` — one row per location with fishing-type count and year range.
- `v_species` — species seen in hydrated detail with location counts.

## API field → column mapping

| API field | Column |
|---|---|
| `lokalId` | `location.lokal_id` |
| `namn` | `location.name` |
| `lan` | `county.lan` / `location.api_lan` |
| `fiske` | `fishing_type.fiske` |
| `ar` | `location_year.year` |
| `fångstområde` | `fangst.fangstomrade` / `langd.fangstomrade` |
| `djupstratum` | `fangst.djupstratum` |
| `stationsNr` | `fangst.stationsnr` |
| `obsId` | `fangst.obsid` |
| `latGrader` / `longGrader` | `fangst.lat` / `fangst.long` |
| `störning` | `fangst.storning` |
| `fångsttyp` | `fangst.fangsttyp` |
| `artbestämning` | `fangst.art` / `langd.art` / `individ.art` |
| `ansträngning` / `ansträngningEnhet` | `fangst.anstrangning` / `anstrangning_enhet` |
| `antal` | `fangst.antal` |
| `vikt` | `fangst.vikt_kg` |
| `beräknadVikt` | `fangst.beraknad_vikt_kg` |
| `antalPerAnstr` | `fangst.antal_per_anstr` |
| `fisketid` / `fisketidEnhet` | `fangst.fisketid` / `fisketid_enhet` |
| `antalRedskap` / `redskapEnhet` | `fangst.antal_redskap` / `redskap_enhet` |
| `år` | `langd.year` |
| `längd` / `längdIntervall` | `langd.langd_cm` / `langd_intervall` |
| `längdstandard` | `langd.langdstandard` |
| `redskap` | `langd.redskap` |
| `fiskeÅr` | `individ.year` |
| `löpNr` | `individ.lopnr` |
| `slutlängdMm` | `individ.slutlangd_mm` |
| `kön` / `ålder` | `individ.kon` / `individ.alder` |
| `totalViktGram` / `somatiskVikt` | `individ.totalvikt_g` / `somatisk_vikt_g` |
| `somatiskViktTyp` | `individ.somatisk_vikt_typ` |
| `undersökningsPlan` | `individ.undersokningsplan` |
| `redskapKod` | `individ.redskap_kod` |
| `godkäntProv` / `godkändÅldersläsning` | `individ.godkant_prov` / `godkand_alderslasning` |

## Measured sizes

| Slice | Size | Rows | Time |
|---|---:|---:|---:|
| Catalog crawl | — | 101 locations / 274 fishing / 1,489 years | ~9 s |
| Askrikefjärden, all years, catch | 1.0 MB | 2,003 | ~1.9 s |
| Askrikefjärden, all years, length | 0.52 MB | 1,768 | ~1.3 s |
| Askrikefjärden, all years, individual | 1.16 MB | 2,917 | ~0.7 s |

A long time series costs about 2.7 MB if all three views are hydrated. Most
combinations are smaller. Fetch catch and length classes by default; add
individuals only when age, sex, or individual weights are needed.

## Known limitations

**County strings are irregular.** The API uses multi-county strings such as
`Blekinge län/Skåne län` and pseudo-counties such as `" -"`, `Utsjögrund`,
`Landskapet Åland`, and `Ej svenskt vatten`. The exact string in
`location.api_lan` is required for detail calls; a single-county string for a
multi-county location returns an empty list.

**`fiske` is an exact programme name.** `Nordiska nät augusti`,
`Yngelinventering`, and `Inspire Hanöbukten` are different fishing types.
Resolve the string before filtering or hydrating.

**All API values arrive as strings.** Numeric fields are parsed on the way in;
a value that is not numeric becomes NULL rather than failing the whole
hydration.

**Catch weights are kilograms; individual weights are grams.** `vikt` and
`beräknadVikt` are kg; `somatiskVikt` and `totalViktGram` are g. Length is cm
in `langd` and mm in `individ`.

**Effort is per station observation.** `ansträngning` is repeated on every
species row for a station, so summing it across rows overcounts effort. The
analysis layer counts each `obsid` once.

**`langd` is aggregated, `individ` is sampled.** The length table is a 1 cm
class distribution. The individual table contains sampled fish, not every
caught fish, so individual counts are not catch totals.

**Non-standard catches are included.** `fångsttyp` distinguishes normal
`Provfiskad` rows from `Skadad fångst ospecificerat`; filter explicitly when
only standardized catches should be used.

**No status indices.** EQR8, AindexW5, and EindexW3 belong to NORS lake
surveys, not KUL.

**2026 data may be provisional.** The catalog extends to 2026.

## Example queries

Locations per county:

```sql
select lan, count(*) as n_locations
from location_county
group by lan
order by n_locations desc;
```

Locations sampled in 2022 or later:

```sql
select distinct l.lokal_id, l.name, l.api_lan
from location l
join location_year y on y.lokal_id = l.lokal_id
where y.year >= 2022
order by l.api_lan, l.name;
```

Fishing types for one location:

```sql
select fiske, n_years, first_year, last_year
from fishing_type
where lokal_id = 203
order by fiske;
```

Catch per species in one year:

```sql
select art, sum(antal) as n, sum(vikt_kg) as weight_kg
from fangst
where lokal_id = 203 and fiske = 'Nordiska nät augusti' and year = 2022
group by art
order by n desc;
```

Effort and CPUE for one year:

```sql
with stations as (
  select coalesce(obsid, fiskedatum || '|' || stationsnr) as station_key,
         max(anstrangning) as effort
  from fangst
  where lokal_id = 203 and fiske = 'Nordiska nät augusti' and year = 2022
  group by station_key
)
select count(*) as n_stations, sum(effort) as effort from stations;
```

Length classes for perch:

```sql
select langd_cm, langd_intervall, sum(antal) as n
from langd
where lokal_id = 203 and fiske = 'Nordiska nät augusti'
  and year = 2022 and art = 'Abborre'
group by langd_cm, langd_intervall
order by langd_cm;
```

Age distribution from sampled perch:

```sql
select alder, count(*) as n
from individ
where lokal_id = 203 and fiske = 'Nordiska nät augusti'
  and year = 2022 and art = 'Abborre'
group by alder
order by alder;
```

Which combinations are hydrated:

```sql
select lokal_id, fiske, kind, fetched_at, n_rows, min_year, max_year
from kul_cache
where status = 'ok'
order by fetched_at desc;
```
