#!/usr/bin/env python3
"""Diagnose: ruft Suchseiten der Portale ab und speichert die Antworten, damit die Parser
passend geschrieben werden koennen. Nur Python-Standardbibliothek, laeuft auf jedem Rechner im
Heimnetz (Unraid-Terminal: python3 diagnose.py). Es werden keine Zugangsdaten benoetigt.
Ergebnis: Ordner diagnose_out/ und die Datei diagnose_out.zip -> bitte diese Zip im Chat senden."""
import os, re, shutil, time, urllib.request, urllib.error

OUT = "diagnose_out"
UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/124.0 Safari/537.36")
TARGETS = {
    "stugknuten_liste": "https://www.stugknuten.com/en/vacation-rentals/dalarna",
    "stugknuten_liste_datum": "https://www.stugknuten.com/en/vacation-rentals/dalarna?checkIn=2027-08-01&checkOut=2027-08-08",
    "stugknuten_detail": "https://www.stugknuten.com/en/holiday-home/28497",
    "airbnb_suche": "https://www.airbnb.de/s/Dalarna--Schweden/homes?checkin=2027-08-01&checkout=2027-08-08&adults=5",
    "booking_suche": "https://www.booking.com/searchresults.de.html?ss=Dalarna&checkin=2027-08-01&checkout=2027-08-08&group_adults=5&no_rooms=1&nflt=ht_id%3D220",
    "hyrenbostad_liste": "https://en.hyrenbostad.se/stugor/dalarna",
    "holidu_suche": "https://www.holidu.de/s/Dalarna--Mittelschweden--Schweden?checkin=2027-08-01&checkout=2027-08-08&adults=5",
    "interhome_liste": "https://www.interhome.de/schweden/dalarna/",
    "hometogo_suche": "https://www.hometogo.de/search/5460aeae5b4c3",
    "vrbo_suche": "https://www.vrbo.com/search?destination=Dalarna%2C%20Sweden&startDate=2027-08-01&endDate=2027-08-08&adults=5",
    "traum_suche": "https://www.traum-ferienwohnungen.de/europa/schweden/dalarna/ergebnisse/?arrival=2027-08-01&departure=2027-08-08&persons=5",
    "stugsommar_dalarna": "https://www.stugsommar.se/hyra-stuga/dalarna/",
}
HINTS = ["__NEXT_DATA__", "application/ld+json", "data-deferred-state", "niobeClientData",
         "captcha", "Access Denied", "cf-chip", "Just a moment", "window.__",
         "awswaf", "challenge", 'data-key="initial-state"']

def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "de,en;q=0.8",
                                               "Accept": "text/html,application/json;q=0.9,*/*;q=0.8"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()
    except Exception as e:
        return None, {}, str(e).encode()

def main():
    shutil.rmtree(OUT, ignore_errors=True); os.makedirs(OUT)
    lines = []
    for name, url in TARGETS.items():
        status, headers, body = fetch(url)
        ext = "json" if name.endswith("openapi") else "html"
        with open(f"{OUT}/{name}.{ext}", "wb") as f:
            f.write(body)
        text = body.decode("utf-8", "ignore")
        found = [h for h in HINTS if h in text]
        title = re.search(r"<title[^>]*>(.*?)</title>", text, re.S | re.I)
        line = (f"{name}: Status={status} Groesse={len(body)} Bytes "
                f"Titel={title.group(1).strip()[:80] if title else '-'} Hinweise={found}")
        print(line); lines.append(line)
        time.sleep(2)
    with open(f"{OUT}/zusammenfassung.txt", "w") as f:
        f.write("\n".join(lines))
    shutil.make_archive(OUT, "zip", OUT)
    print(f"\nFertig. Bitte {OUT}.zip im Chat senden.")

if __name__ == "__main__":
    main()
