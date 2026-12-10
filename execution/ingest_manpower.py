#!/usr/bin/env python3
"""
Manpower Italy Job Scraper — via Firecrawl API.
URL: https://www.manpower.it/it/trova-lavoro/citta/brescia
"""
import sys, os, json, re, hashlib, logging, time, urllib.request, urllib.error
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(__file__))
from config_loader import load_config
import db_client

logger = logging.getLogger("Manpower")
FIRECRAWL_API = "https://api.firecrawl.dev/v2/scrape"

BASE_URL = "https://www.manpower.it/it/trova-lavoro/citta/brescia"


def _load_key():
    k = os.environ.get("FIRECRAWL_API_KEY", "").strip()
    if k: return k
    for p in [os.path.join(os.path.dirname(__file__),"..",".env"),
              os.path.expanduser("~/.hermes/.env")]:
        if not os.path.exists(p): continue
        with open(p) as f:
            for line in f:
                s = line.strip()
                if "FIRECRAWL" in s and "=" in s and not s.startswith("#"):
                    return s.split("=",1)[1].strip().strip('"').strip("'")
    return ""


def _scrape(url, key):
    payload = json.dumps({"url": url, "formats": ["markdown"], "waitFor": 12000}).encode()
    req = urllib.request.Request(FIRECRAWL_API, data=payload,
        headers={"Authorization": "Bearer "+key, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            data = json.loads(r.read())
            return data["data"]["markdown"] if data.get("success") else ""
    except Exception as e:
        logger.warning("Error: %s", e)
        return ""


def _parse_jobs(md):
    """Parse Manpower job listings from markdown.

    Pattern:
    DD/MM/YYYY
    Manpower
    ## [JOB TITLE](URL)
    Location, Region, Province
    Contract type
    Sector
    ANTEPRIMA
    """
    jobs = []

    # Split by date pattern to find job blocks
    # Pattern: date line followed by Manpower, then ## [title](url)
    blocks = re.split(r'\n(?=\d{2}/\d{2}/\d{4}\s*\n)', md)

    for block in blocks:
        # Extract date
        date_match = re.search(r'(\d{2}/\d{2}/\d{4})', block)
        if not date_match:
            continue
        pub_date = date_match.group(1)

        # Extract title and URL: ## [TITLE](URL)
        title_match = re.search(r'##\s+\[([^\]]+)\]\((https://www\.manpower\.it/it/annuncio-lavoro/[^)]+)\)', block)
        if not title_match:
            continue
        title = title_match.group(1).strip()
        url = title_match.group(2)

        # Extract location (after the title link, before contract type)
        loc_match = re.search(r'!\[location icon\][^!]*?\n([^\n,]+)', block)
        location = "Brescia"
        if loc_match:
            location = loc_match.group(1).strip()

        # Extract contract type
        contract_match = re.search(r'!\[type icon\][^!]*?\n([^\n]+)', block)
        contract = ""
        if contract_match:
            contract = contract_match.group(1).strip()

        # Extract sector
        sector_match = re.search(r'!\[domain icon\][^!]*?\n([^\n]+)', block)
        sector = ""
        if sector_match:
            sector = sector_match.group(1).strip()

        # Part-time detection
        is_part_time = "part-time" in title.lower() or "part time" in title.lower()

        # Generate source_id from URL
        source_id = "manpower_" + (url.split("/")[-2] if "/" in url else hashlib.md5(url.encode()).hexdigest()[:12])

        description = f"{title} — {contract} — {sector} — {location}"

        jobs.append({
            "source_id": source_id, "title": title, "company": "Manpower",
            "url": url, "location": location, "contract": contract,
            "sector": sector, "pub_date": pub_date,
            "description": description, "is_remote": False,
            "is_part_time": is_part_time,
        })

    return jobs


def run():
    logger.info("🏢 Manpower Scraper (Firecrawl)")
    key = _load_key()
    if not key:
        logger.error("FIRECRAWL_API_KEY not found!")
        return

    logger.info("   🔍 %s", BASE_URL)
    md = _scrape(BASE_URL, key)
    if not md:
        logger.info("   ❌ Nessun contenuto")
        return

    jobs = _parse_jobs(md)
    logger.info("   🎯 %d jobs", len(jobs))

    if not jobs:
        return

    db_client.initialize_db()
    inserted = 0
    for j in jobs:
        sid = hashlib.md5(j["source_id"].encode()).hexdigest()
        if db_client.is_job_processed(sid):
            continue
        db_client.save_job({
            "system_id": sid, "source": "manpower", "source_id": j["source_id"],
            "title": j["title"], "company": j["company"], "url": j["url"],
            "description": j["description"][:5000],
            "publication_date": j["pub_date"],
            "location": j["location"], "is_remote": False,
            "is_part_time": j["is_part_time"],
            "candidate_url": j["url"],
            "job_type": j["contract"],
            "source_raw": json.dumps({"contract": j["contract"], "sector": j["sector"]}),
        })
        inserted += 1

    logger.info("   💾 DB: %d nuovi inseriti", inserted)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
    run()
