import time, httpx

UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/124.0 Safari/537.36")
HEADERS = {"User-Agent": UA, "Accept-Language": "de,en;q=0.8",
           "Accept": "text/html,application/json;q=0.9,*/*;q=0.8"}

def get(url, pause=2.0):
    """Hoeflicher Abruf: feste Pause pro Request, Timeout, Fehler werden als Exception gemeldet."""
    time.sleep(pause)
    r = httpx.get(url, headers=HEADERS, timeout=30, follow_redirects=True)
    r.raise_for_status()
    return r.text
