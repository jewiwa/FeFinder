import base64, json, re
from datetime import date
from urllib.parse import quote, urlencode
from .base import Scraper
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
            _lat=coord.get("latitude"), _lon=coord.get("longitude"),
            source="airbnb", external_id=lid,
            title=f"{it.get('title', '')} – {it.get('subtitle') or ''}".strip(" –"),
            url=f"https://www.airbnb.de/rooms/{lid}?check_in={leg['checkin']}&check_out={leg['checkout']}&adults={leg['guests']}",
            image=pics[0]["picture"] if pics else None,
            price_total=total, rating=rating, bedrooms=_bedrooms(it),
            description=(it.get("eyebrowLocation") or "") + (f" · {total/nights:.0f} €/Nacht" if total else ""),
            _per_night=(total / nights) if total else None,
        ))
    cursors = (block.get("paginationInfo") or {}).get("pageCursors") or []
    return out, cursors

def in_dalarna(lat, lon):
    """Grobe Naeherung: Airbnb liefert bei 'Dalarna' auch Orte aus Nachbarregionen (z. B. Arvika
    in Vaermland). Rechteck um Dalarna, suedwestliche Ecke abgeschnitten."""
    if lat is None or lon is None:
        return True
    if not (59.6 <= lat <= 62.3 and 12.0 <= lon <= 16.6):
        return False
    return not (lon < 14.0 and lat < 61.0)

def passes(l, leg):
    if "dalarna" in leg["location"].lower() and not in_dalarna(l.get("_lat"), l.get("_lon")):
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
