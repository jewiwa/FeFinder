"""Orte und Attraktionen: gemeinsame Datenbank fuer alle Quellen (place_sources.py, spaeter Research-Agent und PDFs).

Tabelle places = ein Ort (Pin), place_sources = was eine Quelle dazu sagt (Text, Link). Gleicher Ort aus mehreren
Quellen wird zusammengefuehrt: gleiche Wikidata-ID oder gleicher Name in der Naehe. Orte haengen nicht an einer Etappe;
die Etappe bestimmt nur den Ausschnitt (legs.region). `status` (new/wish/rejected) aendert nur der Nutzer, nie ein Lauf.
Jede Quelle laeuft je Etappe hoechstens alle REFRESH_DAYS; fehlgeschlagene beim naechsten Suchlauf erneut."""
import json, logging, math
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from . import db
from .place_sources import SOURCES, CATEGORIES, in_bbox, locate, simple

log = logging.getLogger("places")
REFRESH_DAYS = 30
VERSIONS = {"OpenStreetMap": 2, "Wanderwege": 2}   # erhoehen, wenn eine Quelle mehr abfragt → sofort neu laden

def km(lat1, lon1, lat2, lon2):
    return math.hypot((lat1 - lat2) * 110.6, (lon1 - lon2) * 111.3 * math.cos(math.radians((lat1 + lat2) / 2)))

def region(leg):
    """Kartenausschnitt der Etappe; neu bestimmt, wenn sich der Ort der Etappe geaendert hat."""
    reg = json.loads(leg.get("region") or "null")
    if reg and reg["loc"] == leg["location"]:
        return reg
    reg = locate(leg["location"])
    with db.conn() as c:
        c.execute("UPDATE legs SET region=? WHERE id=?", (json.dumps(reg, ensure_ascii=False), leg["id"]))
    return reg

class Store:
    """Alle Orte im Speicher, damit das Zusammenfuehren ohne tausende Abfragen geht."""
    SAME = [{"natur", "baden"}, {"sehen", "familie"}]

    def __init__(self, c):
        self.places = {r["id"]: self._unpack(r) for r in c.execute("SELECT * FROM places")}
        self.sources = {(r["source"], r["external_id"]): r["place_id"] for r in c.execute("SELECT source,external_id,place_id FROM place_sources")}
        self.by_wd = {p["wikidata"]: p for p in self.places.values() if p["wikidata"]}
        self.by_name = defaultdict(list)
        for p in self.places.values():
            for n in p["names"]:
                self.by_name[n].append(p)

    @staticmethod
    def _unpack(r):
        return {**dict(r), "names": json.loads(r["names"] or "[]"), "data": json.loads(r["data"] or "{}")}

    def match(self, it):
        pid = self.sources.get((it["source"], it["external_id"]))
        if pid:
            return self.places[pid]
        wd = it.get("wikidata")
        if wd and wd in self.by_wd:
            return self.by_wd[wd]
        best = None
        for n in it["names"]:
            for p in self.by_name.get(n, []):
                if wd and p["wikidata"]:   # beide eindeutig bekannt und verschieden
                    continue
                if p["category"] != it["category"] and not any({p["category"], it["category"]} <= s for s in self.SAME):
                    continue
                # Grosse Gebiete: Mittelpunkte der Quellen liegen kilometerweit auseinander
                ha = max(p["data"].get("area_ha") or 0, it["data"].get("area_ha") or 0)
                limit = max(3 if it["category"] != "wandern" else 12, 1.2 * math.sqrt(ha / 100))
                d = km(p["lat"], p["lon"], it["lat"], it["lon"])
                if d <= limit and (best is None or d < best[0]):
                    best = (d, p)
        return best and best[1]

    def save(self, c, it):
        """Ort anlegen oder ergaenzen. Liefert True, wenn er neu ist. Bekannte Felder und status bleiben."""
        it = {**it, "names": list(dict.fromkeys(simple(n) for n in it.get("names") or [it["name"]])),
              "data": {k: v for k, v in (it.get("data") or {}).items() if v not in (None, {}, "")}}
        p, new = self.match(it), False
        if not p:
            new = True
            cur = c.execute("INSERT INTO places(name,category,kind,lat,lon) VALUES(?,?,?,?,?)",
                            (it["name"], it["category"], it.get("kind"), it["lat"], it["lon"]))
            p = dict(id=cur.lastrowid, name=it["name"], category=it["category"], kind=it.get("kind"), lat=it["lat"], lon=it["lon"],
                     wikidata=None, image=None, names=[], data={}, status="new")
            self.places[p["id"]] = p
        for n in it["names"]:
            if n not in p["names"]:
                p["names"].append(n)
                self.by_name[n].append(p)
        if it.get("wikidata") and not p["wikidata"]:
            p["wikidata"] = it["wikidata"]
            self.by_wd[it["wikidata"]] = p
        p["image"] = p["image"] or it.get("image")
        same = self.sources.get((it["source"], it["external_id"])) == p["id"]
        p["data"] = {**p["data"], **it["data"]} if same or new else {**it["data"], **p["data"]}
        self.sources[(it["source"], it["external_id"])] = p["id"]
        c.execute("UPDATE places SET names=?, wikidata=?, image=?, data=?, updated=CURRENT_TIMESTAMP WHERE id=?",
                  (json.dumps(p["names"], ensure_ascii=False), p["wikidata"], p["image"], json.dumps(p["data"], ensure_ascii=False), p["id"]))
        c.execute("""INSERT INTO place_sources(place_id,source,external_id,url,text,lang) VALUES(?,?,?,?,?,?)
                     ON CONFLICT(source,external_id) DO UPDATE SET url=excluded.url, text=excluded.text, lang=excluded.lang,
                     updated=CURRENT_TIMESTAMP""",
                  (p["id"], it["source"], it["external_id"], it.get("url"), it.get("text"), it.get("lang") if it.get("text") else None))
        return new

BONUS = {"familie": 15, "wandern": 15, "kajak": 12, "baden": 12, "natur": 10, "sehen": 5}
KIND_BONUS = {"Nationalpark": 25, "Welterbe": 20, "Wasserfall": 18, "Zoo / Tierpark": 15, "Freizeitpark": 25, "Kletterpark": 10, "Museum": 5, "Slipanlage": -8, "Aussichtspunkt": 6,
              "Kirche": -12, "See": -5}

def score(p, sources):
    """Rang fuer die Karte: Bekanntheit (Wikipedia-Sprachen), Zahl der Quellen, Kategorie, Groesse, Wege."""
    d = p["data"]
    s = min(12 * math.log2(1 + (d.get("links") or 0)), 25 if p["category"] == "stadt" else 55)
    voices = {x.split(" ")[0] for x in sources} - {"Wikidata", "Wikipedia"}   # beides steckt schon in links
    s += 15 * ("Wikivoyage" in voices) + 20 * ("Reiseführer:" in voices) + 12 * ("Web" in voices) + 8 * max(len(voices) - 1, 0) + (8 if p["image"] else 0)
    s += BONUS.get(p["category"], 0) + KIND_BONUS.get(p["kind"], 0)
    s += min(4 * math.log10(1 + (d.get("area_ha") or 0)), 16)
    s += min(3 * math.log2(1 + (d.get("length_km") or d.get("trail_km") or 0)), 15)
    return round(s, 1)

def rescore(c):
    src = defaultdict(set)
    for r in c.execute("SELECT place_id, source FROM place_sources"):
        src[r["place_id"]].add(r["source"])
    for r in c.execute("SELECT * FROM places").fetchall():
        p = Store._unpack(r)
        c.execute("UPDATE places SET score=? WHERE id=?", (score(p, src[p["id"]]), p["id"]))

def _due(key, loc, force, version):
    if force:
        return True
    last = json.loads(db.get_settings(key).get(key) or "null")
    return not last or last["loc"] != loc or last.get("v", 1) != version or last["at"] < (datetime.now(timezone.utc) - timedelta(days=REFRESH_DAYS)).isoformat()

def _log(name, leg_id, found, new, err):
    with db.conn() as c:
        c.execute("INSERT INTO runs(source,leg_id,found,new,error) VALUES(?,?,?,?,?)", (f"Orte: {name}", leg_id, found, new, err))

def run(status, force=False):
    """Alle faelligen Quellen fuer alle aktiven Etappen. Jede Quelle fuer sich: Ein Ausfall stoppt die anderen nicht."""
    with db.conn() as c:
        legs = [dict(r) for r in c.execute("SELECT * FROM legs WHERE active=1")]
    with db.conn() as c:
        rescore(c)   # geaenderte Gewichtung auch ohne neue Daten uebernehmen
    changed = False
    for leg in legs:
        try:
            status["step"] = f"Orte: Region {leg['name']}"
            reg = region(leg)
        except Exception as e:
            log.warning("Region fuer %s nicht bestimmbar: %s", leg["name"], e)
            _log("Region", leg["id"], 0, 0, str(e))
            continue
        for name, fn in SOURCES:
            key = f"places.{leg['id']}.{name}"
            if not _due(key, leg["location"], force, VERSIONS.get(name, 1)):
                continue
            found = new = 0
            err = None
            with db.conn() as c:
                store = Store(c)
            ctx = dict(places=[p for p in store.places.values() if p["wikidata"]], more=False, trail_km={},
                       known={k: (store.places[v]["lat"], store.places[v]["lon"]) for k, v in store.sources.items()},
                       by_wikidata={k: (p["lat"], p["lon"]) for k, p in store.by_wd.items()})
            batch = []
            def flush():   # kurze Schreibvorgaenge, damit die Oberflaeche waehrend des Laufs nicht blockiert
                nonlocal new
                with db.conn() as c:
                    new += sum(store.save(c, it) for it in batch)
                batch.clear()
            try:
                for it in fn(reg, ctx):
                    batch.append(it)
                    found += 1
                    status["step"] = f"Orte: {name} – {found} gefunden"
                    if len(batch) >= 25:
                        flush()
            except Exception as e:
                err = str(e) or type(e).__name__
                log.warning("Orte-Quelle %s fuer %s fehlgeschlagen: %s", name, leg["name"], e)
            flush()
            if ctx["trail_km"]:   # Wege im Schutzgebiet: am Naturreservat vermerken
                with db.conn() as c:
                    for nvr, length in ctx["trail_km"].items():
                        p = store.places.get(store.sources.get(("Naturvårdsverket", nvr)))
                        if p and length >= .5:
                            p["data"]["trail_km"] = round(length, 1)
                            c.execute("UPDATE places SET data=? WHERE id=?", (json.dumps(p["data"], ensure_ascii=False), p["id"]))
            changed = changed or bool(found)
            if not err and not ctx["more"]:
                db.set_settings({key: json.dumps(dict(loc=leg["location"], at=datetime.now(timezone.utc).isoformat(), v=VERSIONS.get(name, 1)))})
            _log(name, leg["id"], found, new, err)
    if changed:
        with db.conn() as c:
            rescore(c)

# ---------------------------------------------------------------- Anzeige

def pins(c, bbox):
    """Orte im Ausschnitt fuer die Karte (ohne Texte), beste zuerst. Abgelehnte fehlen."""
    s, w, n, e = bbox
    return [dict(id=r["id"], name=r["name"], cat=r["category"], kind=r["kind"], lat=round(r["lat"], 5), lon=round(r["lon"], 5),
                 score=r["score"] or 0, wish=r["status"] == "wish")
            for r in c.execute("SELECT * FROM places WHERE status!='rejected' AND lat BETWEEN ? AND ? AND lon BETWEEN ? AND ? "
                               "ORDER BY status='wish' DESC, score DESC", (s, n, w, e))]

LANG_RANK = {"de": 0, "en": 1, "sv": 2}
SOURCE_RANK = {"Web": 1, "Wikipedia": 0, "Wikivoyage": 1, "Naturvårdsverket": 2, "Naturvårdsverket Wege": 3, "OpenStreetMap": 4, "Wikidata": 5}

def detail(c, pid):
    """Ein Ort mit allen Quellen; Texte: deutsch vor englisch vor schwedisch, Wikidata-Kurztext nur, wenn sonst nichts da ist."""
    r = c.execute("SELECT * FROM places WHERE id=?", (pid,)).fetchone()
    if not r:
        return None
    p = Store._unpack(r)
    src = [dict(x) for x in c.execute("SELECT source,url,text,lang FROM place_sources WHERE place_id=?", (pid,))]
    src.sort(key=lambda x: (SOURCE_RANK.get(x["source"], -1 if x["source"].startswith("Reiseführer:") else 9), LANG_RANK.get(x["lang"], 3)))
    texts = [x for x in src if x["text"] and x["source"] != "Wikidata"]
    texts.sort(key=lambda x: (not x["source"].startswith("Reiseführer:"), LANG_RANK.get(x["lang"], 3)))
    d, facts = p["data"], []
    rating = json.loads(p.get("ai") or "null")
    num = lambda v: f"{v:,.0f}".replace(",", ".") if v >= 10 else f"{v:.1f}".replace(".", ",")
    if d.get("length_km"):
        facts.append(f"{num(d['length_km'])} km lang")
    if d.get("trail_km"):
        facts.append(f"{num(d['trail_km'])} km Wege im Gebiet")
    if d.get("area_ha"):
        facts.append(f"{num(d['area_ha'] / 100)} km² groß" if d["area_ha"] >= 100 else f"{num(d['area_ha'])} ha groß")
    if d.get("area"):
        facts.append(f"in {d['area']}")
    if d.get("hours"):
        facts.append(f"Öffnungszeiten: {d['hours']}")
    web = d.get("website") if str(d.get("website") or "").startswith(("http://", "https://")) else None
    return dict(id=p["id"], name=p["name"], cat=p["category"], cat_name=CATEGORIES[p["category"]][0], kind=p["kind"], lat=p["lat"],
                lon=p["lon"], status=p["status"], image=p["image"], facts=facts, website=web,
                texts=texts or [x for x in src if x["text"]], rating=rating,
                sources=[dict(source=x["source"], url=x["url"]) for x in src])
