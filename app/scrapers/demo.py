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
                price_total=rnd.randint(900, 2400), rating=round(rnd.uniform(4.3, 5.0), 2),
                bedrooms=rnd.randint(2, 4), description="Demo-Eintrag zum Testen der Oberfläche."))
        return out
