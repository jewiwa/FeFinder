"""Feste Quellen fuer Orte und Attraktionen (ohne KI): Wikidata, Naturvårdsverket, Wikivoyage, Wikipedia, OpenStreetMap.

Jede Quelle ist eine Funktion (region, ctx) -> Generator von Orten (dict):
  source, external_id, name, category, lat, lon (Pflicht) sowie names, kind, wikidata, url, text, lang, image, data.
Koordinaten kommen immer aus der Quelle selbst oder aus OpenStreetMap, nie geschaetzt. Findet sich keine sichere
Koordinate, wird der Eintrag weggelassen. `region` = {bbox: [S, W, N, O], lat, lon, counties, country} (places.py).

Wikimedia begrenzt Abrufe je IP (HTTP 429 mit Retry-After) → wir warten die genannte Zeit ab und fragen gebuendelt."""
import json, logging, math, re, time
from collections import defaultdict
from urllib.parse import quote
import httpx
from . import geo

log = logging.getLogger("places")
HEADERS = geo.HEADERS

CATEGORIES = {   # Schluessel -> (Name, Farbe); Reihenfolge = Reihenfolge der Filter
    "natur": ("Natur", "#2E7D4F"), "baden": ("Baden", "#0E8FA8"), "wandern": ("Wandern", "#A8641A"), "kajak": ("Kajak & Kanu", "#2B5FB8"),
    "familie": ("Freizeitparks & Aktiv", "#C2408A"), "sehen": ("Sehenswert", "#7A4FB5"),
    "stadt": ("Städte & Orte", "#B23A2E"), "essen": ("Essen", "#8A7A1F")}

_client = httpx.Client(headers=HEADERS, timeout=70, follow_redirects=True)   # haelt Verbindungen offen (halbiert die Zeit)

class Unavailable(RuntimeError):
    """Server nicht erreichbar oder ausgelastet – beim naechsten Lauf erneut versuchen."""

def _request(method, url, tries=4, pause=1.0, headers=None, **kw):
    """Abruf mit Pause; bei 429/503 die vom Server genannte Zeit warten (hoechstens 2 Minuten je Versuch)."""
    host, last = url.split("/")[2], ""
    for i in range(tries):
        time.sleep(pause)
        wait = 5 * (i + 1)
        try:
            r = _client.request(method, url, headers=headers, **kw)
            if r.status_code == 200:
                return r
            last = f"HTTP {r.status_code}"
            if r.status_code not in (429, 500, 502, 503, 504):
                break
            ra = r.headers.get("retry-after", "")
            wait = min(int(ra) + 2, 120) if ra.isdigit() else 20 * (i + 1)
        except httpx.HTTPError as e:
            last = type(e).__name__
        if i < tries - 1:
            time.sleep(wait)
    raise Unavailable(f"{host}: {last}")

def _chunks(seq, n):
    seq = list(seq)
    return (seq[i:i + n] for i in range(0, len(seq), n))

def in_bbox(lat, lon, bbox):
    return bbox[0] <= lat <= bbox[2] and bbox[1] <= lon <= bbox[3]

# ---------------------------------------------------------------- Region (Nominatim)

def _nominatim(path, **params):
    return _request("GET", f"https://nominatim.openstreetmap.org/{path}", pause=1.1,   # hoechstens 1 Abfrage/s
                    params=dict(format="jsonv2", **params)).json()

MIN_KM, MAX_KM = 50, 250   # halbe Kantenlaenge: Orte bekommen Umland, riesige Regionen werden begrenzt

def locate(location):
    """Etappen-Ort → Kartenausschnitt und schwedische Laen (fuer das Naturvårdsregister)."""
    hits = _nominatim("search", q=location, limit=1, addressdetails=1, **{"accept-language": "de"})
    if not hits:
        raise ValueError(f"Ort „{location}“ nicht gefunden")
    h = hits[0]
    lat, lon = float(h["lat"]), float(h["lon"])
    s, n, w, e = map(float, h["boundingbox"])
    def span(lo, hi, mid, per_deg):
        need, cap = MIN_KM / per_deg, MAX_KM / per_deg
        return max(min(lo, mid - need), mid - cap), min(max(hi, mid + need), mid + cap)
    s, n = span(s, n, lat, 110.6)
    w, e = span(w, e, lon, 111.3 * math.cos(math.radians(lat)))
    country = (h.get("address") or {}).get("country_code", "")
    counties = []
    if country == "se":
        points = [(lat, lon)] + [(s + (n - s) * (i + .5) / 4, w + (e - w) * (j + .5) / 4) for i in range(4) for j in range(4)]
        for la, lo in points:
            code = (_nominatim("reverse", lat=la, lon=lo, zoom=8).get("address") or {}).get("ISO3166-2-lvl4", "")
            if code.startswith("SE-") and code[3:] not in counties:
                counties.append(code[3:])   # der erste ist das Laen des Etappen-Ortes
    return dict(loc=location, lat=lat, lon=lon, bbox=[s, w, n, e], counties=counties, country=country)

# ---------------------------------------------------------------- Wikidata

# Oberklasse -> (Kategorie, Bezeichnung, noetige Zahl Wikipedia-Sprachen). Der erste Treffer gewinnt.
WD_CLASSES = {
    "Q9259": ("sehen", "Welterbe", 0), "Q46169": ("natur", "Nationalpark", 0), "Q34038": ("natur", "Wasserfall", 0),
    "Q43501": ("familie", "Zoo / Tierpark", 0), "Q194195": ("familie", "Freizeitpark", 0),
    "Q40080": ("baden", "Strand", 0), "Q2143825": ("wandern", "Wanderweg", 0), "Q6017969": ("natur", "Aussichtspunkt", 0),
    "Q35509": ("natur", "Höhle", 0), "Q150784": ("natur", "Schlucht", 0), "Q179049": ("natur", "Naturreservat", 0),
    "Q820477": ("sehen", "Bergwerk", 0), "Q33506": ("sehen", "Museum", 0), "Q23413": ("sehen", "Burg / Schloss", 0),
    "Q839954": ("sehen", "Archäologische Stätte", 0), "Q570116": ("sehen", "Sehenswürdigkeit", 0),
    "Q12518": ("sehen", "Turm", 0), "Q130003": ("familie", "Skigebiet / Bergsport", 0),
    "Q1497375": ("sehen", "Historisches Ensemble", 3), "Q16970": ("sehen", "Kirche", 4),
    "Q473972": ("natur", "Schutzgebiet", 0), "Q8502": ("natur", "Berg", 3), "Q23397": ("natur", "See", 6),
    "Q486972": ("stadt", "Ort", 8)}

def _sparql(query):
    try:
        r = _request("POST", "https://query.wikidata.org/sparql", tries=3, data={"query": query},
                     headers={"Accept": "application/sparql-results+json"})
        return [{k: v["value"] for k, v in b.items()} for b in r.json()["results"]["bindings"]]
    except ValueError as e:   # abgebrochene Antwort (Zeitlimit des Servers)
        raise Unavailable(f"query.wikidata.org: {e}")

def _qid(uri):
    return uri.rsplit("/", 1)[-1]

def _point(wkt):
    m = re.match(r"Point\(([-\d.]+) ([-\d.]+)\)", wkt or "")
    return (float(m.group(2)), float(m.group(1))) if m else None

def wikidata(region, ctx):
    """Drei Abfragen: alles im Ausschnitt → Klassen der Typen → Texte/Bilder nur fuer die passenden Eintraege."""
    s, w, n, e = region["bbox"]
    rows = _sparql(f"""SELECT ?i ?loc ?links ?t WHERE {{
 SERVICE wikibase:box {{ ?i wdt:P625 ?loc. bd:serviceParam wikibase:cornerSouthWest "Point({w} {s})"^^geo:wktLiteral;
   wikibase:cornerNorthEast "Point({e} {n})"^^geo:wktLiteral. }}
 ?i wikibase:sitelinks ?links; wdt:P31 ?t. FILTER(?links>=2) }}""")
    items = {}
    for r in rows:
        it = items.setdefault(_qid(r["i"]), dict(links=int(r["links"]), pos=_point(r["loc"]), types=set()))
        it["types"].add(_qid(r["t"]))
    classes = defaultdict(set)
    roots = " ".join("wd:" + q for q in WD_CLASSES)
    for part in _chunks(sorted({t for i in items.values() for t in i["types"]}), 150):
        for r in _sparql(f"SELECT ?t ?r WHERE {{ VALUES ?t {{{' '.join('wd:' + t for t in part)}}} VALUES ?r {{{roots}}} ?t wdt:P279* ?r }}"):
            classes[_qid(r["t"])].add(_qid(r["r"]))
    chosen = {}
    for q, it in items.items():
        have = {c for t in it["types"] for c in classes[t]}
        hit = next((WD_CLASSES[c] for c in WD_CLASSES if c in have and it["links"] >= WD_CLASSES[c][2]), None)
        if hit and it["pos"]:
            chosen[q] = (it, hit)
    langs = ("de", "en", "sv")
    for part in _chunks(chosen, 120):
        labels = " ".join(f"OPTIONAL{{?i rdfs:label ?l_{l} FILTER(lang(?l_{l})='{l}')}} "
                          f"OPTIONAL{{?i schema:description ?d_{l} FILTER(lang(?d_{l})='{l}')}}" for l in langs)
        links = " ".join(f"OPTIONAL{{?{p}_{l} schema:about ?i; schema:isPartOf <https://{l}.{host}.org/>}}"
                         for p, host, ls in (("wp", "wikipedia", langs), ("wv", "wikivoyage", ("de", "en"))) for l in ls)
        seen = set()
        for r in _sparql(f"SELECT * WHERE {{ VALUES ?i {{{' '.join('wd:' + q for q in part)}}} {labels} {links} "
                         f"OPTIONAL{{?i wdt:P18 ?img}} OPTIONAL{{?i wdt:P856 ?web}} }}"):
            q = _qid(r["i"])
            names = [r[f"l_{l}"] for l in ("de", "sv", "en") if r.get(f"l_{l}")]
            if q in seen or not names:
                continue
            seen.add(q)
            it, (cat, kind, _) = chosen[q]
            title = lambda k: httpx.URL(r[k]).path.split("/wiki/", 1)[-1].replace("_", " ") if r.get(k) else None
            wiki = {l: title(f"wp_{l}") for l in langs if r.get(f"wp_{l}")}
            lang = next((l for l in langs if r.get(f"d_{l}")), None)
            yield dict(source="Wikidata", external_id=q, wikidata=q, name=names[0], names=names, category=cat, kind=kind,
                       lat=it["pos"][0], lon=it["pos"][1], url=f"https://www.wikidata.org/wiki/{q}",
                       text=r.get(f"d_{lang}") if lang else None, lang=lang,
                       image=r["img"].replace("http://", "https://") + "?width=640" if r.get("img") else None,
                       data=dict(links=it["links"], website=r.get("web"), wiki=wiki,
                                 voyage={l: title(f"wv_{l}") for l in ("de", "en") if r.get(f"wv_{l}")}))

# ---------------------------------------------------------------- Naturvårdsverket (CC0): Schutzgebiete und Wege

NV = "https://geodata.naturvardsverket.se"
NV_TYPES = {"Nationalpark": ("natur", "Nationalpark"), "Naturreservat": ("natur", "Naturreservat"),
            "Kulturreservat": ("sehen", "Kulturreservat")}
NV_MIN_HA = (20, 300)      # Mindestgroesse im Laen der Etappe / in den Nachbar-Laen
NV_MAX_NEW = 500           # neue Gebiete pro Lauf (je eine Abfrage fuer die Lage); Rest folgt beim naechsten Lauf

def sweref_to_wgs(e, n):
    """SWEREF 99 TM (EPSG:3006, Gauss-Krueger, GRS80) → lat, lon. Formeln von Lantmäteriet."""
    f = 1 / 298.257222101
    e2, nn = f * (2 - f), f / (2 - f)
    a = 6378137.0 / (1 + nn) * (1 + nn**2 / 4 + nn**4 / 64)
    d = (nn / 2 - 2 * nn**2 / 3 + 37 * nn**3 / 96, nn**2 / 48 + nn**3 / 15, 17 * nn**3 / 480)
    xi, eta = n / (0.9996 * a), (e - 500000) / (0.9996 * a)
    xp = xi - sum(di * math.sin(2 * k * xi) * math.cosh(2 * k * eta) for k, di in enumerate(d, 1))
    ep = eta - sum(di * math.cos(2 * k * xi) * math.sinh(2 * k * eta) for k, di in enumerate(d, 1))
    phi = math.asin(math.sin(xp) / math.cosh(ep))
    s = math.sin(phi)
    lat = phi + s * math.cos(phi) * (e2 + e2**2 + e2**3 - (7 * e2**2 + 17 * e2**3) / 6 * s**2 + 224 * e2**3 / 120 * s**4)
    return math.degrees(lat), 15 + math.degrees(math.atan2(math.sinh(ep), math.cos(xp)))

def reserves(region, ctx):
    todo, api = [], f"{NV}/naturvardsregistret/rest/v3/omrade"
    for i, county in enumerate(region["counties"]):
        for a in _request("GET", f"{api}/nolinks", params=dict(lan=county, limit=5000)).json():
            if a.get("skyddstyp") not in NV_TYPES or a.get("beslutsstatus") != "Gällande":
                continue
            if a["skyddstyp"] == "Naturreservat" and (a.get("areaHa") or 0) < NV_MIN_HA[min(i, 1)]:
                continue
            todo.append(a)
    todo.sort(key=lambda a: (a["skyddstyp"] == "Naturreservat", -(a.get("areaHa") or 0)))
    fresh, seen = 0, set()
    for a in todo:
        if a["id"] in seen:   # Gebiete in zwei Laen
            continue
        seen.add(a["id"])
        pos = ctx["known"].get(("Naturvårdsverket", a["id"]))
        if not pos:
            if fresh >= NV_MAX_NEW:
                ctx["more"] = True
                continue
            fresh += 1
            wkt = _request("GET", f"{api}/{a['id']}/{quote('Gällande')}/extentAsWkt", pause=.1).text
            xy = [tuple(map(float, p.split())) for p in re.findall(r"[-\d.]+ [-\d.]+", wkt)]
            if not xy:
                continue
            es, ns = zip(*xy)
            pos = sweref_to_wgs((min(es) + max(es)) / 2, (min(ns) + max(ns)) / 2)
        cat, kind = NV_TYPES[a["skyddstyp"]]
        yield dict(source="Naturvårdsverket", external_id=a["id"], name=a["namn"], category=cat, kind=kind,
                   lat=pos[0], lon=pos[1], text=(a.get("beskrivning") or "").strip()[:2500] or None, lang="sv",
                   url=f"https://skyddadnatur.naturvardsverket.se/?nvrid={a['id']}",
                   data=dict(area_ha=a.get("areaHa")))

GENERIC = re.compile(r"^(naturstig|vandringsled(er)?|markerad (led|stig|vandringsled)|led|stig|rundslinga|slinga|blå|röd|gul|grön|vit|orange)?$", re.I)

def trails(region, ctx):
    """Wander-, Natur- und Radwege in Schutzgebieten und staatliche Fjaell-Wege; Teilstuecke nach Namen zusammengefasst."""
    if region["country"] != "se":
        return
    s, w, n, e = region["bbox"]
    crs = "urn:ogc:def:crs:EPSG::4326"
    feats = _request("GET", f"{NV}/leder_friluftsliv/wfs", params=dict(
        service="WFS", version="2.0.0", request="GetFeature", typeNames="Leder_friluftsliv_WFS:LED", outputFormat="GEOJSON",
        srsName=crs, bbox=f"{s},{w},{n},{e},{crs}")).json()["features"]
    groups, per_area = defaultdict(list), defaultdict(float)
    for f in feats:
        p = f["properties"]
        typ = p.get("Typ_av_led") or ""
        if not re.search("Vandringsled|Naturstig|Cykelled|Kanotled", typ) or not f.get("geometry"):
            continue
        km = (p.get("Längd_på_delsträcka_m") or 0) / 1000
        for nvr in re.findall(r"\b\d{7}\b", p.get("Skyddat_område_ID") or ""):
            per_area[nvr] += km
        name = re.sub(r"\s+", " ", p.get("Lednamn") or "").strip()
        area = re.split(r" \(", p.get("Skyddat_område") or "")[0].strip()
        if GENERIC.match(name):
            continue   # namenlose Wege zaehlen nur als "Wege im Gebiet" am Naturreservat
        groups[(name.lower(), "" if km > 15 else area)].append((name, typ, km, area, p, f["geometry"]))
    ctx["trail_km"].update(per_area)
    for (key, area_key), parts in groups.items():
        km = sum(x[2] for x in parts)
        pts = [c for x in parts for line in (x[5]["coordinates"] if x[5]["type"] == "MultiLineString" else [x[5]["coordinates"]]) for c in line]
        if km < .5 or not pts:
            continue
        # Punkt auf dem Weg, der der Mitte am naechsten liegt
        mx, my = sum(c[0] for c in pts) / len(pts), sum(c[1] for c in pts) / len(pts)
        lon, lat = min(pts, key=lambda c: ((c[0] - mx) * .5) ** 2 + (c[1] - my) ** 2)[:2]
        name, typ, _, area, p, _ = max(parts, key=lambda x: x[2])
        text = next((x[4]["Beskrivning"] for x in parts if len(x[4].get("Beskrivning") or "") > 25), None)
        canoe = "Kanotled" in typ
        yield dict(source="Naturvårdsverket Wege", external_id=f"{key}|{area_key}", name=name, category="kajak" if canoe else "wandern",
                   lat=lat, lon=lon, kind="Kanuroute" if canoe else "Naturlehrpfad" if "Naturstig" in typ else "Radweg" if "Vandringsled" not in typ else "Wanderweg",
                   text=text, lang="sv", url=None, data=dict(length_km=round(km, 1), area=area or None))

# ---------------------------------------------------------------- Wikivoyage: Eintraege aus "Sehenswuerdigkeiten", "Aktivitaeten" …

VOYAGE_TYPES = [   # (Muster im Feld type, Kategorie, Bezeichnung)
    (r"national park", "natur", "Nationalpark"), (r"nature reserve", "natur", "Naturreservat"), (r"waterfall", "natur", "Wasserfall"),
    (r"viewpoint|view", "natur", "Aussichtspunkt"), (r"\blake|mountain|cave|island|garden|\bpark\b|forest|gorge", "natur", "Natur"),
    (r"beach|swimming|lido|bath|spa", "baden", "Baden"), (r"trail|hik", "wandern", "Wanderweg"),
    (r"zoo|theme park|amusement|water park|adventure", "familie", "Freizeitpark / Tierpark"),
    (r"museum|gallery", "sehen", "Museum"), (r"church|cathedral|chapel", "sehen", "Kirche"),
    (r"castle|palace|manor", "sehen", "Burg / Schloss"), (r"mine|industr", "sehen", "Bergwerk"),
    (r"monument|memorial|building|ruin|archaeol|attraction|landmark|\bsee\b|tower|farm|village", "sehen", "Sehenswürdigkeit"),
    (r"\bdo\b|canoe|boat rental|ski|golf|sport|activity", "familie", "Aktivität"),
    (r"cafe|café|bakery|confectionery", "essen", "Café / Bäckerei"), (r"restaurant|\beat\b|bistro|pub\b", "essen", "Restaurant")]
VOYAGE_TEMPLATES = ("vcard", "marker", "see", "do", "eat", "listing")
MAX_LOOKUPS = 60   # Nominatim-Suchen pro Lauf fuer Eintraege ohne Koordinate

def _templates(text):
    """Alle {{…}}-Vorlagen (auch verschachtelte) als (Name, {Feld: Wert})."""
    stack = []
    for m in re.finditer(r"\{\{|\}\}", text):
        if m.group() == "{{":
            stack.append(m.end())
        elif stack:
            body = text[stack.pop():m.start()]
            parts, depth, cur = [], 0, ""
            for tok in re.split(r"(\{\{|\}\}|\[\[|\]\]|\|)", body):
                if tok in ("{{", "[["):
                    depth += 1
                elif tok in ("}}", "]]"):
                    depth -= 1
                if tok == "|" and depth == 0:
                    parts.append(cur)
                    cur = ""
                else:
                    cur += tok
            parts.append(cur)
            name = parts[0].strip().lower()
            if name in VOYAGE_TEMPLATES:
                yield name, {k.strip().lower(): v.strip() for k, _, v in (p.partition("=") for p in parts[1:])}

def clean_wiki(t):
    t = re.sub(r"<!--.*?-->|<ref[^>]*/>|<ref.*?</ref>", "", t or "", flags=re.S)
    # Vorlagen, die im Fliesstext nur einen Namen zeigen, durch den Namen ersetzen; alle anderen entfallen
    t = re.sub(r"\{\{\s*wikipedia\s*\|([^|{}=]+)[^{}]*\}\}", r"\1", t, flags=re.I)
    t = re.sub(r"\{\{\s*marker\s*\|(?:[^{}]*\|)?\s*name\s*=\s*([^|{}]+)[^{}]*\}\}", r"\1", t, flags=re.I)
    while re.search(r"\{\{[^{}]*\}\}", t):
        t = re.sub(r"\{\{[^{}]*\}\}", "", t)
    t = re.sub(r"\[\[(?:File|Datei|Image|Bild):[^\]]*\]\]", "", t, flags=re.I)
    t = re.sub(r"\[\[(?:[^\]|]*\|)?([^\]]*)\]\]", r"\1", t)
    t = re.sub(r"\[https?://\S+ ?([^\]]*)\]", r"\1", t)
    t = re.sub(r"<[^>]+>|'{2,}", "", t).replace("&nbsp;", " ").replace("&#x202F;", " ")
    return re.sub(r"[ \t]+", " ", t).strip()

def _wiki_pages(host, titles, **params):
    r = _request("GET", f"https://{host}/w/api.php", params=dict(
        action="query", titles="|".join(titles), format="json", formatversion="2", redirects="1", maxlag="5", **params)).json()
    if "query" not in r:
        raise Unavailable(f"{host}: {(r.get('error') or {}).get('code', 'keine Daten')}")
    return [p for p in r["query"].get("pages", []) if not p.get("missing")]

def voyage(region, ctx):
    """Artikel der Orte in der Region (Titel aus Wikidata); deutsche und englische Fassung."""
    lookups, unknown = 0, 0
    for lang in ("de", "en"):
        titles = {}
        for pl in ctx["places"]:
            t = (pl["data"].get("voyage") or {}).get(lang)
            if t and in_bbox(pl["lat"], pl["lon"], region["bbox"]):
                titles[t] = pl
        pages = [p for part in _chunks(titles, 20) for p in
                 _wiki_pages(f"{lang}.wikivoyage.org", part, prop="revisions", rvprop="content", rvslots="main")]
        for page in pages:
            base = titles.get(page["title"])
            src = page["revisions"][0]["slots"]["main"]["content"]
            url = f"https://{lang}.wikivoyage.org/wiki/{quote(page['title'].replace(' ', '_'))}"
            if not base:   # Weiterleitung auf einen anderen Artikel
                continue
            lead = clean_wiki(re.split(r"^==", src, maxsplit=1, flags=re.M)[0])
            yield dict(source="Wikivoyage", external_id=f"{lang}:{page['title']}", name=base["name"], category=base["category"],
                       kind=base["kind"], wikidata=base["wikidata"], lat=base["lat"], lon=base["lon"], url=url,
                       text=lead[:1500] or None, lang=lang, data={})
            for tpl, f in _templates(src):
                typ = (f.get("type") or ("" if tpl in ("vcard", "marker", "listing") else tpl)).lower()
                hit = next(((c, k) for rx, c, k in VOYAGE_TYPES if re.search(rx, typ)), None)
                name = clean_wiki(f.get("name"))
                if not hit or not name:
                    continue
                wd = f.get("wikidata") if re.fullmatch(r"Q\d+", f.get("wikidata") or "") else None
                try:
                    pos = float(f["lat"]), float(f.get("long") or f.get("lon"))
                except (KeyError, TypeError, ValueError):
                    pos = None
                ext = f"{lang}:{page['title']}#{name}"
                known = ctx["known"].get(("Wikivoyage", ext)) or (ctx["by_wikidata"].get(wd) if wd else None)
                pos = pos or known
                if not pos and lookups < MAX_LOOKUPS:
                    lookups += 1
                    pos = find_near(name, base["lat"], base["lon"])
                if not pos or not in_bbox(*pos, [base["lat"] - 1, base["lon"] - 2, base["lat"] + 1, base["lon"] + 2]):
                    unknown += 1
                    continue
                names = [name] + [clean_wiki(f[k]) for k in ("name-local", "alt") if len(f.get(k) or "") > 2]
                yield dict(source="Wikivoyage", external_id=ext, name=name, names=names, category=hit[0], kind=hit[1], wikidata=wd,
                           lat=pos[0], lon=pos[1], url=url, text=clean_wiki(f.get("description") or f.get("content"))[:1500] or None,
                           lang=lang, data=dict(website=f.get("url") or None, hours=clean_wiki(f.get("hours")) or None))
    if unknown:
        log.info("Wikivoyage: %s Eintraege ohne sichere Koordinate weggelassen", unknown)

def simple(name):
    """Name fuer Vergleiche: klein, ohne Gattungswoerter und Sonderzeichen ("Zorn Museum" = "Zornmuseet")."""
    s = (name or "").lower().replace("é", "e")
    s = re.sub(r"(natur|kultur)reservate?t?|national-?parks?(en)?|muse(um|et)s?|\bvon\b|\bin\b", " ", s)
    return re.sub(r"[^a-zåäöüß0-9]", "", s) or re.sub(r"[^a-zåäöüß0-9]", "", (name or "").lower())

def find_near(name, lat, lon):
    """Koordinate zu einem Namen in der Naehe eines Artikels. Nur wenn der gefundene Name wirklich passt."""
    hits = _nominatim("search", q=name, limit=5, bounded=1, viewbox=f"{lon - .8},{lat + .4},{lon + .8},{lat - .4}")
    a = simple(name)
    for h in hits:
        b = simple(h.get("name"))
        if a and a == b and h.get("category") not in ("highway", "boundary", "place"):
            return float(h["lat"]), float(h["lon"])
    return None

# ---------------------------------------------------------------- Wikipedia: Einleitung (deutsch, sonst englisch, sonst schwedisch)

def wikipedia(region, ctx):
    todo = defaultdict(dict)
    for pl in ctx["places"]:
        lang, title = next(((l, t) for l in ("de", "en", "sv") if (t := (pl["data"].get("wiki") or {}).get(l))), (None, None))
        if lang and in_bbox(pl["lat"], pl["lon"], region["bbox"]) and ("Wikipedia", pl["wikidata"]) not in ctx["known"]:
            todo[lang][title] = pl
    for lang, titles in todo.items():
        for part in _chunks(titles, 20):
            for page in _wiki_pages(f"{lang}.wikipedia.org", part, prop="extracts", exintro="1", explaintext="1", exlimit="20"):
                pl, text = titles.get(page["title"]), re.sub(r"\A(i\d+)+\s+", "", re.sub(r"\n{2,}", "\n", page.get("extract") or "").strip())   # "i3i6" = Rest der Infobox
                if pl and text:
                    yield dict(source="Wikipedia", external_id=pl["wikidata"], wikidata=pl["wikidata"], name=pl["name"],
                               category=pl["category"], kind=pl["kind"], lat=pl["lat"], lon=pl["lon"], text=text[:2500], lang=lang,
                               url=f"https://{lang}.wikipedia.org/wiki/{quote(page['title'].replace(' ', '_'))}", data={})

# ---------------------------------------------------------------- OpenStreetMap (Overpass)

OSM_RULES = [   # (Schluessel, Wert-Muster, Kategorie, Bezeichnung)
    ("waterway", "waterfall", "natur", "Wasserfall"), ("natural", "beach", "baden", "Strand"),
    ("leisure", "bathing_place|swimming_area", "baden", "Badeplatz"), ("leisure", "water_park", "familie", "Freibad / Spaßbad"),
    ("tourism", "theme_park", "familie", "Freizeitpark"),
    ("leisure", "high_ropes_course|adventure_park", "familie", "Kletterpark"), ("attraction", "summer_toboggan", "familie", "Sommerrodelbahn"),
    ("canoe", "put_in", "kajak", "Einsetzstelle"), ("whitewater", "put_in", "kajak", "Einsetzstelle"),
    ("leisure", "slipway", "kajak", "Slipanlage"), ("route", "canoe", "kajak", "Kanuroute"), ("tourism", "zoo", "familie", "Zoo / Tierpark"),
    ("tourism", "viewpoint", "natur", "Aussichtspunkt"), ("tourism", "museum", "sehen", "Museum"),
    ("tourism", "attraction", "sehen", "Sehenswürdigkeit"), ("natural", "cave_entrance", "natur", "Höhle"),
    ("historic", "castle|ruins|mine|archaeological_site", "sehen", "Historischer Ort"), ("route", "hiking|foot", "wandern", "Wanderweg")]

def osm(region, ctx):
    box = ",".join(f"{x:.4f}" for x in region["bbox"])
    by_key = defaultdict(list)
    for k, v, _, _ in OSM_RULES:
        by_key[k].append(v)
    poi = "".join(f'nwr["{k}"~"^({"|".join(v)})$"]["name"]({box});' for k, v in by_key.items() if k != "route")
    put_in = "".join(f'nwr["{k}"="{v}"]({box});' for k, v in (("canoe", "put_in"), ("whitewater", "put_in"), ("leisure", "slipway")))
    route = f'relation["route"~"^({"|".join(by_key["route"])})$"]["name"]({box});'
    for body in (put_in, poi, route):   # kleinste Abfrage zuerst
        try:
            data = geo._post(f"[out:json][timeout:55];({body});out tags center qt;")
        except RuntimeError as e:
            raise Unavailable(str(e))
        yield from osm_items(data)

def osm_items(data):
    for el in data.get("elements", []):
        t, pos = el.get("tags") or {}, el.get("center") or el
        hit = next(((c, kd) for k, v, c, kd in OSM_RULES if re.fullmatch(v, t.get(k, ""))), None)
        if not hit or "lat" not in pos or t.get("access") in ("private", "no") or not (t.get("name") or hit[0] == "kajak"):
            continue
        names = list(dict.fromkeys(t[k] for k in ("name:de", "name", "name:sv", "name:en", "alt_name") if t.get(k))) or [hit[1]]
        wd = t.get("wikidata") if re.fullmatch(r"Q\d+", t.get("wikidata", "")) else None
        km = re.match(r"[\d.]+", (t.get("distance") or "").replace(",", "."))
        text = t.get("description:de") or t.get("description")
        yield dict(source="OpenStreetMap", external_id=f"{el['type']}/{el['id']}", name=names[0], names=names, category=hit[0], kind=hit[1],
                   lat=pos["lat"], lon=pos["lon"], wikidata=wd, url=f"https://www.openstreetmap.org/{el['type']}/{el['id']}",
                   text=text, lang="de" if t.get("description:de") else "sv",
                   data=dict(website=t.get("website") or t.get("contact:website"), hours=t.get("opening_hours"),
                             length_km=float(km.group()) if km else None))

# Reihenfolge zaehlt: Wikidata liefert die Artikel-Titel fuer Wikivoyage und Wikipedia
SOURCES = [("Wikidata", wikidata), ("Schutzgebiete", reserves), ("Wanderwege", trails), ("OpenStreetMap", osm),
           ("Wikivoyage", voyage), ("Wikipedia", wikipedia)]
