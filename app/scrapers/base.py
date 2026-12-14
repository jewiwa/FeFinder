class Scraper:
    """Basisklasse. Jedes Portal implementiert search(leg) und liefert eine Liste von Dicts:
    source, external_id, title, url, image, price_total, rating, bedrooms, description."""
    name = "base"

    def search(self, leg: dict) -> list[dict]:
        raise NotImplementedError
