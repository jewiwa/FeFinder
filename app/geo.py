"""Lage aus OpenStreetMap: Entfernung zum naechsten Gewaesser und Supermarkt.

Einheitlich fuer alle Portale und unabhaengig davon, was der Vermieter angibt. Pro Listing eine
Overpass-Abfrage (Gewaesser im Umkreis WATER_RADIUS, Laeden im Umkreis SHOP_RADIUS), Ergebnis als
JSON in der Spalte geo. Abgefragt werden nur Listings, die noch angezeigt werden koennen.
Airbnb-Standorte sind um einige hundert Meter verschoben → Anzeige dann mit "ca.".

Overpass-Regeln: hoechstens ein paar tausend Abfragen pro Tag, nicht parallel. Wir fragen jedes
Haus nur einmal ab, mit Pause dazwischen."""
import json, logging, math, re, time
import httpx
from . import db

log = logging.getLogger("geo")

ENDPOINTS = ["https://overpass-api.de/api/interpreter",
             "https://overpass.private.coffee/api/interpreter",
             "https://overpass.kumi.systems/api/interpreter",
             "https://overpass.openstreetmap.fr/api/interpreter",
             "https://maps.mail.ru/osm/tools/overpass/api/interpreter"]
ROUNDS = 3                 # so oft werden alle Server durchprobiert
ROUND_PAUSE = (0, 15, 45)  # Wartezeit vor jeder Runde (Sekunden); ueberlastete Server erholen sich oft schnell
HEADERS = {"User-Agent": "Ferienhaus-Finder/1.0 (privat, selbst gehostet, wenige Abfragen)"}
WATER_RADIUS = 3000
SHOP_RADIUS = 20000
MAX_PER_RUN = 300
PAUSE = 1.5
# Kleine oder kuenstliche Gewaesser zaehlen nicht als "See"
SKIP_WATER = {"pond", "basin", "wastewater", "fishpond", "reflecting_pool", "swimming_pool", "fountain",
              "ditch", "drain", "moat", "lock", "canal", "stream_pool"}
RIVER = {"river", "oxbow", "rapids", "stream"}

def query_water(lat, lon):
    # Geometrie nur im Ausschnitt um das Haus (grosse Seen wie der Siljan haben sonst zehntausende Punkte)
    dlat, dlon = 0.04, 0.04 / max(math.cos(math.radians(lat)), 0.2)
    return f"""[out:json][timeout:40];
(way["natural"="water"](around:{WATER_RADIUS},{lat},{lon});
 relation["natural"="water"](around:{WATER_RADIUS},{lat},{lon});
 way["waterway"="riverbank"](around:{WATER_RADIUS},{lat},{lon}););
out tags geom({lat - dlat},{lon - dlon},{lat + dlat},{lon + dlon});"""

def query_shops(lat, lon):
    return f"""[out:json][timeout:30];
(node["shop"~"^(supermarket|convenience)$"](around:{SHOP_RADIUS},{lat},{lon});
 way["shop"~"^(supermarket|convenience)$"](around:{SHOP_RADIUS},{lat},{lon}););
out tags center;"""

def _post(q):
    """Eine Abfrage; probiert die Server der Reihe nach, in mehreren Runden mit Wartezeit.
    Wirft RuntimeError, wenn keiner antwortet. Auch HTTP 200 mit 'remark' (runtime error) zaehlt als Fehler."""
    errors = []
    for rnd in range(ROUNDS):
        if ROUND_PAUSE[rnd]:
            time.sleep(ROUND_PAUSE[rnd])
        errors = []
        for url in ENDPOINTS:
            host = url.split("/")[2]
            try:
                r = httpx.post(url, data={"data": q}, headers=HEADERS, timeout=60)
                if r.status_code == 200 and r.headers.get("content-type", "").startswith("application/json"):
                    data = r.json()
                    if "elements" in data and "runtime error" not in str(data.get("remark", "")):
                        return data
                    errors.append(f"{host}: {str(data.get('remark', 'keine Daten'))[:60]}")
                    continue
                m = re.search(r"Error</strong>:\s*([^<]{0,80})", r.text)   # Overpass meldet Fehler als HTML
                errors.append(f"{host}: HTTP {r.status_code}" + (f" {m.group(1).strip()}" if m else ""))
            except Exception as e:
                errors.append(f"{host}: {type(e).__name__}")
    raise RuntimeError("Overpass nicht erreichbar (" + "; ".join(errors) + ")")

def fetch(lat, lon):
    """Wasser und Laeden in zwei leichten Abfragen; Ergebnis wie eine einzelne Antwort."""
    water = _post(query_water(lat, lon))
    time.sleep(1)
    shops = _post(query_shops(lat, lon))
    return {"elements": water.get("elements", []) + shops.get("elements", [])}

def _xy(lat0, lon0):
    """Lokale Projektion in Meter um (lat0, lon0) – auf wenigen km genau genug."""
    kx = 111320 * math.cos(math.radians(lat0))
    return lambda lat, lon: ((lon - lon0) * kx, (lat - lat0) * 110574)

def _seg_dist(p, a, b):
    (px, py), (ax, ay), (bx, by) = p, a, b
    dx, dy = bx - ax, by - ay
    t = 0 if dx == dy == 0 else max(0, min(1, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
    return math.hypot(px - ax - t * dx, py - ay - t * dy)

def _inside(p, ring):
    x, y, inside = p[0], p[1], False
    for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1]):
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            inside = not inside
    return inside

def _lines(el):
    """Linienzuege (Liste von {lat,lon}) eines Weges oder einer Multipolygon-Relation."""
    if el.get("geometry"):
        yield el["geometry"]
    for m in el.get("members") or []:
        if m.get("geometry") and m.get("role") != "inner":
            yield m["geometry"]

def nearest_water(data, lat, lon):
    xy, p = _xy(lat, lon), (0.0, 0.0)
    best = None
    for el in data.get("elements", []):
        t = el.get("tags") or {}
        if not (t.get("natural") == "water" or t.get("waterway") == "riverbank"):
            continue
        kind = t.get("water")
        if kind in SKIP_WATER:
            continue
        label = "Fluss" if kind in RIVER or t.get("waterway") == "riverbank" else "See"
        for line in _lines(el):
            pts = [xy(g["lat"], g["lon"]) for g in line if g]
            if len(pts) < 2:
                continue
            d = min(_seg_dist(p, a, b) for a, b in zip(pts, pts[1:]))
            if line[0] == line[-1] and len(pts) > 3 and _inside(p, pts):
                d = 0.0   # Standort liegt im Gewaesser (verschobene Koordinate) → direkt am Wasser
            if best is None or d < best[0]:
                best = (d, t.get("name"), label)
    return best

def nearest_shop(data, lat, lon):
    xy, best = _xy(lat, lon), None
    for el in data.get("elements", []):
        t = el.get("tags") or {}
        if t.get("shop") not in ("supermarket", "convenience"):
            continue
        c = el.get("center") or el
        if "lat" not in c:
            continue
        d = math.hypot(*xy(c["lat"], c["lon"]))
        if best is None or d < best[0]:
            best = (d, t.get("name") or t.get("brand"))
    return best

def analyse(data, lat, lon):
    w, s = nearest_water(data, lat, lon), nearest_shop(data, lat, lon)
    return dict(water_m=round(w[0]) if w else None, water_name=w[1] if w else None, water_kind=w[2] if w else None,
                shop_m=round(s[0]) if s else None, shop_name=s[1] if s else None,
                water_radius=WATER_RADIUS, shop_radius=SHOP_RADIUS)

def run(status=None):
    """Fehlende Lage-Daten nachladen. Liefert (versucht, ok, erster Fehler)."""
    with db.conn() as c:
        rows = [dict(r) for r in c.execute(
            "SELECT id,lat,lon FROM listings WHERE geo IS NULL AND lat IS NOT NULL AND lon IS NOT NULL "
            "AND status!='rejected' AND dup_of IS NULL ORDER BY status='liked' DESC, id LIMIT ?", (MAX_PER_RUN,))]
    ok, err = 0, None
    for i, r in enumerate(rows, 1):
        if status is not None:
            status["step"] = f"OpenStreetMap: Lage {i}/{len(rows)}"
        try:
            geo = analyse(fetch(r["lat"], r["lon"]), r["lat"], r["lon"])
        except Exception as e:
            err = str(e)
            log.warning("Lage fuer Listing %s fehlgeschlagen: %s", r["id"], e)
            if "nicht erreichbar" in err:
                return i, ok, err   # Server gestoert → naechster Lauf
            continue
        with db.conn() as c:
            c.execute("UPDATE listings SET geo=? WHERE id=?", (json.dumps(geo, ensure_ascii=False), r["id"]))
        ok += 1
        time.sleep(PAUSE)
    return len(rows), ok, err
