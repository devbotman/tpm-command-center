"""
add_targets.py — Bulk-add missing companies to custom_targets.json
Run once: python add_targets.py
"""
import json
from pathlib import Path
from datetime import date

TARGETS_FILE = Path(__file__).parent / "custom_targets.json"
TODAY = str(date.today())

NEW_COMPANIES = {
    # ── Defense / Gov-adjacent ─────────────────────────────────────────────
    "Raytheon Technologies": {
        "name": "Raytheon Technologies",
        "career_url": "https://rtx.wd1.myworkdayjobs.com/RTX",
        "platform": "workday",
    },
    "L3Harris Technologies": {
        "name": "L3Harris Technologies",
        "career_url": "https://careers.l3harris.com/search-jobs",
        "platform": "generic",
    },
    "Leidos": {
        "name": "Leidos",
        "career_url": "https://careers.leidos.com/search?q=technical+program+manager",
        "platform": "generic",
    },
    "MITRE": {
        "name": "MITRE",
        "career_url": "https://careers.mitre.org/us/en/search-results?keywords=program+manager",
        "platform": "generic",
    },
    "BAE Systems": {
        "name": "BAE Systems",
        "career_url": "https://jobs.baesystems.com/global/en/search-results?keywords=program+manager",
        "platform": "generic",
    },
    "General Dynamics": {
        "name": "General Dynamics",
        "career_url": "https://gdmissionsystems.wd5.myworkdayjobs.com/gdms_careers",
        "platform": "workday",
    },
    "Draper Laboratory": {
        "name": "Draper Laboratory",
        "career_url": "https://draper.com/careers",
        "platform": "generic",
    },
    "MIT Lincoln Laboratory": {
        "name": "MIT Lincoln Laboratory",
        "career_url": "https://www.ll.mit.edu/careers/job-opportunities",
        "platform": "generic",
    },

    # ── Financial Services (Boston-heavy) ─────────────────────────────────
    "State Street": {
        "name": "State Street",
        "career_url": "https://statestreet.wd1.myworkdayjobs.com/External",
        "platform": "workday",
    },
    "Wellington Management": {
        "name": "Wellington Management",
        "career_url": "https://www.wellington.com/en/careers/job-search",
        "platform": "generic",
    },
    "Putnam Investments": {
        "name": "Putnam Investments",
        "career_url": "https://www.putnam.com/careers",
        "platform": "generic",
    },
    "Eaton Vance": {
        "name": "Eaton Vance (Morgan Stanley IM)",
        "career_url": "https://morganstanley.wd1.myworkdayjobs.com/MS_External_Career_Site",
        "platform": "workday",
    },
    "Liberty Mutual": {
        "name": "Liberty Mutual",
        "career_url": "https://libertymutual.wd5.myworkdayjobs.com/LMI_Careers",
        "platform": "workday",
    },
    "John Hancock": {
        "name": "John Hancock",
        "career_url": "https://manulife.wd3.myworkdayjobs.com/MFCJH_Jobs",
        "platform": "workday",
    },
    "Putnam": {
        "name": "Putnam",
        "career_url": "https://boards.greenhouse.io/putnam",
        "platform": "greenhouse",
    },
    "Formlabs": {
        "name": "Formlabs",
        "career_url": "https://boards.greenhouse.io/formlabs",
        "platform": "greenhouse",
    },

    # ── Biotech / Life Sciences ────────────────────────────────────────────
    "Biogen": {
        "name": "Biogen",
        "career_url": "https://biogen.wd1.myworkdayjobs.com/BiogenCareers",
        "platform": "workday",
    },
    "Genentech": {
        "name": "Genentech",
        "career_url": "https://roche.wd3.myworkdayjobs.com/genentech",
        "platform": "workday",
    },
    "Vertex Pharmaceuticals": {
        "name": "Vertex Pharmaceuticals",
        "career_url": "https://vrtx.wd1.myworkdayjobs.com/VertexCareers",
        "platform": "workday",
    },
    "Blueprint Medicines": {
        "name": "Blueprint Medicines",
        "career_url": "https://boards.greenhouse.io/blueprintmedicines",
        "platform": "greenhouse",
    },
    "Agenus": {
        "name": "Agenus",
        "career_url": "https://boards.greenhouse.io/agenus",
        "platform": "greenhouse",
    },
    "Editas Medicine": {
        "name": "Editas Medicine",
        "career_url": "https://boards.greenhouse.io/editasmedicine",
        "platform": "greenhouse",
    },
    "Takeda": {
        "name": "Takeda",
        "career_url": "https://takeda.wd3.myworkdayjobs.com/takedacareers",
        "platform": "workday",
    },
    "Shire / Takeda Rare": {
        "name": "Shire / Takeda Rare",
        "career_url": "https://jobs.takeda.com/search-jobs",
        "platform": "generic",
    },
    "Ipsen": {
        "name": "Ipsen",
        "career_url": "https://ipsen.wd3.myworkdayjobs.com/Ipsen",
        "platform": "workday",
    },

    # ── Consulting / Tech Services ─────────────────────────────────────────
    "Accenture": {
        "name": "Accenture",
        "career_url": "https://www.accenture.com/us-en/careers/jobsearch?jk=technical+program+manager&lc=United+States",
        "platform": "generic",
    },
    "Deloitte": {
        "name": "Deloitte",
        "career_url": "https://deloitte.wd1.myworkdayjobs.com/DTUSACareers",
        "platform": "workday",
    },
    "McKinsey Digital": {
        "name": "McKinsey Digital",
        "career_url": "https://www.mckinsey.com/careers/search-jobs#searchTerm=program+manager",
        "platform": "generic",
    },
    "BCG": {
        "name": "BCG",
        "career_url": "https://careers.bcg.com/search/?q=program+manager",
        "platform": "generic",
    },
    "ThoughtWorks": {
        "name": "ThoughtWorks",
        "career_url": "https://www.thoughtworks.com/careers/jobs?search=program+manager",
        "platform": "generic",
    },
    "Slalom": {
        "name": "Slalom",
        "career_url": "https://boards.greenhouse.io/slalom",
        "platform": "greenhouse",
    },

    # ── Cloud / Infra / SaaS ───────────────────────────────────────────────
    "HashiCorp": {
        "name": "HashiCorp",
        "career_url": "https://www.hashicorp.com/careers/open-positions#t=all",
        "platform": "generic",
    },
    "Grafana Labs": {
        "name": "Grafana Labs",
        "career_url": "https://boards.greenhouse.io/grafanalabs",
        "platform": "greenhouse",
    },
    "Temporal Technologies": {
        "name": "Temporal Technologies",
        "career_url": "https://boards.greenhouse.io/temporal",
        "platform": "greenhouse",
    },
    "Cockroach Labs": {
        "name": "Cockroach Labs",
        "career_url": "https://boards.greenhouse.io/cockroachlabs",
        "platform": "greenhouse",
    },
    "Astronomer": {
        "name": "Astronomer",
        "career_url": "https://boards.greenhouse.io/astronomer",
        "platform": "greenhouse",
    },
    "Databricks": {
        "name": "Databricks",
        "career_url": "https://boards.greenhouse.io/databricks",
        "platform": "greenhouse",
    },
    "Snowflake": {
        "name": "Snowflake",
        "career_url": "https://careers.snowflake.com/us/en/search-results?keywords=program+manager",
        "platform": "generic",
    },
    "Confluent": {
        "name": "Confluent",
        "career_url": "https://boards.greenhouse.io/confluent",
        "platform": "greenhouse",
    },
    "Fivetran": {
        "name": "Fivetran",
        "career_url": "https://boards.greenhouse.io/fivetran",
        "platform": "greenhouse",
    },
    "dbt Labs": {
        "name": "dbt Labs",
        "career_url": "https://boards.greenhouse.io/dbtlabs",
        "platform": "greenhouse",
    },

    # ── Security ───────────────────────────────────────────────────────────
    "Recorded Future": {
        "name": "Recorded Future",
        "career_url": "https://boards.greenhouse.io/recordedfuture",
        "platform": "greenhouse",
    },
    "Cybereason": {
        "name": "Cybereason",
        "career_url": "https://boards.greenhouse.io/cybereason",
        "platform": "greenhouse",
    },
    "Trellix": {
        "name": "Trellix",
        "career_url": "https://trellix.wd1.myworkdayjobs.com/Trellix",
        "platform": "workday",
    },
    "Semgrep": {
        "name": "Semgrep",
        "career_url": "https://boards.greenhouse.io/semgrep",
        "platform": "greenhouse",
    },
    "Vectra AI": {
        "name": "Vectra AI",
        "career_url": "https://boards.greenhouse.io/vectraai",
        "platform": "greenhouse",
    },

    # ── Telecom / Networking ───────────────────────────────────────────────
    "Verizon": {
        "name": "Verizon",
        "career_url": "https://mycareer.verizon.com/jobs/#search/job?q=technical+program+manager",
        "platform": "generic",
    },
    "T-Mobile": {
        "name": "T-Mobile",
        "career_url": "https://tmobile.wd1.myworkdayjobs.com/External",
        "platform": "workday",
    },
    "Juniper Networks": {
        "name": "Juniper Networks",
        "career_url": "https://juniper.wd1.myworkdayjobs.com/External",
        "platform": "workday",
    },

    # ── Hardware / Embedded / IoT ──────────────────────────────────────────
    "Analog Devices": {
        "name": "Analog Devices",
        "career_url": "https://analogdevices.wd1.myworkdayjobs.com/External",
        "platform": "workday",
    },
    "NXP Semiconductors": {
        "name": "NXP Semiconductors",
        "career_url": "https://nxp.wd3.myworkdayjobs.com/careers",
        "platform": "workday",
    },
    "Silicon Labs": {
        "name": "Silicon Labs",
        "career_url": "https://siliconlabs.wd1.myworkdayjobs.com/SiliconLabs",
        "platform": "workday",
    },
    "Sonos": {
        "name": "Sonos",
        "career_url": "https://www.sonos.com/en-us/careers#open-positions",
        "platform": "generic",
    },
    "Zebra Technologies": {
        "name": "Zebra Technologies",
        "career_url": "https://zebra.wd1.myworkdayjobs.com/Zebra",
        "platform": "workday",
    },
    "Cognex Corporation": {
        "name": "Cognex Corporation",
        "career_url": "https://boards.greenhouse.io/cognex",
        "platform": "greenhouse",
    },
    "Brooks Automation": {
        "name": "Brooks Automation",
        "career_url": "https://brooksautomation.wd5.myworkdayjobs.com/BrooksAutomation",
        "platform": "workday",
    },

    # ── Media / Gaming ─────────────────────────────────────────────────────
    "Roblox": {
        "name": "Roblox",
        "career_url": "https://boards.greenhouse.io/roblox",
        "platform": "greenhouse",
    },
    "Epic Games": {
        "name": "Epic Games",
        "career_url": "https://www.epicgames.com/site/en-US/careers/jobs?q=program+manager",
        "platform": "generic",
    },
    "EA (Electronic Arts)": {
        "name": "EA (Electronic Arts)",
        "career_url": "https://ea.gr8people.com/jobs#sc=15&experienceLevel=Senior",
        "platform": "generic",
    },
    "Warner Bros Games": {
        "name": "Warner Bros Games",
        "career_url": "https://warnerbros.wd5.myworkdayjobs.com/global",
        "platform": "workday",
    },

    # ── HR Tech / Fintech ──────────────────────────────────────────────────
    "Workiva": {
        "name": "Workiva",
        "career_url": "https://boards.greenhouse.io/workiva",
        "platform": "greenhouse",
    },
    "Gusto": {
        "name": "Gusto",
        "career_url": "https://boards.greenhouse.io/gusto",
        "platform": "greenhouse",
    },
    "Rippling": {
        "name": "Rippling",
        "career_url": "https://www.rippling.com/careers#open-roles",
        "platform": "generic",
    },
    "Brex": {
        "name": "Brex",
        "career_url": "https://boards.greenhouse.io/brex",
        "platform": "greenhouse",
    },
    "Carta": {
        "name": "Carta",
        "career_url": "https://boards.greenhouse.io/carta",
        "platform": "greenhouse",
    },
    "Plaid": {
        "name": "Plaid",
        "career_url": "https://boards.greenhouse.io/plaid",
        "platform": "greenhouse",
    },
    "Affirm": {
        "name": "Affirm",
        "career_url": "https://boards.greenhouse.io/affirm",
        "platform": "greenhouse",
    },

    # ── DevOps / Platform ──────────────────────────────────────────────────
    "CircleCI": {
        "name": "CircleCI",
        "career_url": "https://boards.greenhouse.io/circleci",
        "platform": "greenhouse",
    },
    "LaunchDarkly": {
        "name": "LaunchDarkly",
        "career_url": "https://boards.greenhouse.io/launchdarkly",
        "platform": "greenhouse",
    },
    "Harness": {
        "name": "Harness",
        "career_url": "https://boards.greenhouse.io/harness",
        "platform": "greenhouse",
    },
    "Buildkite": {
        "name": "Buildkite",
        "career_url": "https://boards.greenhouse.io/buildkite",
        "platform": "greenhouse",
    },
    "Sumo Logic": {
        "name": "Sumo Logic",
        "career_url": "https://boards.greenhouse.io/sumologic",
        "platform": "greenhouse",
    },
}


def main():
    data = json.loads(TARGETS_FILE.read_text(encoding="utf-8"))
    added = 0
    skipped = 0

    for key, cfg in NEW_COMPANIES.items():
        if key in data:
            skipped += 1
            continue
        data[key] = {
            "name": cfg["name"],
            "added": TODAY,
            "scrape_fn": None,
            "career_url": cfg["career_url"],
            "last_scraped": None,
            "job_count": 0,
            "platform_cfg": {
                "platform": cfg["platform"],
            },
            "fail_count": 0,
        }
        added += 1
        print(f"  + {cfg['name']} ({cfg['platform']})")

    TARGETS_FILE.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nAdded {added} companies, skipped {skipped} already present.")
    print(f"New total: {len(data)} targets")


if __name__ == "__main__":
    main()
