"""Labels, units, notes, and species aliases for the KUL dataset.

KUL is the coastal fish monitoring dataset. Its API is more hierarchical than
SERS and NORS:

* the catalog is county -> location -> fishing type -> year;
* detail is fetched for one location and fishing type, all years at once;
* three detail views exist: per-station catch, aggregated length classes, and
  individual sampled fish (length, age, sex, weight).

All API values arrive as strings. This module names them, assigns units where
verified, and records the caveats that matter when presenting numbers.
"""
from __future__ import annotations

from typing import Iterable

#: Non-canonical species spellings seen in the KUL detail endpoints.
SPECIES_ALIASES = {
    "Gers": "Gärs",
    "Benlöja": "Löja",
    "Spigg obestämd": "Spigg",
    "Smörbult obestämd": "Smörbult",
}


def canonical_species(name: str | None) -> str:
    cleaned = str(name or "").strip()
    return SPECIES_ALIASES.get(cleaned, cleaned)


def species_variants(name: str | None) -> list[str]:
    canonical = canonical_species(name)
    variants = {
        raw
        for raw, mapped in SPECIES_ALIASES.items()
        if mapped == canonical
    }
    variants.add(canonical)
    return sorted(variants)


# ---------------------------------------------------------------------------
# Field dictionary
# ---------------------------------------------------------------------------
#
# Rows are (name, scope, sql_type, label_sv, label_en, unit, note). Scopes:
# county, location, fishing_type, fangst, langd, individ, derived.

FIELD_ROWS: tuple[tuple[str, str, str, str, str, str | None, str | None], ...] = (
    # --- catalog ---------------------------------------------------------
    ("lan", "county", "TEXT", "Län", "County", None,
     "API county string. May contain slashes or commas for multi-county areas."),
    ("lokal_id", "location", "INTEGER", "Lokal-id", "Location id", None,
     "KUL location id; pass this to hydrate_kul()."),
    ("name", "location", "TEXT", "Lokal", "Location", None,
     "Location name, e.g. Askrikefjärden."),
    ("api_lan", "location", "TEXT", "API-län", "API county", None,
     "County string used for detail calls. Multi-county locations need this exact string."),
    ("n_counties", "location", "INTEGER", "Antal län", "Number of counties", None,
     "A border location can be listed under more than one county string."),
    ("fiske", "fishing_type", "TEXT", "Fiske", "Fishing type", None,
     "Monitoring programme / fishing type name. Exact string required by the API."),
    ("n_years", "fishing_type", "INTEGER", "Antal år", "Number of years", None, None),
    ("first_year", "fishing_type", "INTEGER", "Första år", "First year", None, None),
    ("last_year", "fishing_type", "INTEGER", "Senaste år", "Last year", None, None),
    ("year", "location", "INTEGER", "År", "Year", None, None),

    # --- fangst ----------------------------------------------------------
    ("fiskedatum", "fangst", "TEXT", "Fiskedatum", "Fishing date", None,
     "ISO date, e.g. 2022-08-25."),
    ("fangstomrade", "fangst", "TEXT", "Fångstområde", "Catch area", None, None),
    ("djupstratum", "fangst", "TEXT", "Djupstratum", "Depth stratum", None,
     "E.g. 0,1-3 m or 6-10 m. The API sometimes includes a leading space."),
    ("stationsnr", "fangst", "TEXT", "Stationsnummer", "Station number", None, None),
    ("obsid", "fangst", "TEXT", "Observation-id", "Observation id", None,
     "Station observation id. Use it to count effort without double-counting species rows."),
    ("lat", "fangst", "REAL", "Latitud", "Latitude", "decimal degrees", None),
    ("long", "fangst", "REAL", "Longitud", "Longitude", "decimal degrees", None),
    ("storning", "fangst", "TEXT", "Störning", "Disturbance", None, None),
    ("fangsttyp", "fangst", "TEXT", "Fångsttyp", "Catch type", None,
     "Provfiskad or Skadad fångst ospecificerat."),
    ("art", "fangst", "TEXT", "Art", "Species", None, None),
    ("anstrangning", "fangst", "REAL", "Ansträngning", "Effort", "nät*natt",
     "Effort for the station observation."),
    ("anstrangning_enhet", "fangst", "TEXT", "Ansträngningsenhet",
     "Effort unit", None, "E.g. översiktsnät * natt."),
    ("antal", "fangst", "INTEGER", "Antal", "Count", "antal", None),
    ("vikt_kg", "fangst", "REAL", "Vikt", "Weight", "kg",
     "vikt. KUL reports catch weight in kilograms."),
    ("beraknad_vikt_kg", "fangst", "REAL", "Beräknad vikt",
     "Calculated weight", "kg", "beräknadVikt."),
    ("antal_per_anstr", "fangst", "REAL", "Antal per ansträngning",
     "Catch per unit effort", "antal/ansträngning", "antalPerAnstr."),
    ("fisketid", "fangst", "REAL", "Fisketid", "Fishing time", None, None),
    ("fisketid_enhet", "fangst", "TEXT", "Fisketidsenhet",
     "Fishing time unit", None, "E.g. natt."),
    ("antal_redskap", "fangst", "REAL", "Antal redskap", "Number of gears", None, None),
    ("redskap_enhet", "fangst", "TEXT", "Redskapsenhet", "Gear unit", None,
     "E.g. översiktsnät."),
    ("information", "fangst", "TEXT", "Information", "Information", None, None),

    # --- langd -----------------------------------------------------------
    ("langdstandard", "langd", "TEXT", "Längdstandard", "Length standard", None,
     "E.g. 3- LgrStd 3 - 1 cm klasser."),
    ("langd_cm", "langd", "REAL", "Längd", "Length", "cm",
     "Class midpoint, e.g. 8.50 for the 8-9 cm class."),
    ("langd_intervall", "langd", "TEXT", "Längdintervall", "Length interval", "cm",
     "Display interval, e.g. 8 - 9."),
    ("redskap", "langd", "TEXT", "Redskap", "Gear", None,
     "E.g. Nordiska kustöversiktsnät."),

    # --- individ ---------------------------------------------------------
    ("lopnr", "individ", "TEXT", "Löpnummer", "Sample number", None, None),
    ("slutlangd_mm", "individ", "REAL", "Slutlängd", "Final length", "mm", None),
    ("kon", "individ", "TEXT", "Kön", "Sex", None, "Hona, Hane, or Obestämd."),
    ("alder", "individ", "REAL", "Ålder", "Age", "år", None),
    ("totalvikt_g", "individ", "REAL", "Totalvikt", "Total weight", "g", None),
    ("somatisk_vikt_g", "individ", "REAL", "Somatisk vikt",
     "Somatic weight", "g", None),
    ("somatisk_vikt_typ", "individ", "TEXT", "Somatisk vikttyp",
     "Somatic weight type", None, None),
    ("undersokningsplan", "individ", "TEXT", "Undersökningsplan",
     "Monitoring plan", None, None),
    ("redskap_kod", "individ", "TEXT", "Redskapskod", "Gear code", None, None),
    ("godkant_prov", "individ", "TEXT", "Godkänt prov",
     "Approved sample", None, None),
    ("godkand_alderslasning", "individ", "TEXT", "Godkänd åldersläsning",
     "Approved age reading", None, None),

    # --- derived ---------------------------------------------------------
    ("n_stations", "derived", "INTEGER", "Antal stationer",
     "Number of stations", None,
     "Distinct observation ids; the effort denominator for CPUE."),
    ("n_dates", "derived", "INTEGER", "Antal datum", "Number of dates", None, None),
    ("n_fish", "derived", "INTEGER", "Antal fiskar", "Number of fish", None, None),
    ("n_species", "derived", "INTEGER", "Antal arter", "Number of species", None, None),
    ("cpue", "derived", "REAL", "CPUE", "Catch per unit effort",
     "antal/ansträngning", "Computed from detail rows."),
    ("bpue", "derived", "REAL", "BPUE", "Biomass per unit effort",
     "kg/ansträngning", "Computed from catch weight and station effort."),
    ("pct_n", "derived", "REAL", "Andel av antal", "Share of count", "%", None),
    ("pct_weight", "derived", "REAL", "Andel av vikt",
     "Share of weight", "%", None),
    ("mean_length_mm", "derived", "REAL", "Medellängd", "Mean length", "mm", None),
    ("median_length_mm", "derived", "REAL", "Medianlängd",
     "Median length", "mm", None),
    ("n_individ", "derived", "INTEGER", "Antal provtagna fiskar",
     "Number of sampled fish", None, None),
)

DEFAULT_LOCATION_FIELDS = (
    "lokal_id",
    "name",
    "api_lan",
    "n_counties",
    "n_fishing_types",
    "first_year",
    "last_year",
    "has_fangst",
    "has_langd",
    "has_individ",
)

DEFAULT_FANGST_FIELDS = (
    "fiskedatum",
    "year",
    "fangstomrade",
    "djupstratum",
    "stationsnr",
    "obsid",
    "fangsttyp",
    "art",
    "antal",
    "vikt_kg",
    "beraknad_vikt_kg",
    "antal_per_anstr",
    "anstrangning",
    "fisketid",
    "antal_redskap",
    "redskap_enhet",
)

DEFAULT_LANGD_FIELDS = (
    "year",
    "art",
    "langdstandard",
    "langd_cm",
    "langd_intervall",
    "antal",
    "redskap",
)

DEFAULT_INDIVID_FIELDS = (
    "year",
    "art",
    "lopnr",
    "slutlangd_mm",
    "kon",
    "alder",
    "somatisk_vikt_g",
    "totalvikt_g",
    "redskap_kod",
)


def field_rows_for_scope(scope: str | None = None) -> Iterable[tuple]:
    if scope is None:
        return FIELD_ROWS
    return (row for row in FIELD_ROWS if row[1] == scope)
