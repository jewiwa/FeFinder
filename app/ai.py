"""Optionale KI-Auswertung ueber einen OpenAI-kompatiblen Endpunkt (z. B. OmniRoute, OpenRouter, Ollama).

Einstellungen auf der Seite /settings (Tabelle settings, Schluessel ai.*): Endpunkt, API-Key, Modelle
(eins pro Zeile; das erste wird gefragt, die weiteren nur, wenn das vorige scheitert), max. Haeuser pro Lauf.
Nicht gesetzte Felder fallen auf die Umgebungsvariablen AI_BASE_URL, AI_API_KEY, AI_MODEL, AI_MAX_PER_RUN zurueck.
Ohne Endpunkt und Modell laeuft die App wie bisher mit den Stichwort-Regeln (tags.py, reviews.py).

Pro Haus (Haupt-Listing, nicht abgelehnt) EIN Aufruf mit Beschreibung, Eckdaten, Ausstattung und den
Bewertungen des Hauses und seiner Duplikate. Antwort als JSON, gespeichert in Spalte `ai` zusammen mit
einem Hash der Eingabe: Neu gefragt wird nur, wenn sich Beschreibung/Bewertungen aendern (Modellwechsel:
"Alles neu auswerten" auf /settings).
Ergebnis: kurz (Kurzbeschreibung DE), lob/kritik (Bewertungen), hinweise, fakten (Waschmaschine,
Endreinigung, Bettwaesche … → Tags, siehe tags.ai_tags)."""
import hashlib, json, logging, os, re, time
from datetime import datetime, timezone
import httpx
from . import db

log = logging.getLogger("ai")

PAUSE = float(os.environ.get("AI_PAUSE_SECONDS", "1"))
VERSION = 1   # erhoehen, wenn sich Prompt oder Antwortformat aendern → alles wird neu ausgewertet

def config():
    """Aktuelle KI-Einstellungen: Oberflaeche (DB) vor Umgebungsvariablen."""
    st = db.get_settings("ai.")
    def get(key, env, default=""):
        v = st.get("ai." + key)
        return v if v not in (None, "") else os.environ.get(env, default)
    models = [m.strip() for m in re.split(r"[\n,]", get("models", "AI_MODEL")) if m.strip()]
    try:
        max_run = int(get("max_per_run", "AI_MAX_PER_RUN", "150"))
    except ValueError:
        max_run = 150
    return dict(base_url=get("base_url", "AI_BASE_URL").strip().rstrip("/"), api_key=get("api_key", "AI_API_KEY").strip(),
                models=models, max_per_run=max_run, off=st.get("ai.off") == "1")

def enabled(cfg=None):
    cfg = cfg or config()
    return bool(cfg["base_url"] and cfg["models"] and not cfg["off"])

PROMPT = """Du hilfst einer deutschen Familie (Reise mit {guests} Personen), Ferienhäuser in Schweden auszuwählen.
Unten stehen Angaben zu EINEM Haus: Beschreibung des Anbieters, Eckdaten, Ausstattung und Gästebewertungen
(teils Schwedisch oder Englisch). Antworte NUR mit einem JSON-Objekt, alles auf Deutsch:

{{
  "kurz": "2–3 Sätze: Was ist das für ein Haus, Lage, Besonderheiten. Keine Werbesprache.",
  "lob": ["bis 5 Punkte, was Gäste gut fanden, je max. 15 Wörter, mit Häufigkeit wenn erkennbar, z. B. 'Ruhige Lage direkt am See (6 Gäste)'"],
  "kritik": ["bis 5 Punkte, was Gäste schlecht fanden oder bemängelten, auch Kleinigkeiten, je max. 20 Wörter; leer wenn nichts"],
  "hinweise": ["bis 4 wichtige Punkte aus der Beschreibung, die man vor dem Buchen wissen muss (Kosten extra, Anreise, Regeln)"],
  "fakten": {{
    "waschmaschine": true/false/null,
    "endreinigung": "inklusive"/"extra"/"selbst"/null,
    "bettwaesche": "inklusive"/"extra"/"mitbringen"/null,
    "boot": "inklusive"/"verleih"/null,
    "plumpsklo": true/false/null,
    "fliessend_wasser": true/false/null,
    "sauna": true/false/null,
    "steg": true/false/null,
    "am_wasser": true/false/null
  }}
}}

Regeln: null, wenn etwas nicht klar aus den Angaben hervorgeht – nichts erfinden. "am_wasser" nur, wenn das Haus
direkt am See/Wasser liegt (max. ca. 100 m), nicht "See in der Nähe". "boot": "inklusive" nur, wenn Gäste ein Boot
des Hauses nutzen dürfen; nur Bootsverleih in der Gegend = "verleih". Lob/Kritik nur aus den Bewertungen,
nicht aus der Beschreibung. Gibt es keine Bewertungstexte, lob und kritik leer lassen.

{data}"""

def _input(row, others):
    """Eingabe fuer ein Haus: eigene Details plus Bewertungen der Duplikate (gleiches Haus, anderes Portal)."""
    det = json.loads(row["details"] or "{}")
    parts = [f"Titel: {row['title']}", f"Portal: {row['source']}"]
    if det.get("location"):
        parts.append(f"Ort: {det['location']}")
    if det.get("facts"):
        parts.append("Eckdaten: " + "; ".join(det["facts"]))
    if det.get("sleeping"):
        parts.append("Schlafaufteilung: " + "; ".join(det["sleeping"]))
    if det.get("amenities"):
        parts.append("Ausstattung: " + ", ".join(det["amenities"][:80]))
    if det.get("portal_tags"):
        parts.append("Merkmale laut Portal: " + ", ".join(det["portal_tags"]))
    parts.append("Beschreibung:\n" + (det.get("description") or row.get("description") or "")[:6000])
    texts = []
    for src, d in [(row["source"], det), *[(o["source"], json.loads(o["details"] or "{}")) for o in others]]:
        rv = d.get("reviews") or {}
        if not rv:
            continue
        head = f"Bewertungen bei {src}: Schnitt {rv.get('avg')} von 5, {rv.get('count')} Bewertungen"
        if rv.get("categories"):
            head += "; Teilnoten: " + ", ".join(f"{k} {v}" for k, v in rv["categories"])
        texts.append(head)
        for t in rv.get("topics") or []:
            if t.get("text"):
                texts.append(f"- Thema {t['label']} ({t.get('count')} Gäste): {t['text']}")
        for t in (rv.get("texts") or [])[:40]:
            line = " ".join(x for x in (t.get("text"), f"Positiv: {t['pos']}" if t.get("pos") else "",
                                        f"Negativ: {t['neg']}" if t.get("neg") else "") if x)
            texts.append(f"- ★{t.get('score')} {t.get('date') or ''}: {line[:700]}")
    parts.append("\n".join(texts) if texts else "Keine Bewertungen.")
    return "\n\n".join(parts)

def _hash(text):
    return hashlib.sha1(f"{VERSION}|{text}".encode()).hexdigest()[:16]

def parse_json(content):
    """Erstes JSON-Objekt aus der Antwort (Modelle setzen gern ```json … ``` drumherum)."""
    m = re.search(r"\{.*\}", content or "", re.S)
    if not m:
        raise ValueError("keine JSON-Antwort")
    data = json.loads(m.group(0))
    lists = {k: [str(x).strip() for x in data.get(k) or [] if str(x).strip()][:6] for k in ("lob", "kritik", "hinweise")}
    facts = data.get("fakten") if isinstance(data.get("fakten"), dict) else {}
    return dict(kurz=str(data.get("kurz") or "").strip(), **lists,
                fakten={k: v for k, v in facts.items() if v is not None})

def _headers(cfg):
    return {"Authorization": f"Bearer {cfg['api_key']}"} if cfg["api_key"] else {}

def ask(cfg, model, prompt, client):
    body = dict(model=model, temperature=0.2, messages=[{"role": "user", "content": prompt}])
    r = client.post(f"{cfg['base_url']}/chat/completions", json=body, headers=_headers(cfg))
    if r.status_code >= 400:
        raise RuntimeError(f"HTTP {r.status_code}: {r.text[:200]}")
    return r.json()["choices"][0]["message"]["content"]

def ask_json(cfg, prompt, client, parse=None):
    """Modelle der Reihe nach probieren, bis eines gueltiges JSON liefert. Liefert (Ergebnis, Modell)."""
    errors = []
    for model in cfg["models"]:
        try:
            return (parse or parse_json)(ask(cfg, model, prompt, client)), model
        except Exception as e:
            errors.append(f"{model}: {e}")
    raise RuntimeError(" | ".join(errors))

def list_models(cfg):
    """Modelle, die der Endpunkt anbietet (GET /models), fuer die Auswahl auf /settings."""
    with httpx.Client(timeout=20) as c:
        r = c.get(f"{cfg['base_url']}/models", headers=_headers(cfg))
        r.raise_for_status()
        return sorted(m.get("id") for m in r.json().get("data") or [] if m.get("id"))

def test(cfg):
    """Verbindungstest fuer /settings: je Modell eine Mini-Anfrage. Liefert Liste (Modell, ok, Text)."""
    out = []
    with httpx.Client(timeout=60) as c:
        for model in cfg["models"]:
            t = time.time()
            try:
                res = parse_json(ask(cfg, model, 'Antworte nur mit diesem JSON: {"kurz": "ok"}', c))
                out.append((model, True, f"Antwort in {time.time() - t:.1f} s: {res.get('kurz') or 'ok'}"))
            except Exception as e:
                out.append((model, False, str(e)[:300]))
    return out

def run(status):
    """Haeuser ohne (aktuelle) KI-Auswertung abarbeiten. Liefert (versucht, ok, erster Fehler)."""
    cfg = config()
    if not enabled(cfg):
        return 0, 0, None
    with db.conn() as c:
        rows = [dict(r) for r in c.execute(
            "SELECT l.*, g.guests FROM listings l JOIN legs g ON g.id=l.leg_id WHERE l.status!='rejected' "
            "AND l.dup_of IS NULL AND l.details IS NOT NULL ORDER BY l.status='liked' DESC, l.ai IS NULL DESC, l.rating DESC")]
        todo = []
        for r in rows:
            others = [dict(o) for o in c.execute("SELECT source, details FROM listings WHERE dup_of=?", (r["id"],))]
            text = _input(r, others)
            old = json.loads(r["ai"] or "{}")
            if old.get("hash") != _hash(text):
                todo.append((r, text))
    tried = ok = 0
    err = None
    with httpx.Client(timeout=180) as client:
        for r, text in todo[:cfg["max_per_run"]]:
            tried += 1
            status["step"] = f"KI-Auswertung {tried}/{min(len(todo), cfg['max_per_run'])}"
            try:
                res, model = ask_json(cfg, PROMPT.format(guests=r.get("guests") or 5, data=text), client)
                res.update(hash=_hash(text), model=model, at=datetime.now(timezone.utc).strftime("%Y-%m-%d"))
                with db.conn() as c:
                    c.execute("UPDATE listings SET ai=? WHERE id=?", (json.dumps(res, ensure_ascii=False), r["id"]))
                ok += 1
            except Exception as e:
                err = err or f"{r['source']}/{r['external_id']}: {e}"
                log.warning("KI-Auswertung %s fehlgeschlagen: %s", r["id"], e)
                if tried >= 3 and ok == 0:   # Endpunkt/Modell falsch konfiguriert → nicht 150-mal wiederholen
                    break
            time.sleep(PAUSE)
    if err:
        err = f"{tried - ok} von {tried} fehlgeschlagen, z. B. {err}"
    return tried, ok, err
