"""
One-off: add S&P 500 top-200 (by weight) companies not already in custom_targets.json,
per the candidate's request, excluding companies with essentially no remote/MA-relevant
TPM/PM hiring (pure oil & gas E&P, regional electric utilities, REITs).
Career URLs left blank — resolved by the existing discovery flow.
"""
import json
import re
from datetime import date

TARGETS_PATH = "custom_targets.json"

MISSING = [
"Apple","Alphabet","Meta Platforms","Tesla","Berkshire Hathaway","Micron Technology",
"JPMorgan Chase","Walmart","Advanced Micro Devices","Visa","Johnson & Johnson","AbbVie",
"Intel","Costco Wholesale","Coca-Cola","Lam Research","Merck & Co","Applied Materials",
"Caterpillar","UnitedHealth Group","Home Depot","Goldman Sachs","RTX Corp","Wells Fargo",
"Amgen","Arista Networks","Texas Instruments","American Express","Linde","Citigroup",
"Sandisk","Abbott Laboratories","Amphenol","Charles Schwab","PepsiCo","Walt Disney",
"McDonald's","Seagate Technology","Union Pacific","Gilead Sciences","Blackrock",
"Deere & Co","Boeing","Uber Technologies","Pfizer","Western Digital","Booking Holdings",
"Danaher","Bristol-Myers Squibb","Capital One Financial","Chubb","Intuitive Surgical",
"Progressive Corp","Lockheed Martin","Parker-Hannifin","Stryker","Corning","Lowe's",
"Starbucks","CVS Health","Medtronic","Altria Group","Automatic Data Processing","Airbnb",
"Adobe","Blackstone","Equinix","Howmet Aerospace","McKesson","AppLovin","DoorDash",
"Robinhood Markets","CME Group","Trane Technologies","Vertiv Holdings",
"PNC Financial Services","Comcast","KKR & Co","CSX Corp","Marriott International","3M Co",
"Marsh & McLennan","Intercontinental Exchange","Cadence Design Systems","Quanta Services",
"United Parcel Service","Waste Management","Moody's","Emerson Electric","Elevance Health",
"Regeneron Pharmaceuticals","Johnson Controls","Sherwin-Williams","American Tower",
"Carvana","Cintas","Mondelez International","Motorola Solutions","Ecolab",
"Illinois Tool Works","SLB","Norfolk Southern","Cummins","FedEx",
"Apollo Global Management","Lumentum Holdings","Royal Caribbean Cruises","Ross Stores",
"Northrop Grumman","Aon","Hilton Worldwide Holdings","Target Corp","Cigna Group",
"Colgate-Palmolive","Arthur J Gallagher","Honeywell International","PACCAR",
"Republic Services","TransDigm Group","United Rentals","Allstate Corp",
"Monolithic Power Systems","CRH","Cencora","Truist Financial","WW Grainger",
]

# Excluded: essentially no remote-eligible TPM/PM hiring — pure oil & gas E&P,
# regional electric utilities, or REITs (no product/engineering org to speak of).
EXCLUDE = {
    "Exxon Mobil", "Chevron", "ConocoPhillips", "Marathon Petroleum", "Valero Energy",
    "Phillips 66", "Williams Cos", "Kinder Morgan", "Targa Resources", "Baker Hughes",
    "EOG Resources", "Freeport-McMoRan", "Southern Co", "Duke Energy", "NextEra Energy",
    "American Electric Power", "Prologis", "Simon Property Group", "Welltower",
}

to_add = [c for c in MISSING if c not in EXCLUDE]

d = json.load(open(TARGETS_PATH, encoding="utf-8"))
added = 0
for name in to_add:
    key = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    if key in d:
        continue
    d[key] = {
        "name": name,
        "added": str(date.today()),
        "career_url": None,
        "platform": None,
        "platform_cfg": None,
        "last_scraped": None,
        "job_count": 0,
        "discovery": {"source": "manual:sp500_top200", "reason": "S&P 500 top-200 by weight, remote/MA-relevant"},
    }
    added += 1

json.dump(d, open(TARGETS_PATH, "w", encoding="utf-8"), indent=2)
print(f"Added {added} companies. Excluded {len(EXCLUDE)} (oil&gas/utility/REIT). Total entries: {len(d)}")
