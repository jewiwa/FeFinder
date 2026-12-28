"""Verfuegbarkeit der Favoriten bei jedem Suchlauf und zusaetzlich alle 24 h neu pruefen.

Fuer jedes gemerkte Haus (und seine Duplikate bei anderen Portalen) fragt das jeweilige Portal:
- Ist der Etappenzeitraum noch buchbar? Nein → "vergeben" (Favoriten-Seite: ausgegraut, rot durchgestrichen).
- Wie viele der Nachbarwochen (gleiche Laenge, um 1–4 Wochen verschoben, gleicher Wochentag) sind noch frei?
  Mind. 75 % belegt → Warnung "Fast ausgebucht". Nur ein Anhaltspunkt: "nicht buchbar" kann auch
  Mindestaufenthalt oder ein noch nicht freigegebener Kalender sein.
Ergebnis als JSON in der Spalte avail. Die Spalte taken (1/0) ist die Hand-Korrektur und gewinnt immer."""
import json, logging
from datetime import date, datetime, timedelta, timezone
from . import db
from .scrapers import SCRAPERS
from .scrapers.base import Scraper

log = logging.getLogger("availability")

SHIFTS = (-28, -21, -14, -7, 7, 14, 21, 28)   # Nachbarwochen in Tagen
MAX_PER_RUN = 60
BUSY = 0.75

def windows(leg):
    """Etappenzeitraum zuerst, dann die Nachbarwochen, soweit nicht in der Vergangenheit."""
    a, b = date.fromisoformat(leg["checkin"]), date.fromisoformat(leg["checkout"])
    out = [(a.isoformat(), b.isoformat())]
    for s in SHIFTS:
        if a + timedelta(s) > date.today():
            out.append(((a + timedelta(s)).isoformat(), (b + timedelta(s)).isoformat()))
    return out

def summarize(results):
    """results[0] = Etappenzeitraum, Rest = Nachbarwochen."""
    free, around = results[0], [r for r in results[1:] if r is not None]
    booked = sum(1 for r in around if r is False)
    return dict(free=free, known=len(around), booked=booked, weeks=len(results) - 1,
                busy=len(around) >= 4 and booked / len(around) >= BUSY,
                checked=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"))

def run(status=None):
    """Liefert (geprueft, vergeben, erster Fehler)."""
    by_name = {s.name: s for s in SCRAPERS}
    with db.conn() as c:
        rows = [dict(r) for r in c.execute(
            "SELECT l.*, g.checkin, g.checkout, g.guests FROM listings l JOIN legs g ON g.id=l.leg_id "
            "WHERE l.status='liked' OR l.dup_of IN (SELECT id FROM listings WHERE status='liked') "
            "ORDER BY json_extract(l.avail, '$.checked'), l.id LIMIT ?", (MAX_PER_RUN,))]
    checked = taken = 0
    err = None
    for i, r in enumerate(rows, 1):
        s = by_name.get(r["source"])
        if not s or type(s).availability is Scraper.availability:
            continue
        if status is not None:
            status["step"] = f"Verfügbarkeit {i}/{len(rows)} ({r['source']})"
        try:
            res = s.availability(r, windows(r), r["guests"])
        except Exception as e:
            err = err or f"{r['source']}/{r['external_id']}: {e}"
            log.warning("Verfuegbarkeit %s/%s fehlgeschlagen: %s", r["source"], r["external_id"], e)
            continue
        if res is None:
            continue
        a = summarize(res)
        with db.conn() as c:
            c.execute("UPDATE listings SET avail=? WHERE id=?", (json.dumps(a), r["id"]))
        checked += 1
        taken += a["free"] is False
    return checked, taken, err

def state(row):
    """Fuer die Anzeige: (vergeben?, avail-dict). Hand-Korrektur (taken) vor automatischer Pruefung."""
    a = row.get("avail")
    a = json.loads(a) if isinstance(a, str) else a   # roh aus der DB oder schon aufbereitet
    if row.get("taken") is not None:
        return bool(row["taken"]), a
    return bool(a and a.get("free") is False), a
