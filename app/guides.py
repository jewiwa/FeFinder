"""Gekaufte Reisefuehrer als PDF: Text seitenweise lesen, KI zieht Orte heraus (extract.py), Orte auf die Karte.

Die PDFs bleiben unter DATA_DIR/guides; an den KI-Anbieter geht der Text. Dafuer kann unter /settings ein eigenes
Modell eingestellt werden. Orte ohne sichere Koordinate landen in guide_unclear und werden auf /reisefuehrer von
Hand gesetzt. Abschnitte werden einzeln gespeichert (guides.done), ein Abbruch setzt dort fort."""
import json, logging, os, time
import httpx
from pypdf import PdfReader
from . import ai, db, extract
from .places import rescore

log = logging.getLogger("guides")
DIR = os.path.join(db.DATA_DIR, "guides")
CHUNK = 9000          # Zeichen je KI-Anfrage
WAITS = (30, 90)      # Sekunden vor neuem Versuch
MAX_BYTES = 150 * 1024 * 1024

def path(gid):
    return os.path.join(DIR, f"{int(gid)}.pdf")

def config():
    """KI-Einstellungen; eigene Modelle fuer PDFs, falls gesetzt."""
    cfg = ai.config()
    own = db.get_settings("ai.pdf_models").get("ai.pdf_models") or ""
    models = [m.strip() for m in own.splitlines() if m.strip()]
    return {**cfg, "models": models} if models else cfg

def add(name, stream):
    """Upload speichern. Liefert die ID; wirft ValueError bei ungeeigneter Datei."""
    os.makedirs(DIR, exist_ok=True)
    with db.conn() as c:
        gid = c.execute("INSERT INTO guides(name) VALUES(?)", (name[:120] or "Reiseführer",)).lastrowid
    try:
        size = 0
        with open(path(gid), "wb") as f:
            while chunk := stream.read(1 << 20):
                size += len(chunk)
                if size > MAX_BYTES:
                    raise ValueError("Datei ist größer als 150 MB")
                f.write(chunk)
        reader = PdfReader(path(gid))
        if reader.is_encrypted and not reader.decrypt(""):
            raise ValueError("PDF ist mit einem Passwort geschützt")
        pages = len(reader.pages)
    except Exception as e:
        remove(gid)
        raise ValueError(str(e) if isinstance(e, ValueError) else f"Keine lesbare PDF-Datei ({type(e).__name__})")
    with db.conn() as c:
        c.execute("UPDATE guides SET pages=? WHERE id=?", (pages, gid))
    return gid

def chunks(reader):
    """Seiten zu Abschnitten buendeln. Liefert (Liste (Text, letzte Seite), Zahl der Seiten ohne Text)."""
    out, cur, empty = [], "", 0
    for i, page in enumerate(reader.pages, 1):
        text = " ".join((page.extract_text() or "").split())
        if len(text) < 40:
            empty += 1
            continue
        cur += f"\n[Seite {i}]\n{text[:CHUNK]}"
        if len(cur) >= CHUNK:
            out.append((cur, i))
            cur = ""
    if cur:
        out.append((cur, len(reader.pages)))
    return out, empty

def _set(gid, **vals):
    with db.conn() as c:
        c.execute(f"UPDATE guides SET {', '.join(k + '=?' for k in vals)} WHERE id=?", (*vals.values(), gid))

def process(gid, status):
    with db.conn() as c:
        g = c.execute("SELECT * FROM guides WHERE id=?", (gid,)).fetchone()
    if not g:
        return
    cfg = config()
    if not ai.enabled(cfg):
        return _set(gid, note="Erst unter Einstellungen die KI-Auswertung einrichten, dann „Auswerten“.")
    parts, empty = chunks(PdfReader(path(gid)))
    if not parts:
        return _set(gid, note="Kein Text gefunden – vermutlich ein Scan. Scans werden noch nicht unterstützt.")
    reader_note = f"{empty} Seiten ohne Text (Bilder oder Scan). " if empty else ""
    with httpx.Client(timeout=240) as client:
        for n, (text, _) in enumerate(parts, 1):
            if n <= (g["done"] or 0):
                continue
            status["step"] = f"Reiseführer: Abschnitt {n}/{len(parts)}"
            for attempt in range(len(WAITS) + 1):
                try:
                    found, _m = ai.ask_json(cfg, extract.prompt("Seiten aus einem Reiseführer", text), client, extract.parse)
                    break
                except Exception as e:   # oft nur das Minutenlimit kostenloser Modelle → warten und nochmal
                    log.warning("Reisefuehrer %s Abschnitt %s: %s", gid, n, e)
                    found, err = None, e
                    if attempt < len(WAITS):
                        status["step"] = f"Reiseführer: Abschnitt {n}/{len(parts)}, warte auf die KI"
                        time.sleep(WAITS[attempt])
            if found is None:   # nicht ueberspringen, sonst fehlen diese Seiten fuer immer
                _set(gid, parts=len(parts), note=f"Abgebrochen bei Abschnitt {n}: {str(err)[:300]} – „Auswerten“ setzt dort fort.")
                break
            for item in found:
                where = f"PDF-S. {item['page']}: " if item["page"] else ""
                item["text"] = where + item["text"]
                try:
                    pos = extract.locate_place(item)
                except Exception as e:   # OpenStreetMap nicht erreichbar → von Hand setzen
                    log.warning("Reisefuehrer: %s nicht verortet: %s", item["name"], e)
                    pos = None
                if pos:
                    extract.save_place(item, pos, f"Reiseführer: {g['name']}", f"guide{gid}#{item['name']}")
                else:
                    with db.conn() as c:
                        c.execute("INSERT OR IGNORE INTO guide_unclear(guide_id,name,town,category,text) VALUES(?,?,?,?,?)",
                                  (gid, item["name"], item["town"], item["category"], item["text"]))
            _set(gid, done=n, parts=len(parts), note=reader_note + f"{n} von {len(parts)} Abschnitten ausgewertet.")
            time.sleep(ai.PAUSE)
    with db.conn() as c:
        rescore(c)

def listing(c):
    out = []
    for g in c.execute("SELECT * FROM guides ORDER BY id DESC"):
        g = dict(g)
        g["found"] = c.execute("SELECT COUNT(DISTINCT place_id) FROM place_sources WHERE external_id LIKE ?", (f"guide{g['id']}#%",)).fetchone()[0]
        g["unclear"] = [dict(r) for r in c.execute("SELECT * FROM guide_unclear WHERE guide_id=? ORDER BY name", (g["id"],))]
        g["complete"] = bool(g["parts"]) and g["done"] >= g["parts"]
        out.append(g)
    return out

def assign(uid, lat, lon):
    """Unklaren Ort von Hand setzen."""
    with db.conn() as c:
        u = c.execute("SELECT u.*, g.name guide FROM guide_unclear u JOIN guides g ON g.id=u.guide_id WHERE u.id=?", (uid,)).fetchone()
    if not u:
        return False
    extract.save_place(dict(name=u["name"], text=u["text"]), dict(lat=lat, lon=lon, category=u["category"]),
                       f"Reiseführer: {u['guide']}", f"guide{u['guide_id']}#{u['name']}")
    drop(uid)
    with db.conn() as c:
        rescore(c)
    return True

def drop(uid):
    with db.conn() as c:
        c.execute("DELETE FROM guide_unclear WHERE id=?", (uid,))

def remove(gid):
    """PDF und seine Angaben loeschen. Orte, die nur daher stammen und unbewertet sind, verschwinden mit."""
    with db.conn() as c:
        ids = [r[0] for r in c.execute("SELECT place_id FROM place_sources WHERE external_id LIKE ?", (f"guide{int(gid)}#%",))]
        c.execute("DELETE FROM place_sources WHERE external_id LIKE ?", (f"guide{int(gid)}#%",))
        for pid in ids:
            c.execute("DELETE FROM places WHERE id=? AND status='new' AND NOT EXISTS (SELECT 1 FROM place_sources WHERE place_id=?)", (pid, pid))
        c.execute("DELETE FROM guides WHERE id=?", (gid,))
        rescore(c)
    if os.path.exists(path(gid)):
        os.remove(path(gid))
