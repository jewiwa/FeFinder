import random
from .base import Scraper

class DemoScraper(Scraper):
    """Erzeugt Testdaten, damit UI und Swipe-Logik ohne echte Portale testbar sind."""
    name = "demo"

    def search(self, leg):
        rnd = random.Random(leg["id"] * 1000 + random.randint(0, 3))
        out = []
        for i in range(6):
            n = rnd.randint(1, 40)
            out.append(dict(
                source=self.name, external_id=f"{leg['id']}-{n}",
                title=f"Rotes Holzhaus am See #{n} bei {leg['location']}",
                url="https://example.com/demo", image=f"https://picsum.photos/seed/{leg['id']}{n}/800/500",
                images=[f"https://picsum.photos/seed/{leg['id']}{n}-{k}/800/500" for k in range(3)],
                price_total=rnd.randint(900, 2400), rating=round(rnd.uniform(4.3, 5.0), 2),
                bedrooms=rnd.randint(2, 4), description="Demo-Eintrag zum Testen der Oberfläche.",
                lat=round(rnd.uniform(60.3, 61.8), 4), lon=round(rnd.uniform(13.5, 16.0), 4)))
        return out

    def details(self, row):
        rnd = random.Random(row["external_id"])
        beds = rnd.randint(4, 9)
        return dict(
            images=[f"https://picsum.photos/seed/{row['external_id']}-{k}/800/500" for k in range(rnd.randint(8, 25))],
            description="Gemütliches Falunrotes Holzhaus direkt am See mit eigenem Steg.\n\n"
                        "Das Haus: großer Wohnraum mit Kamin, offene Küche, Sauna im Nebengebäude.\n"
                        "Ruderboot und Kanu inklusive. Einkaufen 8 km.",
            facts=[f"{beds + 1} Gäste", f"{row['bedrooms'] or 3} Schlafzimmer", f"{beds} Betten", "1 Badezimmer", "95 m²"],
            sleeping=["Schlafzimmer 1: 1 Doppelbett", "Schlafzimmer 2: 2 Einzelbetten", "Dachboden: 1 Etagenbett"],
            amenities=["Sauna", "Kamin", "Ruderboot", "WLAN", "Geschirrspüler", "Waschmaschine", "Grill", "Seezugang"],
            bedrooms=row["bedrooms"], location="Dalarna, Schweden",
            reviews=dict(avg=4.7, count=23, categories=[["Sauberkeit", 4.4], ["Lage", 4.9]], texts=[
                dict(text="Wunderschöne Lage direkt am See, sehr gemütlich. Leider waren die Betten ziemlich durchgelegen.",
                     score=4, date="2026-08", lang="de"),
                dict(text="Fantastiskt läge och trevlig värd. Tyvärr var det lite dammigt under sängarna.", score=4,
                     date="2026-07"),
                dict(text="Great sauna and a lovely quiet spot.", score=5, date="2026-06", lang="en")]))

    def availability(self, row, windows, guests):
        rnd = random.Random(row["external_id"] + "frei")
        p = rnd.choice([0.2, 0.5, 0.9])   # Anteil belegter Wochen
        return [rnd.random() > p for _ in windows]
