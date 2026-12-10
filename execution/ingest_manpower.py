#!/usr/bin/env python3
"""
Manpower Italy Job Scraper — via Firecrawl API.
URL: https://www.manpower.it/it/trova-lavoro/citta/brescia
"""
import sys, os, json, re, hashlib, logging, time
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(__file__))
from config_loader import load_config
from firecrawl_client import load_api_key, scrape_markdown
from gates import config_for_source, evaluate_job_gates
import db_client

logger = logging.getLogger("Manpower")

BASE_URL = "https://www.manpower.it/it/trova-lavoro/citta/brescia"
MANPOWER_WAIT_MS = 12000


def _scrape(url, key):
    return scrape_markdown(url, key, wait_ms=MANPOWER_WAIT_MS)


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
    key = load_api_key()
    if not key:
        logger.error("FIRECRAWL_API_KEY not found!")
        return

    config = load_config()
    gate_config = config_for_source(config, "manpower")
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
    discarded = {}
    for j in jobs:
        sid = hashlib.md5(j["source_id"].encode()).hexdigest()
        if db_client.is_job_processed(sid):
            continue

        ok, reason = evaluate_job_gates({
            "title": j["title"],
            "description": j["description"],
            "location": j["location"],
        }, gate_config)
        if not ok:
            key_reason = reason.split("(")[0].split(":")[0].strip()
            discarded[key_reason] = discarded.get(key_reason, 0) + 1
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
    if discarded:
        elenco = ", ".join(f"{k}={v}" for k, v in sorted(discarded.items()))
        logger.info("   ⛔ scartati dai gate: %d (%s)", sum(discarded.values()), elenco)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
    run()
