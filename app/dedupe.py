"""Doppelte Haeuser ueber Portale hinweg erkennen.

Signal ist vor allem das Foto: dasselbe Haus steht auf Airbnb, Holidu (FeWo-direkt, Novasol …) und
Stugknuten meist mit denselben Bildern, waehrend Titel uebersetzt und Airbnb-Koordinaten verschoben
sind. Pro Listing werden die ersten Bilder klein geladen und als 64-bit-Differenzhash (dHash)
gespeichert (Spalte img_hash). Kandidaten sind Listings derselben Etappe aus verschiedenen Portalen
in hoechstens MAX_KM Entfernung.

Ergebnis: Spalte dup_of zeigt auf das "Haupt"-Listing der Gruppe. Duplikate werden beim Swipen nicht
einzeln gezeigt, sondern auf der Karte des Haupt-Listings als "Auch bei …" mit Preis verlinkt.
Ein Swipe gilt fuer die ganze Gruppe. Status bereits bewerteter Listings wird nie geaendert."""
import io, json, logging, math, time
import httpx
from PIL import Image
from . import db
from .scrapers.http import HEADERS

log = logging.getLogger("dedupe")

MAX_KM = 2.0          # Airbnb verschiebt Standorte um einige hundert Meter
HASH_IMAGES = 12      # Bildreihenfolge ist je Portal anders → mehrere Bilder vergleichen
MAX_BITS = 8          # Hamming-Abstand (von 64), bis zu dem zwei Bilder als gleich gelten
MAX_HASH_PER_RUN = 400

def km(a, b):
    p1, p2 = math.radians(a["lat"]), math.radians(b["lat"])
    dl, do = p2 - p1, math.radians(b["lon"] - a["lon"])
    x = math.sin(dl / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(do / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(x))

def thumb(url):
    """Kleine Variante der Bild-URL, damit nur wenige KB geladen werden."""
    if "muscache.com" in url:
        return url.split("?")[0] + "?im_w=240"
    if "img.holidu.com" in url:
        return url.rsplit("/", 1)[0] + "/t.jpg"
    if "stugknuten.com/img/" in url:
        return url.split("?")[0] + "?w=240&h=240&fit=max"
    return url

RATIO = 3 / 2   # Airbnb-Vorschauen sind breiter (16:9), Holidu schneidet auf 3:2 zu → gemeinsamer Mittelausschnitt

def _crop(im):
    w, h = im.size
    if w / h > RATIO:
        nw = int(h * RATIO)
        return im.crop(((w - nw) // 2, 0, (w - nw) // 2 + nw, h))
    nh = int(w / RATIO)
    return im.crop((0, (h - nh) // 2, w, (h - nh) // 2 + nh))

def dhash(data):
    im = _crop(Image.open(io.BytesIO(data)).convert("L")).resize((9, 8), Image.LANCZOS)
    px = im.tobytes()
    return sum(1 << i for i in range(64) if px[(i // 8) * 9 + i % 8] > px[(i // 8) * 9 + i % 8 + 1])

def image_hashes(urls):
    out = []
    for u in urls[:HASH_IMAGES]:
        try:
            r = httpx.get(thumb(u), headers=HEADERS, timeout=20, follow_redirects=True)
            r.raise_for_status()
            out.append(dhash(r.content))
        except Exception as e:
            log.info("Bild %s nicht ladbar: %s", u, e)
        time.sleep(0.1)   # kleine Vorschaubilder vom CDN
    return out

def same_photos(ha, hb):
    """Anzahl Bilder aus a, zu denen es in b ein (fast) gleiches gibt."""
    return sum(1 for x in ha if any(bin(x ^ y).count("1") <= MAX_BITS for y in hb))

def is_duplicate(a, b, ha, hb, dist):
    m = same_photos(ha, hb)
    if m >= 2:
        return True
    # Ein gleiches Foto reicht nur, wenn Lage und Schlafzimmer passen. Sonst koennte es ein
    # gemeinsames Anlagen-/Landschaftsbild verschiedener Haeuser sein.
    beds_ok = a["bedrooms"] is None or b["bedrooms"] is None or a["bedrooms"] == b["bedrooms"]
    return m == 1 and beds_ok and dist <= 1.0

def _candidates(rows):
    by_leg = {}
    for r in rows:
        by_leg.setdefault(r["leg_id"], []).append(r)
    for legrows in by_leg.values():
        for i, a in enumerate(legrows):
            for b in legrows[i + 1:]:
                if a["source"] != b["source"]:
                    d = km(a, b)
                    if d <= MAX_KM:
                        yield a, b, d

def _main(group):
    """Haupt-Listing: ein bereits bewertetes vor einem neuen, sonst das aelteste; bei Gleichstand
    das mit den meisten Details/Bildern."""
    return min(group, key=lambda r: (r["status"] == "new", r["details"] is None,
                                     -len(json.loads(r["images"] or "[]")), r["id"]))

def run(status=None):
    """Hashes fuer Kandidaten nachladen und Gruppen bilden. Liefert (Kandidaten, Duplikate)."""
    with db.conn() as c:
        rows = [dict(r) for r in c.execute(
            "SELECT id,leg_id,source,lat,lon,bedrooms,status,images,details,img_hash,dup_of FROM listings "
            "WHERE lat IS NOT NULL AND lon IS NOT NULL")]
    pairs = list(_candidates(rows))
    need = {r["id"]: r for p in pairs for r in p[:2] if r["img_hash"] is None}
    for i, r in enumerate(list(need.values())[:MAX_HASH_PER_RUN], 1):
        if status is not None:
            status["step"] = f"Duplikate: Bilder vergleichen {i}/{min(len(need), MAX_HASH_PER_RUN)}"
        r["img_hash"] = json.dumps(image_hashes(json.loads(r["images"] or "[]")))
        with db.conn() as c:
            c.execute("UPDATE listings SET img_hash=? WHERE id=?", (r["img_hash"], r["id"]))

    # Union-Find ueber alle als gleich erkannten Paare
    parent = {}
    def find(x):
        while parent.get(x, x) != x:
            x = parent[x]
        return x
    for a, b, d in pairs:
        if a["img_hash"] is None or b["img_hash"] is None:
            continue
        if is_duplicate(a, b, json.loads(a["img_hash"]), json.loads(b["img_hash"]), d):
            parent[find(a["id"])] = find(b["id"])

    byid = {r["id"]: r for r in rows}
    groups = {}
    for x in list(parent):              # Schluessel = alle Nicht-Wurzeln; Wurzel selbst mit aufnehmen
        root = find(x)
        groups.setdefault(root, {root}).add(x)
    dups = 0
    with db.conn() as c:
        for members in groups.values():
            group = [byid[i] for i in members]
            main = _main(group)
            c.execute("UPDATE listings SET dup_of=NULL WHERE id=?", (main["id"],))
            for r in group:
                if r["id"] != main["id"]:
                    c.execute("UPDATE listings SET dup_of=? WHERE id=?", (main["id"], r["id"]))
                    dups += 1
    return len(pairs), dups
