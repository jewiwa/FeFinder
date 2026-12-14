import os
from .demo import DemoScraper
from .airbnb import AirbnbScraper
from .stugknuten import StugknutenScraper

# Weitere Portale (Booking.com, schwedische Anbieter) kommen als eigene Module hier dazu.
SCRAPERS = [AirbnbScraper(), StugknutenScraper()]
if os.environ.get("ENABLE_DEMO", "0") == "1":
    SCRAPERS.append(DemoScraper())
