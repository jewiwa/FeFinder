import os
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request, Form
from fastapi.responses import RedirectResponse, JSONResponse
from fastapi.templating import Jinja2Templates
from apscheduler.schedulers.background import BackgroundScheduler
from . import db, runner

HOURS = int(os.environ.get("SCAN_INTERVAL_HOURS", "84"))
templates = Jinja2Templates(directory=os.path.join(os.path.dirname(__file__), "templates"))
sched = BackgroundScheduler()

@asynccontextmanager
async def lifespan(app):
    db.init()
    sched.add_job(runner.run_all, "interval", hours=HOURS, id="scan", replace_existing=True)
    sched.start()
    yield
    sched.shutdown(wait=False)

app = FastAPI(lifespan=lifespan)

@app.get("/")
def index(request: Request, leg: int | None = None):
    with db.conn() as c:
        legs = [dict(r) for r in c.execute("SELECT * FROM legs ORDER BY checkin")]
        cur = leg or (legs[0]["id"] if legs else None)
        nxt = c.execute("SELECT * FROM listings WHERE leg_id=? AND status='new' ORDER BY rating DESC LIMIT 1",
                        (cur,)).fetchone() if cur else None
        left = c.execute("SELECT COUNT(*) n FROM listings WHERE leg_id=? AND status='new'", (cur,)).fetchone()["n"] if cur else 0
    return templates.TemplateResponse(request, "swipe.html", dict(legs=legs, cur=cur, item=nxt, left=left))

@app.post("/swipe/{lid}")
def swipe(lid: int, verdict: str = Form(...)):
    if verdict not in ("liked", "rejected"):
        return JSONResponse({"error": "bad verdict"}, 400)
    with db.conn() as c:
        row = c.execute("SELECT leg_id FROM listings WHERE id=?", (lid,)).fetchone()
        c.execute("UPDATE listings SET status=? WHERE id=?", (verdict, lid))
    return RedirectResponse(f"/?leg={row['leg_id']}", 303)

@app.get("/liked")
def liked(request: Request):
    with db.conn() as c:
        rows = [dict(r) for r in c.execute(
            "SELECT l.*, g.name leg_name FROM listings l JOIN legs g ON g.id=l.leg_id WHERE status='liked' ORDER BY g.checkin")]
    return templates.TemplateResponse(request, "liked.html", dict(rows=rows))

@app.get("/legs")
def legs_page(request: Request):
    with db.conn() as c:
        legs = [dict(r) for r in c.execute("SELECT * FROM legs ORDER BY checkin")]
        runs = [dict(r) for r in c.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 15")]
    return templates.TemplateResponse(request, "legs.html", dict(legs=legs, runs=runs))

@app.post("/legs")
def add_leg(name: str = Form(...), location: str = Form(...), checkin: str = Form(...), checkout: str = Form(...),
            guests: int = Form(5), min_bedrooms: int = Form(2), max_price_per_night: float | None = Form(None)):
    with db.conn() as c:
        c.execute("INSERT INTO legs(name,location,checkin,checkout,guests,min_bedrooms,max_price_per_night) VALUES(?,?,?,?,?,?,?)",
                  (name, location, checkin, checkout, guests, min_bedrooms, max_price_per_night))
    return RedirectResponse("/legs", 303)

@app.post("/legs/{lid}/delete")
def del_leg(lid: int):
    with db.conn() as c:
        c.execute("DELETE FROM legs WHERE id=?", (lid,))
    return RedirectResponse("/legs", 303)

@app.post("/scan")
def scan_now():
    sched.add_job(runner.run_all, id="manual", replace_existing=True)
    return RedirectResponse("/legs", 303)
