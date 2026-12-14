import logging
from . import db
from .scrapers import SCRAPERS

log = logging.getLogger("runner")

def run_all():
    with db.conn() as c:
        legs = [dict(r) for r in c.execute("SELECT * FROM legs WHERE active=1")]
    for leg in legs:
        for s in SCRAPERS:
            found = new = 0
            err = None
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
