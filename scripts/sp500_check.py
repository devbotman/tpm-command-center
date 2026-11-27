import json, re

SP500_TOP = [
"NVIDIA","Apple","Microsoft","Amazon.com","Alphabet","Broadcom","Meta Platforms","Tesla",
"Eli Lilly","Berkshire Hathaway","Micron Technology","JPMorgan Chase","Walmart",
"Advanced Micro Devices","Visa","Exxon Mobil","Johnson & Johnson","Mastercard","AbbVie",
"Intel","Cisco Systems","Bank of America","Costco Wholesale","Oracle","Palantir Technologies",
"Coca-Cola","Chevron","Lam Research","Merck & Co","Applied Materials","Caterpillar",
"General Electric","UnitedHealth Group","Netflix","Morgan Stanley","Procter & Gamble",
"Home Depot","Goldman Sachs","Philip Morris International","Dell Technologies","RTX Corp",
"Palo Alto Networks","Wells Fargo","GE Vernova","Amgen","KLA Corp","Arista Networks",
"Texas Instruments","Thermo Fisher Scientific","American Express","Linde","Citigroup",
"International Business Machines","Sandisk","Marvell Technology","Verizon Communications",
"Abbott Laboratories","Amphenol","Charles Schwab","T-Mobile US","PepsiCo","Walt Disney",
"McDonald's","Crowdstrike Holdings","Seagate Technology","Union Pacific","Gilead Sciences",
"Blackrock","Analog Devices","AT&T","NextEra Energy","Welltower","Deere & Co","Salesforce",
"QUALCOMM","Boeing","Uber Technologies","Pfizer","Western Digital","Booking Holdings",
"ConocoPhillips","Eaton Corp","TJX Cos","Danaher","Newmont","Vertex Pharmaceuticals",
"Bristol-Myers Squibb","Prologis","Capital One Financial","Chubb","ServiceNow",
"Intuitive Surgical","Progressive Corp","Lockheed Martin","Parker-Hannifin","S&P Global",
"Stryker","Corning","Lowe's","Starbucks","CVS Health","Medtronic","Accenture","Altria Group",
"Freeport-McMoRan","Fortinet","Automatic Data Processing","Airbnb","Bank of New York Mellon",
"Adobe","Blackstone","Equinix","Howmet Aerospace","McKesson","Southern Co","AppLovin",
"General Dynamics","DoorDash","Robinhood Markets","Marathon Petroleum","CME Group",
"Trane Technologies","Valero Energy","Constellation Energy","Vertiv Holdings","Intuit",
"PNC Financial Services","US Bancorp","Comcast","KKR & Co","Phillips 66","CSX Corp",
"Duke Energy","Monster Beverage","Marriott International","3M Co","Marsh & McLennan",
"HCA Healthcare","Intercontinental Exchange","Cadence Design Systems","Quanta Services",
"United Parcel Service","Waste Management","Moody's","Williams Cos","Emerson Electric",
"Elevance Health","Regeneron Pharmaceuticals","Johnson Controls","Sherwin-Williams",
"American Tower","Carvana","Cintas","Mondelez International","Motorola Solutions","Ecolab",
"Datadog","Illinois Tool Works","SLB","Norfolk Southern","Cummins","FedEx",
"Apollo Global Management","Lumentum Holdings","Royal Caribbean Cruises","Synopsys",
"Ross Stores","EOG Resources","Northrop Grumman","Travelers Cos","General Motors","Aon",
"Hilton Worldwide Holdings","Target Corp","Cigna Group","O'Reilly Automotive",
"Colgate-Palmolive","Boston Scientific","Warner Bros Discovery","Digital Realty Trust",
"Simon Property Group","Hewlett Packard Enterprise","Kinder Morgan","Arthur J Gallagher",
"Honeywell International","PACCAR","Republic Services","Air Products and Chemicals",
"American Electric Power","TransDigm Group","United Rentals","Allstate Corp",
"Monolithic Power Systems","CRH","Moderna","Cencora","Targa Resources","Baker Hughes",
"Truist Financial","WW Grainger",
]

path = "custom_targets.json"
d = json.load(open(path, encoding="utf-8"))
existing_names = [v.get("name","") for v in d.values()]

def norm(n):
    n = n.lower()
    n = re.sub(r"\b(inc|corp|corporation|co|ltd|plc|group|the|holdings?|cos?)\b\.?", "", n)
    n = re.sub(r"[^a-z0-9]+", " ", n).strip()
    return n

existing_norm = [norm(n) for n in existing_names]

missing = []
for sp in SP500_TOP:
    sp_n = norm(sp)
    sp_first_word = sp_n.split()[0] if sp_n.split() else sp_n
    found = any(sp_first_word and sp_first_word in en for en in existing_norm)
    if not found:
        missing.append(sp)

print(f"Total S&P 500 top-{len(SP500_TOP)} checked")
print(f"Already tracked: {len(SP500_TOP) - len(missing)}")
print(f"NOT currently tracked ({len(missing)}):")
for m in missing:
    print(" -", m)
