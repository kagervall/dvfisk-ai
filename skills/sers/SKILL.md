---
name: sers
description: Elfiske (SERS) från SLU DVFisk – lokaler, lokal_id, VIX-index och tidsserier per vattendrag. Använd denna skill för alla frågor om elfiske, VIX, öringtäthet, elfiskelokaler eller årsserier i rinnande vatten. Sjöprovfiske (NORS) ligger i nors-skillen och kustprovfiske (KUL) i kul-skillen.
---

# SERS elfiske

Lokalt SQLite-index (`data/sers/sers.sqlite3`) med 24 967 lokaler från 1951–2025,
plus VIX-detalj som hämtas per huvudavrinningsområde och cachas. Verktygen är
MCP-verktyg med namnen nedan. Körs de inte, finns CLI-alternativet längst ner.

## Fyra regler

1. **Gissa aldrig namn.** Län, vattendrag och avrinningsområden måste stavas som
   i databasen. `resolve_name` ger rätt stavning och det `haro_nr` som behövs.
2. **Ett entydigt svar eller en fråga.** Ger `resolve_name` `ambiguous: true`
   eller `exact: false` ska du visa alternativen och fråga användaren i stället
   för att välja själv. Se "När resolve inte ger ett entydigt svar".
3. **Fråga aldrig API:et om ett helt län.** VIX-detaljens minsta skiva är ett
   avrinningsområde. Hämta det med `hydrate_basin`, fråga sedan lokalt.
4. **Hämta aldrig om data du redan har.** `find_sites` har fältet `has_detail`.
   Är det 1 finns VIX-detaljen redan lokalt.

## Arbetsflöde

```
resolve_name("Rickleån")              → rätt stavning + haro_nr
find_sites(vattendrag="Rickleån")     → lokal_id, provplats_id, last_year, has_detail
hydrate_basin(24000)                  → en hämtning; cachad data kan vara upp till 7 dygn gammal
vix_series(vattendrag="Rickleån", min_year=2016)  → en rad per fisketillfälle
```

Det sista steget är det som inte går mot API:et: det filtrerar på vattendrag
över hela avrinningsområdet, vilket VIX-endpointen inte kan.

**Färskhet:** `hydrate_basin` återanvänder en cachad hämtning i upp till 168 h
(7 dygn). Utan `force=True` kan detaljdata alltså vara upp till en vecka
gammal. Frågar användaren efter senaste säsongen, eller måste svaret spegla
dagens register, kör `hydrate_basin(haro_nr, force=True)`. `hydrate_basin`-svaret
säger `cached` och `stale`; `vix_series` har ett `cache`-block med `fetched_at`
per hämtat avrinningsområde, så du kan redovisa åldern.

## Verktyg

| Verktyg | Använd när |
|---|---|
| `resolve_name(text, kind?)` | Användaren nämner ett län, vattendrag, avrinningsområde eller en lokal. |
| `list_counties()` | Länsnamnet är osäkert. |
| `list_basins(min_year?)` | Du behöver giltiga `haro_nr` med datatäckning. |
| `list_streams(lan?, haro_nr?, min_year?)` | Du behöver exakt stavning av ett vattendrag. |
| `find_sites(lan?, haro_nr?, vattendrag?, species?, min_year?)` | **Lokal_id-uppslagningen.** |
| `get_site(lokal_id? / provplats_id?)` | Allt om en lokal, inklusive hämtad VIX-detalj. |
| `hydrate_basin(haro_nr, force?)` | Per-år-VIX behövs och avrinningsområdet är inte hämtat. `force=True` om svaret måste spegla senaste säsongen. |
| `list_vix_fields(match?)` | Du behöver namnet på en detaljkolumn, t.ex. `abbor` eller `viXh`. |
| `vix_series(..., fields?)` | Hämtad data finns; du vill ha raderna. |
| `snapshot_info()` | Du behöver veta hur gammal datan är. |

## När resolve inte ger ett entydigt svar

`resolve_name` svarar med `exact`, `exact_total`, `kinds`, `suggestions`,
`truncated` och `ambiguous`. Läs dem innan du går vidare:

| Svar | Betydelse | Gör |
|---|---|---|
| `exact: true`, `ambiguous: false` | Ett entydigt svar | Fortsätt. Upprepa namnet och `haro_nr`/`lokal_id` i svaret. |
| `exact: true`, `ambiguous: true` | Flera olika platser heter samma sak | Visa kandidaterna och fråga vilken som avses. |
| `exact: false` med `suggestions` | Ingen exakt träff, men nära namn | Föreslå stavningarna och fråga vilken som avses. |
| `exact: false` utan `suggestions` | Namnet finns inte i datan | Säg det rakt ut. Föreslå `list_streams`/`list_counties`, eller `find_sites` med ett bredare filter. |

Så här frågar du:

* Numrerad lista, högst fem rader, som går att svara på med en siffra. En rad
  per kandidat: namn — typ — län — `haro_nr` — `lokal_id`/`provplats_id` —
  årtal eller antal lokaler.
* Säg vad som skiljer kandidaterna åt (län, vattendrag, årtal), inte bara att
  det finns flera.
* **Hämta inget förrän valet är gjort.** `hydrate_basin` är en nätverkshämtning
  per avrinningsområde — fel val kostar tid och ger fel svar.
* `truncated: true` betyder att `exact_matches` är kapad. Säg att det finns
  fler, och smalna av med `kind` (`county`/`basin`/`stream`/`site`) eller ett
  annat filter i stället för att lista allt.
* Noll träffar med `kind` betyder inte att namnet är okänt. Kör om utan `kind`
  och titta på `kinds` — namnet kan finnas som en annan typ.

**Undantag — när du får anta.** Du får gå vidare utan att fråga bara om alla
kandidater ger samma svar i varje värde som svaret beror på (till exempel samma
`haro_nr` eller samma `lokal_id`). Skriv då ut antagandet i svaret: "Jag tolkar
X som Y (haro_nr Z); säg till om du menade den andra."

Vanliga fällor:

* `Fräkenbäcken` finns bara som **lokal**, i två olika avrinningsområden
  (Klammaälven/Värmland och Tryssjöbäcken/Västerbotten). Det finns inget
  vattendrag med namnet, så `kind="stream"` ger noll träffar.
* `Mynningen` är ett vanligt lokalnamn — över hundra lokaler i landet. Fråga
  alltid efter län eller vattendrag.
* `Rickleån` är både avrinningsområde och vattendrag med samma `haro_nr`. Det är
  **inte** tvetydigt: `ambiguous: false`, ett svar.
* Ett namn som stavas nästan rätt (`Rickleåm`) ger `exact: false` och förslag.
  Rätta stavningen först, sök sedan igen.

## Svar och fel

Varje svar slutar med `data_version` (`built_at`, `source_sha256`,
`schema_version`). Listor har `total`, `count`, `offset`, `truncated`. Är
`truncated` sant: bläddra med `offset` — höj inte `limit` blint, taket är 1000.
`resolve_name` har en egen form (`exact`, `exact_total`, `kinds`, `ambiguous`)
och är inte en lista; se avsnittet ovan.

Fel kommer som `{"error": {"code", "message", "hint"}}` i stället för att kasta.
`hint` innehåller ofta rätt värde att prova. Koder: `invalid_filter`,
`not_found`, `unavailable`, `schema_mismatch`, `api_unavailable`, `forbidden`,
`internal_error`. `schema_mismatch` betyder att databasen byggts av en annan
version — bygg om med `build_db.py --rebuild` och hämta sedan om de
avrinningsområden du behöver.

## VIX-klasser

Samma fem klasser, två kodningar:

| `viX_klass` | `latest_vix_class` | Beteckning |
|---:|---|---|
| 1 | `H` | Hög |
| 2 | `G` | God |
| 3 | `M` | Måttlig |
| 4 | `O` | Otillräcklig |
| 5 | `D` | Dålig |

`vix_series` lägger till `vix_class_label` när `viX_klass` är valt (det ingår i
standardfälten), så mappningen behövs sällan. Okänd klasskod sparas ordagrant och
rapporteras som `warnings` i hydrate-svaret i stället för att avbryta hämtningen.

## Recept: årsserie för utvalda lokaler

1. `resolve_name("<vattendrag>")` → välj rätt `haro_nr`. Är svaret tvetydigt:
   fråga först (se "När resolve inte ger ett entydigt svar").
2. `find_sites(vattendrag="<vattendrag>")` → välj lokaler på `lokal` /
   `provplats_id`. Notera `last_year` per lokal.
3. `hydrate_basin(haro_nr)` om någon lokal har `has_detail: 0`.
4. `vix_series(lokal_id=..., min_year=..., max_year=...)` per lokal, eller
   `vix_series(vattendrag=...)` en gång och filtrera i efterhand.
5. Skapa lång CSV: en rad per år och lokal, kolumnerna
   `år, lokal, öring0, öring, lax0, lax`. `fields=[...]` ersätter
   standardurvalet med exakt de kolumner du anger, så ta med de du behöver.
   Slå upp namnen med `list_vix_fields(match=...)` — detaljtabellen har 244
   kolumner.

**Skapa aldrig år som inte finns i datan.** Saknas ett år för en lokal betyder
det att lokalen inte fiskades då — `site_year` visar vilka år som faktiskt
provfiskades.

## Recept: "vilka lokaler finns i X?"

`find_sites(lan=..., vattendrag=...)` returnerar `lokal_id`, `provplats_id`,
`vattendrag`, `lokal`, `first_year`, `last_year`, `n_occasions`, `n_years`,
`latest_vix_value`, `latest_vix_class`, `has_detail`. Det är svaret på frågan
och det underlag som behövs för att sedan fråga API:et om enskilda lokaler.

Nivån är en del av svaret. `find_sites(haro_nr=...)` ger hela avrinningsområdet,
inklusive biflöden; `find_sites(vattendrag="X")` ger bara lokaler på flödet.
Redovisa båda nivåerna separat när användaren inte specificerat, och blanda inte
siffrorna. Att båda nivåerna har samma `haro_nr` gör namnet inte tvetydigt — det
gör bara siffrorna till två olika mått.

En `truncated: true`-sida med `count < total` är inte en inventering. Bläddra med
`offset`, eller kör CLI med högt `limit` och verifiera att `count == total`, innan
du säger något om antalet lokaler.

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
dvfisk sers resolve "Rickleån" --json
dvfisk sers sites --vattendrag "Rickleån" --json
dvfisk sers hydrate 24000 --json
dvfisk sers vix --vattendrag "Rickleån" --from-year 2016 --json
dvfisk sers vix --basin 24000 --fields abbor,viXh --json
dvfisk sers fields --match täthet
```

`SERS_OFFLINE=1` stoppar nätverkshämtning; `SERS_DB` pekar ut en annan databas.

Full dokumentation: `docs/sers/agents.md` och `docs/sers/database.md` i
dvfisk-ai-repot.
