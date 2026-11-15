---
name: sers
description: Elfiske (SERS) från SLU DVFisk – lokaler, lokal_id, VIX-index och tidsserier per vattendrag. Använd denna skill för alla frågor om elfiske, VIX, öringtäthet, elfiskelokaler eller årsserier i rinnande vatten. Sjöprovfiske (NORS) och kustprovfiske (KUL) ligger i dvfisk-skillen.
---

# SERS elfiske

Lokalt SQLite-index (`data_raw/sers.sqlite3`) med 24 967 lokaler från 1951–2025,
plus VIX-detalj som hämtas per huvudavrinningsområde och cachas. Verktygen är
MCP-verktyg med namnen nedan. Körs de inte, finns CLI-alternativet längst ner.

## Tre regler

1. **Gissa aldrig namn.** Län, vattendrag och avrinningsområden måste stavas som
   i databasen. `resolve_name` ger rätt stavning och det `haro_nr` som behövs.
2. **Fråga aldrig API:et om ett helt län.** VIX-detaljens minsta skiva är ett
   avrinningsområde. Hämta det med `hydrate_basin`, fråga sedan lokalt.
3. **Hämta aldrig om data du redan har.** `find_sites` har fältet `has_detail`.
   Är det 1 finns VIX-detaljen redan lokalt.

## Arbetsflöde

```
resolve_name("Rickleån")              → rätt stavning + haro_nr
find_sites(vattendrag="Rickleån")     → lokal_id, provplats_id, last_year, has_detail
hydrate_basin(24000)                  → en hämtning, cachas i 168 h
vix_series(vattendrag="Rickleån", min_year=2016)  → en rad per fisketillfälle
```

Det sista steget är det som inte går mot API:et: det filtrerar på vattendrag
över hela avrinningsområdet, vilket VIX-endpointen inte kan.

## Verktyg

| Verktyg | Använd när |
|---|---|
| `resolve_name(text)` | Användaren nämner ett län, vattendrag, avrinningsområde eller en lokal. |
| `list_counties()` | Länsnamnet är osäkert. |
| `list_basins(min_year?)` | Du behöver giltiga `haro_nr` med datatäckning. |
| `list_streams(lan?, haro_nr?, min_year?)` | Du behöver exakt stavning av ett vattendrag. |
| `find_sites(lan?, haro_nr?, vattendrag?, species?, min_year?)` | **Lokal_id-uppslagningen.** |
| `get_site(lokal_id? / provplats_id?)` | Allt om en lokal, inklusive hämtad VIX-detalj. |
| `hydrate_basin(haro_nr, force?)` | Per-år-VIX behövs och avrinningsområdet är inte hämtat. |
| `vix_series(...)` | Hämtad data finns; du vill ha raderna. |
| `snapshot_info()` | Du behöver veta hur gammal datan är. |

## Svar och fel

Varje svar slutar med `data_version` (`built_at`, `source_sha256`,
`schema_version`). Listor har `total`, `count`, `offset`, `truncated`. Är
`truncated` sant: bläddra med `offset` — höj inte `limit` blint, taket är 1000.

Fel kommer som `{"error": {"code", "message", "hint"}}` i stället för att kasta.
`hint` innehåller ofta rätt värde att prova. Koder: `invalid_filter`,
`not_found`, `unavailable`, `api_unavailable`, `forbidden`, `internal_error`.

## VIX-klasser

Samma fem klasser, två kodningar:

| `vix_klass` | `latest_vix_class` | Beteckning |
|---:|---|---|
| 1 | `H` | Hög |
| 2 | `G` | God |
| 3 | `M` | Måttlig |
| 4 | `O` | Otillräcklig |
| 5 | `D` | Dålig |

`vix_series` lägger till `vix_class_label`, så mappningen behövs sällan.

## Recept: årsserie för utvalda lokaler

1. `resolve_name("<vattendrag>")` → välj rätt `haro_nr`.
2. `find_sites(vattendrag="<vattendrag>")` → välj lokaler på `lokal` /
   `provplats_id`. Notera `last_year` per lokal.
3. `hydrate_basin(haro_nr)` om någon lokal har `has_detail: 0`.
4. `vix_series(lokal_id=..., min_year=..., max_year=...)` per lokal, eller
   `vix_series(vattendrag=...)` en gång och filtrera i efterhand.
5. Skapa lång CSV: en rad per år och lokal, kolumnerna
   `år, lokal, öring0, öring, lax0, lax`. `öringtot`/`laxtot` motsvarar
   `trout_total`/`salmon_total`.

**Skapa aldrig år som inte finns i datan.** Saknas ett år för en lokal betyder
det att lokalen inte fiskades då — `site_year` visar vilka år som faktiskt
provfiskades.

## Recept: "vilka lokaler finns i X?"

`find_sites(lan=..., vattendrag=...)` returnerar `lokal_id`, `provplats_id`,
`vattendrag`, `lokal`, `first_year`, `last_year`, `n_occasions`, `n_years`,
`latest_vix_value`, `latest_vix_class`, `has_detail`. Det är svaret på frågan
och det underlag som behövs för att sedan fråga API:et om enskilda lokaler.

## Recept: senaste årets data

Frågan "vilka lokaler fiskades 2025?" besvaras av `find_sites(min_year=2025)`
plus `site_year` — inte av VIX-detaljen, som bara finns för hämtade
avrinningsområden. Saknas VIX för året (ännu inte beräknat) finns fiskeåret
ändå i `site_year`.

## Vad datan inte säger

* **Arter är inte knutna till år i snapshotet.** `arter` är unionen över alla år
  för lokalen. Per-år-arter finns bara i `vix_sampling`.
* **916 lokaler saknar `provplats_id`** och kan inte kopplas till VIX-detalj.
  561 av dem har heller inget VIX-värde.
* **`lokal_id` är koordinatbaserat** och kan ändras vid rättade koordinater.
  Använd `provplats_id` när identiteten måste vara stabil.
* **Enheter är inte deklarerade av API:et.** Tätheter anges normalt per 100 m²
  och yta i m² — bekräfta innan siffror publiceras.

## Presentation

* Tabell med lokalnamn, fiskedatum, kommun, arter/tätheter och VIX-värde/klass.
* Saknas efterfrågat år: ange uttryckligen senaste registrerade fiskeår.
* Tidsserie: CSV i långt format, en rad per år och lokal.

## Utan MCP: CLI

Samma svar som JSON, för agenter som bara kan köra kommandon:

```sh
python3 /home/anders/Private/Hermes/SERS/importer/sers_index.py resolve "Rickleån" --json
python3 /home/anders/Private/Hermes/SERS/importer/sers_index.py sites --vattendrag "Rickleån" --json
python3 /home/anders/Private/Hermes/SERS/importer/sers_index.py hydrate 24000 --json
python3 /home/anders/Private/Hermes/SERS/importer/sers_index.py vix --vattendrag "Rickleån" --from-year 2016 --json
```

`SERS_OFFLINE=1` stoppar nätverkshämtning; `SERS_DB` pekar ut en annan databas.

Full dokumentation: `docs/agents.md` och `docs/database.md` i SERS-repot.
