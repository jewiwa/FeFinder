# Ferienhaus-Finder

Self-hosted App, die alle 2 Tage Ferienhaus-Portale nach Unterkuenften pro Reise-Etappe
durchsucht und sie in einer Swipe-Oberflaeche (Tinder-Stil) zeigt. Abgelehnte Haeuser
werden nie wieder angezeigt. Laeuft als Docker-Container auf Unraid im Heimnetz (Port 8080).
Sprache der Oberflaeche und Kommunikation: Deutsch.

## Aufbau
- `app/main.py` – FastAPI: Swipe-Seite `/`, Favoriten `/liked`, Entdecken `/entdecken`, Etappen `/legs`, `POST /scan`
- `app/db.py` – SQLite (`$DATA_DIR/finder.db`), Tabellen legs/listings/runs, Seed-Etappe
- `app/runner.py` – fuehrt alle Scraper fuer alle aktiven Etappen aus, protokolliert in `runs`
- `app/scrapers/` – ein Modul pro Portal, Basisklasse `Scraper.search(leg) -> list[dict]`
  - `http.py` gemeinsamer Abruf mit Browser-User-Agent und 2 s Pause pro Request
  - `airbnb.py`, `stugknuten.py`, `holidu.py`, `demo.py` (Testdaten, nur mit `ENABLE_DEMO=1`)
- Detailseiten: nach den Suchen laedt `runner._fetch_details` fuer neue/gemerkte Listings ohne
  Details (max. 250 pro Lauf) `Scraper.details(row)` → Spalten `images` (JSON-Liste) und `details`
  (JSON: description, facts, sleeping, amenities, location). Swipe-Karte zeigt Galerie mit allen Bildern.
- Karte: Spalten `lat`/`lon` (aus der Suche, Detailseite ueberschreibt). Swipe-Karte zeigt OpenStreetMap
  per Leaflet (lokal unter `app/static/leaflet`, v1.9.4), antippen = Vollbild mit Zoom. Kacheln laedt
  der Browser direkt von tile.openstreetmap.org.
- Duplikate: `app/dedupe.py` laeuft nach den Detailseiten. Kandidaten = gleiche Etappe, anderes Portal,
  <= 2 km. Bis 12 Vorschaubilder je Listing → Mittelausschnitt 3:2 → 64-bit-dHash (Spalte `img_hash`).
  Gleich = Hamming <= 8; Duplikat bei >= 2 gleichen Fotos (oder 1 Foto + <= 1 km + gleiche Schlafzimmer).
  Spalte `dup_of` zeigt aufs Haupt-Listing (bewertet vor neu, dann meiste Bilder). Swipe-Seite zeigt nur
  `dup_of IS NULL`; ein Swipe setzt neue Duplikate mit. Preisvergleich (`main.price_compare`): Tabelle aller
  Portale nach Preis/Nacht, guenstigster markiert, sonst "+X € (+Y %)" auf den Gesamtpreis der Etappe; nur
  Preise fuer die Reisedaten (Airbnb, Holidu) zaehlen, Stugknuten (Ab-Preis/Woche SEK) = "Richtwert".
  Unterschied ab 10 € bzw. 2 % → Tag "Bei <Portal> X € guenstiger" auf der Karte.
  Kalibriert Dez 2026: echtes Paar (Tomtebo, Airbnb/Holidu) Abstand 0–3, verschiedene Haeuser >= 13.
  Ohne Zuschnitt (Airbnb 16:9, Holidu 3:2) lag das echte Paar bei 9 → Zuschnitt ist wichtig.
- Tags: `app/tags.py` berechnet beim Anzeigen (keine DB-Spalte) farbige Chips aus Ausstattung,
  Holidu-Merkmalen (`details.portal_tags`), Eckdaten und Stichworten der Beschreibung (DE/EN/SV):
  Warnungen (Plumpsklo, kein fliessendes Wasser, Endreinigung selbst/extra, Bettwaesche mitbringen,
  zu wenig Betten/Schlafsofa), Pluspunkte (Am Wasser, Steg, Boot inklusive, Sauna, Kamin, Guenstig =
  guenstigstes Drittel pro Nacht der Etappe, Top bewertet >= 4.8, kostenlos stornierbar), Info (WLAN,
  Bootsverleih in der Naehe, Auto noetig, Teurer). Inklusive/extra wird nur im selben Satz gewertet.
  Kalibriert an 36 echten Haeusern (Dez 2026); "Boat rental"/"Kanu mieten" ist Verleih, nicht Boot am Haus.
  Waschmaschine ist uns immer wichtig: gruener Tag "Waschmaschine" (Ausstattung oder Beschreibung, auch
  tvättmaskin/tvättstuga/laundry), "Keine Waschmaschine" als Warnung, sonst Info "Waschmaschine nicht erwaehnt".
- Lage aus OpenStreetMap: `app/geo.py` laeuft nach der Duplikatsuche, einmal pro Haus (nicht abgelehnt,
  `dup_of IS NULL`, max. 300 pro Lauf, 1,5 s Pause). Eine Overpass-Abfrage: `natural=water` im Umkreis 3 km
  (ohne Teiche/Becken, Fluss als "Fluss"), Geometrie auf Ausschnitt begrenzt, Abstand Punkt–Uferlinie;
  `shop=supermarket|convenience` im Umkreis 20 km. Spalte `geo` (JSON water_m/name/kind, shop_m/name).
  Server: overpass-api.de, dann Spiegel. Tags "See 200 m" (gut <= 500 m, Info <= 2 km), "Laden 3 km"
  (Warnung > 15 km oder keiner); bei Airbnb "ca.", weil der Standort verschoben ist.
  Dez 2026 aus dem Cloud-Container nicht live testbar (overpass-api.de trennt, Spiegel ohne Datenbank).
- Bewertungen: Detailseiten liefern `details.reviews` (avg, count, categories [[Label, Note]], texts [{text, pos, neg,
  score, date, lang}], Airbnb zusaetzlich topics [{label, count, text}] und low_share). Airbnb: `pdpPresentation.quality`
  (Schnitt, Kategorien, `reviewTags` = Airbnbs Themen-Saetze; Einzeltexte nur per JS → keine). Holidu: `apartment.rating`
  (value 0–100) + meist nur 3 `reviews` (comment.general/positive/negative). Stugknuten: `pageProps.reviews` = alle
  (Dez 2026: 64 von 64), meist Schwedisch, Teilnoten accuracy/cleanliness/location. Alte Details ohne Schluessel
  "reviews" laedt der Runner einmal nach. `app/reviews.py` fasst beim Anzeigen zusammen (keine KI): Saetze/Teilsaetze
  ("…, men …"), Themen (Lage, Sauberkeit, Betten, Waschmaschine …) und Kritik-/Lobwoerter je Sprache DE/EN/SV;
  Duplikate fliessen mit ein. Anzeige "★ 4,7 von 5", Liste "Das fanden Gaeste gut/schlecht" mit Original-Zitaten
  (Link "uebersetzen" = Google Translate), Teilnote < 4,5 → Warn-Tag. Kalibriert an 55 Stugknuten-Haeusern (Dez 2026).
- Orte & Aktivitaeten ("Entdecken", `/entdecken`, Schritt 1 von 4, Dez 2026): `app/places.py` (Datenbank, Zusammenfuehren, Rang,
  Lauf) und `app/place_sources.py` (feste Quellen ohne KI). Tabellen `places` (ein Pin; `status` new/wish/rejected aendert nur der
  Nutzer, nie ein Lauf) und `place_sources` (Text/Link je Quelle). Orte haengen nicht an Etappen; `legs.region` (Nominatim: bbox,
  mind. ±50 km, Laen-Kuerzel) bestimmt den Ausschnitt. Laeuft nach der KI, je Quelle und Etappe alle 30 Tage (settings
  `places.<leg>.<Quelle>`), Fehler → naechster Lauf; Knopf auf /entdecken erzwingt. Zeilen "Orte: …" in `runs` zaehlen nicht fuer
  den Such-Zeitplan. Zusammenfuehren: gleiche Wikidata-ID oder gleicher vereinfachter Name (`simple`) in der Naehe.
  Koordinaten nur aus Quellen/OSM, nie von einer KI; ohne sichere Koordinate kein Pin.
  Quellen: Wikidata (SPARQL-Box, Klassen `WD_CLASSES`), Naturvårdsverket (REST `naturvardsregistret/rest/v3`, Lage per
  `extentAsWkt` in SWEREF 99 TM; Wege per WFS `leder_friluftsliv`, bbox in lat,lon), Wikivoyage (vCard/marker, de+en),
  Wikipedia-Einleitungen, OSM per Overpass (aus der Cloud nicht live testbar). Wikimedia drosselt je IP: 429 → `Retry-After`.
  Oberflaeche: bis 60 Symbole ohne Ueberlappung, Rest als Punkte; Bilder laedt der Browser von Wikimedia Commons.
  "Rund um eure Favoriten" (`app/nearby.py`): je Favorit die besten Orte bis 60 km (nah bis 30, Luftlinie), auf /entdecken und
  als Link auf /liked; Filter "Nur Highlights". Die KI (Einstellungen von `ai.py`) bewertet nur diese Kandidaten in Buendeln,
  Stufe 1–3 + Satz in `places.ai`, nach dem Profil unter /settings (`profil.text`). Orte-Routen heissen `/ort/{id}`
  (`/place/{id}` ist die Rangliste der Favoriten). Kategorie `kajak` (eigenes Kajak): Einsetzstellen/Slipanlagen aus OSM.
  Quelle aendert ihre Abfrage → `places.VERSIONS` erhoehen.
  Web-Recherche (`app/research.py`): `POST {ai.base_url}/search` (OmniRoute-Websuche, Anbieter unter /settings, leer = automatisch),
  feste Suchmuster DE/SV/EN je Etappe + je Ort rund um die Favoriten, max. `research.max_searches` (20) Suchen und 40 Seiten;
  Seiten liest die App selbst (robots.txt, nur oeffentliche IPs – App laeuft im Heimnetz!), jede Seite einmal (`research_pages`).
  Aus, bis "Monatlich suchen" an ist; Knopf "Im Netz recherchieren" auf /entdecken geht immer. Zeile "Orte: Web-Recherche" in `runs`.
  Reisefuehrer (`app/guides.py`, Seite `/reisefuehrer`, verlinkt auf /entdecken): PDF unter `$DATA_DIR/guides`, Text mit pypdf
  in Abschnitten von ~9000 Zeichen an die KI (eigene Modelle `ai.pdf_models` moeglich), Fortschritt in `guides.done` (Abbruch →
  "Auswerten" setzt fort), Scans nicht unterstuetzt. Kalibriert an Baedeker Schweden (450 S., 34 MB, 76 Abschnitte).
  `app/extract.py` (beide): KI zieht Name/Ort/Kategorie/Text; Koordinate nie von der KI, sondern aus vorhandenem Ort oder
  Nominatim bei passendem, eindeutigem Namen; sonst bei PDFs `guide_unclear` → von Hand auf der Karte setzen.
  Haeuser nach Umgebung: `nearby.highlights` (Wunschorte, KI-Stufe 3, ohne KI Rang >= 45; bis 30 km) → Tag auf der Swipe-Karte,
  Zahl auf /liked, Reihenfolge `/?sort=umgebung`.
- KI (optional): `app/ai.py`, eingerichtet auf der Seite `/settings` (Tabelle `settings`, Schluessel `ai.*`: Endpunkt,
  API-Key (nie angezeigt, leer = behalten), Modelle eins pro Zeile = Reserve-Reihenfolge, max. pro Lauf, Pause);
  leere Felder fallen auf `AI_BASE_URL`/`AI_API_KEY`/`AI_MODEL`/`AI_MAX_PER_RUN` zurueck. OpenAI-kompatibel
  (`/chat/completions`, `/models` fuer "Modelle laden"), bei uns OmniRoute (dahinter Google, OpenRouter).
  "Speichern & testen" fragt jedes Modell kurz an. Laeuft nach Geo, vor Verfuegbarkeit:
  ein Aufruf pro Haupt-Listing (nicht abgelehnt), Eingabe = Details + Bewertungen inkl. Duplikate, Antwort-JSON
  kurz/lob/kritik/hinweise/fakten → Spalte `ai` mit Hash der Eingabe und genutztem Modell (neu nur bei
  Aenderung oder `VERSION`-Wechsel; Modellwechsel → "Alles neu auswerten" auf /settings). Standard max. 150 pro Lauf,
  nach 3 Fehlern ohne Erfolg Abbruch, Zeile "KI" unter /legs.
  Anzeige: KI-Kurzfassung ueber der Beschreibung, Lob/Kritik der KI statt Stichwort-Listen (diese aufklappbar).
  `tags._ai_tags`: KI-Fakten ergaenzen nur, wo die Stichwort-Regeln nichts gefunden haben.
- Design "Nordisch" (Dez 2026, Entwurf als Design-Canvas): Sandton `#F2EFE8`, Seeblau `#1F5F8B`, Gruen `#1E6B42`,
  Falunrot `#B23A2E`, Farben als CSS-Variablen in `base.html` (mit Dark Mode). Schriften Inter + Space Grotesk lokal
  unter `app/static/fonts` (OFL, nichts von Google laden). Kopfzeile: Logo + runde Icon-Knoepfe Swipen/Favoriten/Entdecken/Etappen/Einstellungen.
- Swipen (`swipe.html`, Karte `#swipecard`): Foto fuellt die Karte (Hoehe ~ Bildschirm), unten auf dunklem Verlauf Titel,
  Ort/Portal/Bewertung, 3 Eckdaten, Preis/Nacht + Gesamt, max. 4 Tags; Preisvorteil (`item.deal` aus `price_compare`)
  als Schild oben links. Foto: links/rechts antippen = blaettern (Fortschrittsbalken), Mitte = Vollbild (dort wischen).
  Pfeil hoch springt zu den Details (`#details`, Bereich unter der Karte: Eckdaten, Tags nach gut/Warnung/Info,
  Preisvergleich, KI-Kurzfassung, Lage, Beschreibung, Bewertungen, Schlafaufteilung, Ausstattung). Touch-Wischen rechts = Gefaellt, links = Nein
  (ab 28 % Breite, max. 120 px), Stempel GEFAELLT/NEIN auf dem Foto, Wegfliegen; `touch-action: pan-y`, Richtung nach
  10 px festgelegt. Karte (Leaflet), Links, Knoepfe und Vollbild-Galerie wischen nicht. Runde Knoepfe kleben unten
  (`.acts`: Nein, Beim Anbieter, Gefaellt), Pfeiltasten und Knoepfe nutzen dieselbe Animation (`swipeOut`).
- Verfuegbarkeit der Favoriten: `app/availability.py` laeuft bei jedem Suchlauf zuletzt und zusaetzlich alle
  `AVAIL_INTERVAL_HOURS` (24; stuendlich `runner.run_availability_if_due`), fuer gemerkte Haeuser
  und ihre Duplikate (max. 60 pro Lauf, am laengsten ungeprueft zuerst). `Scraper.availability(row, windows, guests)` → je Zeitraum
  True/False/None; Zeitraeume = Etappe + 8 Nachbarwochen (±1–4 Wochen, gleicher Wochentag).
  Airbnb: Kartensuche mit Daten in ±0,01° um das Haus (Detailseite zeigt ohne JS keine Verfuegbarkeit;
  die interne Kalender-API wird bewusst nicht genutzt). Holidu: Detailseite mit Daten → `apartment.isAvailable`.
  Stugknuten: Detail-`calendar`, 1 = frei, 2/5 = nicht buchbar; belegt nur, wenn im Umkreis von 3 Wochen
  ein freier Tag liegt (sonst Kalender noch zu → unbekannt; Kalender hat Luecken). Spalte `avail` (JSON free,
  known, booked, busy, checked), Spalte `taken` = Hand-Korrektur (1/0/NULL) auf /liked.
  Haus "vergeben" = bei diesem Portal nicht buchbar und bei keinem Duplikat frei (Hand: immer) → Favoriten
  unten, grau, Titel rot durchgestrichen, Stempel "Vergeben"; Preistabelle zeigt vergebene Portale rot.
  >= 75 % der bekannten Nachbarwochen (mind. 4) belegt → Tag "Fast ausgebucht". Live getestet Dez 2026.
- Favoriten (`/liked`, `main.fav_groups`, gleiches Farbschema, Aufbau unveraendert): gruppiert nach Etappe, je Etappe eine Leaflet-Karte (`.favmap`).
  Die Etappen-Karte zeigt auch die Wunschorte (`nearby.wishes`: Region der Etappe oder <= 100 km um einen Favoriten),
  Popups nennen die Luftlinie Haus ↔ Wunschort.
  Jede Etappe laesst sich ueber ihre Ueberschrift ein-/ausklappen (`details.leggroup`, Stand je Geraet in localStorage `favClosed`).
  Nummern gibt es nur fuer den Platz in der Rangliste (Pins und Schild am Favoriten): 1–3 gross in Gold/Silber/Bronze, weitere blau,
  ohne Platz kleiner Punkt, vergeben grau. Pin antippen = Popup (Bild, Preis, "Zum Favoriten"), Schild am Favoriten = Pin zeigen. Karte antippen = Vollbild.
  Rangliste je Etappe: Spalte `place` (lueckenlos ab 1 je Etappe, NULL = ohne Platz), `POST /place/{id}` mit `value` (1–100, zu gross =
  letzter Platz) oder `move` = top/up/down/clear; das Haus wird eingereiht, die folgenden ruecken nach. Reihenfolge der Liste
  (`main.fav_rows`): Platzierte, ohne Platz, Vergebene. Vergebene behalten `place`, zaehlen aber nicht mit (`show_place`).
  Uebersicht "Unsere Rangliste" unter der Karte mit Pfeilen je Zeile; am Favoriten Zahlenfeld, Top/Hoch/Runter/✕. Nach dem Neuladen
  scrollt `base.html` so, dass derselbe Knopf an derselben Stelle bleibt (`favAt` in sessionStorage).
  Je Favorit eine Galerie mit allen Bildern (`.gal.favgal`, gleiches Skript in `base.html` wie die Swipe-Karte): direkt wischen,
  antippen = Vollbild, mit Maus Pfeile. Roter Knopf "Löschen" (`.delform`) unter den Eckdaten, mit Rueckfrage → `rejected`;
  danach bleibt die Seite an derselben Stelle.
- `diagnose.py` – Standalone-Skript (nur stdlib), speichert Roh-Antworten der Portale
- Scheduler: APScheduler im Prozess, Intervall `SCAN_INTERVAL_HOURS` (Standard 48),
  gerechnet ab dem letzten Suchlauf in `runs` (uebersteht Neustarts); manuell ueber "Jetzt suchen".
  Geplante Laeufe warten auf die Sperre (`runner._locked(wait=True)`), manuelle entfallen, wenn schon einer laeuft.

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
  `demandStayListing.location.coordinate`. Suche liefert 6 Bilder (`contextualPictures`).
  Detailseite `/rooms/<id>` (gleiches data-deferred-state-0) → Knoten mit `pdpPresentation`:
  `heroMedia.edges[].node.image.uri` (alle Fotos, z. B. 66), `descriptions.longDescriptionHtml`,
  `overview.items` ("12 Gaeste", "4 Schlafzimmer", "10 Betten", "2 Badezimmer"),
  `sleepingArrangements.stops`, `amenities.seeAllAmenitiesGroups`. Bilder per `?im_w=1200` verkleinern. 18 Treffer/Seite, Paging ueber
  `paginationInfo.pageCursors` (Parameter `cursor`). Liefert auch Orte ausserhalb der
  Region → grober Koordinatenfilter `in_dalarna()` (Naeherung).
- **Stugknuten** (`stugknuten.com/en/vacation-rentals/dalarna?page=N`): Status 200,
  `__NEXT_DATA__` → `props.initialState.cottages.search.results` (20/Seite, ~975 gesamt).
  Felder: id, beds, price_low_day/week (SEK), images, reviews_avg, cities, lat/lng.
  Keine Schlafzimmer, Datumsparameter in der Liste wirkungslos. Verfuegbarkeit nur im
  Kalender der Detailseite `/en/holiday-home/<id>`. Detail-`__NEXT_DATA__` →
  `props.initialProps.pageProps.cottage`: alle `images` (z. B. 37), `description` (HTML, meist Englisch),
  beds, extra_beds, area, rent_out_type, amenities (Schluessel), price_low/high_week und `calendar`
  ([{date, state}], Dez 2026 nur bis ~Ende Juni 2027 gefuellt; states 1/2/5, Bedeutung noch unklar).
  Auch die Listen-Ergebnisse enthalten ein `calendar`-Feld. Bilder per `?w=1200&h=900&fit=max` verkleinern.
- **Booking.com**: Status 202 mit Bot-Challenge (AWS WAF) → nicht nutzbar ohne echten Browser.
- **Hyrenbostad.se**: OpenAPI unter `/.well-known/openapi.json` (API `https://www.hyrenbostad.se/api/v1`),
  aber nur Langzeitmiete von Wohnungen (Miete, Mietdauer) → fuer Ferienhaeuser ungeeignet.

## Portal-Recherche (Dez 2026, Abruf aus Rechenzentrum, ohne Browser)
- **Holidu** (`holidu.de/s/Dalarna--Mittelschweden--Schweden?checkin=&checkout=&adults=`): Status 200,
  `<script type="application/json" data-key="initial-state"><!--{json}-->` → `zustand.offersV2.offers`
  (dict id → Angebot, ~19/Seite, `totalNumberOfOffers` ~328, `&page=2` liefert weitere). Felder: provider.id
  (VRBO, NOVASOL, LANDFOLK, AVANTIO_*, …), price.total/daily (EUR, fuer die Daten), usps (USP_PEOPLE,
  USP_BED_ROOM …), details.name, location.lat/lng, photos (12, Groessen t/m/l/hr), rating, internalLink
  `/d/<id>`. Metasuche → deckt Novasol und FeWo-direkt/VRBO mit ab. Umgesetzt in `holidu.py`
  (max. 8 Seiten, Filter wie Airbnb plus Personen). Detailseite `/d/<id>` → `apartment`: photos (~25),
  details.description, rooms (Betten je Raum), amenitiesV2, isAvailable, cancellationPolicy.
  `usps.USP_PETS_ALLOWED` widerspricht teils houseRules → nicht anzeigen.
- **Novasol** direkt: Regionsseiten liefern 404 bzw. laden Treffer per JS; ueber Holidu abgedeckt.
- **Interhome/Interchalet** (gleiche Gruppe), **HomeToGo**: Cloudflare "Just a moment" (403).
- **VRBO**: 429. **Traum-Ferienwohnungen** (`__NEXT_DATA__`): Landingpage hat nur 8 Empfehlungen,
  Trefferliste wird per JS geladen. **Stugsommar/DanCenter**: Trefferliste per JS, Dalarna kaum vertreten.
- **Trivago**: Hotel-Metasuche mit numerischen Orts-IDs; Ferienhaeuser kommen von Booking/HomeToGo → nicht noetig.
- **FeWo-direkt** (`fewo-direkt.de`, VRBO-Gruppe): 429 mit Captcha-Seite "Bot oder Mensch?" → nicht nutzbar;
  VRBO-Angebote kommen ueber Holidu.
- **Ferienhausmiete.de** (vor allem Privatvermieter, keine Servicegebuehr): kein Bot-Schutz, alles serverseitiges HTML.
  Dalarna nur 31 Angebote (Holidu ~328). Regions-ID: Schweden `r34`, Dalarna `r5909`.
  Trefferliste `/ferienwohnung-ferienhaus-urlaub/dalarna/liste/r5909` (25/Seite, Seite 2 = `…/r5909-1`,
  Gesamtzahl in `#pagination[data-total-items]`). Karte `div.object-block#object_box<id>`, `data-url` → `/<id>.htm`:
  Ort, Titel, "6 Gaeste", m², "2 Schlafzimmer (+1)", "ab 100 € pro Nacht" (teils "Preis auf Anfrage"), ~15 Bilder
  (`data-original`, static.ferienhausmiete.de, Groessen small/bilder_gross/bilder_original).
  Mit `?an=01.08.2027&ab=08.08.2027&adults=5&kid=0` (an = Anreise, TT.MM.JJJJ; `sz` = Schlafzimmer) nur freie
  Haeuser (Aug 2027: 8) mit Gesamtpreis "640 € 5 Gaeste / 7 Naechte", teils in SEK.
  Detailseite `/<id>.htm`: JSON-LD `VacationRental` → geo (lat/lon), bed[], occupancy, numberOfBedrooms,
  floorSize, amenityFeature (wifi, fireplace, privateBeachAccess …), image[] (bilder_original), description
  (gekuerzt; voll im HTML). Belegung: `POST /verwalten/widgets/widget6/data.php` (id=<id>, lang=1) → JS
  `days<id>['2027/8/29'] = {an: {dtan, dtab} …}` = gebuchte Zeitraeume, gefuellt bis ~Sept 2027.
  **robots.txt** (`User-agent: *`) verbietet `/ferienwohnung-ferienhaus-urlaub/*?*` (Suche mit Daten) und
  `/verwalten/*` (Kalender); erlaubt sind Liste ohne Parameter und Detailseiten.
  **Entscheidung Dez 2026: nicht umsetzen** (Angebot zu klein/uninteressant).
- `diagnose.py` enthaelt diese Ziele, um vom Heimanschluss (Wohn-IP) gegenzupruefen.

## Offene Punkte
1. Stugknuten: Verfuegbarkeit fuer den Etappenzeitraum pruefen (`calendar` im Detail-JSON,
   state-Codes entschluesseln; August 2027 ist noch nicht freigeschaltet), nur freie Haeuser speichern.
2. Erster echter Lauf auf Unraid, Fehler unter `/legs` ("Letzte Suchlaeufe") auswerten.
3. Weitere Etappen/Route eintragen; Regionsfilter verallgemeinern (nicht nur Dalarna).
4a. Seenaehe/Laden live pruefen (erster Lauf auf Unraid, Zeile "OpenStreetMap" unter /legs);
    danach Filter nach Tags, Vergleichstabelle fuer Favoriten.
5. Optional: Booking.com/Interhome per Headless-Browser (Playwright), Benachrichtigung bei neuen Treffern.

## Deployment
Jeder Push auf `main` baut per GitHub Actions (`.github/workflows/docker.yml`) das Image
`ghcr.io/jewiwa/fefinder:latest`. Unraid nutzt dieses Image (Docker-Tab → Update).
Kein Build auf dem Server noetig.

## Entwicklung
    pip install -r requirements.txt
    DATA_DIR=./data ENABLE_DEMO=1 uvicorn app.main:app --reload --port 8080
    docker compose up -d --build
