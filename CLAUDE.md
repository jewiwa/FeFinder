# Ferienhaus-Finder

Self-hosted App, die alle 3–4 Tage Ferienhaus-Portale nach Unterkuenften pro Reise-Etappe
durchsucht und sie in einer Swipe-Oberflaeche (Tinder-Stil) zeigt. Abgelehnte Haeuser
werden nie wieder angezeigt. Laeuft als Docker-Container auf Unraid im Heimnetz (Port 8080).
Sprache der Oberflaeche und Kommunikation: Deutsch.

## Aufbau
- `app/main.py` – FastAPI: Swipe-Seite `/`, Favoriten `/liked`, Etappen `/legs`, `POST /scan`
- `app/db.py` – SQLite (`$DATA_DIR/finder.db`), Tabellen legs/listings/runs, Seed-Etappe
- `app/runner.py` – fuehrt alle Scraper fuer alle aktiven Etappen aus, protokolliert in `runs`
- `app/scrapers/` – ein Modul pro Portal, Basisklasse `Scraper.search(leg) -> list[dict]`
  - `http.py` gemeinsamer Abruf mit Browser-User-Agent und 2 s Pause pro Request
  - `airbnb.py`, `stugknuten.py`, `demo.py` (Testdaten, nur mit `ENABLE_DEMO=1`)
- `diagnose.py` – Standalone-Skript (nur stdlib), speichert Roh-Antworten der Portale
- Scheduler: APScheduler im Prozess, Intervall `SCAN_INTERVAL_HOURS` (Standard 84),
  gerechnet ab dem letzten Lauf in `runs` (uebersteht Neustarts); manuell ueber "Jetzt suchen"

## Wichtige Regel
`db.upsert_listing` aendert bei bekannten Listings nie `status` – so bleiben abgelehnte
Haeuser dauerhaft abgelehnt. Diese Eigenschaft beim Umbauen erhalten.

## Etappe 1 (Seed)
"Stopp 1 Dalarna": ganz Dalarna, 2027-08-01 bis 2027-08-08 (Datum noch Platzhalter,
erste Augustwoche), 5 Personen, min. 2 Schlafzimmer, max. 180 EUR/Nacht.
Weitere Stopps der Schweden-Route folgen.

## Erkenntnisse aus der Diagnose (Dez 2026, Abruf ohne Login)
- **Airbnb** (`airbnb.de/s/<Ort>/homes?checkin=&checkout=&adults=`): Ort als `Dalarna--Schweden`
  schreiben (mit Komma/Leerzeichen landet die Suche an der Westkueste), `price_max` gilt pro Nacht. Status 200, Daten im
  `<script id="data-deferred-state-0">` JSON → `searchResults`. ID = base64 von
  `demandStayListing.id` ("DemandStayListing:<id>"). Gesamtpreis in
  `structuredDisplayPrice.primaryLine.price` bzw. `discountedPrice`, Schlafzimmer in
  `structuredContent.primaryLine[].body` ("3 Schlafzimmer"), Koordinaten in
  `demandStayListing.location.coordinate`. 18 Treffer/Seite, Paging ueber
  `paginationInfo.pageCursors` (Parameter `cursor`). Liefert auch Orte ausserhalb der
  Region → grober Koordinatenfilter `in_dalarna()` (Naeherung).
- **Stugknuten** (`stugknuten.com/en/vacation-rentals/dalarna?page=N`): Status 200,
  `__NEXT_DATA__` → `props.initialState.cottages.search.results` (20/Seite, ~975 gesamt).
  Felder: id, beds, price_low_day/week (SEK), images, reviews_avg, cities, lat/lng.
  Keine Schlafzimmer, Datumsparameter in der Liste wirkungslos. Verfuegbarkeit nur im
  Kalender der Detailseite `/en/holiday-home/<id>` – im Detail-`__NEXT_DATA__`
  (`cottages.show`) war sie bisher nicht zu finden, evtl. separater API-Call (Netzwerk pruefen).
- **Booking.com**: Status 202 mit Bot-Challenge → derzeit nicht nutzbar ohne echten Browser.
- **Hyrenbostad.se**: Liste per JavaScript nachgeladen; bietet `/.well-known/openapi.json`
  und `/.well-known/search?q=` – noch nicht untersucht.

## Offene Punkte
1. Stugknuten: Verfuegbarkeit fuer den Etappenzeitraum pruefen (Kalender-API finden),
   nur freie Haeuser speichern.
2. Erster echter Lauf auf Unraid, Fehler unter `/legs` ("Letzte Suchlaeufe") auswerten.
3. Weitere Etappen/Route eintragen; Regionsfilter verallgemeinern (nicht nur Dalarna).
4. Touch-Swipe auf dem Handy (aktuell Buttons + Pfeiltasten).
5. Optional: Hyrenbostad, Booking.com (Browser-basiert), Benachrichtigung bei neuen Treffern.

## Deployment
Jeder Push auf `main` baut per GitHub Actions (`.github/workflows/docker.yml`) das Image
`ghcr.io/jewiwa/fefinder:latest`. Unraid nutzt dieses Image (Docker-Tab → Update).
Kein Build auf dem Server noetig.

## Entwicklung
    pip install -r requirements.txt
    DATA_DIR=./data ENABLE_DEMO=1 uvicorn app.main:app --reload --port 8080
    docker compose up -d --build
