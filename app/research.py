"""Web-Recherche: sucht ueber OmniRoute (POST /search) nach Ausflugszielen je Etappe und rund um die Favoriten,
liest die gefundenen Seiten und laesst die KI Orte herausziehen (extract.py).

Aus, solange unter /settings nicht eingeschaltet (kostet Such- und KI-Aufrufe). Danach alle REFRESH_DAYS oder per
Knopf. Jede Seite wird nur einmal ausgewertet (Tabelle research_pages). Seiten-Adressen kommen aus dem Netz,
die App laeuft im Heimnetz → nur oeffentliche IPs abrufen (_public) und robots.txt beachten."""
import html, ipaddress, json, logging, re, socket, time, urllib.robotparser
from datetime import datetime, timedelta, timezone
from urllib.parse import urljoin, urlsplit
import httpx
from . import ai, db, extract, nearby
from .places import region, rescore
from .place_sources import HEADERS, _nominatim

log = logging.getLogger("research")
REFRESH_DAYS = 30
MAX_PAGES = 40
SKIP_DOMAINS = ("wikipedia.org", "wikivoyage.org", "wikidata.org", "openstreetmap.org", "airbnb.", "booking.com",
                "facebook.com", "instagram.com", "youtube.com", "tiktok.com", "pinterest.", "tripadvisor.")
QUERIES = [   # (Sprache, Land, Muster)
    ("de", "DE", "Ausflugsziele mit Kindern {r} Schweden"), ("sv", "SE", "utflyktsmål med barn {r}"),
    ("de", "DE", "schönste Wanderungen {r} Schweden Familie"), ("sv", "SE", "paddla kajak {r} bästa turerna"),
    ("sv", "SE", "bästa badplatser {r}"), ("sv", "SE", "nöjespark äventyrspark {r}"),
    ("en", "GB", "best museums {r} Sweden with kids"), ("en", "GB", "hidden gems {r} Sweden nature")]
LOCAL = [("sv", "SE", "sevärdheter {r}"), ("sv", "SE", "att göra med barn {r}")]   # je Ort rund um die Favoriten

def config():
    st = db.get_settings("research.")
    try:
        n = max(1, min(int(st.get("research.max_searches") or 20), 100))
    except ValueError:
        n = 20
    return dict(on=st.get("research.on") == "1", provider=(st.get("research.provider") or "").strip(), max_searches=n)

def search(cfg, ai_cfg, query, lang, country, client, limit=6):
    body = dict(query=query, max_results=limit, language=lang, country=country)
    if cfg["provider"]:
        body["provider"] = cfg["provider"]
    r = client.post(f"{ai_cfg['base_url']}/search", json=body, headers=ai._headers(ai_cfg), timeout=60)
    if r.status_code >= 400:
        raise RuntimeError(f"Websuche HTTP {r.status_code}: {r.text[:200]}")
    return [x for x in r.json().get("results") or [] if x.get("url")]

def test():
    """Fuer /settings: eine Testsuche. Liefert Text."""
    with httpx.Client() as c:
        res = search(config(), ai.config(), "Dalarna sevärdheter", "sv", "SE", c, 3)
    return f"{len(res)} Treffer, z. B. {res[0]['title']}" if res else "Keine Treffer"

def _public(url):
    """Nur http(s) auf oeffentliche Adressen – kein Zugriff auf Geraete im Heimnetz."""
    p = urlsplit(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        return False
    try:
        ips = [ipaddress.ip_address(i[4][0].split("%")[0]) for i in socket.getaddrinfo(p.hostname, p.port or 443)]
    except (OSError, ValueError):
        return False
    return bool(ips) and all(ip.is_global for ip in ips)

def _get(client, url, max_bytes=2_000_000):
    for _ in range(4):   # Weiterleitungen einzeln pruefen
        if not _public(url):
            return None
        with client.stream("GET", url) as r:
            if r.is_redirect:
                url = urljoin(url, r.headers.get("location", ""))
                continue
            if r.status_code != 200:
                return None
            body = b""
            for chunk in r.iter_bytes():
                body += chunk
                if len(body) > max_bytes:
                    break
            return body.decode(r.encoding or "utf-8", "replace"), r.headers.get("content-type", "")
    return None

def _allowed(client, url, cache):
    p = urlsplit(url)
    root = f"{p.scheme}://{p.netloc}"
    if root not in cache:
        rp = urllib.robotparser.RobotFileParser()
        try:
            got = _get(client, root + "/robots.txt", 200_000)
            rp.parse(got[0].splitlines() if got else [])
        except httpx.HTTPError:
            rp.parse([])
        cache[root] = rp
    return cache[root].can_fetch("FeFinder", url)

def page_text(raw):
    t = re.sub(r"(?is)<(script|style|nav|footer|header|form|svg|noscript)\b.*?</\1>|<!--.*?-->", " ", raw)
    t = re.sub(r"(?i)</(p|div|li|h\d|tr)>|<br[^>]*>", "\n", t)
    t = html.unescape(re.sub(r"<[^>]+>", " ", t))
    return re.sub(r"\s*\n\s*", "\n", re.sub(r"[ \t\xa0]+", " ", t)).strip()

def _queries(leg, reg):
    name = leg["location"].split(",")[0].strip()
    out = [(l, c, q.format(r=name)) for l, c, q in QUERIES]
    with db.conn() as c:
        favs = nearby.homes(c, leg["id"])
    towns = []
    for h in favs[:6]:
        a = _nominatim("reverse", lat=h["lat"], lon=h["lon"], zoom=10).get("address") or {}
        town = a.get("town") or a.get("city") or a.get("village") or a.get("municipality")
        if town and town not in towns:
            towns.append(town)
    local = [(l, c, q.format(r=t)) for t in towns for l, c, q in LOCAL]
    mixed = []   # abwechselnd, damit beim Limit beides vorkommt
    for i in range(max(len(out), len(local))):
        mixed += out[i:i + 1] + local[i:i + 1]
    return mixed

def due():
    last = db.get_settings("research.last").get("research.last")
    return not last or last < (datetime.now(timezone.utc) - timedelta(days=REFRESH_DAYS)).isoformat()

def run(status, force=False):
    """Liefert (Seiten ausgewertet, neue Orte, Fehlertext) oder None, wenn nichts zu tun war."""
    cfg, ai_cfg = config(), ai.config()
    if not (force or (cfg["on"] and due())):
        return None
    if not ai.enabled(ai_cfg):
        return (0, 0, "Für die Recherche muss die KI-Auswertung eingerichtet sein.") if force else None
    with db.conn() as c:
        legs = [dict(r) for r in c.execute("SELECT * FROM legs WHERE active=1")]
        seen = {r["url"] for r in c.execute("SELECT url FROM research_pages")}
    searches = pages = new = unclear = 0
    errors, robots = [], {}
    with httpx.Client(headers=HEADERS, timeout=30) as web, httpx.Client(timeout=180) as api:
        for leg in legs:
            try:
                reg = region(leg)
                queries = _queries(leg, reg)
            except Exception as e:
                errors.append(str(e))
                continue
            for lang, country, query in queries:
                if searches >= cfg["max_searches"] or pages >= MAX_PAGES:
                    break
                searches += 1
                status["step"] = f"Web-Recherche {searches}/{cfg['max_searches']}: {query}"
                try:
                    results = search(cfg, ai_cfg, query, lang, country, api)
                except Exception as e:
                    errors.append(str(e))
                    if searches == 1:   # Suche falsch eingerichtet → nicht 20-mal wiederholen
                        break
                    continue
                for res in results[:4]:
                    url = res["url"]
                    host = (urlsplit(url).hostname or "").lower()
                    if url in seen or pages >= MAX_PAGES or any(d in host for d in SKIP_DOMAINS):
                        continue
                    seen.add(url)
                    try:
                        got = _allowed(web, url, robots) and _get(web, url)
                        if not got or "html" not in got[1]:
                            continue
                        text = page_text(got[0])[:12000]
                        if len(text) < 400:
                            continue
                        found, _ = ai.ask_json(ai_cfg, extract.prompt("eine Webseite", text), api, extract.parse)
                    except Exception as e:
                        errors.append(f"{host}: {e}"[:200])
                        continue
                    pages += 1
                    for item in found:
                        try:
                            pos = extract.locate_place(item, reg["bbox"])
                        except Exception as e:
                            errors.append(str(e)[:200])
                            continue
                        if pos:
                            new += extract.save_place(item, pos, "Web", f"{url}#{item['name']}", url)
                        else:
                            unclear += 1
                    with db.conn() as c:
                        c.execute("INSERT OR REPLACE INTO research_pages(url, found) VALUES(?, ?)", (url, len(found)))
                    time.sleep(ai.PAUSE)
    with db.conn() as c:
        rescore(c)
    if pages:
        db.set_settings({"research.last": datetime.now(timezone.utc).isoformat()})
    log.info("Recherche: %s Suchen, %s Seiten, %s neue Orte, %s ohne sichere Lage", searches, pages, new, unclear)
    err = f"{len(errors)} Fehler, z. B. {errors[0]}"[:500] if errors else None
    return pages, new, err
