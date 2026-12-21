import json, re
from datetime import date, timedelta
from .base import Scraper, html_to_text, unique
from . import http

BASE = "https://www.stugknuten.com"
# Gebietsfilter: Stugknuten kennt Orte/Regionen per Slug (cities=...). Etappenort wird darauf abgebildet.
SLUGS = {"dalarna": "dalarna"}

# Ausstattungs-Schluessel der Detailseite -> deutsche Bezeichnung (unbekannte werden lesbar gemacht)
AMENITIES = {
    "broadband": "WLAN/Internet", "charging_station_electric_car": "Ladestation E-Auto",
    "cooking_facilities": "Kochmöglichkeit", "cross_country_skiing": "Langlauf", "dishwasher": "Geschirrspüler",
    "dogs_not_allowed": "Keine Hunde", "dogs_allowed": "Hunde erlaubt", "pets_allowed": "Haustiere erlaubt",
    "downhill_skiing": "Abfahrtski", "drying_cabinet": "Trockenschrank", "fishing": "Angeln", "freezer": "Gefrierschrank",
    "golf": "Golf", "hiking_trails": "Wanderwege", "microwave_oven": "Mikrowelle",
    "mobile_telephone_coverage": "Handyempfang", "no_smoking_indoors": "Rauchen drinnen verboten",
    "smoking_allowed": "Rauchen erlaubt", "open_fireplace": "Kamin", "outdoor_furniture": "Gartenmöbel",
    "outdoor_place_terrace_etc": "Terrasse/Außenbereich", "refrigerator": "Kühlschrank",
    "separate_bedrooms": "Separate Schlafzimmer", "shower": "Dusche", "snowmobile_driving": "Schneemobil",
    "tv": "Fernseher", "washing_machine": "Waschmaschine", "wc": "WC", "sauna": "Sauna", "pool": "Pool",
    "boat": "Boot", "canoe": "Kanu", "beach": "Strand in der Nähe", "lake": "See in der Nähe",
    "barbecue": "Grill", "grill": "Grill", "outhouse_toilet": "Plumpsklo", "wood_stove": "Holzofen",
    "electric_heating": "Elektroheizung", "bathtub": "Badewanne", "hot_tub": "Whirlpool", "jacuzzi": "Whirlpool",
    "bed_linen_included": "Bettwäsche inklusive", "final_cleaning_included": "Endreinigung inklusive",
    "child_friendly": "Kinderfreundlich", "high_chair": "Hochstuhl", "cot": "Kinderbett", "parking": "Parkplatz",
    "swimming": "Baden", "playground": "Spielplatz", "bicycles": "Fahrräder", "sea_view": "Meerblick",
    "lake_view": "Seeblick", "running_water": "Fließendes Wasser", "electricity": "Strom", "coffee_maker": "Kaffeemaschine",
}
RENT_TYPES = {"ENTIRE_HOME": "Ganzes Haus", "PART_OF_HOME": "Teil eines Hauses", "ROOM": "Zimmer"}

def img(url, w=1200, h=900):
    """Stugknuten liefert Originale (bis 9000 px); /img/ skaliert ueber w/h/fit."""
    return f"{url.split('?')[0]}?w={w}&h={h}&fit=max" if url else None

def _num(x):
    return f"{x:,.0f}".replace(",", ".")

def _page_props(html):
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
    if not m:
        raise RuntimeError("Stugknuten-Detail: kein __NEXT_DATA__ gefunden")
    props = json.loads(m.group(1))["props"]
    ip = (props.get("initialProps") or {}).get("pageProps") or {}
    return ip if ip.get("cottage") else (props.get("pageProps") or {})

def _cottage(html):
    return _page_props(html).get("cottage")

REVIEW_CATS = {"accuracy": "Genauigkeit der Angaben", "cleanliness": "Sauberkeit", "location": "Lage"}
MAX_TEXTS = 60

def _reviews(pp):
    """pageProps.reviews: alle Bewertungen (Dez 2026: 64 von 64) mit score 1–5, Teilnoten und Text (meist Schwedisch)."""
    rv = [r for r in pp.get("reviews") or [] if r.get("score")]
    if not rv:
        return None
    rv.sort(key=lambda r: r.get("reviewed_at") or "", reverse=True)
    cats = []
    for k, label in REVIEW_CATS.items():
        v = [r[k] for r in rv if r.get(k)]
        if v:
            cats.append([label, round(sum(v) / len(v), 1)])
    texts = [dict(text=r["body"].strip(), score=r["score"], date=(r.get("reviewed_at") or "")[:7])
             for r in rv if (r.get("body") or "").strip()][:MAX_TEXTS]
    return dict(avg=round(sum(r["score"] for r in rv) / len(rv), 2), count=len(rv), categories=cats, texts=texts)

def parse_details(html):
    """Detailseite /en/holiday-home/<id>: pageProps.cottage mit allen Bildern, Beschreibung,
    Betten, Flaeche, Ausstattung und Preisspanne; pageProps.reviews mit den Bewertungen."""
    pp = _page_props(html)
    c = pp.get("cottage")
    if not c:
        raise RuntimeError("Stugknuten-Detail: kein cottage im JSON")
    facts = []
    if c.get("rent_out_type"):
        facts.append(RENT_TYPES.get(c["rent_out_type"], c["rent_out_type"]))
    if c.get("beds"):
        facts.append(f"{c['beds']} Betten" + (f" (+{c['extra_beds']} Zustellbetten)" if c.get("extra_beds") else ""))
    if c.get("area"):
        facts.append(f"{c['area']} m²")
    lo, hi = c.get("price_low_week"), c.get("price_high_week")
    if lo:
        facts.append(f"{_num(lo)}–{_num(hi)} SEK/Woche" if hi and hi != lo else f"{_num(lo)} SEK/Woche")
    amen = []
    for a in c.get("amenities") or []:
        k = a.get("key") or ""
        label = AMENITIES.get(k, k.replace("_", " ").capitalize())
        note = a.get("comment_de") or a.get("comment_en") or a.get("comment_sv")
        ok = note and "http" not in note and len(note) <= 40   # lange Notizen/Links nur auf der Detailseite
        amen.append(f"{label} ({note})" if ok else label)
    return dict(
        images=[img(i.get("url")) for i in c.get("images") or [] if i.get("url")],
        description=html_to_text(c.get("description")),
        facts=facts, sleeping=[], amenities=unique(amen), bedrooms=None,
        lat=c.get("lat"), lon=c.get("lng"), exact_location=not c.get("hide_location"),
        location=", ".join([x["name"] for x in c.get("cities") or [] if x.get("type") == "CITY"][:3]) or None,
        reviews=_reviews(pp),
    )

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
        image=img(imgs[0]["url"]) if imgs else None,
        images=[img(i["url"]) for i in imgs if i.get("url")],
        price_total=r.get("price_low_week"), currency="SEK",
        rating=r.get("reviews_avg") or None, bedrooms=None,
        lat=r.get("lat"), lon=r.get("lng"),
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

    def details(self, row):
        return parse_details(http.get(f"{BASE}/en/holiday-home/{row['external_id']}"))

    def availability(self, row, windows, guests):
        html = http.get(f"{BASE}/en/holiday-home/{row['external_id']}")
        cal = (_cottage(html) or {}).get("calendar") or []
        return calendar_windows({c["date"]: c["state"] for c in cal if c.get("date")}, windows)

def calendar_windows(days, windows):
    """Kalender (Datum → state) fuer Zeitraeume auswerten. state 1 = frei; 2 und 5 = nicht buchbar
    (Dez 2026 beobachtet: 5 in Wochenbloecken = belegt, 2 und 5 auch fuer noch nicht freigegebene Monate).
    Deshalb: alles 1 → frei. Nicht frei zaehlt nur als belegt, wenn in den 3 Wochen rundherum
    mindestens ein freier Tag liegt (Kalender also offen); sonst unbekannt."""
    out = []
    for ci, co in windows:
        a, b = date.fromisoformat(ci), date.fromisoformat(co)
        nights = [(a + timedelta(d)).isoformat() for d in range((b - a).days)]
        if any(d not in days for d in nights):
            out.append(None)
        elif all(days[d] == 1 for d in nights):
            out.append(True)
        else:
            near = [(a + timedelta(d)).isoformat() for d in range(-21, (b - a).days + 21)]
            out.append(False if any(days.get(d) == 1 for d in near) else None)
    return out
