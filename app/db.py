import os, sqlite3, json
from contextlib import contextmanager

DATA_DIR = os.environ.get("DATA_DIR", "./data")
os.makedirs(DATA_DIR, exist_ok=True)
DB_PATH = os.path.join(DATA_DIR, "finder.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS legs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  location TEXT NOT NULL,
  checkin TEXT NOT NULL,
  checkout TEXT NOT NULL,
  guests INTEGER DEFAULT 5,
  min_bedrooms INTEGER DEFAULT 2,
  max_price_per_night REAL,
  active INTEGER DEFAULT 1,
  region TEXT                  -- JSON: Kartenausschnitt fuer die Orte-Suche (places.py)
);
CREATE TABLE IF NOT EXISTS listings (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  leg_id INTEGER NOT NULL REFERENCES legs(id) ON DELETE CASCADE,
  source TEXT NOT NULL,
  external_id TEXT NOT NULL,
  title TEXT, url TEXT, image TEXT,
  price_total REAL, currency TEXT DEFAULT 'EUR',
  rating REAL, bedrooms INTEGER, description TEXT,
  images TEXT,                 -- JSON-Liste aller Bild-URLs (aus Suche, spaeter von der Detailseite)
  details TEXT,                -- JSON von der Detailseite: description, facts, sleeping, amenities
  lat REAL, lon REAL,          -- (ungefaehrer) Standort fuer die Karte
  img_hash TEXT,               -- JSON-Liste von Bild-Hashes (dedupe.py)
  dup_of INTEGER,              -- gleiches Haus wie Listing dup_of (anderes Portal)
  geo TEXT,                    -- JSON: naechstes Gewaesser/Supermarkt aus OpenStreetMap (geo.py)
  avail TEXT,                  -- JSON: Verfuegbarkeit der Favoriten (availability.py)
  taken INTEGER,               -- Hand-Korrektur "vergeben": 1 ja, 0 nein, NULL = automatisch
  place INTEGER,               -- Platz in der Rangliste der Etappe (nur Favoriten), NULL = noch keiner
  ai TEXT,                     -- JSON: optionale KI-Auswertung (ai.py)
  first_seen TEXT DEFAULT CURRENT_TIMESTAMP,
  last_seen TEXT DEFAULT CURRENT_TIMESTAMP,
  status TEXT DEFAULT 'new',   -- new | liked | rejected
  UNIQUE(leg_id, source, external_id)
);
CREATE TABLE IF NOT EXISTS settings (   -- Einstellungen aus der Oberflaeche (/settings), z. B. KI
  key TEXT PRIMARY KEY, value TEXT
);
CREATE TABLE IF NOT EXISTS places (     -- Orte/Attraktionen aus allen Quellen (places.py), unabhaengig von Etappen
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  category TEXT NOT NULL,      -- natur | baden | wandern | familie | sehen | stadt | essen
  kind TEXT,                   -- genauere Bezeichnung, z. B. "Wasserfall"
  lat REAL NOT NULL, lon REAL NOT NULL,
  wikidata TEXT,
  names TEXT,                  -- JSON-Liste vereinfachter Namen fuer den Abgleich
  image TEXT,
  data TEXT,                   -- JSON: links, area_ha, length_km, trail_km, website, hours, wiki, voyage
  score REAL,
  ai TEXT,                     -- JSON: Bewertung fuer die Familie (nearby.py)
  status TEXT DEFAULT 'new',   -- new | wish | rejected (nur vom Nutzer geaendert)
  created TEXT DEFAULT CURRENT_TIMESTAMP,
  updated TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS place_sources (   -- was eine Quelle ueber einen Ort sagt
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  place_id INTEGER NOT NULL REFERENCES places(id) ON DELETE CASCADE,
  source TEXT NOT NULL, external_id TEXT NOT NULL,
  url TEXT, text TEXT, lang TEXT,
  updated TEXT DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(source, external_id)
);
CREATE INDEX IF NOT EXISTS place_sources_place ON place_sources(place_id);
CREATE TABLE IF NOT EXISTS research_pages (   -- schon ausgewertete Webseiten (research.py)
  url TEXT PRIMARY KEY, found INTEGER, at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS guides (           -- hochgeladene Reisefuehrer (guides.py)
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL, pages INTEGER, parts INTEGER, done INTEGER DEFAULT 0, note TEXT,
  uploaded TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS guide_unclear (    -- Orte aus PDFs ohne sichere Koordinate
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  guide_id INTEGER NOT NULL REFERENCES guides(id) ON DELETE CASCADE,
  name TEXT NOT NULL, town TEXT, category TEXT, text TEXT,
  UNIQUE(guide_id, name)
);
CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  started TEXT DEFAULT CURRENT_TIMESTAMP,
  source TEXT, leg_id INTEGER, found INTEGER, new INTEGER, error TEXT
);
"""

@contextmanager
def conn():
    c = sqlite3.connect(DB_PATH)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    try:
        yield c
        c.commit()
    finally:
        c.close()

SEED_LEGS = [
    # Erste Etappe: ganz Dalarna, erste Augustwoche 2027 (Platzhalter, in der Oberfläche änderbar)
    dict(name="Stopp 1 Dalarna", location="Dalarna, Schweden", checkin="2027-08-01",
         checkout="2027-08-08", guests=5, min_bedrooms=2, max_price_per_night=180),
]

MIGRATIONS = {"images": "ALTER TABLE listings ADD COLUMN images TEXT",
              "details": "ALTER TABLE listings ADD COLUMN details TEXT",
              "lat": "ALTER TABLE listings ADD COLUMN lat REAL",
              "lon": "ALTER TABLE listings ADD COLUMN lon REAL",
              "img_hash": "ALTER TABLE listings ADD COLUMN img_hash TEXT",
              "dup_of": "ALTER TABLE listings ADD COLUMN dup_of INTEGER",
              "geo": "ALTER TABLE listings ADD COLUMN geo TEXT",
              "avail": "ALTER TABLE listings ADD COLUMN avail TEXT",
              "taken": "ALTER TABLE listings ADD COLUMN taken INTEGER",
              "ai": "ALTER TABLE listings ADD COLUMN ai TEXT",
              "place": "ALTER TABLE listings ADD COLUMN place INTEGER"}

def init():
    with conn() as c:
        c.executescript(SCHEMA)
        cols = {r["name"] for r in c.execute("PRAGMA table_info(listings)")}
        for col, sql in MIGRATIONS.items():
            if col not in cols:
                c.execute(sql)
        if "region" not in {r["name"] for r in c.execute("PRAGMA table_info(legs)")}:
            c.execute("ALTER TABLE legs ADD COLUMN region TEXT")
        if "ai" not in {r["name"] for r in c.execute("PRAGMA table_info(places)")}:
            c.execute("ALTER TABLE places ADD COLUMN ai TEXT")
        if c.execute("SELECT COUNT(*) FROM legs").fetchone()[0] == 0:
            for l in SEED_LEGS:
                c.execute("""INSERT INTO legs(name,location,checkin,checkout,guests,min_bedrooms,max_price_per_night)
                             VALUES(:name,:location,:checkin,:checkout,:guests,:min_bedrooms,:max_price_per_night)""", l)

def upsert_listing(c, leg_id, l):
    """Insert new listing; for known ones only refresh price/url/description/last_seen. Never touches status,
    so rejected listings stay rejected."""
    row = c.execute("SELECT id FROM listings WHERE leg_id=? AND source=? AND external_id=?",
                    (leg_id, l["source"], l["external_id"])).fetchone()
    if row:
        c.execute("""UPDATE listings SET last_seen=CURRENT_TIMESTAMP, price_total=?, url=?, description=?,
                     lat=COALESCE(lat, ?), lon=COALESCE(lon, ?) WHERE id=?""",
                  (l.get("price_total"), l.get("url"), l.get("description"), l.get("lat"), l.get("lon"), row["id"]))
        return False
    imgs = l.get("images") or ([l["image"]] if l.get("image") else [])
    c.execute("""INSERT INTO listings(leg_id,source,external_id,title,url,image,price_total,currency,
                 rating,bedrooms,description,images,lat,lon) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
              (leg_id, l["source"], l["external_id"], l.get("title"), l.get("url"), imgs[0] if imgs else None,
               l.get("price_total"), l.get("currency", "EUR"), l.get("rating"), l.get("bedrooms"),
               l.get("description"), json.dumps(imgs), l.get("lat"), l.get("lon")))
    return True

def save_details(c, listing_id, d):
    """Ergebnis der Detailseite speichern. Bilder ersetzen die (wenigen) Bilder aus der Suche.
    Status bleibt wie er ist."""
    imgs = d.pop("images", None)
    old = c.execute("SELECT images FROM listings WHERE id=?", (listing_id,)).fetchone()
    if imgs and (not old or old["images"] != json.dumps(imgs)):   # gleiche Bilder: Fotovergleich nicht neu rechnen
        c.execute("UPDATE listings SET images=?, image=?, img_hash=NULL WHERE id=?", (json.dumps(imgs), imgs[0], listing_id))
    rv = d.get("reviews") or {}
    if rv.get("avg"):   # Schnitt der Detailseite ist genauer als der aus der Suche (Stugknuten: ganze Sterne)
        c.execute("UPDATE listings SET rating=? WHERE id=?", (rv["avg"], listing_id))
    if d.get("lat") is not None and d.get("lon") is not None:
        c.execute("UPDATE listings SET lat=?, lon=? WHERE id=?", (d["lat"], d["lon"], listing_id))
    d.setdefault("reviews", None)   # Schluessel immer setzen: runner erkennt daran, dass Bewertungen geladen sind
    if d.get("bedrooms"):
        c.execute("UPDATE listings SET bedrooms=? WHERE id=?", (d["bedrooms"], listing_id))
    c.execute("UPDATE listings SET details=? WHERE id=?", (json.dumps(d, ensure_ascii=False), listing_id))

def get_settings(prefix=""):
    with conn() as c:
        return {r["key"]: r["value"] for r in c.execute("SELECT key, value FROM settings WHERE key LIKE ?", (prefix + "%",))}

def set_settings(values):
    with conn() as c:
        for k, v in values.items():
            c.execute("INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (k, v))
