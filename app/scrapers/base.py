import html as _html, re

class Scraper:
    """Basisklasse. Jedes Portal implementiert search(leg) und liefert eine Liste von Dicts:
    source, external_id, title, url, image, images, price_total, rating, bedrooms, description.

    details(row) ist optional: ruft die Detailseite eines gespeicherten Listings ab und liefert
    dict(images=[...], description=str, facts=[...], sleeping=[...], amenities=[...], bedrooms=int|None)
    oder None, wenn das Portal keine Details anbietet."""
    name = "base"

    def search(self, leg: dict) -> list[dict]:
        raise NotImplementedError

    def details(self, row: dict) -> dict | None:
        return None

    def availability(self, row: dict, windows: list[tuple[str, str]], guests: int) -> list[bool | None] | None:
        """Ist das Haus in den Zeitraeumen (checkin, checkout) buchbar? Je Zeitraum True/False/None
        (unbekannt). None insgesamt = Portal kann das nicht pruefen. Siehe app/availability.py."""
        return None

def html_to_text(s):
    """Beschreibungs-HTML der Portale (<br />, <b>…) in reinen Text mit Zeilenumbruechen."""
    if not s:
        return ""
    s = re.sub(r"<br\s*/?>", "\n", s, flags=re.I)
    s = re.sub(r"</(p|div|li|h\d)>", "\n", s, flags=re.I)
    s = re.sub(r"<[^>]+>", "", s)
    s = _html.unescape(s)
    s = re.sub(r"[ \t]+\n", "\n", s)
    return re.sub(r"\n{3,}", "\n\n", s).strip()

def unique(seq):
    seen, out = set(), []
    for x in seq:
        if x and x not in seen:
            seen.add(x)
            out.append(x)
    return out
