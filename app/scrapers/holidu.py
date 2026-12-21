import json, re
from datetime import date
from urllib.parse import quote, urlencode
from .base import Scraper, html_to_text, unique
from .airbnb import _slug, in_dalarna
from . import http

BASE = "https://www.holidu.de"

def _state(html):
    """Holidu bettet den Seitenzustand als JSON in einen HTML-Kommentar ein."""
    m = re.search(r'<script type="application/json" data-key="initial-state"><!--(.*?)--></script>', html, re.S)
    if not m:
        raise RuntimeError("Holidu: kein initial-state gefunden (Seite geaendert oder blockiert)")
    return json.loads(m.group(1))

def _usps(o):
    return {u.get("id"): u.get("value") for u in o.get("usps") or []}

def _facts(o):
    u, det = _usps(o), o.get("details") or {}
    facts = []
    typ = u.get("USP_APARTMENT_TYPE") or det.get("apartmentTypeName") or det.get("apartmentTypeTitle")
    if typ:
        facts.append(typ)
    people = u.get("USP_PEOPLE") or det.get("guestsCount")
    if people:
        facts.append(f"{people} Gäste")
    beds = u.get("USP_BED_ROOM") or det.get("bedroomsCount")
    if beds:
        facts.append(f"{beds} Schlafzimmer")
    if u.get("USP_BATH_ROOM"):
        facts.append(f"{u['USP_BATH_ROOM']} Badezimmer")
    area = u.get("USP_AREA") or (det.get("area") or {}).get("value")
    if area:
        facts.append(f"{area:g} m²")
    if u.get("USP_SKI"):
        facts.append(f"Skilift {u['USP_SKI']:g} km")
    prov = (o.get("provider") or {}).get("shortName")
    if prov:
        facts.append(f"Anbieter: {prov}")
    return facts

def _photos(o, size="l"):
    return unique(p.get(size) or p.get("m") for p in o.get("photos") or [])

def _rating(o):
    r = o.get("rating") or {}
    return round(r["value"] / 20, 2) if r.get("value") else None   # Holidu: 0-100 → 0-5 Sterne

# Teilnoten einzelner Bewertungen. HOST und LOCAL_SERVICE sind oft 1 bzw. leer (nicht bewertet) → weglassen
REVIEW_CATS = {"CLEANLINESS": "Sauberkeit", "FURNISHINGS": "Ausstattung", "ACCOMMODATION": "Unterkunft",
               "LOCATION": "Lage", "PRICE": "Preis-Leistung"}

def _reviews(a):
    """Bewertungen der Detailseite: Schnitt und Anzahl ueber alle Partner, dazu (meist nur 3) Texte.
    Texte koennen getrennte Felder fuer Positives und Negatives haben."""
    r = a.get("rating") or {}
    count = r.get("count") or 0
    if not count:
        return None
    texts, cats = [], {}
    for x in a.get("reviews") or []:
        if x.get("aggregated"):
            continue   # Sammel-Eintrag eines Partners ohne Text
        c = x.get("translatedComment") or x.get("comment") or {}
        for d in x.get("ratingDetailsV2") or []:
            if d.get("id") in REVIEW_CATS and d.get("rating"):
                cats.setdefault(REVIEW_CATS[d["id"]], []).append(d["rating"])
        if c.get("general") or c.get("positive") or c.get("negative"):
            texts.append(dict(text=c.get("general") or "", pos=c.get("positive") or "", neg=c.get("negative") or "",
                              score=x.get("rating"), date=(x.get("publishedAt") or "")[:7],
                              lang=(c.get("language") or "").lower()))
    return dict(avg=round(r["value"] / 20, 2) if r.get("value") else None, count=count,
                categories=[[k, round(sum(v) / len(v), 1)] for k, v in cats.items()], texts=texts)

ROOM_NAMES = {"Bedroom": "Schlafzimmer", "Living Room": "Wohnzimmer"}

def parse_page(html, leg):
    st = _state(html)
    offers = ((st.get("zustand") or {}).get("offersV2") or {}).get("offers") or {}
    total = None
    m = re.search(r'"totalNumberOfOffers":(\d+)', html)
    if m:
        total = int(m.group(1))
    params = urlencode(dict(checkin=leg["checkin"], checkout=leg["checkout"], adults=leg["guests"]))
    out = []
    for o in offers.values():
        oid = str(o.get("id") or "")
        if not oid:
            continue
        det, price, loc = o.get("details") or {}, o.get("price") or {}, o.get("location") or {}
        imgs = _photos(o)
        prov = (o.get("provider") or {}).get("shortName")
        nights = price.get("nights") or max((date.fromisoformat(leg["checkout"]) - date.fromisoformat(leg["checkin"])).days, 1)
        total_price = price.get("total")
        out.append(dict(
            source="holidu", external_id=oid,
            title=det.get("name") or det.get("longName") or "Ferienhaus",
            url=f"{BASE}/d/{oid}?{params}",
            image=imgs[0] if imgs else None, images=imgs,
            price_total=total_price, currency=price.get("currency") or "EUR",
            rating=_rating(o), bedrooms=det.get("bedroomsCount") or _usps(o).get("USP_BED_ROOM"),
            lat=loc.get("lat"), lon=loc.get("lng"),
            description=" · ".join(x for x in [
                loc.get("name"), f"{total_price / nights:.0f} €/Nacht" if total_price else None,
                f"via {prov}" if prov else None] if x),
            _guests=det.get("guestsCount") or _usps(o).get("USP_PEOPLE"),
            _per_night=(total_price / nights) if total_price else None,
        ))
    return out, total

def passes(l, leg):
    if "dalarna" in leg["location"].lower() and not in_dalarna(l.get("lat"), l.get("lon")):
        return False
    if leg.get("max_price_per_night") and l.get("_per_night") and l["_per_night"] > leg["max_price_per_night"]:
        return False
    if leg.get("min_bedrooms") and l.get("bedrooms") is not None and l["bedrooms"] < leg["min_bedrooms"]:
        return False
    if l.get("_guests") is not None and l["_guests"] < leg["guests"]:
        return False
    return True

def parse_details(html):
    """Detailseite /d/<id>: apartment mit allen Fotos, Beschreibung, Raeumen und Ausstattung."""
    a = _state(html).get("apartment")
    if not a:
        raise RuntimeError("Holidu-Detail: kein apartment im JSON")
    det = a.get("details") or {}
    sleeping, counter = [], {}
    for r in a.get("rooms") or []:
        beds = ", ".join(f"{b['count']} × {b['value']}" if (b.get("count") or 1) > 1 else b.get("value", "")
                         for b in r.get("amenities") or [] if b.get("group") == "BED")
        if beds:
            kind = re.sub(r"\s*\d+$", "", r.get("id") or "Raum")
            name = ROOM_NAMES.get(kind, kind)
            counter[name] = counter.get(name, 0) + 1
            sleeping.append(f"{name} {counter[name]}: {beds}")
    amen = [x.get("value") for grp in (a.get("amenitiesV2") or {}).values() if isinstance(grp, list)
            for x in grp if isinstance(x, dict) and x.get("value")]
    facts = _facts(a)
    if a.get("isAvailable") is False:
        facts.insert(0, "Für den Zeitraum nicht verfügbar")
    free = ((a.get("cancellationPolicy") or {}).get("freeCancellation") or {}).get("untilDate")
    if free:
        facts.append(f"Kostenlos stornierbar bis {date.fromisoformat(free):%d.%m.%Y}")
    loc = a.get("location") or {}
    # Merkmale, die Holidu selbst vergibt (z. B. "Direkt am Wasser", "Auto empfohlen") → app/tags.py
    portal_tags = [c.get("value") for c in a.get("characteristics") or []
                   if c.get("id") in ("VIEW", "OTHERS") and isinstance(c.get("value"), str)]
    portal_tags += [x.get("value") for k in ("tags", "goodToKnow", "reasonsToBook", "fuzzyTagReasonsToBook")
                    for x in a.get(k) or [] if isinstance(x, dict) and x.get("value")]
    return dict(
        portal_tags=unique(portal_tags),
        images=_photos(a), description=html_to_text(det.get("description") or ""),
        facts=facts, sleeping=sleeping, amenities=unique(amen), bedrooms=det.get("bedroomsCount"),
        location=loc.get("name"),
        lat=loc.get("lat"), lon=loc.get("lng"), exact_location=False,
        reviews=_reviews(a),
    )

class HoliduScraper(Scraper):
    """Holidu-Metasuche (u. a. Novasol, FeWo-direkt/VRBO, Landfolk) ohne Login. Preise gelten fuer
    die Etappendaten. Ortsangabe wie bei Airbnb ('Dalarna--Schweden'), Holidu leitet passend um."""
    name = "holidu"
    MAX_PAGES = 8

    def search(self, leg):
        base = f"{BASE}/s/{quote(_slug(leg['location']))}"
        params = dict(checkin=leg["checkin"], checkout=leg["checkout"], adults=leg["guests"])
        seen, items = set(), []
        for page in range(1, self.MAX_PAGES + 1):
            got, total = parse_page(http.get(base + "?" + urlencode(params | ({"page": page} if page > 1 else {}))), leg)
            new = [l for l in got if l["external_id"] not in seen]
            seen.update(l["external_id"] for l in new)
            items += new
            if not new or (total and len(seen) >= total):
                break
        ok = [l for l in items if passes(l, leg)]
        if items and not ok:
            raise RuntimeError(f"Holidu: {len(items)} Treffer, aber keiner passt zu Region, Preis, Personen und Schlafzimmern")
        return [{k: v for k, v in l.items() if not k.startswith("_")} for l in ok]

    def details(self, row):
        return parse_details(http.get(row["url"]))

    def availability(self, row, windows, guests):
        """Detailseite mit Daten → apartment.isAvailable (der Kalender selbst kommt per JavaScript)."""
        out = []
        for ci, co in windows:
            a = _state(http.get(f"{BASE}/d/{row['external_id']}?" + urlencode(dict(checkin=ci, checkout=co, adults=guests)))).get("apartment") or {}
            v = a.get("isAvailable")
            out.append(v if isinstance(v, bool) else None)
        return out
