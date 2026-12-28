import os, json
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from fastapi import FastAPI, Request, Form, File, UploadFile
from fastapi.responses import RedirectResponse, JSONResponse
from fastapi.templating import Jinja2Templates
from fastapi.staticfiles import StaticFiles
from apscheduler.schedulers.background import BackgroundScheduler
from datetime import date
from . import db, runner, tags, availability, reviews, ai, places, nearby, research, guides
from .scrapers.stugknuten import StugknutenScraper

HOURS = int(os.environ.get("SCAN_INTERVAL_HOURS", "48"))
AVAIL_HOURS = int(os.environ.get("AVAIL_INTERVAL_HOURS", "24"))
templates = Jinja2Templates(directory=os.path.join(os.path.dirname(__file__), "templates"))
sched = BackgroundScheduler()

def price_text(item):
    """Airbnb: Gesamtpreis in EUR. Stugknuten: Mindestpreis pro Woche in SEK, grob umgerechnet."""
    p = item["price_total"]
    if not p:
        return "Preis unbekannt"
    num = lambda x: f"{x:,.0f}".replace(",", ".")
    if item["currency"] == "SEK":
        return f"ab ca. {num(p / StugknutenScraper.SEK_PER_EUR)} €/Woche ({num(p)} SEK)"
    return f"{num(p)} € gesamt"

templates.env.filters["dist"] = tags.dist_text
templates.env.filters["price"] = price_text
templates.env.filters["num"] = reviews.num_text

def nights(leg):
    return max((date.fromisoformat(leg["checkout"]) - date.fromisoformat(leg["checkin"])).days, 1)

def leg_context(c, leg_id):
    """Etappe und Preisdrittel (pro Nacht) aller noch relevanten Treffer – Grundlage fuer 'Guenstig'."""
    leg = c.execute("SELECT * FROM legs WHERE id=?", (leg_id,)).fetchone()
    if not leg:
        return None, None
    leg = dict(leg)
    rows = c.execute("SELECT price_total,currency FROM listings WHERE leg_id=? AND status!='rejected' AND dup_of IS NULL",
                     (leg_id,)).fetchall()
    return leg, tags.price_thirds([tags.per_night(dict(r), nights(leg)) for r in rows])

def enrich(row, leg=None, cut=None):
    """Listing fuer die Anzeige: Bilderliste und Details (JSON-Spalten) auspacken, Tags berechnen."""
    if not row:
        return None
    item = dict(row)
    det = json.loads(item.get("details") or "{}")
    imgs = json.loads(item.get("images") or "[]") or ([item["image"]] if item.get("image") else [])
    item.update(images=imgs, facts=det.get("facts") or [], long_description=det.get("description") or "",
                sleeping=det.get("sleeping") or [], amenities=det.get("amenities") or [],
                location=det.get("location"), has_details=bool(det),
                exact_location=det.get("exact_location", False), portal_tags=det.get("portal_tags") or [],
                geo=json.loads(item.get("geo") or "null"), reviews=det.get("reviews"),
                ai=json.loads(item.get("ai") or "null"))
    item["is_taken"], item["avail"] = availability.state(item)
    if leg:
        item["_per_night"] = tags.per_night(item, nights(leg))
        if item["_per_night"] and leg.get("guests"):
            item["per_person"] = item["_per_night"] / leg["guests"]
    item["tags"] = tags.compute(item, leg, cut)
    return item

def next_scan():
    """Naechster Lauf = letzter Lauf + Intervall. Steht in der DB und uebersteht so Neustarts und
    Updates. Noch nie gelaufen oder ueberfaellig: kurz nach dem Start."""
    with db.conn() as c:
        last = c.execute("SELECT MAX(started) FROM runs WHERE source NOT LIKE 'Orte:%' AND source!='Verfügbarkeit'").fetchone()[0]
    soon = datetime.now(timezone.utc) + timedelta(seconds=10)
    if not last:
        return soon
    return max(soon, datetime.fromisoformat(last).replace(tzinfo=timezone.utc) + timedelta(hours=HOURS))

@asynccontextmanager
async def lifespan(app):
    db.init()
    sched.add_job(runner.run_scheduled, "interval", hours=HOURS, id="scan", replace_existing=True,
                  next_run_time=next_scan(), misfire_grace_time=None)
    # Stuendlich nachsehen, ob die Verfuegbarkeit faellig ist (uebersteht Neustarts, kein Doppellauf nach dem Suchlauf)
    sched.add_job(runner.run_availability_if_due, "interval", hours=1, args=[AVAIL_HOURS], id="availability",
                  replace_existing=True, next_run_time=datetime.now(timezone.utc) + timedelta(minutes=2),
                  misfire_grace_time=None)
    sched.start()
    yield
    sched.shutdown(wait=False)

app = FastAPI(lifespan=lifespan)
app.mount("/static", StaticFiles(directory=os.path.join(os.path.dirname(__file__), "static")), name="static")

@app.get("/")
def index(request: Request, leg: int | None = None, sort: str = ""):
    with db.conn() as c:
        legs = [dict(r) for r in c.execute("SELECT * FROM legs ORDER BY checkin")]
        cur = leg or (legs[0]["id"] if legs else None)
        # Duplikate (dup_of gesetzt) erscheinen nicht einzeln, sondern als "Auch bei" am Haupt-Listing
        count = nearby.highlights(c)
        rows = c.execute("SELECT * FROM listings WHERE leg_id=? AND status='new' AND dup_of IS NULL "
                         "ORDER BY rating DESC", (cur,)).fetchall() if cur else []
        if sort == "umgebung":
            rows = sorted(rows, key=lambda r: -count(r["lat"], r["lon"]))   # bei Gleichstand bleibt die Bewertung
        nxt = rows[0] if rows else None
        left = c.execute("SELECT COUNT(*) n FROM listings WHERE leg_id=? AND status='new' AND dup_of IS NULL",
                         (cur,)).fetchone()["n"] if cur else 0
        leg_row, cut = leg_context(c, cur) if cur else (None, None)
        item = enrich(nxt, leg_row, cut)
        if item:
            price_compare(item, alternatives(c, item["id"]), leg_row)
            n = count(item.get("lat"), item.get("lon"))
            if n:
                item["tags"].insert(0, (f"{n} Highlight{'s' if n != 1 else ''} bis 30 km", "good"))
    return templates.TemplateResponse(request, "swipe.html", dict(sort=sort, legs=legs, cur=cur, item=item, left=left))

def alternatives(c, lid):
    """Dasselbe Haus bei anderen Portalen (fuer Preisvergleich und Links)."""
    return [dict(r) for r in c.execute(
        "SELECT id,source,url,price_total,currency,avail,taken,place,details FROM listings WHERE dup_of=? ORDER BY price_total", (lid,))]

def avail_tags(item, others):
    """Vergeben/fast ausgebucht. Das Haus gilt als vergeben, wenn es bei diesem Portal nicht mehr buchbar ist
    und bei keinem anderen Portal als frei gemeldet wird. "Vergeben" von Hand gilt immer fuers ganze Haus."""
    free_elsewhere = [o["source"] for o in others
                      if not availability.state(o)[0] and ((availability.state(o)[1] or {}).get("free") or o.get("taken") == 0)]
    item["house_taken"] = item["is_taken"] and (item.get("taken") == 1 or not free_elsewhere)
    a, add = item.get("avail"), item["tags"].insert
    if item["house_taken"]:
        pass   # Favoriten-Seite zeigt Stempel "Vergeben" statt Tag
    elif item["is_taken"]:
        add(0, (f"Hier vergeben, frei bei {', '.join(free_elsewhere)}", "warn"))
    elif a and a.get("free") and a.get("busy"):
        add(0, (f"Fast ausgebucht: {a['booked']} von {a['known']} Nachbarwochen belegt", "warn"))
    elif a and a.get("free"):
        item["tags"].append((f"Noch frei (geprüft {a['checked'][8:10]}.{a['checked'][5:7]}.)", "good"))

def review_summary(item, others):
    """Bewertungen dieses Listings und seiner Duplikate zusammenfassen (app/reviews.py).
    Teilnote unter 4,5 (z. B. Sauberkeit 3,3) → Warn-Tag."""
    other = [(o["source"], json.loads(o.get("details") or "{}").get("reviews")) for o in others]
    s = item["rv"] = reviews.summarize([(item["source"], item.get("reviews")), *other])
    item["rv_line"] = reviews.short_line(s)
    if s:
        for w in s["weak"]:
            if w["value"] < 4.5:
                item["tags"].insert(0, (f"Bewertung {w['label']} nur {w['text']}", "warn"))
                break

def price_compare(item, others, leg):
    """Preise desselben Hauses bei allen Portalen vergleichen. item["prices"]: Liste nach Preis pro Nacht,
    mit Abstand zum guenstigsten. Gezaehlt werden nur Preise fuer die Reisedaten (Airbnb, Holidu);
    Stugknuten liefert nur einen Ab-Preis pro Woche und wird als Richtwert gezeigt.
    Ist ein anderes Portal deutlich guenstiger, kommt ein Tag dazu."""
    item["others"] = others
    review_summary(item, others)
    avail_tags(item, others)
    if not others:
        return
    n = nights(leg) if leg else 7
    entries = []
    for o in [item, *others]:
        pn = tags.per_night(o, n)
        entries.append(dict(source=o["source"], url=o["url"], price=price_text(o), per_night=pn,
                            total=pn * n if pn else None, exact=o.get("currency") != "SEK", shown=o is item,
                            taken=availability.state(o)[0]))
    entries.sort(key=lambda e: (not e["exact"], e["per_night"] is None, e["per_night"] or 0))
    exact = [e for e in entries if e["exact"] and e["total"] and not e["taken"]]   # Vergebene zaehlen nicht
    best = exact[0] if exact else None
    for e in entries:
        e["best"] = e is best and len(exact) > 1
        if best and e is not best and e["exact"] and e["total"] and not e["taken"]:
            e["diff"] = e["total"] - best["total"]
            e["pct"] = 100 * e["diff"] / best["total"]
    item["prices"] = entries
    spread = exact[-1]["total"] - best["total"] if len(exact) > 1 else 0
    # Kleinere Abweichungen sind Rundung/Waehrung, keine echten Preisunterschiede
    item["price_differs"] = spread >= max(10, 0.02 * best["total"]) if best else False
    shown = next(e for e in entries if e["shown"])
    if item["price_differs"] and not shown["best"] and shown.get("diff", 0) >= max(10, 0.02 * best["total"]):
        num = f"{shown['diff']:,.0f}".replace(",", ".")
        item["deal"] = f"Bei {best['source']} {num} € günstiger"   # Swipe-Karte zeigt ihn als Schild auf dem Foto
        item["tags"].insert(next((i for i, t in enumerate(item["tags"]) if t[1] != "warn"), len(item["tags"])),
                            (item["deal"], "good"))

@app.post("/swipe/{lid}")
def swipe(lid: int, verdict: str = Form(...), back: str = Form(""), sort: str = Form("")):
    if verdict not in ("liked", "rejected"):
        return JSONResponse({"error": "bad verdict"}, 400)
    with db.conn() as c:
        row = c.execute("SELECT leg_id FROM listings WHERE id=?", (lid,)).fetchone()
        c.execute("UPDATE listings SET status=? WHERE id=?", (verdict, lid))
        # gilt fuer das ganze Haus: noch unbewertete Duplikate bei anderen Portalen mitnehmen
        c.execute("UPDATE listings SET status=? WHERE dup_of=? AND status='new'", (verdict, lid))
        if back == "liked" and verdict == "rejected":   # Favorit entfernen: auch gemerkte Duplikate ablehnen
            c.execute("UPDATE listings SET status='rejected' WHERE dup_of=? AND status='liked'", (lid,))
    if back == "liked":
        return RedirectResponse("/liked", 303)
    return RedirectResponse(f"/?leg={row['leg_id']}" + ("&sort=umgebung" if sort == "umgebung" else ""), 303)

def fav_rows(c):
    """Alle Favoriten fuer die Anzeige, in Listenreihenfolge: Rangliste, dann ohne Platz, Vergebene zuletzt.
    r["place"] = gespeicherter Platz, r["show_place"] = angezeigter Platz (1..n ohne Luecken, Vergebene zaehlen nicht)."""
    ctx = {}
    rows = [enrich(r, *ctx.setdefault(r["leg_id"], leg_context(c, r["leg_id"]))) for r in c.execute(
        "SELECT l.*, g.name leg_name FROM listings l JOIN legs g ON g.id=l.leg_id "
        "LEFT JOIN listings m ON m.id=l.dup_of "
        "WHERE l.status='liked' AND (l.dup_of IS NULL OR m.status IS NOT 'liked') ORDER BY g.checkin")]
    for r in rows:
        others = alternatives(c, r["id"])
        price_compare(r, others, ctx[r["leg_id"]][0])
        # Wird ein Favorit spaeter als Duplikat eines anderen erkannt, bleibt der bessere Platz erhalten
        r["place"] = min((x["place"] for x in [r, *others] if x["place"]), default=None)
    rows.sort(key=lambda r: (r["house_taken"], r["place"] is None, r["place"] or 0))
    count = {}
    for r in rows:
        r["show_place"] = None
        if r["place"] and not r["house_taken"]:
            r["show_place"] = count[r["leg_id"]] = count.get(r["leg_id"], 0) + 1
    return rows

@app.get("/liked")
def liked(request: Request):
    with db.conn() as c:
        rows = fav_rows(c)
        count = nearby.highlights(c)
        for r in rows:
            r["highlights"] = count(r.get("lat"), r.get("lon"))
        legs = [dict(r) for r in c.execute("SELECT * FROM legs ORDER BY checkin")]
        groups = fav_groups(legs, rows)
        for g in groups:
            g["wishes"] = nearby.wishes(c, g["leg"], g["pins"])
    return templates.TemplateResponse(request, "liked.html", dict(groups=groups))

@app.post("/place/{lid}")
def set_place(lid: int, value: str = Form(""), move: str = Form("")):
    """Rangliste der Etappe aendern: value = Platz 1–100 (zu gross = letzter Platz) oder
    move = top/up/down/clear. Das Haus wird eingereiht, die folgenden ruecken nach. "up" ohne Platz = hinten anstellen."""
    value = value.strip()
    if not move and not (value.isascii() and value.isdigit() and 1 <= int(value) <= 100):
        return JSONResponse({"error": "Platz muss zwischen 1 und 100 liegen"}, 400)
    if move not in ("", "top", "up", "down", "clear"):
        return JSONResponse({"error": "bad move"}, 400)
    with db.conn() as c:
        rows = fav_rows(c)
        me = next((r for r in rows if r["id"] == lid), None)
        if me:
            order = sorted((r for r in rows if r["leg_id"] == me["leg_id"] and r["place"] and r is not me),
                           key=lambda r: r["place"])
            # Zahl = sichtbarer Platz; Vergebene behalten ihren Platz im Hintergrund und werden uebersprungen
            free = [i for i, r in enumerate(order) if not r["house_taken"]]
            cur = me["show_place"] or len(free) + 2   # ohne Platz: "up" stellt hinten an
            target = {"top": 1, "up": cur - 1, "down": cur + 1}.get(move) or int(value or 1)
            if move != "clear":
                n = max(target, 1) - 1
                order.insert(free[n] if n < len(free) else len(order), me)
            c.execute("UPDATE listings SET place=NULL WHERE leg_id=?", (me["leg_id"],))
            c.executemany("UPDATE listings SET place=? WHERE id=?", [(i, r["id"]) for i, r in enumerate(order, 1)])
    return RedirectResponse("/liked", 303)

def fav_groups(legs, rows):
    """Favoriten je Etappe. pins: Daten fuer die Etappen-Karte, nur Haeuser mit Koordinaten.
    Eine Nummer (n) haben nur platzierte Haeuser, sie ist der Platz in der Rangliste."""
    groups = []
    for leg in legs:
        items = [r for r in rows if r["leg_id"] == leg["id"]]
        pins = [dict(n=r["show_place"], id=r["id"], lat=r["lat"], lon=r["lon"], title=r["title"], img=r.get("image"),
                     price=price_text(r), source=r["source"], taken=bool(r["house_taken"]),
                     exact=bool(r.get("exact_location"))) for r in items if r.get("lat") and r.get("lon")]
        groups.append(dict(leg=leg, favs=items, pins=pins))
    return groups

@app.post("/taken/{lid}")
def set_taken(lid: int, value: str = Form(...)):
    """Hand-Korrektur fuer "vergeben": 1 = vergeben, 0 = doch frei, auto = automatische Pruefung."""
    v = {"1": 1, "0": 0}.get(value)
    with db.conn() as c:
        c.execute("UPDATE listings SET taken=? WHERE id=?", (v, lid))
    return RedirectResponse(f"/liked#l{lid}", 303)

@app.get("/entdecken")
def discover(request: Request, leg: int | None = None):
    """Karte mit Orten/Attraktionen und Haeusern der Etappe."""
    with db.conn() as c:
        legs = [dict(r) for r in c.execute("SELECT * FROM legs ORDER BY checkin")]
        cur = next((l for l in legs if l["id"] == leg), legs[0] if legs else None)
        reg = json.loads(cur["region"] or "null") if cur else None
        if reg and reg["loc"] != cur["location"]:
            reg = None   # Ort der Etappe geaendert, Region noch nicht neu bestimmt
        found = places.pins(c, reg["bbox"]) if reg else []
        around = nearby.for_leg(c, cur["id"]) if reg else []
        unrated = len(nearby.todo(c)) if reg and ai.enabled() else 0
        homes = [dict(r) for r in c.execute(
            "SELECT id,title,source,url,image,price_total,currency,lat,lon,status FROM listings WHERE leg_id=? AND status!='rejected' "
            "AND dup_of IS NULL AND lat IS NOT NULL AND lon IS NOT NULL ORDER BY status='liked' DESC", (cur["id"],))] if cur else []
    homes = [dict(id=h["id"], title=h["title"], source=h["source"], url=h["url"], img=h["image"], price=price_text(h),
                  lat=h["lat"], lon=h["lon"], liked=h["status"] == "liked") for h in homes]
    return templates.TemplateResponse(request, "discover.html", dict(
        legs=legs, cur=cur, region=reg, places=found, homes=homes, cats=places.CATEGORIES,
        around=around, unrated=unrated, ai_on=ai.enabled(), scan=runner.status))

@app.get("/ort/{pid}")
def place(pid: int):
    with db.conn() as c:
        p = places.detail(c, pid)
    return p or JSONResponse(dict(error="unbekannt"), 404)

@app.post("/ort/{pid}")
def rate_place(pid: int, status: str = Form(...)):
    if status not in ("new", "wish", "rejected"):
        return JSONResponse(dict(error="status"), 400)
    with db.conn() as c:
        ok = c.execute("UPDATE places SET status=? WHERE id=?", (status, pid)).rowcount
    return dict(ok=True) if ok else JSONResponse(dict(error="unbekannt"), 404)

@app.post("/places/research")
def research_now(leg: int | None = Form(None)):
    if not runner.status["running"]:
        runner.status.update(running=True, step="startet")
        sched.add_job(runner.run_research, id="research", replace_existing=True, misfire_grace_time=None)
    return RedirectResponse(f"/entdecken?leg={leg}" if leg else "/entdecken", 303)

def guides_page(request, msg=None):
    with db.conn() as c:
        items = guides.listing(c)
    return templates.TemplateResponse(request, "guides.html", dict(guides=items, scan=runner.status, msg=msg))

def start_guide(gid):
    runner.status.update(running=True, step="startet")
    sched.add_job(runner.run_guide, args=[gid], id=f"guide{gid}", replace_existing=True, misfire_grace_time=None)

@app.get("/reisefuehrer")
def guides_list(request: Request):
    return guides_page(request)

@app.post("/reisefuehrer")
def upload_guide(request: Request, file: UploadFile = File(...), name: str = Form("")):
    try:
        gid = guides.add(name.strip() or os.path.splitext(file.filename or "")[0], file.file)
    except ValueError as e:
        return guides_page(request, str(e))
    start_guide(gid)
    return RedirectResponse("/reisefuehrer", 303)

@app.post("/reisefuehrer/{gid}/run")
def run_guide(gid: int):
    start_guide(gid)
    return RedirectResponse("/reisefuehrer", 303)

@app.post("/reisefuehrer/{gid}/delete")
def delete_guide(request: Request, gid: int):
    if runner.status["running"]:
        return guides_page(request, "Bitte warten, bis der laufende Vorgang fertig ist.")
    guides.remove(gid)
    return RedirectResponse("/reisefuehrer", 303)

@app.post("/reisefuehrer/unklar/{uid}")
def unclear_place(uid: int, lat: float | None = Form(None), lon: float | None = Form(None), drop: str = Form("")):
    if drop:
        guides.drop(uid)
    elif lat is not None and lon is not None and 54 < lat < 70 and 4 < lon < 32:
        guides.assign(uid, lat, lon)
    return RedirectResponse("/reisefuehrer", 303)

@app.post("/places/rank")
def rank_places(leg: int | None = Form(None)):
    if not runner.status["running"]:
        runner.status.update(running=True, step="startet")
        sched.add_job(runner.run_rank, id="rank", replace_existing=True, misfire_grace_time=None)
    return RedirectResponse(f"/entdecken?leg={leg}" if leg else "/entdecken", 303)

@app.post("/places/scan")
def scan_places(leg: int | None = Form(None)):
    if not runner.status["running"]:
        runner.status.update(running=True, step="startet")
        sched.add_job(runner.run_places, id="places", replace_existing=True, misfire_grace_time=None)
    return RedirectResponse(f"/entdecken?leg={leg}" if leg else "/entdecken", 303)

@app.get("/legs")
def legs_page(request: Request):
    with db.conn() as c:
        legs = [dict(r) for r in c.execute("SELECT * FROM legs ORDER BY checkin")]
        runs = [dict(r) for r in c.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 25")]
    return templates.TemplateResponse(request, "legs.html", dict(
        legs=legs, runs=runs, scan=runner.status, hours=HOURS, avail_hours=AVAIL_HOURS, ai_cfg=ai.config(), next_run=sched.get_job("scan").next_run_time))

@app.post("/legs")
def add_leg(name: str = Form(...), location: str = Form(...), checkin: str = Form(...), checkout: str = Form(...),
            guests: int = Form(5), min_bedrooms: int = Form(2), max_price_per_night: float | None = Form(None)):
    with db.conn() as c:
        c.execute("INSERT INTO legs(name,location,checkin,checkout,guests,min_bedrooms,max_price_per_night) VALUES(?,?,?,?,?,?,?)",
                  (name, location, checkin, checkout, guests, min_bedrooms, max_price_per_night))
    return RedirectResponse("/legs", 303)

@app.post("/legs/{lid}")
def edit_leg(lid: int, name: str = Form(...), location: str = Form(...), checkin: str = Form(...), checkout: str = Form(...),
             guests: int = Form(5), min_bedrooms: int = Form(2), max_price_per_night: float | None = Form(None)):
    """Aendern sich Suchkriterien, fliegen noch unbewertete Treffer raus (Preise/Links passen nicht mehr)
    und kommen mit der naechsten Suche neu. Favoriten und Abgelehnte bleiben immer erhalten."""
    crit = (location, checkin, checkout, guests, min_bedrooms, max_price_per_night)
    with db.conn() as c:
        old = c.execute("SELECT location,checkin,checkout,guests,min_bedrooms,max_price_per_night FROM legs WHERE id=?", (lid,)).fetchone()
        if old and tuple(old) != crit:
            c.execute("DELETE FROM listings WHERE leg_id=? AND status='new'", (lid,))
            c.execute("UPDATE listings SET dup_of=NULL WHERE dup_of IS NOT NULL AND dup_of NOT IN (SELECT id FROM listings)")
        c.execute("UPDATE legs SET name=?,location=?,checkin=?,checkout=?,guests=?,min_bedrooms=?,max_price_per_night=? WHERE id=?",
                  (name, *crit, lid))
    return RedirectResponse("/legs", 303)

@app.post("/legs/{lid}/delete")
def del_leg(lid: int):
    with db.conn() as c:
        c.execute("DELETE FROM legs WHERE id=?", (lid,))
    return RedirectResponse("/legs", 303)

@app.post("/scan")
def scan_now():
    if not runner.status["running"]:
        runner.status.update(running=True, step="startet")   # sofort sichtbar nach dem Redirect
        sched.add_job(runner.run_all, id="manual", replace_existing=True, misfire_grace_time=None)
    return RedirectResponse("/legs", 303)

def settings_page(request, **extra):
    cfg = ai.config()
    with db.conn() as c:
        n_ai = c.execute("SELECT COUNT(*) FROM listings WHERE ai IS NOT NULL").fetchone()[0]
    stored = db.get_settings("ai.")
    return templates.TemplateResponse(request, "settings.html", dict(
        cfg=cfg, profile=nearby.profile(), research=research.config(),
        pdf_models=db.get_settings("ai.pdf_models").get("ai.pdf_models", ""), enabled=ai.enabled(cfg), n_ai=n_ai, key_stored=bool(cfg["api_key"]),
        from_env={k: not stored.get("ai." + k) and bool(os.environ.get(e))
                  for k, e in (("base_url", "AI_BASE_URL"), ("api_key", "AI_API_KEY"), ("models", "AI_MODEL"))},
        **extra))

@app.get("/settings")
def settings(request: Request):
    return settings_page(request)

@app.post("/settings")
def save_settings(request: Request, base_url: str = Form(""), api_key: str = Form(""), models: str = Form(""),
                  max_per_run: str = Form("150"), off: str = Form(""), clear_key: str = Form(""), action: str = Form("save")):
    """KI-Einstellungen speichern. Leeres Key-Feld = gespeicherten Key behalten (er wird nie angezeigt)."""
    vals = {"ai.base_url": base_url.strip(), "ai.models": "\n".join(m.strip() for m in models.splitlines() if m.strip()),
            "ai.max_per_run": max_per_run.strip() or "150", "ai.off": "1" if off else ""}
    if api_key.strip():
        vals["ai.api_key"] = api_key.strip()
    elif clear_key:
        vals["ai.api_key"] = ""
    db.set_settings(vals)
    if action == "test":
        cfg = ai.config()
        if not (cfg["base_url"] and cfg["models"]):
            return settings_page(request, msg="Für den Test Endpunkt und mindestens ein Modell eintragen.")
        return settings_page(request, results=ai.test(cfg))
    if action == "models":
        try:
            return settings_page(request, available=ai.list_models(ai.config()))
        except Exception as e:
            return settings_page(request, msg=f"Modelle konnten nicht geladen werden: {e}")
    return settings_page(request, msg="Gespeichert. Die KI-Auswertung läuft beim nächsten Suchlauf.")

@app.post("/settings/profile")
def save_profile(request: Request, profile: str = Form("")):
    """Wer faehrt mit, was macht ihr gern – Grundlage der KI-Bewertung der Orte."""
    db.set_settings({"profil.text": profile.strip()[:1000]})
    return settings_page(request, msg="Profil gespeichert. Die Orte werden beim nächsten Suchlauf neu bewertet.")

@app.post("/settings/research")
def save_research(request: Request, on: str = Form(""), provider: str = Form(""), max_searches: str = Form("20"),
                  pdf_models: str = Form(""), action: str = Form("save")):
    """Web-Recherche (an/aus, Suchanbieter in OmniRoute) und eigenes Modell fuer Reisefuehrer."""
    db.set_settings({"research.on": "1" if on else "", "research.provider": provider.strip()[:60],
                     "research.max_searches": max_searches.strip() or "20",
                     "ai.pdf_models": "\n".join(m.strip() for m in pdf_models.splitlines() if m.strip())})
    if action == "test":
        try:
            return settings_page(request, msg="Websuche: " + research.test())
        except Exception as e:
            return settings_page(request, msg=f"Websuche fehlgeschlagen: {e}")
    return settings_page(request, msg="Gespeichert.")

@app.post("/settings/reset-ai")
def reset_ai(request: Request):
    """Alle KI-Ergebnisse verwerfen (z. B. nach Modellwechsel) → beim naechsten Lauf neu auswerten."""
    with db.conn() as c:
        c.execute("UPDATE listings SET ai=NULL")
    return settings_page(request, msg="KI-Ergebnisse gelöscht. Sie werden beim nächsten Suchlauf neu erstellt.")
