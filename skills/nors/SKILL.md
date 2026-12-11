---
name: nors
description: Sjöprovfiske (NORS) från SLU DVFisk – sjöar, provfiskeår, EQR8/Aindex/Eindex, arter, NPUE/WPUE, nät- och individdata. Använd denna skill för alla frågor om sjöprovfiske, ekologisk status i sjöar, fisksamhällen, fångst per djupzon eller längdfördelningar. Elfiske (SERS) ligger i sers-skillen.
---

# NORS sjöprovfiske

Lokalt SQLite-index (`data/nors/nors.sqlite3`) med ett katalogunderlag av sjöar,
provfiskelokaler och provfiskeår från 1952–2026. Exakta antal varierar mellan
crawls — läs dem från `dvfisk nors info`, inte ur denna text. Hela aggregerade
rapporten är bara ca 4 MB och finns alltid lokalt. Detaljdata (fångst per nät och
individlängder) hämtas per sjö och cachas. Verktygen är MCP-verktyg med namnen
nedan. Körs de inte, finns CLI-alternativet längst ner.

**Indexet kan saknas.** Katalogen är gitignored och en ren checkout har inte
alltid databasen. Saknas den: `python3 -m datasets.nors.fetch_nors` (snapshot +
kommunkarta) följt av `python3 -m datasets.nors.build_db`. Kontrollera med
`dvfisk nors info`. En rebuild tar bort hydraterad detalj, så detaljdata måste
hämtas på nytt per sjö eller län.

## Fyra regler

1. **Gissa aldrig namn.** Län stavas olika i de två endpointarna (`Kalmar` mot `Kalmar Län`), sjönamn upprepas (`Stensjön` finns många gånger) och arter har alias (`Gers`/`Gärs`, `Benlöja`/`Löja`). `resolve_name` ger rätt stavning och det `lake_key` som behövs. Finns inte användarens term som exakt artsträng, byt inte till en närliggande art för att hitta "något": svara att strängen saknas, visa eventuella alternativ och fråga. En synonym i vardagligt språk är inte en match i datan.
2. **Ett entydigt svar eller en fråga.** Ger `resolve_name` `ambiguous: true`
   eller `exact: false` ska du visa alternativen och fråga användaren i stället
   för att välja själv. Hämta inget förrän valet är gjort.
3. **Svara lokalt på sjönivå.** `find_lakes`, `get_lake` och `lake_series`
   behöver ingen nätverkshämtning. Detalj krävs bara för per-år, per-nät eller
   per-fisk.
4. **Hämta minsta skiva som svarar på frågan.** En sjö för en sjöfråga; ett
   län bara när frågan gäller många sjöar. Individdata är 4–6 gånger större än
   fångstdata och används bara för längdfrågor.

## Arbetsflöde

```
resolve_name("Allgunnen")                 → rätt stavning + lake_key
find_lakes / get_lake                     → metadata, år, arter, senaste EQR8
lake_series(lake_key)                     → trend; lokalt, ingen hämtning
hydrate_lake(lake_key)                    → en hämtning; fångst per nät
species_summary / depth_summary           → arter, CPUE, djupzoner
hydrate_county(county)                    → bara för många sjöar i ett län
hydrate_lake(lake_key, include_individ=True)
length_distribution                       → längdfördelning
```

**Färskhet:** `hydrate_lake` och `hydrate_county` återanvänder en cachad
hämtning i upp till 168 h (7 dygn). Utan `force=True` kan detaljdata alltså
vara upp till en vecka gammal. Frågar användaren efter senaste säsongen, kör
`force=True`. Svaren säger `cached` och `stale`; `nors_cache` har `fetched_at`.

**Sjö eller län:** Använd `hydrate_lake` för en sjö. Använd `hydrate_county`
bara när frågan gäller många sjöar i samma län, till exempel "jämför NPUE för
alla sjöar i Kalmar". Ett län är 0,4–30 MB fångstdata; individdata för ett län
är betydligt större och ska bara hämtas när längdfördelningar för många sjöar
behövs.

## Verktyg

| Verktyg | Använd när |
|---|---|
| `resolve_name(text, kind?)` | Användaren nämner ett län, avrinningsområde, en sjö, art eller lokal. |
| `list_counties()` | Länsnamnet är osäkert. |
| `list_basins(min_year?)` | Du behöver giltiga `haro_nr`. |
| `list_species()` | Du behöver kanoniskt artnamn eller alias. |
| `find_lakes(county?, basin_nr?, species?, name?, min_year?, eqr8_class?, method?, municipality?, has_eqr8?)` | **Sjöuppslagningen.** En rad per lokal; `lake_total` räknar unika sjöar. |
| `get_lake(lake_key? / name?)` | Allt om en sjö, inklusive alla lokaler, år och arter. |
| `lake_series(lake_key, lokal?, ...)` | **Trenden.** År + EQR8 + detaljmetrik om hämtat. |
| `hydrate_lake(lake_key, include_individ?, force?)` | Per-år/per-nät/per-fisk behövs och sjön är inte hämtad. |
| `hydrate_county(county, include_individ?, force?)` | **Många sjöar i ett län.** En hämtning för hela länet. |
| `species_summary(lake_key, year?, net_type?)` | **Artfördelning och CPUE.** Kräver sjö- eller länscache. |
| `depth_summary(lake_key, year?, net_type?)` | Fångst per djupzon. Kräver sjö- eller länscache. |
| `status_summary(county?, basin_nr?, index?)` | **Statusklasser.** Antal sjöar per H/G/M/O/D plus saknade. |
| `compare_lakes(lake_keys, year?)` | Jämför 2–10 sjöar sida vid sida. |
| `length_distribution(lake_key, species, ...)` | Längdfördelning. Kräver `include_individ=True`. |
| `catch_rows(lake_key, level="net" or "fish", ...)` | Råa detaljrader; sista utvägen. |
| `list_fields(match?, scope?)` | **Kolumnordlistan.** Hitta `npue_3`, `nMört131_140`, `b_P`. |
| `snapshot_info()` | Du behöver veta hur gammal datan är. |

## När resolve inte ger ett entydigt svar

`resolve_name` svarar med `exact`, `exact_total`, `kinds`, `suggestions`,
`truncated` och `ambiguous`. Läs dem innan du går vidare:

| Svar | Betydelse | Gör |
|---|---|---|
| `exact: true`, `ambiguous: false` | Ett entydigt svar | Fortsätt. Upprepa namnet och `lake_key` i svaret. |
| `exact: true`, `ambiguous: true` | Flera olika platser heter samma sak | Visa kandidaterna och fråga vilken som avses. |
| `exact: false` med `suggestions` | Ingen exakt träff, men nära namn | Föreslå stavningarna och fråga. |
| `exact: false` utan `suggestions` | Namnet finns inte i datan | Säg det rakt ut. Föreslå `list_species`/`list_counties` eller bredare `find_lakes`. |

Så här frågar du:

* Numrerad lista, högst fem rader, som går att svara på med en siffra. En rad
  per kandidat: namn — län — avrinningsområde — `lake_key` — årtal — area.
* Säg vad som skiljer kandidaterna åt (län, avrinningsområde, årtal), inte bara
  att det finns flera.
* **Hämta inget förrän valet är gjort.** `hydrate_lake` är en nätverkshämtning
  per sjö; fel val kostar tid och ger fel svar.
* `truncated: true` betyder att `exact_matches` är kapad. Säg att det finns
  fler och smalna av med län, avrinningsområde eller `name`.
* `Hela sjön` är lokalnamnet på över fyra tusen sjöar. Sök inte `kind="site"`
  efter det; standardläget utelämnar site av den anledningen.

**Undantag — när du får anta.** Du får gå vidare utan att fråga bara om alla
kandidater ger samma svar i varje värde som svaret beror på (till exempel samma
`lake_key`). Skriv då ut antagandet: "Jag tolkar X som Y (lake_key Z); säg till
om du menade den andra."

## EQR8, Aindex och Eindex

Samma fem klasser:

| Kod | Beteckning |
|---|---|
| `H` | Hög |
| `G` | God |
| `M` | Måttlig |
| `O` | Otillräcklig |
| `D` | Dålig |

Index finns **bara för standardiserade provfisken** (`method = Stand`). Antalet
lokaler med och utan senaste EQR8 varierar per crawl — läs det från
`dvfisk nors info` eller `status_summary`, inte från den här texten. Ett saknat
värde är inte noll.

`eqr8_mapping` avgör om årsserien får användas:

| Värde | Betydelse | Gör |
|---|---|---|
| `complete` | Varje provfiskeår har exakt ett EQR8-värde | Använd `lake_series`-raderna. |
| `unknown` | Källan har färre värden än år | Redovisa bara senaste `eqR8`; hitta inte på en trend. |
| `mixed` | Lokalerna skiljer sig | Skicka `lokal=` och använd den lokalens mappning. |

## NPUE, WPUE och djup

`npue_total` och `wpue_total` är **bottennät**. Pelagiska nät räknas inte. Det
är inte avrundning: i Allgunnen 2022 är fångsten i bottennäten 474 fiskar på 40
nät = 11,85, exakt officiella `npueTot`. Med de fyra pelagiska näten blir det
15,4.

Använd `net_type="B"` (standard) för jämförelse med officiella siffror. Använd
`"P"` för pelagiskt eller `"all"` för båda, och märk resultatet som beräknat.

`npue_0_3` … `npue_75_plus` är bottennäts-NPUE per djupzon, motsvarande
"Fångst per djupzon" i NORS rapporter. De är inte längdklasser.

## Arter och alias

Aggregerade endpointen säger `Gers` och `Benlöja`; detaljen säger `Gärs` och
`Löja`. Verktygen accepterar båda och returnerar kanoniskt namn. Rånamnet finns
kvar i `raw_names` på sammanställningar.

## Recept: status per län

1. `resolve_name("<län>")` → rätt `lan`/`api_lan`.
2. `status_summary(county="<län>", index="eqr8")` → antal per H/G/M/O/D plus
   `missing`.
3. Vill du ha sjöarna bakom en klass: `find_lakes(county="<län>",
   eqr8_class="D")`.
4. `count`/`lake_total` ger antalet. `latest_eqr8` och `eqr8_class` per rad.

Eftersom många lokaler saknar EQR8 (kontrollera antalet med `status_summary`) är "alla sjöar" inte samma som "alla sjöar med EQR8". `n_lakes` i `status_summary` räknar sjöar med minst en lokal i klassen; en sjö med flera lokaler kan förekomma i flera klasser.

## Recept: vilka lokaler provfiskades år X i län Y?

1. `resolve_name("<län>")` → kort lännamn (t.ex. `Västerbotten`); använd
   `api_lan` bara för detaljanrop.
2. `find_lakes(county="<län>", min_year=X, max_year=X)` eller direkt
   `lake_year` kopplad till `lake_site` och `lake`: `lake_year` är tabellen som
   faktiskt säger vilket år som är provfiskat. `lake_site.last_year` är bara det
   senaste året och får inte användas för ett historiskt år.
3. Gruppera efter `method` (`Stand`, `Oklas`, `Inven`) och redovisa antal
   lokaler och antal unika sjöar. `find_lakes` ger en rad per lokal;
   `lake_total` räknar unika sjöar.
4. `n_years`/`years_raw` visar hela serien, men för ett enskilt år är
   `lake_year` auktoritativt.
5. Aggregerat underlag ger metadata, senaste index och NPUE/WPUE. Fångst per
   nät och längdfördelning kräver hydratisering.

## Recept: rangordna lokaler efter latitud

1. Hämta kandidatlokalerna med `find_lakes(species="<art>")` eller direkt
   `lake_site` kopplad till `lake_species`; behåll `lake_key`, `lokal`,
   `sweref99_n`, `sweref99_e`, `n_years`, `n_occasions`, `first_year`,
   `last_year`.
2. Räkna om SWEREF99 TM (`EPSG:3006`) till WGS84 med
   `pyproj.Transformer.from_crs("EPSG:3006", "EPSG:4326", always_xy=True)`:
   `lon, lat = tr.transform(e, n)`.
3. Sortera på den räknade latituden, inte på `sweref99_n`. Norring är inte
   latitud: i SWEREF99 TM beror norringen även på österkordinaten och kan
   snurra ordningen för lokalerna som ligger nära varandra.
4. Redovisa latitud (och längd om kartan krävs) och gör tydligt att ordningen
   kommer från latituden.

## Recept: arter per år för flera lokaler

1. Hitta kandidater med `find_lakes(species="<art>")`; det säger bara att arten
   förekommit vid något år.
2. Hydratera sjön som kandidaten ligger i (eller använd redan hämtad
   cache). `lake_species` och artslistan är en union och kan inte ge år.
3. Använd `species_summary(lake_key=..., year=...)` eller detaljvärdet som
   bevarar `lokal` och filtrera på exakt `species == "<art>"`. Summera antal
   fiskar per år, inte antal rader: nollrader finns per nät/djupzon och ska
   inte räknas som fångst.
4. Har sjön flera lokaler, håll koll på `lokal`; lake-nivåresultat blandar
   lokaler och ger inte lokalspecifika år.

## Recept: jämför sjöar

`compare_lakes(lake_keys=["...", "..."], year=...)` ger area, djup, senaste
EQR8/Aindex/Eindex, NPUE/WPUE, dominant art och om detalj finns. För flera
lokaler är `latest_eqr8` tom och `n_sites_with_eqr8` visar hur många lokaler som
har ett värde. Med `year` läggs per-årsmetrik till om sjön är hämtad.

## Recept: trend för en sjö

1. `resolve_name("<sjö>")` → välj rätt `lake_key`. Är svaret tvetydigt: fråga
   först.
2. `lake_series(lake_key=...)` → år, `eqr8`, `eqr8_mapping`.
3. Om `eqr8_mapping = "unknown"`: redovisa bara senaste `eqR8` och säg att
   mellanliggande år inte kan kopplas.
4. Om detalj behövs: `hydrate_lake(lake_key=...)` och kör `lake_series` igen.
   Då får du `n_nets`, `n_fish`, `n_species`, `npue` och `wpue` per år.
5. Skapa aldrig år som inte finns i `lake_year`. Saknas ett år provfiskades
   sjön inte då.

## Recept: arter och fångst

1. `hydrate_lake(lake_key=...)` om `has_fangst` är false.
2. `species_summary(lake_key=..., year=..., net_type="B")` → antal, vikt,
   andel, NPUE/WPUE per art.
3. `depth_summary(lake_key=..., year=..., net_type="B")` → fångst per djupzon.
4. `catch_rows(level="net", fields=[...])` bara om du behöver råa rader.
   Nollrader är verklig data: arten fångades inte på det nätet.

## Recept: många sjöar i ett län

1. `hydrate_county("<län>")` en gång. Det är ett anrop för hela länet.
2. `find_lakes(county="<län>", min_year=...)` för urvalet.
3. `lake_series`/`species_summary` per sjö fungerar nu utan fler hämtningar:
   `has_fangst` är true för sjöarna i länet.
4. Individdata för länet: `hydrate_county("<län>", include_individ=True)`.
   Det är stort; gör det bara om längdfördelningar för många sjöar behövs.

Hämta inte ett helt län för en enskild sjöfråga.

## Recept: längdfördelning

1. `hydrate_lake(lake_key=..., include_individ=True)`.
2. `length_distribution(lake_key=..., species="Abborre", year=...)`.
3. Svaret har `n`, `min_mm`, `max_mm`, `mean_mm`, `median_mm`,
   `geometric_mean_mm` och `bins`. NORS använder geometrisk medellängd för
   abborre och mört.

Individdata har inget nätval i längdfördelningen; längderna omfattar alla nät.
Säg det om frågan gäller bottennät specifikt.

## Vad datan inte säger

* **`nätprovfiske` är inte ett fält.** Metoden är `Stand` (standardiserad
  nätprovfiske), `Oklas` eller `Inven`. Fortsätt med året först och redovisa
  metodfördelningen; filtrera till `Stand` först om användaren bekräftar att
  bara standardiserat nät avses.
* **Arter är inte knutna till år i aggregerade datan.** `fångadeArter` är
  unionen över alla år. Per-år-arter finns bara i `fangst`.
* **EQR8 finns inte för alla.** Bara `Stand`; antalet som saknar värde
  varierar per crawl — kontrollera med `status_summary`.
* **Per-år-EQR8 kan inte alltid kopplas.** Bara när `eqr8_mapping` är
  `complete`.
* **NPUE/WPUE är bottennät.** Pelagiska nät ingår inte.
* **`nMört_*` slutar vid 150 mm.** Använd `individ` för hela fördelningen.
* **`NORGE` saknar detalj-endpoint.**
* **2026 kan vara preliminärt.** Antal rader med 2026 varierar; kontrollera i
  databasen.
* **Sjönamn är inte unika.** Många namn finns på flera sjöar; `Stensjön`
  förekommer flera gånger. Använd `lake_key`.
* **Stora sjöar har flera lokaler.** Vättern har 36. År och index är per
  `lokal`, inte per sjö.

## Svar och fel

Varje svar slutar med `data_version` (`built_at`, `source_sha256`,
`schema_version`). Listor har `total`, `count`, `offset`, `truncated`.
`find_lakes` har även `lake_total`. Är `truncated` sant: bläddra med `offset` —
höj inte `limit` blint, taket är 1000.

Fel kommer som `{"error": {"code", "message", "hint"}}` i stället för att kasta.
Koder: `invalid_filter`, `not_found`, `unavailable`, `schema_mismatch`,
`api_unavailable`, `forbidden`, `internal_error`. `schema_mismatch` betyder att
databasen byggts av en annan version — bygg om med `build_db.py --rebuild` och
hämta sedan om de sjöar du behöver.

## Presentation

* Tabell med sjönamn, län, avrinningsområde, area, senaste EQR8/klass och
  provfiskeår.
* Tidsserie: en rad per år; EQR8 bara när `eqr8_mapping = "complete"`.
* Artfördelning: art, antal, vikt, andel, NPUE. Ange `net_type`.
* Längdfördelning: klasser i mm, `n`, medel/median/geometrisk medel.
* Saknas efterfrågat år: ange uttryckligen senaste registrerade provfiskeår.

## Utan MCP: CLI

Samma svar som JSON, för agenter som bara kan köra kommandon:

```sh
dvfisk nors resolve "Allgunnen" --json
dvfisk nors find --county Kalmar --min-year 2020 --json
dvfisk nors lake --key 631706-151419 --json
dvfisk nors series --key 631706-151419 --json
dvfisk nors hydrate 631706-151419 --json
dvfisk nors species-summary --key 631706-151419 --year 2022 --json
dvfisk nors depth --key 631706-151419 --year 2022 --json
dvfisk nors hydrate 631706-151419 --individ --json
dvfisk nors length --key 631706-151419 --species Abborre --year 2022 --json
dvfisk nors hydrate-county Kalmar --json
dvfisk nors status --county Kalmar --index eqr8 --json
dvfisk nors compare 631706-151419 625881-143651 --year 2022 --json
dvfisk nors fields --match npue
```

`NORS_OFFLINE=1` stoppar nätverkshämtning; `NORS_DB` pekar ut en annan databas.

Full dokumentation: `docs/nors/agents.md` och `docs/nors/database.md` i
dvfisk-ai-repot.
