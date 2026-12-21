"""Tags fuer die Swipe-Karte: vergleichbare Merkmale ueber alle Portale.

Drei Quellen, ausgewertet beim Anzeigen (keine DB-Spalte noetig, Regeln wirken sofort auf alle Daten):
1. Strukturierte Angaben der Portale: Ausstattung (amenities), Holidu-Merkmale (portal_tags), Eckdaten.
2. Stichworte in der Beschreibung (Deutsch, Englisch, Schwedisch) – vor allem fuer Warnungen.
3. Berechnet: Preis im Vergleich zur Etappe, Betten vs. Personen, Bewertung, Stornierung.

Jeder Tag ist (Text, Art) mit Art "good" (gruen), "warn" (orange) oder "info" (grau)."""
import re

def _rx(*words):
    return re.compile("|".join(words), re.I)

# Merkmal: (Text, Art, Muster fuer strukturierte Angaben, Muster fuer die Beschreibung oder None)
FEATURES = [
    ("Am Wasser", "good",
     _rx(r"\bam see\b", r"direkt am wasser", r"seezugang", r"am wasser", r"seeblick", r"strandzugang",
         r"\blake\b", r"\bsee \(", r"wassernähe", r"waterfront", r"strand in der nähe", r"see in der nähe"),
     _rx(r"direkt am see", r"am seeufer", r"seegrundstück", r"eigener strand", r"eigenem strand",
         r"lake ?view", r"lakeside", r"by the lake", r"on the lake", r"lake ?front", r"private beach",
         r"own beach", r"sjötomt", r"egen strand", r"sjöutsikt", r"vid sjön", r"precis vid sjön")),
    ("Steg", "good", _rx(r"\bsteg\b", r"\bbrygga\b", r"\bjetty\b", r"\bdock\b"),
     _rx(r"\b(boots|bade)?steg\b", r"\bbrygga\b", r"\bjetty\b", r"\bdock\b", r"\bpier\b")),
    ("Sauna", "good", _rx(r"sauna", r"bastu"), _rx(r"\bsauna", r"\bbastu")),
    ("Kamin", "good", _rx(r"kamin", r"fireplace", r"holzofen", r"wood ?stove", r"öppen spis"),
     _rx(r"\bkamin", r"fireplace", r"öppen spis", r"braskamin", r"kakelugn", r"vedspis", r"wood ?stove")),
    ("Whirlpool", "good", _rx(r"whirlpool", r"jacuzzi", r"hot ?tub"), None),
    ("WLAN", "info", _rx(r"wlan", r"wi-?fi", r"internet", r"broadband"), None),
    ("Auto nötig", "info", _rx(r"auto empfohlen"), None),
    ("Skilift nah", "info", _rx(r"skilift", r"ski-in", r"ski in", r"piste"), None),
]

# Boot: beim Haus (inklusive) oder nur Verleih in der Gegend – beides kommt oft vor
BOAT = _rx(r"ruderboot", r"\bboot\b", r"\bkanu\b", r"\bkajak", r"row(ing)? ?boat", r"\bboat\b", r"\bcanoe\b",
           r"\bkayak", r"roddbåt", r"\bbåt\b", r"\bkanot\b")
BOAT_AT_HOUSE = _rx(r"inbegriffen", r"inklusive", r"zur verfügung", r"vorhanden", r"gehört", r"zum haus", r"included",
                    r"available for (our )?guests", r"free (use|of charge)", r"kostenlos", r"ingår", r"finns att låna",
                    r"\bfrei\b", r"zur freien")
BOAT_RENTAL = _rx(r"miet", r"leih", r"lieh", r"verleih", r"rental", r"\brent", r"\bhyr", r"gegen (gebühr|aufpreis)", r"bootsfahrt",
                  r"kanufahr", r"canoeing", r"kanutour", r"paddeltour")
BOAT_STRUCT_HOUSE = _rx(r"boot vorhanden", r"^boot$", r"ruderboot", r"\| boot \|", r"boat included")
BOAT_STRUCT_RENTAL = _rx(r"boat rental", r"canoe rental", r"bootsfahrten", r"kanufahren", r"bootsverleih", r"kanuverleih")

# Waschmaschine: fuer uns immer wichtig → gruenes Highlight, sonst Hinweis. Trockner allein zaehlt nicht.
WASHER = _rx(r"waschmaschine", r"waschtrockner", r"washing ?machine", r"\bwasher\b", r"washer[- ]dryer",
             r"tvättmaskin", r"tvättstuga", r"laundry ?(room|facilities)", r"\blaundry\b")
NO_WASHER = _rx(r"keine waschmaschine", r"ohne waschmaschine", r"no washing ?machine", r"no washer",
                r"ingen tvättmaskin", r"tvättmaskin saknas")

OUTHOUSE = _rx(r"plumpsklo", r"utedass", r"torrdass", r"outhouse", r"trockentoilette", r"komposttoilette",
               r"dry toilet", r"compost(ing)? toilet", r"outdoor toilet", r"außentoilette")
NO_WATER = _rx(r"kein fließendes wasser", r"no running water", r"inget rinnande vatten", r"ej rinnande vatten",
               r"utan rinnande vatten", r"without running water", r"wasser (muss|aus dem) brunnen")
CLEANING = _rx(r"endreinigung", r"slutstäd", r"final cleaning", r"departure cleaning", r"cleaning fee",
               r"clean before (their |your )?departure", r"guests clean", r"städa själv", r"selbst reinigen",
               r"reinigung (ist )?nicht inklusive")
LINEN = _rx(r"bettwäsche", r"sänglinne", r"sängkläder", r"bed ?linen", r"\blinen\b", r"bed ?sheets")
INCLUDED = _rx(r"inklusive", r"inkl\.", r"inbegriffen", r"included", r"includes", r"ingår", r"ist im preis",
               r"is provided", r"werden gestellt", r"bereitgestellt")
NOT_INCLUDED = _rx(r"nicht inklusive", r"nicht inbegriffen", r"nicht im preis", r"mitbringen", r"mitzubringen",
                   r"bring (your )?own", r"not included", r"ingår (ej|inte)", r"tas med", r"ta med",
                   r"selbst mit", r"exklusive")
EXTRA_COST = _rx(r"\bextra\b", r"gegen gebühr", r"zusätzlich", r"aufpreis", r"can be rented", r"kann gemietet",
                 r"for a fee", r"\bhyras\b", r"\bsek\b", r"\bkr\b", r"€", r"\beur\b", r"tillägg")

def _verdict(text, subj):
    """'no' = ausdruecklich nicht inklusive, 'yes' = inklusive, 'extra' = Kosten erwaehnt, None = unklar."""
    if _near(text, subj, NOT_INCLUDED, 60):
        return "no"
    if _near(text, subj, INCLUDED, 60):
        return "yes"
    if _near(text, subj, EXTRA_COST, 60):
        return "extra"
    return None

def _near(text, subj, word_rx, window=90):
    """Steht eines der Woerter im selben Satz wie das Subjekt (hoechstens window Zeichen entfernt)?"""
    for sentence in re.split(r"(?<=[.!?])\s+|\n+|\s\|\s", text):
        for m in subj.finditer(sentence):
            if word_rx.search(sentence[max(0, m.start() - window): m.end() + window]):
                return True
    return False

def _beds_capacity(sleeping):
    """Schlafplaetze ohne Schlafsofa aus der Schlafaufteilung schaetzen.
    Liefert (Plaetze, hat_Sofa) oder (None, False), wenn nichts bekannt ist."""
    if not sleeping:
        return None, False
    cap, sofa = 0, False
    for line in sleeping:
        beds = line.split(":", 1)[-1]
        for part in beds.split(","):
            part = part.strip().lower()
            m = re.match(r"(\d+)\s*×?\s*(.*)", part)
            n, kind = (int(m.group(1)), m.group(2)) if m else (1, part)
            if re.search(r"sofa|couch|matratze|mattress|luftmatratze", kind):
                sofa = True
            elif re.search(r"doppel|queen|king|double|etagen|bunk|hochbett", kind):
                cap += 2 * n
            elif kind:
                cap += n
    return cap, sofa

def per_night(item, nights):
    """Preis pro Nacht in EUR (Stugknuten: Mindestpreis pro Woche in SEK, grob umgerechnet)."""
    p = item.get("price_total")
    if not p:
        return None
    if item.get("currency") == "SEK":
        from .scrapers.stugknuten import StugknutenScraper
        return p / StugknutenScraper.SEK_PER_EUR / 7
    return p / max(nights, 1)

def compute(item, leg=None, price_cut=None):
    """Tags fuer ein (mit main.enrich aufbereitetes) Listing. price_cut = (unteres, oberes Drittel)
    der Preise pro Nacht in der Etappe."""
    structured = " | ".join([*item.get("amenities", []), *item.get("portal_tags", []), *item.get("facts", [])])
    desc = " ".join([item.get("title") or "", item.get("long_description") or ""])
    tags, seen = [], set()

    def add(text, kind):
        if text not in seen:
            seen.add(text)
            tags.append((text, kind))

    # Warnungen zuerst, sie sind fuer die Entscheidung am wichtigsten
    if OUTHOUSE.search(structured) or OUTHOUSE.search(desc):
        add("Plumpsklo", "warn")
    if NO_WATER.search(desc):
        add("Kein fließendes Wasser", "warn")
    if CLEANING.search(desc):
        # Wird die Endreinigung erwaehnt, ist sie meist Sache der Gaeste oder kostet extra
        if _verdict(desc, CLEANING) == "yes":
            add("Endreinigung inklusive", "good")
        else:
            add("Endreinigung selbst/extra", "warn")
    elif re.search(r"endreinigung inklusive|final cleaning included", structured, re.I):
        add("Endreinigung inklusive", "good")
    if LINEN.search(desc) or LINEN.search(structured):
        v = _verdict(desc + " | " + structured, LINEN)
        if v in ("no", "extra"):
            add("Bettwäsche mitbringen/extra", "warn")
        elif v == "yes":
            add("Bettwäsche inklusive", "good")
    if any("nicht verfügbar" in f for f in item.get("facts", [])):
        add("Nicht verfügbar", "warn")

    # Waschmaschine gleich nach den Warnungen, damit sie unter den gruenen Tags vorne steht
    if NO_WASHER.search(desc):
        add("Keine Waschmaschine", "warn")
    elif WASHER.search(structured) or WASHER.search(desc):
        add("Waschmaschine", "good")
    elif item.get("has_details"):
        add("Waschmaschine nicht erwähnt", "info")

    guests = (leg or {}).get("guests")
    cap, sofa = _beds_capacity(item.get("sleeping"))
    if guests and cap is not None and cap:
        if cap >= guests:
            add(f"Betten für {guests}", "good")
        elif sofa:
            add("Teils Schlafsofa", "warn")
        else:
            add(f"Nur {cap} Schlafplätze", "warn")

    s_pad = f"| {structured} |"
    if BOAT_STRUCT_HOUSE.search(s_pad) or _near(desc, BOAT, BOAT_AT_HOUSE, 60):
        add("Boot inklusive", "good")
    elif BOAT_STRUCT_RENTAL.search(structured) or _near(desc, BOAT, BOAT_RENTAL, 60):
        add("Bootsverleih in der Nähe", "info")

    for text, kind, srx, drx in FEATURES:
        if srx.search(structured) or (drx is not None and drx.search(desc)):
            add(text, kind)

    if price_cut and item.get("_per_night"):
        lo, hi = price_cut
        if item["_per_night"] <= lo:
            add("Günstig", "good")
        elif item["_per_night"] >= hi:
            add("Teurer", "info")
    _geo_tags(item, add)
    _ai_tags(item, tags, add)

    if item.get("rating") and item["rating"] >= 4.8:
        add("Top bewertet", "good")
    if any(f.startswith("Kostenlos stornierbar") for f in item.get("facts", [])):
        add("Kostenlos stornierbar", "good")

    order = {"warn": 0, "good": 1, "info": 2}
    return sorted(tags, key=lambda t: order[t[1]])

def dist_text(m):
    """Entfernung lesbar: unter 100 m zusammengefasst, bis 1 km auf 50 m, darueber auf 0,1 km."""
    if m < 100:
        return "< 100 m"
    if m < 1000:
        return f"{int(round(m / 50) * 50)} m"
    return f"{m / 1000:.1f} km".replace(".", ",") if m < 10000 else f"{round(m / 1000)} km"

def _ai_tags(item, tags, add):
    """Fakten der optionalen KI-Auswertung (ai.py). Sie ergaenzen die Stichwort-Regeln nur dort, wo diese
    nichts Eindeutiges gefunden haben – ein Treffer der Regeln (mit Fundstelle) hat Vorrang."""
    f = (item.get("ai") or {}).get("fakten") or {}
    if not f:
        return
    have = {t for t, _ in tags}
    def has(*prefixes):
        return any(t.startswith(p) for t in have for p in prefixes)
    if "waschmaschine" in f and "Waschmaschine nicht erwähnt" in have:
        tags.remove(("Waschmaschine nicht erwähnt", "info"))
        add("Waschmaschine", "good") if f["waschmaschine"] else add("Keine Waschmaschine", "warn")
    if not has("Endreinigung"):
        if f.get("endreinigung") in ("extra", "selbst"):
            add("Endreinigung selbst/extra", "warn")
        elif f.get("endreinigung") == "inklusive":
            add("Endreinigung inklusive", "good")
    if not has("Bettwäsche"):
        if f.get("bettwaesche") in ("extra", "mitbringen"):
            add("Bettwäsche mitbringen/extra", "warn")
        elif f.get("bettwaesche") == "inklusive":
            add("Bettwäsche inklusive", "good")
    if f.get("plumpsklo") is True:
        add("Plumpsklo", "warn")
    if f.get("fliessend_wasser") is False:
        add("Kein fließendes Wasser", "warn")
    if not has("Boot"):
        if f.get("boot") == "inklusive":
            add("Boot inklusive", "good")
        elif f.get("boot") == "verleih":
            add("Bootsverleih in der Nähe", "info")
    for key, text in (("sauna", "Sauna"), ("steg", "Steg"), ("am_wasser", "Am Wasser")):
        if f.get(key) is True:
            add(text, "good")

def _geo_tags(item, add):
    """Tags aus OpenStreetMap (geo.py). Airbnb verschiebt den Standort um einige hundert Meter
    → dann "ca." davor."""
    g = item.get("geo")
    if not g:
        return
    ca = "" if item.get("exact_location") else "ca. "
    w = g.get("water_m")
    if w is not None:
        kind = g.get("water_kind") or "See"
        text = f"{kind} {ca}{dist_text(w)}"
        if w <= 500:
            add(text, "good")
        elif w <= 2000:
            add(text, "info")
    elif g.get("water_radius"):
        add(f"Kein See in {g['water_radius'] // 1000} km", "info")
    sm = g.get("shop_m")
    if sm is not None:
        add(f"Laden {ca}{dist_text(sm)}", "warn" if sm > 15000 else "info")
    elif g.get("shop_radius"):
        add(f"Kein Laden in {g['shop_radius'] // 1000} km", "warn")

def price_thirds(values):
    """Grenzen des guenstigsten und teuersten Drittels; None bei zu wenig Daten."""
    v = sorted(x for x in values if x)
    if len(v) < 6:
        return None
    return v[len(v) // 3], v[(2 * len(v)) // 3]
