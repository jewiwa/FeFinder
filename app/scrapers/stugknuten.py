import json, re
from .base import Scraper
from . import http

BASE = "https://www.stugknuten.com"
# Gebietsfilter: Stugknuten kennt Orte/Regionen per Slug (cities=...). Etappenort wird darauf abgebildet.
SLUGS = {"dalarna": "dalarna"}

def parse_page(html):
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
    if not m:
        raise RuntimeError("Stugknuten: kein __NEXT_DATA__ gefunden (Seite geaendert oder blockiert)")
    s = json.loads(m.group(1))["props"]["initialState"]["cottages"]["search"]
    return s["results"], s.get("total", 0), s.get("limit", 20)

def to_listing(r):
    imgs = r.get("images") or []
    per_night = r.get("price_low_day") or (r["price_low_week"] / 7 if r.get("price_low_week") else None)
    return dict(
        source="stugknuten", external_id=str(r["id"]),
        title=r.get("title"), url=f"{BASE}/en/holiday-home/{r['id']}",
        image=imgs[0]["url"] if imgs else None,
        price_total=r.get("price_low_week"), currency="SEK",
        rating=r.get("reviews_avg") or None, bedrooms=None,
        description=(f"{r['beds']} Betten · " if r.get("beds") else "")
                    + ", ".join(r.get("cities") or [])
                    + (f" · ab {r['price_low_week']} SEK/Woche" if r.get("price_low_week") else "")
                    + " · Verfuegbarkeit im Kalender pruefen",
    ), r.get("beds"), per_night

class StugknutenScraper(Scraper):
    """Stugknuten.com ohne Login. Die Liste enthaelt Betten und 'ab'-Preise in SEK, aber keine
    Verfuegbarkeit fuer Daten: die muss auf der Detailseite im Kalender geprueft werden.
    Preislimit wird deshalb ueber den Mindestpreis in EUR (grober Kurs) vorgefiltert."""
    name = "stugknuten"
    MAX_PAGES = 6
    SEK_PER_EUR = 11.5

    def search(self, leg):
        slug = next((v for k, v in SLUGS.items() if k in leg["location"].lower()), None)
        if not slug:
            return []
        out = []
        for page in range(1, self.MAX_PAGES + 1):
            html = http.get(f"{BASE}/en/vacation-rentals/{slug}?page={page}")
            rows, total, limit = parse_page(html)
            for r in rows:
                l, beds, per_night = to_listing(r)
                if beds is not None and beds < leg["guests"]:
                    continue
                if leg.get("max_price_per_night") and per_night and per_night / self.SEK_PER_EUR > leg["max_price_per_night"]:
                    continue
                out.append(l)
            if page * limit >= total or not rows:
                break
        return out
