"""Labels, units, notes, and species aliases for the NORS dataset.

The NORS API mixes three vocabularies:

* the aggregated endpoint's Swedish/CamelCase fields (``fångadeArter``,
  ``eqR8``),
* the detail endpoints' similarly named but differently spelled fields
  (``vatten``, ``art``, ``b_P``), and
* NORS' own index vocabulary (``npueTot``, ``npue_3``, ``nMört131_140``).

This module is the single place where those names are translated into
something an agent can search. It is hand-written, like ``sers/vix_labels.py``,
because the semantics matter more than mechanical generation.

Verified against the live API and SLU's NORS documentation:

* ``npueTot`` / ``wpueTot`` are benthic-net CPUE; pelagic nets are excluded.
* ``npue_3`` ... are per-depth-zone benthic NPUE (``<3 m``, ``3-6 m``, ...).
* ``nMört_*`` are roach counts in 10 mm length classes below 150 mm.
* ``eqR8`` / ``aindexW5`` / ``eindexW3`` carry a value and a status class.
* Only standardized surveys (``senasteMetod = Stand``) have the indices.
"""
from __future__ import annotations

from typing import Iterable

#: The five Water Framework Directive status classes.
STATUS_CLASSES = (
    ("H", "Hög"),
    ("G", "God"),
    ("M", "Måttlig"),
    ("O", "Otillräcklig"),
    ("D", "Dålig"),
)
STATUS_CODES = {code for code, _ in STATUS_CLASSES}

#: Non-canonical species spellings used by one endpoint or the other.
#: The aggregate endpoint says ``Gers`` and ``Benlöja``; the detail endpoint
#: says ``Gärs`` and ``Löja``. Keeping both visible while filtering on the
#: canonical name is the whole point of this table.
SPECIES_ALIASES = {
    "Gers": "Gärs",
    "Benlöja": "Löja",
    "Spigg obestämd": "Spigg",
    "Smörbult obestämd": "Smörbult",
}


def canonical_species(name: str | None) -> str:
    """Return the canonical spelling for a species name."""
    cleaned = str(name or "").strip()
    return SPECIES_ALIASES.get(cleaned, cleaned)


def species_variants(name: str | None) -> list[str]:
    """Every raw spelling that belongs to the same canonical species."""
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
# Rows are (name, scope, sql_type, label_sv, label_en, unit, note). ``scope``
# is one of lake, lake_site, lake_year, fangst, individ, derived. The same
# column name may appear in more than one scope, so the database key is
# (name, scope).

FIELD_ROWS: tuple[tuple[str, str, str, str, str, str | None, str | None], ...] = (
    # --- lake ------------------------------------------------------------
    ("lake_key", "lake", "TEXT", "Sjö-id", "Lake id", None,
     "Coordinate-based water-body id from the leading part of sjö, e.g. 631706-151419."),
    ("name", "lake", "TEXT", "Sjönamn", "Lake name", None,
     "Name after the coordinate id. Not unique: Stensjön exists 23 times."),
    ("full_name", "lake", "TEXT", "Fullt sjönamn", "Full lake name", None,
     "API identity: coordinate id + name, e.g. 631706-151419 Allgunnen."),
    ("county", "lake", "TEXT", "Län", "County", None,
     "Aggregated endpoint's short county name, e.g. Kalmar."),
    ("basin_nr", "lake", "INTEGER", "Huvudavrinningsområde (nr)", "Drainage basin code", None,
     "haroNr. Pass this to basin filters."),
    ("basin_name", "lake", "TEXT", "Huvudavrinningsområde", "Drainage basin", None,
     "Basin name from haro."),
    ("eu_cd", "lake", "TEXT", "EU-vattenförekomst", "EU water body code", None,
     "Blank for some lakes; not a join key."),
    ("area_ha", "lake", "REAL", "Sjöarea", "Lake area", "ha",
     "Confirmed against known lake sizes."),
    ("max_depth_m", "lake", "REAL", "Maxdjup", "Maximum depth", "m", None),
    ("elevation_m", "lake", "REAL", "Höjd över havet", "Elevation", "m", None),
    ("n_sites", "lake", "INTEGER", "Antal delområden", "Number of sub-sites", None,
     "Most lakes have one row (Hela sjön); large lakes can have many."),
    ("first_year", "lake", "INTEGER", "Första provfiskeår", "First survey year", None,
     "Minimum across all sub-sites."),
    ("last_year", "lake", "INTEGER", "Senaste provfiskeår", "Last survey year", None,
     "Maximum across all sub-sites. 2026 data may still be provisional."),
    ("url", "lake", "TEXT", "Rapportlänk", "Report URL", None, None),

    # --- lake_site -------------------------------------------------------
    ("lokal", "lake_site", "TEXT", "Lokal", "Sub-site", None,
     "Hela sjön for most lakes; a named basin or station in large lakes."),
    ("station_id", "lake_site", "INTEGER", "Övervakningsstation", "Monitoring station id", None,
     "nationelltÖvervakningsstationsID. Not unique."),
    ("sweref99_n", "lake_site", "INTEGER", "Norr (SWEREF99)", "Northing (SWEREF99 TM)", "m", None),
    ("sweref99_e", "lake_site", "INTEGER", "Öst (SWEREF99)", "Easting (SWEREF99 TM)", "m", None),
    ("n_years", "lake_site", "INTEGER", "Antal år", "Number of sampled years", None,
     "Derived from allaFiskeår."),
    ("n_occasions", "lake_site", "INTEGER", "Antal provfisken", "Number of survey occasions", None,
     "antalFisken. Usually equals n_years but can be larger."),
    ("latest_eqr8", "lake_site", "REAL", "EQR8 (senaste)", "Latest EQR8", None,
     "Only standardized surveys (method Stand) have an EQR8."),
    ("eqr8_class", "lake_site", "TEXT", "EQR8-klass", "EQR8 class", None,
     "H/G/M/O/D. Use status_class for labels."),
    ("latest_aindex", "lake_site", "REAL", "AindexW5 (senaste)", "Latest AindexW5", None,
     "Acidification index; only standardized surveys."),
    ("aindex_class", "lake_site", "TEXT", "AindexW5-klass", "AindexW5 class", None,
     "H/G/M/O/D."),
    ("latest_eindex", "lake_site", "REAL", "EindexW3 (senaste)", "Latest EindexW3", None,
     "Eutrophication index; only standardized surveys."),
    ("eindex_class", "lake_site", "TEXT", "EindexW3-klass", "EindexW3 class", None,
     "H/G/M/O/D."),
    ("npue_total", "lake_site", "REAL", "NPUE (bottennät)", "NPUE (benthic nets)", "antal/nät",
     "Official npueTot. Benthic nets only; pelagic catches are excluded."),
    ("wpue_total", "lake_site", "REAL", "WPUE (bottennät)", "WPUE (benthic nets)", "g/nät",
     "Official wpueTot. Benthic nets only."),
    ("npue_0_3", "lake_site", "REAL", "NPUE <3 m", "NPUE <3 m", "antal/nät",
     "Benthic NPUE in the 0-3 m depth zone."),
    ("npue_3_6", "lake_site", "REAL", "NPUE 3-6 m", "NPUE 3-6 m", "antal/nät", None),
    ("npue_6_12", "lake_site", "REAL", "NPUE 6-12 m", "NPUE 6-12 m", "antal/nät", None),
    ("npue_12_20", "lake_site", "REAL", "NPUE 12-20 m", "NPUE 12-20 m", "antal/nät", None),
    ("npue_20_35", "lake_site", "REAL", "NPUE 20-35 m", "NPUE 20-35 m", "antal/nät", None),
    ("npue_35_50", "lake_site", "REAL", "NPUE 35-50 m", "NPUE 35-50 m", "antal/nät", None),
    ("npue_50_75", "lake_site", "REAL", "NPUE 50-75 m", "NPUE 50-75 m", "antal/nät", None),
    ("npue_75_plus", "lake_site", "REAL", "NPUE >75 m", "NPUE >75 m", "antal/nät", None),
    ("dominant_species", "lake_site", "TEXT", "Vanligaste art", "Dominant species", None,
     "vanlArt, by weight in the latest standardized sample."),
    ("dominant_species_pct", "lake_site", "REAL", "Vanligaste art, andel",
     "Dominant species share", "%", "Percentage, not a 0-1 fraction."),
    ("second_species", "lake_site", "TEXT", "Näst vanligaste art", "Second species", None, None),
    ("second_species_pct", "lake_site", "REAL", "Näst vanligaste art, andel",
     "Second species share", "%", None),
    ("n_species", "lake_site", "INTEGER", "Antal arter", "Number of species", None,
     "Union across all sampled years in the aggregate."),
    ("no_catch", "lake_site", "INTEGER", "Ingen fångst", "No catch", "0/1",
     "1 when fångadeArter was exactly Ingen fångst."),
    ("roach_lt_100", "lake_site", "INTEGER", "Mört <100 mm", "Roach <100 mm", "antal",
     "nMört_100. Roach length classes stop at 150 mm."),
    ("roach_101_110", "lake_site", "INTEGER", "Mört 101-110 mm", "Roach 101-110 mm", "antal", None),
    ("roach_111_120", "lake_site", "INTEGER", "Mört 111-120 mm", "Roach 111-120 mm", "antal", None),
    ("roach_121_130", "lake_site", "INTEGER", "Mört 121-130 mm", "Roach 121-130 mm", "antal", None),
    ("roach_131_140", "lake_site", "INTEGER", "Mört 131-140 mm", "Roach 131-140 mm", "antal", None),
    ("roach_141_150", "lake_site", "INTEGER", "Mört 141-150 mm", "Roach 141-150 mm", "antal", None),
    ("method", "lake_site", "TEXT", "Metod (senaste)", "Latest method", None,
     "Stand = standardized, Oklas = unclassified, Inven = inventory. Only Stand has EQR8."),
    ("net_type", "lake_site", "TEXT", "Nättyp (senaste)", "Latest net type", None,
     "bNätTyp, e.g. Bnord12 or Bdrot14."),
    ("years_raw", "lake_site", "TEXT", "Alla fiskeår (rå)", "All survey years (raw)", None,
     "Comma-separated allaFiskeår."),
    ("eqr8_raw", "lake_site", "TEXT", "Alla EQR8 (rå)", "All EQR8 values (raw)", None,
     "Comma-separated allaEQR8. Not year-aligned unless eqr8_mapping is complete."),
    ("n_eqr8", "lake_site", "INTEGER", "Antal EQR8-värden", "Number of EQR8 values", None, None),
    ("eqr8_mapping", "lake_site", "TEXT", "EQR8-årskoppling", "EQR8 year mapping", None,
     "complete when n_eqr8 equals n_years; otherwise unknown. Do not invent years."),

    # --- lake_year -------------------------------------------------------
    ("year", "lake_year", "INTEGER", "År", "Year", None, "A year the site was surveyed."),
    ("eqr8", "lake_year", "REAL", "EQR8", "EQR8", None,
     "Only filled when the source series maps 1:1 to years."),

    # --- fangst ----------------------------------------------------------
    ("lake_key", "fangst", "TEXT", "Sjö-id", "Lake id", None, None),
    ("lan", "fangst", "TEXT", "Län", "County", None,
     "Detail spelling, e.g. Kalmar Län."),
    ("vatten", "fangst", "TEXT", "Vatten", "Water body", None,
     "Full API identity, e.g. 631706-151419 Allgunnen."),
    ("lokal", "fangst", "TEXT", "Lokal", "Sub-site", None, None),
    ("datum", "fangst", "TEXT", "Provfiskedatum", "Survey date", None,
     "ISO date, e.g. 2022-07-03."),
    ("year", "fangst", "INTEGER", "År", "Year", None, None),
    ("net_number", "fangst", "TEXT", "Nätnummer (rå)", "Net number (raw)", None,
     "API string. Pelagic nets are often 201 and above."),
    ("net_number_int", "fangst", "INTEGER", "Nätnummer", "Net number", None, None),
    ("net_type", "fangst", "TEXT", "Nättyp", "Net type", None,
     "B = benthic, P = pelagic. Official NPUE/WPUE use B only."),
    ("net_code", "fangst", "TEXT", "Nätkod", "Net code", None,
     "E.g. Bnord12, Pnord11, Bdrot14. The suffix +2 marks extra nets."),
    ("species", "fangst", "TEXT", "Art (rå)", "Species (raw)", None,
     "Detail spelling, e.g. Gärs. Use canonical species for cross-grain queries."),
    ("depth_from", "fangst", "REAL", "Djup från", "Depth from", "m",
     "djup1. Pelagic nets are split into depth segments."),
    ("depth_to", "fangst", "REAL", "Djup till", "Depth to", "m", "djup2."),
    ("depth_zone", "fangst", "TEXT", "Djupzon", "Depth zone", None,
     "E.g. <3 m, 3-5.9 m, 0-6 m. Benthic and pelagic zones differ."),
    ("count", "fangst", "REAL", "Antal", "Count", "antal",
     "Zero rows are real: they mean the species was not caught on that net."),
    ("weight_g", "fangst", "REAL", "Vikt", "Weight", "g", "vikt."),

    # --- individ ---------------------------------------------------------
    ("lake_key", "individ", "TEXT", "Sjö-id", "Lake id", None, None),
    ("lan", "individ", "TEXT", "Län", "County", None, None),
    ("vatten", "individ", "TEXT", "Vatten", "Water body", None, None),
    ("lokal", "individ", "TEXT", "Lokal", "Sub-site", None, None),
    ("datum", "individ", "TEXT", "Provfiskedatum", "Survey date", None, None),
    ("year", "individ", "INTEGER", "År", "Year", None, None),
    ("net_number", "individ", "INTEGER", "Nätnummer", "Net number", None, None),
    ("species", "individ", "TEXT", "Art (rå)", "Species (raw)", None, None),
    ("length_mm", "individ", "REAL", "Längd", "Length", "mm",
     "One row per fish. Identical lengths on the same net are legitimate."),

    # --- derived ---------------------------------------------------------
    ("n_nets", "derived", "INTEGER", "Antal nät", "Number of nets", None,
     "Distinct (datum, lokal, net_number) for the selected net type."),
    ("n_fish", "derived", "INTEGER", "Antal fiskar", "Number of fish", None, None),
    ("n_species", "derived", "INTEGER", "Antal arter", "Number of species", None, None),
    ("npue", "derived", "REAL", "NPUE", "NPUE", "antal/nät",
     "Computed from detail rows. Use net_type=B to match official npueTot."),
    ("wpue", "derived", "REAL", "WPUE", "WPUE", "g/nät",
     "Computed from detail rows. Use net_type=B to match official wpueTot."),
    ("pct_n", "derived", "REAL", "Andel av antal", "Share of count", "%", None),
    ("pct_weight", "derived", "REAL", "Andel av vikt", "Share of weight", "%", None),
    ("mean_length_mm", "derived", "REAL", "Medellängd", "Mean length", "mm", None),
    ("median_length_mm", "derived", "REAL", "Medianlängd", "Median length", "mm", None),
    ("geometric_mean_mm", "derived", "REAL", "Geometrisk medellängd",
     "Geometric mean length", "mm",
     "NORS uses the geometric mean of perch and roach lengths in its indices."),
    ("n_individ", "derived", "INTEGER", "Antal längdmätta fiskar",
     "Number of measured fish", None, None),
)

#: Columns returned by find_lakes unless a narrower selection is requested.
DEFAULT_LAKE_FIELDS = (
    "lake_key",
    "name",
    "full_name",
    "county",
    "basin_nr",
    "basin_name",
    "area_ha",
    "max_depth_m",
    "elevation_m",
    "n_sites",
    "lokal",
    "station_id",
    "first_year",
    "last_year",
    "n_years",
    "n_occasions",
    "latest_eqr8",
    "eqr8_class",
    "latest_aindex",
    "aindex_class",
    "latest_eindex",
    "eindex_class",
    "npue_total",
    "wpue_total",
    "dominant_species",
    "dominant_species_pct",
    "n_species",
    "no_catch",
    "method",
    "eqr8_mapping",
    "has_fangst",
    "has_individ",
)

DEFAULT_NET_FIELDS = (
    "datum",
    "year",
    "lokal",
    "net_number",
    "net_type",
    "net_code",
    "species",
    "depth_from",
    "depth_to",
    "depth_zone",
    "count",
    "weight_g",
)

DEFAULT_FISH_FIELDS = (
    "datum",
    "year",
    "lokal",
    "net_number",
    "species",
    "length_mm",
)

DEFAULT_SPECIES_SUMMARY_FIELDS = (
    "species",
    "canonical",
    "n",
    "weight_g",
    "pct_n",
    "pct_weight",
    "n_nets",
    "npue",
    "wpue",
    "mean_length_mm",
    "median_length_mm",
    "n_individ",
)

DEFAULT_DEPTH_FIELDS = (
    "depth_zone",
    "n_nets",
    "n_fish",
    "weight_g",
    "npue",
    "wpue",
    "n_species",
    "top_species",
)


def field_rows_for_scope(scope: str | None = None) -> Iterable[tuple]:
    """Yield field dictionary rows, optionally narrowed to one scope."""
    if scope is None:
        return FIELD_ROWS
    return (row for row in FIELD_ROWS if row[1] == scope)
