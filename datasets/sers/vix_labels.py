"""Human-readable labels for the VIX detail fields.

``vix_columns.py`` is generated from the API, so translations live here, hand
written from SLU's field description *SERS: Elfiskeresultat inklusive
VIX/VIXmorf-beräkningar* (``https://dvfisk.slu.se/assets/SERS_databeskrivning.pdf``).

Each label is ``(label_sv, label_en, unit, note)``. ``note`` carries what the
raw value cannot say: class scales, sentinel codes, and which index a metric
belongs to. Species densities are generated from :data:`SPECIES`, so the
thirteen columns for one fish share one source of truth.

``build_db.py`` copies this into the ``vix_field`` table, which is what
``list_vix_fields()`` reads. A field with no label is not unknown -- it just
has no translation -- and :data:`MISSING` lists any, so a test can keep it
empty as the API grows.
"""
from __future__ import annotations

from typing import NamedTuple

from .vix_columns import VIX_NAMES, VIX_TYPES


class Label(NamedTuple):
    sv: str
    en: str
    unit: str | None = None
    note: str | None = None


#: Field name -> Swedish and English name of the species.
SPECIES: dict[str, tuple[str, str]] = {
    "abbor": ("Abborre", "Perch"),
    "asp": ("Asp", "Asp"),
    "benlö": ("Benlöja", "Bleak"),
    "besim": ("Bergsimpa", "Alpine bullhead"),
    "bjöna": ("Björkna", "White bream"),
    "braxe": ("Braxen", "Bream"),
    "bäcne": ("Bäcknejonöga", "Brook lamprey"),
    "bäcrö": ("Bäckröding", "Brook trout"),
    "elrit": ("Elritsa", "Minnow"),
    "flodkräf": ("Flodkräfta", "Noble crayfish"),
    "flone": ("Flodnejonöga", "River lamprey"),
    "färna": ("Färna", "Chub"),
    "gers": ("Gers", "Ruffe"),
    "grolö": ("Groplöja", "Schneider"),
    "grönl": ("Grönling", "Stone loach"),
    "gädda": ("Gädda", "Pike"),
    "gös": ("Gös", "Zander"),
    "harr": ("Harr", "Grayling"),
    "havne": ("Havsnejonöga", "Sea lamprey"),
    "hosim": ("Hornsimpa", "Fourhorn sculpin"),
    "id": ("Id", "Ide"),
    "kanrö": ("Kanadaröding", "Lake trout"),
    "karp": ("Karp", "Carp"),
    "kräfta": ("Kräfta (obestämd)", "Crayfish (unidentified)"),
    "lake": ("Lake", "Burbot"),
    "lax": ("Lax", "Salmon"),
    "laxfisk": ("Laxfisk (obestämd)", "Salmonid (unidentified)"),
    "laxör": ("Laxöring (hybrid)", "Salmon x trout hybrid"),
    "lerst": ("Lerstubb", "Lerstubb goby"),
    "mal": ("Mal", "Wels catfish"),
    "mört": ("Mört", "Roach"),
    "nejonöga": ("Nejonöga (obestämd)", "Lamprey (unidentified)"),
    "nissö": ("Nissöga", "Spined loach"),
    "nors": ("Nors", "Smelt"),
    "regnb": ("Regnbåge", "Rainbow trout"),
    "ruda": ("Ruda", "Crucian carp"),
    "rödin": ("Röding", "Arctic char"),
    "rödsp": ("Rödspotta", "Plaice"),
    "sankr": ("Sandkrypare", "Gudgeon"),
    "sanst": ("Sandstubb", "Sand goby"),
    "sarv": ("Sarv", "Rudd"),
    "sik": ("Sik", "Whitefish"),
    "siklö": ("Siklöja", "Vendace"),
    "signkräf": ("Signalkräfta", "Signal crayfish"),
    "simpa": ("Simpa (obestämd)", "Sculpin (unidentified)"),
    "skrub": ("Skrubba", "Flounder"),
    "smsmörb": ("Svartmunnad smörbult", "Round goby"),
    "småsp": ("Småspigg", "Ninespine stickleback"),
    "spigg": ("Spigg (obestämd)", "Stickleback (unidentified)"),
    "stesi": ("Stensimpa", "Bullhead"),
    "stosp": ("Storspigg", "Three-spined stickleback"),
    "stäm": ("Stäm", "Dace"),
    "sutar": ("Sutare", "Tench"),
    "vimma": ("Vimma", "Vimba bream"),
    "ål": ("Ål", "Eel"),
    "öring": ("Öring", "Brown trout"),
}

DENSITY = "ind/100 m²"

#: Labels for everything that is not a per-species density or length.
EXPLICIT: dict[str, Label] = {
    "län": Label("Län", "County"),
    "länskod": Label("Länskod", "County code", note="1-25 enligt SCB"),
    "harO_NR": Label(
        "Huvudavrinningsområdesnummer",
        "Main drainage basin code",
        note="SMHI, numeriskt i tusental",
    ),
    "huvudavrinningsområde": Label(
        "Huvudavrinningsområde", "Main drainage basin"
    ),
    "hflodomr": Label("Huvudflodområde", "Main river area", note="SVAR, t.ex. 024"),
    "biflnr": Label("Biflödesnummer", "Tributary number"),
    "vattendrag": Label("Vattendrag", "Watercourse"),
    "xkoorvdr": Label(
        "Vattendragets x-koordinat",
        "Watercourse x coordinate",
        note="SVAR; närmaste nedströms vattendrag om koordinat saknas",
    ),
    "ykoorvdr": Label("Vattendragets y-koordinat", "Watercourse y coordinate"),
    "lokal": Label("Lokal", "Site name"),
    "lokalnr": Label(
        "Lokalnummer", "Site number", note="frivillig uppgift vid första elfisket"
    ),
    "rT90_X": Label("Lokalens x-koordinat (RT90)", "Site x coordinate (RT90)"),
    "rT90_Y": Label("Lokalens y-koordinat (RT90)", "Site y coordinate (RT90)"),
    "swereF99_TM_N": Label(
        "Nordkoordinat (SWEREF99 TM)", "Northing (SWEREF99 TM)"
    ),
    "swereF99_TM_E": Label(
        "Ostkoordinat (SWEREF99 TM)", "Easting (SWEREF99 TM)"
    ),
    "fiskedatum": Label(
        "Fiskedatum", "Sampling date", note="YYYYMMDD som heltal"
    ),
    "syfte": Label(
        "Syfte", "Purpose", note="t.ex. Monitor, Invent, Lova, Nö-lax"
    ),
    "artantal": Label("Artantal", "Number of species caught", unit="arter"),
    "utförare": Label(
        "Utförare",
        "Performed by",
        note="kod, t.ex. Lst, Lst24, Kons, Aclax, Hs",
    ),
    "ansvarig": Label(
        "Ansvarig för fisket",
        "Responsible party",
        note="institution, myndighet eller förening",
    ),
    "fabrikat": Label("Utrustningens fabrikat", "Equipment make"),
    "aggregat": Label(
        "Kraftkälla",
        "Power source",
        note="batteri eller bensindriven generator",
    ),
    "volt": Label("Utgående volt", "Output voltage", unit="V"),
    "strstyrk": Label("Utgående strömstyrka", "Output current", unit="A"),
    "pulsfrek": Label(
        "Pulsfrekvens", "Pulse frequency", unit="Hz", note="gäller batteriaggregat"
    ),
    "antutfis": Label(
        "Antal utfisken",
        "Depletion passes",
        note="1 = endast översiktsfiske",
    ),
    "metod": Label(
        "Metod",
        "Method",
        note="Kval = kvalitativt, Kvant = kvantitativt",
    ),
    "bredd": Label(
        "Vattendragets medelbredd",
        "Stream width",
        unit="m",
        note="vid provtagningstillfället",
    ),
    "langd": Label("Lokalens längd", "Site length", unit="m"),
    "lokalbre": Label("Lokalens bredd", "Site width", unit="m"),
    "area": Label("Avfiskad area", "Fished area", unit="m²"),
    "avfiskbr": Label(
        "Avfiskades hela bredden?", "Whole width fished?", note="N = nej"
    ),
    "medbredd": Label(
        "Medelbredd vid normal vattenföring",
        "Mean width at normal flow",
        unit="m",
    ),
    "medyta": Label(
        "Medelyta vid normal vattenföring",
        "Mean area at normal flow",
        unit="m²",
    ),
    "grumligh": Label(
        "Grumlighet",
        "Turbidity",
        note="1 = klart, 2 = grumligt, 3 = mycket grumligt",
    ),
    "vtnfarg": Label(
        "Vattenfärg",
        "Water colour",
        note="1 = klart, 2 = färgat, 3 = mycket färgat",
    ),
    "maxdjup": Label("Största djup", "Maximum depth", unit="m"),
    "medeldju": Label("Medeldjup", "Mean depth", unit="m"),
    "bottento": Label(
        "Bottentopografi",
        "Bottom topography",
        note="1 = jämn, 2 = intermediär, 3 = ojämn",
    ),
    "substr1": Label("Dominerande bottensubstrat", "Dominant substrate"),
    "substr2": Label("Näst dominerande bottensubstrat", "Second substrate"),
    "substr3": Label("Tredje dominerande bottensubstrat", "Third substrate"),
    "vattenni": Label(
        "Vattennivå", "Water level", note="Låg, Med eller Hög"
    ),
    "vattenha": Label(
        "Vattenhastighet",
        "Water velocity",
        note="Lugn, Strö eller Stråk/Fors",
    ),
    "vattente": Label("Vattentemperatur", "Water temperature", unit="°C"),
    "lufttemp": Label("Lufttemperatur", "Air temperature", unit="°C"),
    "ovegmang": Label(
        "Övervattensvegetation",
        "Emergent vegetation",
        note="SAKN, RING, MÅTT eller RIKL",
    ),
    "uvegmang": Label(
        "Bottenvegetation",
        "Submerged vegetation",
        note="SAKN, RING, MÅTT eller RIKL",
    ),
    "uvegtyp": Label(
        "Undervattensvegetationstyp",
        "Submerged vegetation type",
        note="Blom, Moss eller Palg",
    ),
    "narmiljo": Label("Närmiljö", "Surrounding environment"),
    "domtra1": Label("Dominerande trädslag", "Dominant tree species"),
    "domtra2": Label("Näst dominerande trädslag", "Second tree species"),
    "beskuggn": Label(
        "Beskuggning",
        "Shade",
        unit="%",
        note="avrundade klasser, 10 = 5-14 %",
    ),
    "vedivant": Label(
        "Död ved i vattnet",
        "Large woody debris",
        unit="antal",
        note="minst 10 cm diameter och 50 cm längd",
    ),
    "vedivpar": Label(
        "Död ved per 100 m²", "Large woody debris", unit="antal/100 m²"
    ),
    "vandhind": Label(
        "Vandringshinder",
        "Migration barrier",
        note="Inga, Upp, Ned eller Både",
    ),
    "typavpop": Label(
        "Populationstyp",
        "Population type",
        note="Ström = strömlevande, Vandr = vandrande",
    ),
    "lokalvar": Label(
        "Lokalens biotopvärde för laxfiskungar",
        "Habitat value for salmonid juveniles",
        note="0+ till 2+",
    ),
    "kalkpave": Label(
        "Kalkning uppströms", "Liming upstream", note="Ja eller Nej"
    ),
    "kalkdatu": Label(
        "Senaste kalkningsdatum",
        "Last liming date",
        note="YYYYMMDD, YYYYMM00 eller YYYY0000",
    ),
    "kalkntyp": Label(
        "Kalkningstyp",
        "Liming type",
        note="Sjö, Våt, Dos, Bäc, Bru, Mar eller Bla",
    ),
    "paverkt1": Label("Påverkan 1", "Impact 1"),
    "paverkt2": Label("Påverkan 2", "Impact 2"),
    "paverkt3": Label("Påverkan 3", "Impact 3"),
    "pastyrk1": Label(
        "Påverkansstyrka 1", "Impact strength 1", note="0 = ingen, 3 = stark"
    ),
    "pastyrk2": Label("Påverkansstyrka 2", "Impact strength 2"),
    "pastyrk3": Label("Påverkansstyrka 3", "Impact strength 3"),
    "elfiske_anmarkni": Label("Anmärkning", "Sampling remark"),
    "xkoorlok": Label("Lokalens x-koordinat (RT90)", "Site x (RT90)"),
    "ykoorlok": Label("Lokalens y-koordinat (RT90)", "Site y (RT90)"),
    "wgS84_Dec_N": Label(
        "Nordkoordinat (WGS84)", "Latitude (WGS84)", unit="grader"
    ),
    "wgS84_Dec_E": Label(
        "Ostkoordinat (WGS84)", "Longitude (WGS84)", unit="grader"
    ),
    "provplatsID": Label(
        "Provplats-ID",
        "Sampling site ID",
        note="nationella stationsregistret; NULL för vissa rader",
    ),
    "stationsID": Label("Stations-ID", "Monitoring station ID"),
    "eU_CD": Label("EU_CD (SVAR)", "EU water body ID"),
    "mS_CD": Label("MS_CD (SVAR)", "MS water body ID"),
    "svaR_Ver": Label("SVAR-version", "SVAR version"),
    "kommunnr": Label("Kommunkod", "Municipality code"),
    "kommun": Label("Kommun", "Municipality"),
    "år": Label("Fiskeår", "Sampling year"),
    "månad": Label("Fiskemånad", "Sampling month"),
    "vtyP_ED": Label(
        "Öringens populationstyp",
        "Trout population type",
        note="Hav, Insjö eller Ström",
    ),
    "vtyp_123": Label(
        "Öringens populationstyp, kod",
        "Trout population type code",
        note="1 = strömlevande, 2 = sjövandrande, 3 = havsvandrande",
    ),
    "hoh": Label("Höjd över havet", "Elevation", unit="m"),
    "avriomrk": Label(
        "Avrinningsområdets storlek",
        "Catchment size",
        note="klass: <10, <100, <1000 eller >1000 km²",
    ),
    "andsjopr": Label(
        "Andel sjö i avrinningsområdet",
        "Lake share of catchment",
        note="klass: <1, <5, <10 eller >10 %",
    ),
    "avstupp": Label(
        "Avstånd till uppströms sjö",
        "Distance to upstream lake",
        unit="km",
        note="10 = 10 km eller mer",
    ),
    "avstner": Label(
        "Avstånd till nedströms sjö",
        "Distance to downstream lake",
        unit="km",
        note="10 = 10 km eller mer",
    ),
    "mindistsj": Label(
        "Minsta avstånd till närmaste sjö",
        "Nearest lake distance",
        unit="km",
        note="10 = 10 km eller mer",
    ),
    "lutninG_PROM": Label("Lutning", "Slope", unit="‰"),
    "medtempar": Label(
        "Medeltemperatur helår",
        "Mean annual air temperature",
        unit="°C",
        note="SMHI 1961-1990",
    ),
    "medT_JULI": Label(
        "Medeltemperatur juli",
        "Mean July air temperature",
        unit="°C",
        note="SMHI 1961-1990",
    ),
    "nsp": Label("Antal inhemska arter", "Number of native species", unit="arter"),
    "nölax": Label(
        "Täthet av öring och lax",
        "Trout and salmon density",
        unit=DENSITY,
        note="sammanlagd täthet",
    ),
    "pred_nölax": Label(
        "Förväntad täthet av öring och lax",
        "Predicted trout and salmon density",
        unit=DENSITY,
        note="tillbakatransformerat regressionsvärde",
    ),
    "p_VIX_nölax": Label(
        "p-värde för nölax", "nölax VIX indicator", unit="0-1"
    ),
    "nandtol": Label(
        "Andel toleranta individer",
        "Share of tolerant individuals",
        unit="kvot 0-1",
    ),
    "pred_nandtol": Label(
        "Förväntad andel toleranta individer",
        "Predicted share of tolerant individuals",
        unit="kvot 0-1",
    ),
    "p_VIX_nandtol": Label(
        "p-värde för nandtol", "nandtol VIX indicator", unit="0-1"
    ),
    "nandlith": Label(
        "Andel lithofila individer",
        "Share of lithophilic individuals",
        unit="kvot 0-1",
    ),
    "pred_nandlith": Label(
        "Förväntad andel lithofila individer",
        "Predicted share of lithophilic individuals",
        unit="kvot 0-1",
    ),
    "p_VIX_nandlith": Label(
        "p-värde för nandlith", "nandlith VIX indicator", unit="0-1"
    ),
    "spproptol": Label(
        "Andel toleranta arter", "Share of tolerant species", unit="kvot 0-1"
    ),
    "pred_spproptol": Label(
        "Förväntad andel toleranta arter",
        "Predicted share of tolerant species",
        unit="kvot 0-1",
    ),
    "p_VIX_spproptol": Label(
        "p-värde för spproptol", "spproptol VIX indicator", unit="0-1"
    ),
    "sppropint": Label(
        "Andel intoleranta arter",
        "Share of intolerant species",
        unit="kvot 0-1",
    ),
    "pred_sppropintol": Label(
        "Förväntad andel intoleranta arter",
        "Predicted share of intolerant species",
        unit="kvot 0-1",
    ),
    "p_VIX_sppropintol": Label(
        "p-värde för sppropint", "sppropint VIX indicator", unit="0-1"
    ),
    "kvot": Label(
        "Andel laxfiskarter med reproduktion",
        "Share of reproductive salmonid species",
        unit="kvot 0-1",
    ),
    "pred_kvot": Label(
        "Förväntad andel laxfiskarter med reproduktion",
        "Predicted share of reproductive salmonids",
        unit="kvot 0-1",
    ),
    "p_VIX_kvot": Label("p-värde för kvot", "kvot VIX indicator", unit="0-1"),
    "simpson": Label(
        "Simpsons index",
        "Simpson index",
        unit="0-1",
        note="används endast i sidoindex VIXh",
    ),
    "pred_simpson": Label(
        "Förväntat Simpsons index", "Predicted Simpson index", unit="0-1"
    ),
    "p_VIXh_simpson": Label(
        "p-värde för Simpson", "Simpson VIXh indicator", unit="0-1"
    ),
    "viXsm": Label(
        "Sidoindex VIXsm",
        "VIXsm sub-index",
        note="försurning och morfologisk påverkan",
    ),
    "viXh": Label(
        "Sidoindex VIXh",
        "VIXh sub-index",
        note="hydrologisk påverkan",
    ),
    "vix": Label(
        "VIX",
        "VIX index",
        note="medelvärde av sex indikatorer",
    ),
    "viX_klass": Label(
        "VIX-klass",
        "VIX class",
        note="1 = hög, 2 = god, 3 = måttlig, 4 = otillräcklig, 5 = dålig",
    ),
    "fisktom": Label(
        "Fisktomt",
        "No fish caught",
        note="1 = ingen fisk registrerades",
    ),
    "viX_anmärkni": Label("VIX-anmärkning", "VIX remark"),
    "viX_anmärkni2": Label(
        "VIX-anmärkning 2",
        "VIX remark 2",
        note="omgivningsvariabel saknades",
    ),
    "pre_sd_VIX_c": Label(
        "Förväntad standardavvikelse",
        "Expected standard deviation",
        note="naturlig variation enligt regressionsmodell",
    ),
    "p_1": Label(
        "Kumulativ sannolikhet för klass 1",
        "Cumulative probability, class 1 (high)",
        unit="0-1",
    ),
    "p_2": Label(
        "Kumulativ sannolikhet för klass 2",
        "Cumulative probability, class 2 (good)",
        unit="0-1",
    ),
    "p_3": Label(
        "Kumulativ sannolikhet för klass 3",
        "Cumulative probability, class 3 (moderate)",
        unit="0-1",
    ),
    "p_4": Label(
        "Kumulativ sannolikhet för klass 4",
        "Cumulative probability, class 4 (poor)",
        unit="0-1",
    ),
    "p_5": Label(
        "Kumulativ sannolikhet för klass 5",
        "Cumulative probability, class 5 (bad)",
        unit="0-1",
    ),
    "p23_diff": Label(
        "Differens mellan p_2 och p_3", "p_2 minus p_3", unit="0-1"
    ),
    "viX23_gränsfall": Label(
        "Gränsfall mellan klass 2 och 3",
        "Class 2/3 borderline",
        note="1 = gränsfall, p23_diff <= 0,1",
    ),
    "gränsfall_string": Label("Gränsfallstext", "Borderline note"),
    "viXmorf": Label(
        "VIXmorf",
        "VIXmorf index",
        note="under 0,35 indikerar morfologisk påverkan",
    ),
    "påverkat_VIXmorf": Label(
        "Morfologisk påverkan",
        "Morphological impact",
        note="0 = ingen, 1 = påverkan",
    ),
    "komm_VIXmorf": Label(
        "Kommentar till VIXmorf", "VIXmorf comment"
    ),
}

#: Hybrids and the few species columns whose suffix is irregular.
EXTRA_SPECIES: dict[str, Label] = {
    "bäcröxö0": Label(
        "Hybrid bäckröding/öring 0+", "Brook trout x trout hybrid, age 0",
        DENSITY,
    ),
    "bäcröxör": Label(
        "Hybrid bäckröding/öring >0+",
        "Brook trout x trout hybrid, older than age 0",
        DENSITY,
    ),
    "bäcröxöt": Label(
        "Hybrid bäckröding/öring, totalt",
        "Brook trout x trout hybrid, total",
        DENSITY,
    ),
    "bäCXömax": Label(
        "Hybrid bäckröding/öring, längsta",
        "Brook trout x trout hybrid, longest",
        "mm",
    ),
    "bäCXömin": Label(
        "Hybrid bäckröding/öring, kortaste",
        "Brook trout x trout hybrid, shortest",
        "mm",
    ),
    "bäCXömx0": Label(
        "Hybrid bäckröding/öring 0+, längsta",
        "Brook trout x trout hybrid, age 0, longest",
        "mm",
    ),
    "laxörTOT": Label(
        "Laxöring (hybrid), totalt", "Salmon x trout hybrid, total", DENSITY
    ),
    "laxfixto": Label(
        "Laxfisk (obestämd), totalt", "Salmonid (unidentified), total", DENSITY
    ),
    "laxfimax": Label(
        "Laxfisk (obestämd), längsta",
        "Salmonid (unidentified), longest",
        "mm",
    ),
    "laxfimin": Label(
        "Laxfisk (obestämd), kortaste",
        "Salmonid (unidentified), shortest",
        "mm",
    ),
    "laxfmax0": Label(
        "Laxfisk (obestämd) 0+, längsta",
        "Salmonid (unidentified), age 0, longest",
        "mm",
    ),
    "lax0ber": Label(
        "Beräkningsmetod, lax 0+",
        "Calculation method, salmon age 0",
        note="-9 = saknas, 1 = estimerat, 2 = totalfångst/area, 3 = Zippin",
    ),
    "laxber": Label(
        "Beräkningsmetod, lax >0+",
        "Calculation method, salmon older than age 0",
        note="-9 = saknas, 1 = estimerat, 2 = totalfångst/area, 3 = Zippin",
    ),
    "lax0pval": Label(
        "Fångstsannolikhet, lax 0+",
        "Capture probability, salmon age 0",
        unit="0-1",
        note="slut-p från utfiskena",
    ),
    "laxpval": Label(
        "Fångstsannolikhet, lax >0+",
        "Capture probability, salmon older than age 0",
        unit="0-1",
        note="slut-p från utfiskena",
    ),
    "öri0pval": Label(
        "Fångstsannolikhet, öring 0+",
        "Capture probability, trout age 0",
        unit="0-1",
        note="slut-p från utfiskena",
    ),
    "örinpval": Label(
        "Fångstsannolikhet, öring >0+",
        "Capture probability, trout older than age 0",
        unit="0-1",
        note="slut-p från utfiskena",
    ),
    "örin0ber": Label(
        "Beräkningsmetod, öring 0+",
        "Calculation method, trout age 0",
        note="-9 = saknas, 1 = estimerat, 2 = totalfångst/area, 3 = Zippin",
    ),
    "öringber": Label(
        "Beräkningsmetod, öring >0+",
        "Calculation method, trout older than age 0",
        note="-9 = saknas, 1 = estimerat, 2 = totalfångst/area, 3 = Zippin",
    ),
    "örinmax0": Label("Öring 0+, längsta", "Trout age 0, longest", "mm"),
    "bäCRmax0": Label(
        "Bäckröding 0+, längsta", "Brook trout age 0, longest", "mm"
    ),
    "regnmax0": Label(
        "Regnbåge 0+, längsta", "Rainbow trout age 0, longest", "mm"
    ),
    "rödimax0": Label(
        "Röding 0+, längsta", "Arctic char age 0, longest", "mm"
    ),
}


def _species_labels() -> dict[str, Label]:
    """Build the density and length columns for every species in the spec."""
    labels: dict[str, Label] = {}
    suffixes = (
        ("", ">0+", "older than age 0", DENSITY),
        ("0", "0+ (årsyngel)", "age 0", DENSITY),
        ("tot", ", totalt", ", total", DENSITY),
        ("max", ", längsta", ", longest", "mm"),
        ("min", ", kortaste", ", shortest", "mm"),
        ("max0", " 0+, längsta (bedömd)", " age 0, longest (estimated)", "mm"),
    )
    for code, (sv, en) in SPECIES.items():
        for suffix, sv_tail, en_tail, unit in suffixes:
            name = code + suffix
            if name in VIX_TYPES:
                labels[name] = Label(sv + sv_tail, en + en_tail, unit)
    return labels


#: Every labelled field. Fields absent here still exist in the database.
FIELD_LABELS: dict[str, Label] = {
    **_species_labels(),
    **EXTRA_SPECIES,
    **EXPLICIT,
}

#: Fields the API has and this module has no label for.
MISSING: tuple[str, ...] = tuple(
    sorted(name for name in VIX_NAMES if name not in FIELD_LABELS)
)


def field_label(name: str) -> Label:
    """Label for a field, falling back to the raw name."""
    label = FIELD_LABELS.get(name)
    if label is not None:
        return label
    return Label(name, name)
