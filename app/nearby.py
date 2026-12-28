""""Rund um eure Favoriten": pro gemerktem Haus die lohnendsten Orte in der Naehe, optional von der KI bewertet.

Orte und Entfernungen (Luftlinie) kommen nur aus der Datenbank; die KI vergibt je Ort eine Stufe (3 lohnt sich,
2 ganz nett, 1 eher nicht) und einen Satz. Sie bewertet nur Kandidaten in der Naehe von Favoriten, gebuendelt
zu BATCH Orten je Anfrage, und nur neu, wenn sich Profil oder Ortsdaten aendern. Ohne KI zaehlt der Rang aus places.py."""
import hashlib, json, logging, re, time
import httpx
from . import ai, db
from .places import km, Store, CATEGORIES
from .place_sources import in_bbox

log = logging.getLogger("nearby")
NEAR_KM, DAY_KM = 30, 60
WISH_KM = 100        # Wunschorte ausserhalb der Region noch auf der Favoriten-Karte
PER_CAT = 8          # Kandidaten je Haus und Kategorie
SHOW, SHOW_PER_CAT = 12, 3
BATCH, MAX_PER_RUN = 15, 300
VERSION = 1
HIGH_SCORE = 45
SKIP_KINDS = {"Ort", "Kirche", "See", "Berg", "Restaurant", "Café / Bäckerei", "Schutzgebiet"}
STUFEN = {3: "Lohnt sich", 2: "Ganz nett", 1: "Eher nicht"}
DEFAULT_PROFILE = ("Familie mit Kindern. Uns gefallen Wandern, Natur, Museen, Seen, Kajakfahren (mit eigenem Kajak) "
                   "und Freizeitparks.")

def profile():
    return db.get_settings("profil.").get("profil.text") or DEFAULT_PROFILE

def homes(c, leg_id=None):
    """Favoriten mit Standort (Duplikate eines Favoriten nicht einzeln)."""
    return [dict(r) for r in c.execute(
        "SELECT l.id, l.leg_id, l.title, l.lat, l.lon FROM listings l LEFT JOIN listings m ON m.id=l.dup_of "
        "WHERE l.status='liked' AND (l.dup_of IS NULL OR m.status IS NOT 'liked') AND l.lat IS NOT NULL AND l.lon IS NOT NULL "
        "AND (? IS NULL OR l.leg_id=?) ORDER BY l.place IS NULL, l.place, l.id", (leg_id, leg_id))]

def _places(c):
    out = []
    for r in c.execute("SELECT * FROM places WHERE status!='rejected'"):
        p = Store._unpack(r)
        p["ai"] = json.loads(p.get("ai") or "null")
        if p["kind"] not in SKIP_KINDS or p["status"] == "wish":
            out.append(p)
    return out

def _around(home, found):
    for p in found:
        if abs(p["lat"] - home["lat"]) < 0.6:   # grobe Vorauswahl
            d = km(home["lat"], home["lon"], p["lat"], p["lon"])
            if d <= DAY_KM:
                yield d, p

def _base(d, p):
    return (p["score"] or 0) - (15 if d > NEAR_KM else 0)

def candidates(home, found):
    """Die besten Orte je Kategorie rund um ein Haus – nur diese bekommt die KI."""
    count, out = {}, []
    for d, p in sorted(_around(home, found), key=lambda x: (x[1]["status"] != "wish", -_base(*x))):
        count[p["category"]] = count.get(p["category"], 0) + 1
        if count[p["category"]] <= PER_CAT or p["status"] == "wish":
            out.append((d, p))
    return out

def best(home, found):
    """Liste fuers Haus: Wunschorte, dann KI-Stufe, dann Rang; je Kategorie hoechstens SHOW_PER_CAT, "eher nicht" fehlt."""
    def key(x):
        d, p = x
        return (p["status"] != "wish", -(p["ai"] or {}).get("stufe", 2), -_base(d, p))
    count, out = {}, []
    for d, p in sorted(candidates(home, found), key=key):
        stufe = (p["ai"] or {}).get("stufe")
        if p["status"] != "wish" and (stufe == 1 or count.get(p["category"], 0) >= SHOW_PER_CAT):
            continue
        count[p["category"]] = count.get(p["category"], 0) + 1
        out.append(dict(id=p["id"], name=p["name"], cat=p["category"], kind=p["kind"], lat=p["lat"], lon=p["lon"],
                        km=round(d), far=d > NEAR_KM, wish=p["status"] == "wish", stufe=stufe,
                        label=STUFEN.get(stufe), satz=(p["ai"] or {}).get("satz")))
        if len(out) >= SHOW:
            break
    return out

def highlights(c):
    """Funktion (lat, lon) → Zahl der Highlights bis NEAR_KM: Wunschorte, KI-Stufe 3, ohne KI-Urteil ein hoher Rang."""
    good = [p for p in _places(c) if p["status"] == "wish" or ((p["ai"] or {}).get("stufe") == 3)
            or (not p["ai"] and (p["score"] or 0) >= HIGH_SCORE)]
    def count(lat, lon):
        if lat is None or lon is None:
            return 0
        return sum(1 for p in good if abs(p["lat"] - lat) < 0.3 and km(lat, lon, p["lat"], p["lon"]) <= NEAR_KM)
    return count

def wishes(c, leg, pins):
    """Wunschorte fuer die Etappen-Karte der Favoriten: alle in der Region der Etappe oder bis WISH_KM um einen
    Favoriten. Ergaenzt in beiden Richtungen die Luftlinie: am Ort zu den Favoriten, am Haus zu den Wunschorten."""
    if not pins:
        return []
    reg = json.loads(leg.get("region") or "null")
    bbox = reg["bbox"] if reg and reg.get("loc") == leg["location"] else None
    out = []
    for p in c.execute("SELECT id,name,category,lat,lon FROM places WHERE status='wish' ORDER BY name").fetchall():
        dist = sorted(((km(h["lat"], h["lon"], p["lat"], p["lon"]), h) for h in pins), key=lambda x: x[0])
        if dist[0][0] > WISH_KM and not (bbox and in_bbox(p["lat"], p["lon"], bbox)):
            continue
        cat_name, color = CATEGORIES[p["category"]]
        out.append(dict(id=p["id"], name=p["name"], lat=p["lat"], lon=p["lon"], cat=cat_name, color=color,
                        homes=[dict(km=round(d), title=h["title"], n=h["n"]) for d, h in dist[:5]]))
        for d, h in dist:
            h.setdefault("wishes", []).append(dict(km=round(d), name=p["name"]))
    for h in pins:
        h.get("wishes", []).sort(key=lambda w: w["km"])
    return out

def for_leg(c, leg_id):
    found = _places(c)
    return [dict(id=h["id"], title=h["title"], places=best(h, found)) for h in homes(c, leg_id)]

# ---------------------------------------------------------------- KI-Bewertung

PROMPT = """Du hilfst bei der Urlaubsplanung in Schweden. Über die Reisenden:
{profile}

Bewerte jeden Ort danach, wie gut er zu diesen Reisenden passt:
3 = lohnt sich sehr (dafür fährt man gern los), 2 = ganz nett (wenn man in der Nähe ist), 1 = eher nicht.
Antworte NUR mit JSON: {{"orte": [{{"id": 1, "stufe": 3, "satz": "ein kurzer Satz auf Deutsch, warum"}}]}}
Regeln: Stütze den Satz auf die Angaben unten oder auf sicheres Wissen. Erfinde nichts (keine Öffnungszeiten,
Preise, Angebote). Weißt du wenig über den Ort, gib Stufe 2 und sag knapp, was er laut Angaben ist.

{data}"""

def _describe(c, p):
    texts = c.execute("SELECT text FROM place_sources WHERE place_id=? AND text IS NOT NULL "
                      "ORDER BY lang!='de', lang!='en', length(text) DESC LIMIT 1", (p["id"],)).fetchone()
    d = p["data"]
    facts = "".join(f"; {label}: {d[k]}" for k, label in (("length_km", "Länge km"), ("trail_km", "Wege km"), ("area_ha", "Fläche ha")) if d.get(k))
    text = re.sub(r"\s+", " ", texts["text"])[:400] if texts else ""
    return f"{p['name']} ({p['kind'] or p['category']}{facts}) {text}".strip()

def parse(content):
    m = re.search(r"\{.*\}", content or "", re.S)
    if not m:
        raise ValueError("keine JSON-Antwort")
    out = {}
    for o in json.loads(m.group(0))["orte"]:
        try:
            if int(o["stufe"]) in STUFEN:
                out[int(o["id"])] = dict(stufe=int(o["stufe"]), satz=str(o.get("satz") or "").strip()[:240])
        except (KeyError, TypeError, ValueError):
            continue
    if not out:
        raise ValueError("keine Bewertungen in der Antwort")
    return out

def todo(c):
    """Kandidaten ohne aktuelle Bewertung: [(id, Beschreibung, Hash)]."""
    found, who = _places(c), profile()
    cand = {p["id"]: p for h in homes(c) for _, p in candidates(h, found)}
    out = []
    for p in sorted(cand.values(), key=lambda p: -(p["score"] or 0)):
        text = _describe(c, p)
        h = hashlib.sha1(f"{VERSION}|{who}|{text}".encode()).hexdigest()[:16]
        if (p["ai"] or {}).get("hash") != h:
            out.append((p["id"], text, h))
    return out

def run(status):
    """Offene Kandidaten bewerten lassen. Liefert (versucht, ok, erster Fehler)."""
    cfg = ai.config()
    if not ai.enabled(cfg):
        return 0, 0, None
    with db.conn() as c:
        rows = todo(c)[:MAX_PER_RUN]
    tried = ok = 0
    err = None
    with httpx.Client(timeout=180) as client:
        for i in range(0, len(rows), BATCH):
            part = rows[i:i + BATCH]
            status["step"] = f"KI bewertet Orte {i + len(part)}/{len(rows)}"
            tried += len(part)
            try:
                data = "\n".join(f"id {pid}: {text}" for pid, text, _ in part)
                res, model = ai.ask_json(cfg, PROMPT.format(profile=profile(), data=data), client, parse)
                with db.conn() as c:
                    for pid, _, h in part:
                        if pid in res:
                            c.execute("UPDATE places SET ai=? WHERE id=?",
                                      (json.dumps({**res[pid], "hash": h, "model": model}, ensure_ascii=False), pid))
                            ok += 1
            except Exception as e:
                err = err or str(e)[:500]
                log.warning("KI-Bewertung der Orte fehlgeschlagen: %s", e)
                if i >= 2 * BATCH and ok == 0:
                    break
            time.sleep(ai.PAUSE)
    if tried > ok:
        err = f"{tried - ok} von {tried} ohne Bewertung" + (f", z. B. {err}" if err else "")
    return tried, ok, err
