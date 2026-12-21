"""Bewertungen zusammenfassen: Durchschnitt ("4,7 von 5"), Teilnoten und was Gaeste gut und schlecht fanden.

Wie app/tags.py beim Anzeigen berechnet (keine DB-Spalte): Die Scraper legen in details["reviews"] ab:
  avg, count, categories [[Label, Note]], texts [{text, pos, neg, score, date, lang}],
  bei Airbnb ausserdem topics [{label, count, text}] (Airbnbs eigene Themen-Saetze), low_share (Anteil <= 3 Sterne).

Texte (Deutsch, Englisch, Schwedisch) werden in Saetze und Teilsaetze ("…, aber …", "…, men …") zerlegt.
Jeder Teilsatz bekommt Themen (Lage, Sauberkeit, Betten …) und eine Richtung: Kritik, wenn ein Kritikwort
vorkommt ("leider", "dirty", "tyvärr", "saknades" …), sonst Lob, wenn ein Lobwort vorkommt. Gezaehlt wird
je Bewertung und Thema hoechstens einmal. Ohne KI, deshalb bewusst einfache Regeln; Zitate bleiben im Original."""
import re
from urllib.parse import quote

def _rx(*words):
    return re.compile("|".join(words), re.I)

# Thema: (Anzeige, {Sprache: Muster}). "*" gilt fuer alle Sprachen.
TOPICS = [
    ("Lage", {"de": _rx(r"\blage\b", r"gelegen", r"zentral", r"\bnähe\b"),
              "en": _rx(r"\blocation", r"located", r"situated", r"\bcentral"),
              "sv": _rx(r"\bläge", r"belägen", r"beläget", r"centralt", r"närhet", r"\bnära\b")}),
    ("See & Natur", {"de": _rx(r"\bsees?\b", r"\bseen\b", r"\bwasser\b", r"\bnatur", r"\bbaden", r"badestelle", r"\bstrand",
                               r"\bwald", r"\bufer", r"aussicht", r"\bblick\b"),
                     "en": _rx(r"\blakes?\b", r"\bwater\b", r"\bnature", r"\bswim", r"\bbeach", r"\bforest", r"\bview"),
                     "sv": _rx(r"\bsjö", r"\bvatten\b", r"\bnatur", r"\bbada", r"badplats", r"\bstrand", r"\bskog", r"utsikt")}),
    ("Sauberkeit", {"de": _rx(r"sauber", r"schmutz", r"dreck", r"staub", r"reinlich", r"verschmutz"),
                    "en": _rx(r"\bclean", r"\bdirt", r"\bdust", r"\btidy", r"\bfilth"),
                    "sv": _rx(r"\bren\b", r"\brent\b", r"\bstäd", r"smuts", r"\bdamm", r"\bskitig")}),
    ("Ausstattung", {"de": _rx(r"ausgestattet", r"ausstattung", r"eingerichtet", r"einrichtung", r"an nichts gefehlt",
                               r"alles da\b", r"alles vorhanden"),
                     "en": _rx(r"equipped", r"amenities", r"furnish", r"everything (you|we|one) (could )?need"),
                     "sv": _rx(r"utrustad", r"utrustat", r"utrustning", r"inredning", r"inredd", r"inrett",
                               r"allt (man|vi) behöv")}),
    ("Küche & Geschirr", {"de": _rx(r"küche", r"geschirr", r"gläser", r"\bglas\b", r"\bkochen", r"\bherd", r"kaffeemaschine",
                                    r"töpfe", r"messer"),
                          "en": _rx(r"kitchen", r"\bdishes", r"glasses", r"cookware", r"\bcooking", r"\bstove", r"\bpots\b",
                                    r"knives"),
                          "sv": _rx(r"\bkök", r"porslin", r"\bglas", r"vinglas", r"husgeråd", r"matlagning", r"\bspis",
                                    r"kastrull", r"knivar")}),
    ("Betten & Schlafen", {"de": _rx(r"\bbett", r"matratze", r"\bschlaf", r"kissen", r"decken"),
                           "en": _rx(r"\bbeds?\b", r"mattress", r"\bsleep", r"pillow", r"bedding"),
                           "sv": _rx(r"\bsäng", r"madrass", r"\bsova\b", r"\bsömn", r"sovplats", r"sovrum", r"kudde")}),
    ("Platz", {"de": _rx(r"geräumig", r"\bplatz\b", r"\beng\b", r"zu klein", r"sehr klein"),
               "en": _rx(r"spacious", r"\bspace\b", r"\broomy", r"cramped", r"too small"),
               "sv": _rx(r"rymlig", r"\bplats\b", r"utrymme", r"\btrång", r"för liten", r"för litet")}),
    ("Gemütlichkeit", {"de": _rx(r"gemütlich", r"charm", r"liebevoll", r"\burig", r"atmosphäre", r"flair", r"idyll"),
                       "en": _rx(r"\bcozy", r"\bcosy", r"charm", r"atmosphere", r"homely", r"idyllic"),
                       "sv": _rx(r"\bmysig", r"\bmysigt", r"charm", r"atmosfär", r"hemtrevlig", r"ombonad", r"idyll")}),
    ("Gastgeber", {"de": _rx(r"gastgeber", r"vermieter", r"besitzer", r"eigentümer", r"kommunikation", r"\bhost"),
                   "en": _rx(r"\bhosts?\b", r"\bowners?\b", r"landlord", r"communicat"),
                   "sv": _rx(r"\bvärd", r"\bägare", r"uthyrare", r"hyresvärd", r"kommunikation", r"bemötande")}),
    ("Waschmaschine", {"*": _rx(r"waschmaschine", r"washing ?machine", r"\bwasher\b", r"\blaundry", r"tvättmaskin",
                                r"tvättstuga", r"\btorktumlare", r"trockner")}),
    ("Sauna", {"*": _rx(r"sauna", r"\bbastu")}),
    ("Heizung & Kamin", {"de": _rx(r"\bkamin", r"heizung", r"\bofen", r"\bwarm\b", r"\bkalt\b", r"wärme", r"heizen"),
                         "en": _rx(r"fireplace", r"heating", r"heater", r"\bwood ?stove", r"\bwarm\b", r"\bcold\b"),
                         "sv": _rx(r"\bkamin", r"braskamin", r"\bvärme", r"eldstad", r"\bkallt\b", r"\bvarmt\b",
                                   r"\belement", r"vedspis", r"\belda")}),
    ("Ruhe", {"de": _rx(r"\bruhig", r"\bruhe\b", r"\bstill\b", r"\blaut\b", r"hellhörig", r"lärm"),
              "en": _rx(r"\bquiet", r"peaceful", r"\bcalm\b", r"\bnois", r"\bloud\b"),
              "sv": _rx(r"\blugn", r"\btyst", r"\bstilla\b", r"lyhört", r"\bljud", r"\bstörande", r"\bbuller")}),
    ("Ausflüge & Aktivitäten", {"de": _rx(r"wander", r"\bski", r"piste", r"loipe", r"angeln", r"\bkanu", r"\bboot\b",
                                          r"fahrrad", r"ausflug"),
                                "en": _rx(r"\bhik", r"\bski", r"slope", r"fishing", r"canoe", r"\bboat", r"\bbik(e|ing)",
                                          r"\btrails?\b"),
                                "sv": _rx(r"\bvandr", r"\bskid", r"\bbacke", r"\bbackarna", r"\bpist", r"längdspår",
                                          r"\bfisk", r"\bkanot", r"\bbåt", r"\bcykel", r"\bleder")}),
    ("Anfahrt & Parken", {"de": _rx(r"anfahrt", r"zufahrt", r"\bstraße", r"anreise", r"parkplatz", r"\bparken",
                                    r"zu finden", r"erreichen", r"schotter"),
                          "en": _rx(r"\bdrive\b", r"\broad", r"\baccess\b", r"parking", r"find the", r"gravel"),
                          "sv": _rx(r"\bväg(en)?\b", r"parkering", r"\bhitta", r"grusväg", r"\bkörde", r"\bta sig")}),
    ("Bad & Dusche", {"de": _rx(r"badezimmer", r"\bbad\b", r"dusche", r"toilette", r"\bwc\b", r"warmwasser", r"warmes wasser"),
                      "en": _rx(r"bathroom", r"shower", r"toilet", r"hot water"),
                      "sv": _rx(r"badrum", r"\bdusch", r"toalett", r"\bwc\b", r"varmvatten", r"varmt vatten", r"\bdass")}),
    ("WLAN & Empfang", {"*": _rx(r"wlan", r"wi-?fi", r"internet", r"empfang", r"reception", r"\bsignal", r"täckning",
                                 r"bredband", r"mobilnät")}),
    ("Preis-Leistung", {"de": _rx(r"\bpreis", r"günstig", r"\bteuer", r"preiswert"),
                        "en": _rx(r"\bprice", r"\bvalue\b", r"expensive", r"\bcheap", r"worth"),
                        "sv": _rx(r"\bpris", r"prisvärd", r"\bdyr", r"\bbillig", r"\bvärt\b")}),
    ("Mücken & Ungeziefer", {"de": _rx(r"mücke", r"ameise", r"spinne", r"\bmaus\b", r"mäuse", r"insekt", r"fliegen\b"),
                             "en": _rx(r"mosquito", r"\bants?\b", r"spider", r"\bmice\b", r"\bmouse\b", r"\bbugs?\b",
                                       r"insect", r"\bflies\b"),
                             "sv": _rx(r"\bmygg", r"\bknott", r"\bmyr(a|or)", r"spindl", r"\bmöss", r"\bmus\b", r"insekt",
                                       r"flugor")}),
    ("Kinder & Familie", {"de": _rx(r"\bkinder", r"familie", r"spielplatz"),
                          "en": _rx(r"\bkids?\b", r"children", r"family", r"playground"),
                          "sv": _rx(r"\bbarn", r"\bfamilj", r"lekplats")}),
]

# Kritik. Bewusst konkrete Wendungen statt blossem "nicht"/"inte" ("nicht weit" ist Lob).
NEG = {
    "de": _rx(r"\bleider", r"schade", r"schmutzig", r"dreckig", r"staubig", r"verschmutzt", r"\blaut\b", r"hellhörig",
              r"\bkalt\b", r"\beng\b", r"\bhart(e|en)?\b", r"durchgelegen", r"kaputt", r"defekt", r"veraltet", r"abgenutzt",
              r"renovierungsbedürftig", r"muffig", r"schimmel", r"\broch\b", r"gestunken", r"\bteuer", r"zu klein",
              r"zu weit", r"weit weg", r"schwer zu finden", r"abenteuerlich", r"manko", r"\bminus(et)?\b(?!\s*\d)", r"verbesserungs",
              r"enttäusch", r"mangel", r"mängel", r"bemängel", r"zusätzlich (be)?zahlen", r"katastroph", r"\bfehlte",
              r"\bfehlten", r"gefehlt", r"nicht (so |ganz |besonders |sehr |wirklich )?(sauber|gut|schön|bequem|warm|"
              r"gemütlich|funktion|ausreichend|vorhanden|wie beschrieben)", r"funktionierte nicht", r"ging nicht",
              r"\bkein(e|en)? (warmes|wlan|internet|empfang|wasser|platz|handtücher|bettwäsche)", r"\bproblem",
              r"\bärger", r"unfreundlich", r"\bwenig\b", r"\bnur ein(e)? ", r"hätte(n)? (man|es) ", r"wäre schön",
              r"etwas (klein|eng|alt|dunkel|laut|kalt|teuer|weit)", r"mücken", r"\bspinnen", r"mäuse", r"ameisen"),
    "en": _rx(r"unfortunate", r"\bsadly", r"\bdirty", r"\bdusty", r"\bnoisy", r"\bloud\b", r"\bcold\b", r"cramped",
              r"uncomfortable", r"\bhard (bed|mattress)", r"\bbroken", r"(did ?n[o']t|does ?n[o']t|not) work",
              r"\bmissing", r"\black(ed|ing)?\b", r"outdated", r"\bworn\b", r"\bsmell", r"\bmusty", r"\bmou?ld",
              r"mosquito", r"\bbugs\b", r"spiders", r"\bmice\b", r"expensive", r"overpriced", r"far from",
              r"hard to find", r"difficult", r"could (be|use) ", r"would (be|have been) nice", r"disappoint",
              r"\bissues?\b", r"\bproblems?\b", r"downside", r"\bonly (one|a few)\b", r"too (small|far|cold|hot|few)",
              r"\bbad\b", r"\bpoor", r"\bnot (very |so |that |as |really )?(clean|good|comfortable|warm|cozy|nice|"
              r"as described)", r"\bwish\b", r"\bhowever\b"),
    "sv": _rx(r"\btyvärr", r"\bsynd\b", r"smutsig", r"\bdammig", r"\bskitig", r"lyhört", r"\bkall\b", r"\bkallt\b",
              r"\btrång", r"\bhård(a)?\b", r"obekväm", r"\btrasig", r"(fungerade|funkade|fungerar|funkar) inte",
              r"\bsaknade", r"\bsaknades", r"\bsaknas", r"\bsliten", r"\bslitet", r"\bslitna", r"\bunken", r"\blukt",
              r"mögel", r"\bmygg", r"\bknott", r"\bmöss\b", r"\bdyr(t|a)?\b", r"långt (ifrån|från|till)",
              r"svårt att hitta", r"kunde (ha )?(varit|vara) bättre", r"skulle behöva", r"\bbesvik", r"\bproblem",
              r"katastrof", r"\bminus(et)?\b(?!\s*\d)", r"\bdålig", r"\bdåligt", r"\bdåliga", r"\binte (så |speciellt |helt |riktigt )?"
              r"(rent|bra|skönt|varmt|mysigt|fräscht|som beskrivet)", r"\bbrist", r"\bönskvärt", r"\bnackdel",
              r"\bgnäll", r"\bklaga"),
}
# Ausdruecklich keine Kritik ("nichts auszusetzen", "inga problem")
NO_COMPLAINT = _rx(r"nichts (zu )?(auszusetzen|bemängeln|beanstanden|meckern)", r"an nichts (ge)?fehlt", r"keine wünsche",
                   r"kein(e)? (problem|mängel)", r"ohne (probleme|mängel)", r"nothing (to complain|missing|was missing)",
                   r"no (complaints|problems?|issues?)\b", r"without (any )?(problems?|issues?)", r"inget att (klaga|anmärka)",
                   r"inga (problem|klagomål)", r"utan problem", r"saknade(s)? (ingenting|inget)", r"inget saknades", r"inte (\w+ )?saknade (något|nåt|vi något)", r"fehlte (es )?(an )?nichts",
                   r"ingenting saknades", r"inget (större |stort )?problem", r"(nicht|inte|not|won'?t|never) (\w+ ){0,2}"
                   r"(enttäuscht|besvik|disappoint)",
                   r"(löste|löser|löst|hanter\w*|åtgärd\w*|solved|fixed|sorted|resolved|gelöst|behoben|kümmer\w*)"
                   r"\b.{0,30}\bproblem", r"\bproblem\w* .{0,30}(löstes|hanteras|åtgärdades|solved|fixed|gelöst|behoben)")
POS = {
    "de": _rx(r"schön", r"\btoll", r"\bsuper", r"perfekt", r"sauber", r"gemütlich", r"empfehl", r"\btraum", r"herrlich",
              r"wunderbar", r"wundervoll", r"großartig", r"hervorragend", r"\bideal", r"\bnett", r"freundlich",
              r"hilfsbereit", r"\bgut(e|en|er|es)?\b", r"\btop\b", r"genossen", r"\bbequem", r"\bruhig", r"geräumig",
              r"liebevoll", r"fantastisch", r"klasse", r"zufrieden", r"gerne wieder", r"\bjuwel", r"bestens",
              r"wohlgefühlt", r"erholsam", r"traumhaft", r"genial", r"prima"),
    "en": _rx(r"\bgreat", r"\blovely", r"beautiful", r"perfect", r"\bclean\b", r"\bcozy", r"\bcosy", r"comfortable",
              r"amazing", r"wonderful", r"excellent", r"\bnice", r"friendly", r"helpful", r"recommend", r"enjoy",
              r"\bquiet", r"peaceful", r"spacious", r"fantastic", r"\bgood\b", r"well equipped", r"\blove(d|ly)?\b",
              r"\bgem\b", r"stunning", r"relax"),
    "sv": _rx(r"\bbra\b", r"\bfin(t|a)?\b", r"\bmysig", r"\bmysigt", r"underbar", r"härlig", r"perfekt", r"\brent\b",
              r"\bren\b", r"trevlig", r"rekommendera", r"toppen", r"fantastisk", r"\blugn", r"rymlig", r"prisvärd",
              r"utmärkt", r"vacker", r"vackert", r"bekväm", r"hjälpsam", r"välutrustad", r"\bnöjd", r"gärna igen",
              r"\bsuperb", r"\bskön", r"\bgod\b", r"\bgott\b", r"\bstrålande", r"\bkanon", r"\bbäst", r"\btrivdes",
              r"\bälskade", r"\bfräsch"),
}
# Sprache raten, wenn das Portal keine angibt (Stugknuten, Airbnb): haeufige Woerter zaehlen
STOP = {"de": _rx(r"\b(und|der|die|das|wir|sehr|ist|war|nicht|mit|ein|eine|haben)\b"),
        "en": _rx(r"\b(the|and|was|we|very|is|with|it|of|to|great|had)\b"),
        "sv": _rx(r"\b(och|det|var|är|vi|mycket|med|att|som|på|för|en|ett|bra)\b")}
# Zerlegen: Saetze, dann Teilsaetze vor Gegensatz-Woertern (das Wort bleibt beim zweiten Teil)
SENT = re.compile(r"(?<=[.!?…])\s+|\n+|(?<=[.!?])(?=[A-ZÄÖÜÅ])|\s+[-–]\s+|;")
CLAUSE = re.compile(r",?\s+(?=(?:aber|jedoch|allerdings|leider|nur|but|however|although|though|unfortunately|except|"
                    r"apart from|men|dock|tyvärr|förutom|annars|ansonsten|sonst|otherwise)\b)", re.I)

def num_text(x, digits=None):
    """4.98 → "4,98", 5 → "5,0", 4.5 → "4,5" (deutsches Komma, mind. eine Nachkommastelle)."""
    if x is None:
        return "–"
    if digits is None:
        digits = 1 if round(x, 1) == round(x, 2) else 2
    return f"{x:.{digits}f}".replace(".", ",")

def lang_of(text, hint=""):
    hint = (hint or "").lower()
    if hint in ("de", "en", "sv"):
        return hint
    if hint in ("da", "no", "nb", "nn"):
        return "sv"   # Daenisch/Norwegisch: schwedische Muster passen am ehesten
    hits = {k: len(rx.findall(text)) for k, rx in STOP.items()}
    best = max(hits, key=hits.get)
    return best if hits[best] else "sv"

def _clauses(text):
    for s in SENT.split(text or ""):
        s = (s or "").strip(" ,.-–\t")
        if not s:
            continue
        for part in CLAUSE.split(s):
            part = part.strip(" ,.")
            if len(part) > 2:
                yield part

def _topics(clause, lang):
    out = []
    for label, pats in TOPICS:
        rx = pats.get(lang) or pats.get("*")
        if rx and rx.search(clause):
            out.append(label)
    return out

def classify(clause, lang, score=None):
    """'neg', 'pos' oder None fuer einen Teilsatz."""
    if NO_COMPLAINT.search(clause):
        return "pos"
    if NEG[lang].search(clause):
        return "neg"
    if POS[lang].search(clause):
        return "pos"
    if score is not None and score <= 2:
        return "neg"
    return None

def short(text, n=180):
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= n else text[:n].rsplit(" ", 1)[0] + " …"

def translate_url(text):
    return "https://translate.google.com/?sl=auto&tl=de&op=translate&text=" + quote(text[:1500])

def analyze(texts):
    """Lob und Kritik je Thema aus Bewertungstexten. Ergebnis: (lob, kritik), jeweils Liste von
    dict(label, n, quotes=[dict(text, lang, url)]), nach Haeufigkeit sortiert."""
    acc = {"pos": {}, "neg": {}}
    quoted = set()   # ein Teilsatz mit mehreren Themen wird nur einmal zitiert
    for i, t in enumerate(texts):
        base = " ".join(x for x in (t.get("text"), t.get("pos"), t.get("neg")) if x)
        lang = lang_of(base, t.get("lang"))
        parts = [(c, None) for c in _clauses(t.get("text"))]
        parts += [(c, "pos") for c in _clauses(t.get("pos"))]
        parts += [(c, "neg") for c in _clauses(t.get("neg"))]
        for clause, forced in parts:
            kind = forced or classify(clause, lang, t.get("score"))
            if not kind:
                continue
            for label in _topics(clause, lang) or (["Sonstiges"] if kind == "neg" else []):
                e = acc[kind].setdefault(label, dict(label=label, reviews=set(), quotes=[]))
                if i in e["reviews"]:
                    continue
                e["reviews"].add(i)
                if len(e["quotes"]) < 3 and clause not in quoted:
                    quoted.add(clause)
                    q = short(clause)
                    e["quotes"].append(dict(text=q, lang=lang, url=None if lang == "de" else translate_url(q)))
    out = []
    for kind in ("pos", "neg"):
        items = [dict(label=e["label"], n=len(e["reviews"]), quotes=e["quotes"]) for e in acc[kind].values()]
        items.sort(key=lambda e: (e["label"] == "Sonstiges", -e["n"]))
        out.append(items)
    return out

def summarize(reviews_by_source):
    """reviews_by_source: Liste von (Portal, details["reviews"]) – das gezeigte Listing zuerst, dann Duplikate.
    Liefert dict fuer die Vorlage oder None, wenn kein Portal Bewertungen hat."""
    parts = [(src, r) for src, r in reviews_by_source if r and r.get("count")]
    if not parts:
        return None
    main_src, main = parts[0]
    texts = [t for _, r in parts for t in r.get("texts") or []]
    praise, critique = analyze(texts)
    # Airbnb-Themen sind bereits zusammengefasst und (fast) immer positiv
    topics = [t for _, r in parts for t in r.get("topics") or [] if t.get("text")]
    topics.sort(key=lambda t: -(t.get("count") or 0))
    # Teilnoten: unterdurchschnittliche als Kritik hervorheben
    cats = []
    for src, r in parts:
        for label, v in r.get("categories") or []:
            cats.append(dict(label=label, value=v, text=num_text(v, 1), src=src, weak=v < 4.7))
    weak = sorted((c for c in cats if c["weak"]), key=lambda c: c["value"])
    low_scores = sum(1 for t in texts if t.get("score") is not None and t["score"] <= 3)
    return dict(
        avg=main.get("avg"), avg_text=num_text(main.get("avg")), count=main["count"], source=main_src,
        portals=[dict(source=s, avg_text=num_text(r.get("avg")), count=r["count"]) for s, r in parts],
        categories=[c for c in cats if c["src"] == main_src], weak=weak,
        topics=topics[:8], summary=next((r.get("summary") for _, r in parts if r.get("summary")), ""),
        praise=praise[:6], critique=critique[:6], n_texts=len(texts),
        low_share=main.get("low_share") or 0, low_scores=low_scores,
        texts=sorted(texts, key=lambda t: t.get("date") or "", reverse=True)[:30],
    )

def short_line(s):
    """Kurzfassung fuer Favoriten: "★ 4,7 von 5 (59) · Lob: Lage, Sauberkeit · Kritik: Betten"."""
    if not s:
        return ""
    bits = [f"★ {s['avg_text']} von 5 ({s['count']})"]
    good = [t["label"] for t in s["topics"][:3]] or [p["label"] for p in s["praise"][:3]]
    if good:
        bits.append("Lob: " + ", ".join(good))
    bad = [c["label"] for c in s["critique"][:3]] or [w["label"] for w in s["weak"][:2]]
    if bad:
        bits.append("Kritik: " + ", ".join(bad))
    return " · ".join(bits)
