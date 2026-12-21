import base64, json, re
from datetime import date
from urllib.parse import quote, urlencode
from .base import Scraper, html_to_text, unique
from . import http

def _nights(leg):
    return max((date.fromisoformat(leg["checkout"]) - date.fromisoformat(leg["checkin"])).days, 1)

def _slug(location):
    """'Dalarna, Schweden' -> 'Dalarna--Schweden'. Nur diese Schreibweise loest Airbnb richtig auf;
    mit Komma und Leerzeichen landet die Suche in einer ganz anderen Gegend."""
    return "--".join("-".join(p.split()) for p in location.split(",") if p.strip())

def _money(s):
    """'1.037,89 €' -> 1037.89"""
    if not s:
        return None
    m = re.search(r"\d[\d.  ]*(?:,\d+)?", s)
    if not m:
        return None
    return float(m.group(0).replace(".", "").replace(" ", "").replace(" ", "").replace(",", "."))

def img(url, w=1200):
    """Airbnb-Bilder sind Originale (teils mehrere MB); muscache skaliert ueber im_w."""
    return f"{url.split('?')[0]}?im_w={w}" if url else None

def _find_results(o):
    if isinstance(o, dict):
        if isinstance(o.get("searchResults"), list):
            return o
        for v in o.values():
            r = _find_results(v)
            if r:
                return r
    elif isinstance(o, list):
        for v in o:
            r = _find_results(v)
            if r:
                return r

def _total_price(item):
    line = (item.get("structuredDisplayPrice") or {}).get("primaryLine") or {}
    # Bei Rabatt steht der Endpreis in discountedPrice, sonst in price
    for key in ("discountedPrice", "price"):
        p = _money(line.get(key))
        if p:
            return p
    return _money(line.get("accessibilityLabel"))

def _bedrooms(item):
    sc = item.get("structuredContent") or {}
    for part in (sc.get("primaryLine") or []) + (sc.get("mapPrimaryLine") or []):
        m = re.match(r"(\d+)\s+Schlafzimmer", part.get("body") or "")
        if m:
            return int(m.group(1))
    return None

def parse_page(html, leg):
    """Liest eine Airbnb-Suchseite (eingebettetes JSON data-deferred-state-0) und liefert Listings."""
    m = re.search(r'<script id="data-deferred-state-0"[^>]*>(.*?)</script>', html, re.S)
    if not m:
        raise RuntimeError("Airbnb: kein data-deferred-state gefunden (Seite geaendert oder blockiert)")
    block = _find_results(json.loads(m.group(1)))
    if not block:
        raise RuntimeError("Airbnb: keine searchResults im JSON")
    nights, out = _nights(leg), []
    for it in block["searchResults"]:
        try:
            raw_id = base64.b64decode(it["demandStayListing"]["id"]).decode()   # 'DemandStayListing:47868727'
            lid = raw_id.split(":")[1]
        except Exception:
            continue
        total = _total_price(it)
        pics = it.get("contextualPictures") or []
        rating = None
        mr = re.match(r"(\d+(?:,\d+)?)", it.get("avgRatingLocalized") or "")
        if mr:
            rating = float(mr.group(1).replace(",", "."))
        coord = (it["demandStayListing"].get("location") or {}).get("coordinate") or {}
        out.append(dict(
            lat=coord.get("latitude"), lon=coord.get("longitude"),
            source="airbnb", external_id=lid,
            title=f"{it.get('title', '')} – {it.get('subtitle') or ''}".strip(" –"),
            url=f"https://www.airbnb.de/rooms/{lid}?check_in={leg['checkin']}&check_out={leg['checkout']}&adults={leg['guests']}",
            image=img(pics[0]["picture"]) if pics else None,
            images=[img(p["picture"]) for p in pics if p.get("picture")],
            price_total=total, rating=rating, bedrooms=_bedrooms(it),
            description=(it.get("eyebrowLocation") or "") + (f" · {total/nights:.0f} €/Nacht" if total else ""),
            _per_night=(total / nights) if total else None,
        ))
    cursors = (block.get("paginationInfo") or {}).get("pageCursors") or []
    return out, cursors

def _find_pdp(o):
    """Sucht im eingebetteten JSON den Knoten mit pdpPresentation (Detailseite /rooms/<id>)."""
    if isinstance(o, dict):
        if isinstance(o.get("pdpPresentation"), dict):
            return o["pdpPresentation"]
        for v in o.values():
            r = _find_pdp(v)
            if r:
                return r
    elif isinstance(o, list):
        for v in o:
            r = _find_pdp(v)
            if r:
                return r

def _ugc(o):
    o = o or {}
    return o.get("localizedStringWithTranslationPreference") or o.get("localizedString") or ""

def _num(x):
    try:
        return float(str(x).replace(",", "."))
    except (TypeError, ValueError):
        return None

def _reviews(pp):
    """Bewertungen ohne JavaScript: Schnitt, Anzahl, Kategorien (Sauberkeit, Lage …), Sterne-Verteilung und
    Airbnbs eigene Themen-Zusammenfassungen (reviewTags, z. B. "Gastfreundschaft" mit Satz). Einzelne
    Bewertungstexte kommen erst per JavaScript (interne API, bewusst nicht genutzt)."""
    q = pp.get("quality") or {}
    st = (q.get("listingRatingStats") or {}).get("overallRatingStats") or {}
    avg, count = _num(st.get("ratingAverage")), int(_num(st.get("ratingCount")) or 0)
    if not count:
        return None
    cats = [[c["label"], v] for c in q.get("categoryRatings") or []
            if c.get("label") and (v := _num(c.get("localizedRating"))) is not None]
    low = sum(d.get("percentage") or 0 for d in q.get("ratingDistribution") or [] if d.get("label") in ("1", "2", "3"))
    topics = [dict(label=t.get("localizedName") or t.get("name"), count=t.get("count") or 0,
                   text=_ugc(t.get("summary")) if isinstance(t.get("summary"), dict) else "")
              for t in q.get("reviewTags") or [] if t.get("localizedName") or t.get("name")]
    summ = q.get("listingReviewSummary")
    summary = (_ugc(summ.get("summary")) or _ugc(summ)) if isinstance(summ, dict) else ""
    return dict(avg=avg, count=count, categories=cats, low_share=round(low, 3), topics=topics,
                summary=summary if isinstance(summary, str) else "", texts=[])

def parse_details(html):
    """Detailseite: alle Fotos (heroMedia/mediaTour), lange Beschreibung, Eckdaten
    ('12 Gaeste', '4 Schlafzimmer', ...), Schlafaufteilung und Ausstattung."""
    m = re.search(r'<script id="data-deferred-state-0"[^>]*>(.*?)</script>', html, re.S)
    if not m:
        raise RuntimeError("Airbnb-Detail: kein data-deferred-state gefunden")
    pp = _find_pdp(json.loads(m.group(1)))
    if not pp:
        raise RuntimeError("Airbnb-Detail: keine pdpPresentation im JSON")
    uris = [((e.get("node") or {}).get("image") or {}).get("uri") for e in (pp.get("heroMedia") or {}).get("edges") or []]
    for stop in (pp.get("mediaTour") or {}).get("stops") or []:
        uris += [(it.get("image") or {}).get("uri") for it in stop.get("items") or []]
    desc = (pp.get("descriptions") or {})
    facts = (pp.get("overview") or {}).get("items") or []
    sleeping = []
    for stop in (pp.get("sleepingArrangements") or {}).get("stops") or []:
        beds = ", ".join(x.get("text", "") for x in ((stop.get("description") or {}).get("descriptions") or []))
        sleeping.append(f"{stop.get('name')}: {beds}" if beds else stop.get("name"))
    amenities = [a["title"].replace("\xa0", " ") for g in (pp.get("amenities") or {}).get("seeAllAmenitiesGroups") or []
                 for a in g.get("amenities") or [] if a.get("available") and a.get("title")]
    bedrooms = next((int(m.group(1)) for f in facts if (m := re.match(r"(\d+)\s+Schlafzimmer", f))), None)
    return dict(
        images=[img(u) for u in unique(uris)],
        description=html_to_text(_ugc(desc.get("longDescriptionHtml")) or _ugc(desc.get("shortDescriptionHtml"))),
        facts=facts, sleeping=[x for x in sleeping if x], amenities=unique(amenities), bedrooms=bedrooms,
        location=(pp.get("location") or {}).get("subtitle"),
        lat=(pp.get("location") or {}).get("latitude"), lon=(pp.get("location") or {}).get("longitude"),
        exact_location=(pp.get("location") or {}).get("isExactLocation"),
        reviews=_reviews(pp),
    )

def in_dalarna(lat, lon):
    """Grobe Naeherung: Airbnb liefert bei 'Dalarna' auch Orte aus Nachbarregionen (z. B. Arvika
    in Vaermland). Rechteck um Dalarna, suedwestliche Ecke abgeschnitten."""
    if lat is None or lon is None:
        return True
    if not (59.6 <= lat <= 62.3 and 12.0 <= lon <= 16.6):
        return False
    return not (lon < 14.0 and lat < 61.0)

def passes(l, leg):
    if "dalarna" in leg["location"].lower() and not in_dalarna(l.get("lat"), l.get("lon")):
        return False
    if leg.get("max_price_per_night") and l.get("_per_night") and l["_per_night"] > leg["max_price_per_night"]:
        return False
    if leg.get("min_bedrooms") and l.get("bedrooms") is not None and l["bedrooms"] < leg["min_bedrooms"]:
        return False
    return True

class AirbnbScraper(Scraper):
    """Airbnb ohne Login: Suchseite abrufen, eingebettetes JSON parsen. Fragil – bei Aenderungen
    des Seitenaufbaus meldet der Lauf einen Fehler (sichtbar unter 'Etappen')."""
    name = "airbnb"
    MAX_PAGES = 3

    def search(self, leg):
        base = f"https://www.airbnb.de/s/{quote(_slug(leg['location']))}/homes"
        params = dict(checkin=leg["checkin"], checkout=leg["checkout"], adults=leg["guests"],
                      min_bedrooms=leg.get("min_bedrooms") or 0, price_max=int(leg.get("max_price_per_night") or 0) or "")   # price_max gilt pro Nacht
        params = {k: v for k, v in params.items() if v != ""}
        items, cursors = [], []
        for page in range(self.MAX_PAGES):
            url = base + "?" + urlencode(params | ({"cursor": cursors[page]} if page and len(cursors) > page else {}))
            html = http.get(url)
            got, cur = parse_page(html, leg)
            cursors = cursors or cur
            items += got
            if not got or page + 1 >= len(cursors):
                break
        ok = [l for l in items if passes(l, leg)]
        if items and not ok:
            raise RuntimeError(f"Airbnb: {len(items)} Treffer, aber keiner passt zu Region, Preis und Schlafzimmern")
        return [{k: v for k, v in l.items() if not k.startswith("_")} for l in ok]

    def details(self, row):
        return parse_details(http.get(row["url"]))

    def availability(self, row, windows, guests):
        """Die Detailseite verraet ohne JavaScript nichts ueber freie Tage. Die Suche mit Daten zeigt aber
        nur buchbare Haeuser → Kartensuche in einem kleinen Ausschnitt um das Haus. Taucht es auf: frei.
        Getestet Dez 2026: August 2027 frei, Weihnachten 2026 (ausgebucht) nicht in der Liste."""
        if row.get("lat") is None:
            return None
        return [self._in_box(row, ci, co, guests) for ci, co in windows]

    def _in_box(self, row, ci, co, guests):
        for d in (0.01, 0.003):   # Ausschnitt ca. 2 x 2 km, bei voller Seite enger
            q = dict(checkin=ci, checkout=co, adults=guests, search_by_map="true", search_type="user_map_move",
                     ne_lat=row["lat"] + d, ne_lng=row["lon"] + 2 * d, sw_lat=row["lat"] - d, sw_lng=row["lon"] - 2 * d)
            got, _ = parse_page(http.get("https://www.airbnb.de/s/homes?" + urlencode(q)),
                                dict(checkin=ci, checkout=co, guests=guests))
            if row["external_id"] in {g["external_id"] for g in got}:
                return True
            if len(got) < 18:   # Seite nicht voll → wirklich nicht dabei
                return False
        return None
