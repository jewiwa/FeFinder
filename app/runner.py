import logging, threading
from datetime import datetime, timedelta, timezone
from . import db, dedupe, geo, availability, ai, places, nearby, research, guides
from .scrapers import SCRAPERS
from .scrapers.base import Scraper

log = logging.getLogger("runner")

_lock = threading.Lock()
status = {"running": False, "step": ""}   # fuer die Anzeige unter /legs

def run_all():
    _locked(_run)

def run_scheduled():
    """Geplanter Suchlauf: wartet, falls gerade etwas anderes laeuft, statt bis zum naechsten Termin auszufallen."""
    _locked(_run, wait=True)

def run_availability_if_due(hours):
    """Favoriten auf Verfuegbarkeit pruefen, wenn die letzte Pruefung (auch die im Suchlauf) `hours` her ist."""
    def job():
        with db.conn() as c:   # erst mit Sperre lesen: ein laufender Suchlauf prueft selbst
            last = c.execute("SELECT MAX(started) FROM runs WHERE source='Verfügbarkeit'").fetchone()[0]
        if not last or datetime.now(timezone.utc) - datetime.fromisoformat(last).replace(tzinfo=timezone.utc) >= timedelta(hours=hours):
            _availability()
    _locked(job, wait=True)

def run_places():
    """Nur die Orte-Suche (Knopf auf /entdecken), auch wenn die Daten noch frisch sind."""
    def job():
        places.run(status, force=True)
        _rank()
    _locked(job)

def run_research():
    """Web-Recherche sofort (Knopf auf /entdecken), danach neue Orte bewerten."""
    def job():
        _research(force=True)
        _rank()
    _locked(job)

def run_guide(gid):
    """Ein PDF auswerten. Wartet, falls gerade ein anderer Lauf aktiv ist."""
    with _lock:
        status.update(running=True, step="Reiseführer")
        try:
            guides.process(gid, status)
            _rank()
        finally:
            status.update(running=False, step="")

def _research(force=False):
    try:
        res = research.run(status, force)
    except Exception as e:
        res = (0, 0, str(e))
        log.warning("Web-Recherche fehlgeschlagen: %s", e)
    if res:
        with db.conn() as c:
            c.execute("INSERT INTO runs(source,leg_id,found,new,error) VALUES(?,?,?,?,?)", ("Orte: Web-Recherche", None, *res))

def run_rank():
    """Nur die KI-Bewertung der Orte rund um die Favoriten (Knopf auf /entdecken)."""
    _locked(_rank)

def _rank():
    try:
        tried, ok, err = nearby.run(status)
    except Exception as e:
        tried, ok, err = 0, 0, str(e)
        log.warning("KI-Bewertung der Orte fehlgeschlagen: %s", e)
    if tried or err:
        with db.conn() as c:
            c.execute("INSERT INTO runs(source,leg_id,found,new,error) VALUES(?,?,?,?,?)",
                      ("Orte: KI-Bewertung", None, tried, ok, err))

def _locked(job, wait=False):
    """Ein Lauf zur Zeit: Laeuft schon einer, passiert nichts (wait=True: warten, bis er fertig ist)."""
    if not _lock.acquire(blocking=wait):
        return
    status.update(running=True, step="")
    try:
        job()
    finally:
        status.update(running=False, step="")
        _lock.release()

MAX_DETAILS = 250   # Detailseiten pro Lauf (je 2 s Pause); Rest folgt beim naechsten Lauf

def _run():
    with db.conn() as c:
        legs = [dict(r) for r in c.execute("SELECT * FROM legs WHERE active=1")]
    for leg in legs:
        for s in SCRAPERS:
            found = new = 0
            err = None
            status["step"] = f"{s.name} – {leg['name']}"
            try:
                results = s.search(leg)
                with db.conn() as c:
                    for l in results:
                        found += 1
                        new += db.upsert_listing(c, leg["id"], l)
            except Exception as e:
                err = str(e)
                log.warning("%s für %s fehlgeschlagen: %s", s.name, leg["name"], e)
            with db.conn() as c:
                c.execute("INSERT INTO runs(source,leg_id,found,new,error) VALUES(?,?,?,?,?)",
                          (s.name, leg["id"], found, new, err))
    _fetch_details()
    _dedupe()
    _geo()
    _ai()
    try:
        places.run(status)
    except Exception as e:
        log.exception("Orte-Suche fehlgeschlagen: %s", e)
    _research()
    _rank()
    _availability()

def _dedupe():
    err = None
    pairs = dups = 0
    try:
        pairs, dups = dedupe.run(status)
    except Exception as e:
        err = str(e)
        log.warning("Duplikatsuche fehlgeschlagen: %s", e)
    with db.conn() as c:
        c.execute("INSERT INTO runs(source,leg_id,found,new,error) VALUES(?,?,?,?,?)",
                  ("Duplikate", None, pairs, dups, err))

def _geo():
    """Entfernung zu See und Supermarkt aus OpenStreetMap (nur einmal pro Haus)."""
    try:
        tried, ok, err = geo.run(status)
    except Exception as e:
        tried, ok, err = 0, 0, str(e)
        log.warning("OpenStreetMap-Abfrage fehlgeschlagen: %s", e)
    if tried or err:
        with db.conn() as c:
            c.execute("INSERT INTO runs(source,leg_id,found,new,error) VALUES(?,?,?,?,?)",
                      ("OpenStreetMap", None, tried, ok, err))

def _ai():
    """Optionale KI-Auswertung (nur wenn unter /settings bzw. per Umgebungsvariablen eingerichtet), einmal pro Haus bzw. bei geaenderten Daten."""
    try:
        tried, ok, err = ai.run(status)
    except Exception as e:
        tried, ok, err = 0, 0, str(e)
        log.warning("KI-Auswertung fehlgeschlagen: %s", e)
    if tried or err:
        with db.conn() as c:
            c.execute("INSERT INTO runs(source,leg_id,found,new,error) VALUES(?,?,?,?,?)",
                      ("KI", None, tried, ok, err))

def _availability():
    """Favoriten: noch frei im Etappenzeitraum? Wie voll sind die Wochen drumherum?"""
    try:
        checked, taken, err = availability.run(status)
    except Exception as e:
        checked, taken, err = 0, 0, str(e)
        log.warning("Verfuegbarkeitspruefung fehlgeschlagen: %s", e)
    if checked or err:
        with db.conn() as c:
            c.execute("INSERT INTO runs(source,leg_id,found,new,error) VALUES(?,?,?,?,?)",
                      ("Verfügbarkeit", None, checked, taken, err))

def _fetch_details():
    """Fuer neue und gemerkte Listings ohne Details die Detailseite laden (alle Bilder, Beschreibung,
    Eckdaten, Bewertungen). Abgelehnte werden nie mehr angezeigt und deshalb uebersprungen.
    Details von vor Dez 2026 ohne Schluessel "reviews" werden einmal nachgeladen."""
    by_name = {s.name: s for s in SCRAPERS}
    with db.conn() as c:
        rows = [dict(r) for r in c.execute(
            "SELECT * FROM listings WHERE (details IS NULL OR details NOT LIKE '%\"reviews\":%') AND status!='rejected' "
            "ORDER BY details IS NULL DESC, status='liked' DESC, rating DESC")]
    has_details = {n for n, s in by_name.items() if type(s).details is not Scraper.details}
    rows = [r for r in rows if r["source"] in has_details][:MAX_DETAILS]
    stats = {}   # source -> [versucht, ok, erster Fehler]
    for i, r in enumerate(rows, 1):
        st = stats.setdefault(r["source"], [0, 0, None])
        st[0] += 1
        status["step"] = f"Details {i}/{len(rows)} ({r['source']})"
        try:
            d = by_name[r["source"]].details(r)
            if d:
                with db.conn() as c:
                    db.save_details(c, r["id"], d)
                st[1] += 1
        except Exception as e:
            st[2] = st[2] or f"{r['external_id']}: {e}"
            log.warning("Details %s/%s fehlgeschlagen: %s", r["source"], r["external_id"], e)
    with db.conn() as c:
        for src, (tried, ok, err) in stats.items():
            if err:
                err = f"{tried - ok} von {tried} Detailseiten fehlgeschlagen, z. B. {err}"
            c.execute("INSERT INTO runs(source,leg_id,found,new,error) VALUES(?,?,?,?,?)",
                      (f"{src} (Details)", None, tried, ok, err))
