---
name: kul
description: Kustprovfiske (KUL) från SLU DVFisk – lokaler, fiskeår, fångst per station, arter, CPUE/BPUE, längdfördelning, ålder och kön. Använd denna skill för alla frågor om kustprovfiske, kustfisk, nordiska nät, ungfisk/kustens fisksamhällen. Sjöprovfiske (NORS) ligger i nors-skillen och elfiske (SERS) i sers-skillen.
---

# KUL kustprovfiske

Lokalt SQLite-index (`data/kul/kul.sqlite3`) med ett hundratal lokaler,
några hundra lokal/fiske-kombinationer och omkring 1 500 fiskeår från
1988–2026. Exakta tal rör sig mellan crawls — läs dem från `dvfisk kul
info`, inte ur denna text. Katalogen (län → lokal → fiske → år) är alltid
lokal. Detaljdata hämtas per lokal och fiske, alla år i ett anrop.

**Indexet kan saknas.** Katalogen är gitignored och en ren checkout har inte
alltid databasen. Saknas den: `python3 -m datasets.kul.fetch_kul` (crawl)
följt av `python3 -m datasets.kul.build_db`. Kontrollera med `dvfisk kul
info`. En rebuild tar bort hydraterad detalj, så detaljdata måste hämtas på
nytt per lokal och fiske.

## Fyra regler

1. **Gissa aldrig namn.** Länssträngarna är oregelbundna (`Stockholms län`,
   `Blekinge län/Skåne län`, `" -"`, `Utsjögrund`), lokalnamn kan upprepas och
   `fiske` är ett långt programnamn. `resolve_name` ger rätt sträng.
2. **Ett entydigt svar eller en fråga.** `ambiguous: true` eller
   `exact: false` → visa alternativen och fråga. Hämta inget förrän valet är
   gjort.
3. **Katalog först.** `find_locations`, `get_location`,
   `list_fishing_types` och `list_years` svarar utan nätverk.
4. **Hämta en lokal + ett fiske.** Det är API:ets minsta skiva och alla år
   kommer i samma anrop. Individdata är större och används bara för ålder,
   kön eller individuella vikter.

## Arbetsflöde

```
resolve_name("Askrikefjärden")            → lokal-id + län
find_locations / get_location             → fiske-typer och år
list_fishing_types / list_years           → exakt fiske-sträng
hydrate_kul(203, "Nordiska nät augusti")  → fångst + längdklasser, alla år
fangst_summary / depth_summary            → arter, CPUE, djup
length_distribution                       → 1 cm-klasser eller individlängder
hydrate_kul(..., include_individ=True)
individ_summary                           → ålder, kön, vikt
```

**Färskhet:** `hydrate_kul` återanvänder en cachad hämtning i upp till 168 h
(7 dygn). Utan `force=True` kan detaljdata vara upp till en vecka gammal.
`cached` och `stale` i svaret; `kul_cache` har `fetched_at`.

## Verktyg

| Verktyg | Använd när |
|---|---|
| `resolve_name(text, kind?)` | Användaren nämner ett län, en lokal eller ett fiske. |
| `list_counties()` | Länssträngen är osäker. |
| `find_locations(county?, name?, fishing_type?, species?, min_year?, max_year?)` | **Lokaluppslagningen.** |
| `get_location(lokal_id? / name?)` | Allt om en lokal: län, fiske-typer, år, arter. |
| `list_fishing_types(lokal_id)` | Du behöver exakt `fiske`-sträng. |
| `list_years(lokal_id, fiske)` | Du behöver åren för en kombination. |
| `hydrate_kul(lokal_id, fiske, include_individ?, include_langd?)` | Fångst/längd/individ behövs och är inte hämtat. |
| `fangst_summary(lokal_id, fiske, year?, species?)` | **Artfördelning, CPUE, BPUE.** |
| `fangst_rows(...)` | Råa stationsrader; sista utvägen. |
| `length_distribution(lokal_id, fiske, species, year?, source?)` | Längdfördelning från `langd` eller `individ`. |
| `individ_summary(lokal_id, fiske, year?, species?)` | Ålder, kön, medellängd, medelvikt. |
| `depth_summary(lokal_id, fiske, year?, species?)` | Fångst och CPUE per djupstratum. |
| `list_species()` | Arter som finns i hämtad detaljdata. |
| `list_fields(match?, scope?)` | Kolumnordlista, enheter och noter. |
| `snapshot_info()` | Katalogens ålder och vilka kombinationer som är hämtade. |

## När resolve inte ger ett entydigt svar

| Svar | Betydelse | Gör |
|---|---|---|
| `exact: true`, `ambiguous: false` | Ett entydigt svar | Fortsätt. Upprepa namn och id/sträng. |
| `exact: true`, `ambiguous: true` | Flera lokaler heter samma sak | Visa kandidaterna och fråga. |
| `exact: false` med `suggestions` | Nära namn finns | Föreslå stavningarna och fråga. |
| `exact: false` utan `suggestions` | Namnet finns inte | Säg det och föreslå bredare sökning. |

Numrerad lista, högst fem rader: namn — lokal-id — län — fiske — år. Hämta
inget förrän valet är gjort.

## Enheter och ansträngning

| Storhet | Enhet | Fält |
|---|---|---|
| Fångstantal | fiskar | `fangst.antal` |
| Fångstvikt | **kg** | `fangst.vikt_kg`, `beraknad_vikt_kg` |
| Ansträngning | nät × natt | `fangst.anstrangning` |
| CPUE | fiskar/ansträngning | beräknat |
| BPUE | kg/ansträngning | beräknat |
| Längdklass | **cm** | `langd.langd_cm` |
| Individlängd | **mm** | `individ.slutlangd_mm` |
| Individvikt | **g** | `individ.somatisk_vikt_g`, `totalvikt_g` |

Ansträngningen räknas **en gång per station** (`obsid`), inte en gång per
artrad. Summera aldrig `anstrangning` över artrader.

## Recept: arter och CPUE

1. `resolve_name("<lokal>")` → välj rätt `lokal_id`; fråga om tvetydigt.
2. `get_location(lokal_id=...)` → välj rätt `fiske`.
3. `hydrate_kul(lokal_id, fiske)` om `has_fangst` är false.
4. `fangst_summary(lokal_id=..., fiske=..., year=...)` → antal, vikt, andel,
   CPUE/BPUE per art.
5. `depth_summary(...)` → fångst per djupstratum.

## Recept: längdfördelning

1. `hydrate_kul(lokal_id, fiske)` (längdklasser ingår).
2. `length_distribution(..., species="Abborre", year=..., source="langd")`
   → 1 cm-klasser, medel och geometrisk medel.
3. Vill du ha individlängder: `hydrate_kul(..., include_individ=True)` och
   `source="individ"`. Individdata är ett urval av fiskar, inte hela fångsten.

## Recept: ålder och kön

1. `hydrate_kul(lokal_id, fiske, include_individ=True)`.
2. `individ_summary(lokal_id=..., fiske=..., year=..., species=...)`.
3. Svaret har `n`, medellängd, medianlängd, medelvikt, åldersfördelning och
   könsfördelning.

## Recept: vilka lokaler provfiskades år X?

1. `find_locations(county=..., min_year=X, max_year=X)`.
2. `get_location`/`find_locations` visar `fishing_types` med år.
3. `truncated: true` → bläddra med `offset` eller smalna av med län/fiske.

Katalogen har år per lokal/fiske; detaljdata behövs inte för den frågan.

## Vad datan inte säger

* **KUL har inga statusindex.** EQR8, AindexW5 och EindexW3 är NORS.
* **`langd` är aggregerade klasser.** Individuella längder finns bara i
  `individ`, som är ett urval.
* **Fångstvikt är kg, individvikt g.** Blanda inte enheterna.
* **Länssträngar kan omfatta flera län.** Använd exakt `api_lan`; en
  enkel-länssträng ger tomt svar för en gränslokal.
* **`fiske` är programnamn, inte redskap.** `Nordiska nät augusti`,
  `Yngelinventering` och `Inspire Hanöbukten` är olika.
* **`fångsttyp` kan vara `Skadad fångst ospecificerat`.** Filtrera om bara
  standardiserad fångst ska användas.
* **2026 kan vara preliminärt.**
* **" -", `Utsjögrund`, `Landskapet Åland` och `Ej svenskt vatten`** är
  API:ets egna pseudo-/specialområden.

## Svar och fel

Varje svar slutar med `data_version` (`built_at`, `source_sha256`,
`schema_version`). Listor har `total`, `count`, `offset`, `truncated`. Är
`truncated` sant: bläddra med `offset`.

Fel kommer som `{"error": {"code", "message", "hint"}}`. Koder:
`invalid_filter`, `not_found`, `unavailable`, `schema_mismatch`,
`api_unavailable`, `forbidden`, `internal_error`. `schema_mismatch` betyder att
databasen byggts av en annan version — bygg om och hämta om det du behöver.

## Presentation

* Tabell med lokal, län, fiske, år och fångst per art.
* CPUE/BPUE med enheten fiskar respektive kg per nätnatt.
* Längdfördelning i cm (från `langd`) eller mm (från `individ`).
* Ålder/kön som fördelning, inte som enskilda individer.
* Saknas efterfrågat år: ange uttryckligen vilka år som finns.

## Utan MCP: CLI

```sh
dvfisk kul resolve "Askrikefjärden" --json
dvfisk kul locations --county "Stockholms län" --min-year 2020 --json
dvfisk kul location --id 203 --json
dvfisk kul fishing --location-id 203 --json
dvfisk kul years --location-id 203 --fiske "Nordiska nät augusti" --json
dvfisk kul hydrate 203 "Nordiska nät augusti" --json
dvfisk kul fangst-summary --location-id 203 --fiske "Nordiska nät augusti" --year 2022 --json
dvfisk kul depth --location-id 203 --fiske "Nordiska nät augusti" --year 2022 --json
dvfisk kul length --location-id 203 --fiske "Nordiska nät augusti" --species Abborre --year 2022 --json
dvfisk kul hydrate 203 "Nordiska nät augusti" --individ --json
dvfisk kul individ-summary --location-id 203 --fiske "Nordiska nät augusti" --year 2022 --json
dvfisk kul fields --match anstrangning
```

`KUL_OFFLINE=1` stoppar nätverkshämtning; `KUL_DB` pekar ut en annan databas.

Full dokumentation: `docs/kul/agents.md` och `docs/kul/database.md` i
dvfisk-ai-repot.
