#!/usr/bin/env python3
"""
Randstad Italy Job Scraper — via Firecrawl API.
URL: https://www.randstad.it/offerte-lavoro/re-lombardia/ci-brescia/
"""
import sys, os, json, re, hashlib, logging, time
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(__file__))
from config_loader import load_config
from firecrawl_client import load_api_key, scrape_markdown
from gates import config_for_source, evaluate_job_gates
import db_client

logger = logging.getLogger("Randstad")

BASE_URL = "https://www.randstad.it/offerte-lavoro/re-lombardia/ci-brescia/"
REQUEST_DELAY = 3
RANDSTAD_WAIT_MS = 12000


def _scrape(url, key):
    return scrape_markdown(url, key, wait_ms=RANDSTAD_WAIT_MS)


def _parse_jobs(md):
    """Parse Randstad job listings from markdown.

    Pattern seen:
    [**job title**](url)
    - [contract type](url)
    - XX.000 € - YY.000 € period
    description text
    """
    jobs = []
    job_pattern = re.compile(
        r'\[\*\*([^*]+)\*\*\]\((https://www\.randstad\.it/offerte-lavoro/[^)]+)\)',
        re.MULTILINE
    )

    for m in job_pattern.finditer(md):
        title = m.group(1).strip()
        url = m.group(2)

        # Get context around this match (next ~5 lines)
        start = max(0, m.start() - 50)
        end = min(len(md), m.end() + 500)
        context = md[start:end]

        # Contract type
        contract = ""
        ct_match = re.search(r'\[(tempo\s+(determinato|indeterminato)|stage|tirocinio|somministrazione)\]', context, re.IGNORECASE)
        if ct_match:
            contract = ct_match.group(1)

        # Salary
        salary = ""
        sal_match = re.search(r'(\d+\.?\d*)\s*€\s*[-–]\s*(\d+\.?\d*)\s*€\s*(annuale|oraria|mensile)?', context)
        if sal_match:
            salary = f"{sal_match.group(1)}-{sal_match.group(2)}€/{sal_match.group(3) or '?'}"

        # Location
        location = "Brescia"
        loc_match = re.search(r'(?:filiale|sede)\s+(?:di|a)\s+([A-Z][a-zà-ù]+(?:\s+d[\'’][A-Z][a-zà-ù]+|\s+sull\'Oglio)?)', context)
        if loc_match:
            location = loc_match.group(1)

        # Part-time detection
        is_part_time = "part-time" in title.lower() or "part time" in title.lower()
        is_remote = "remoto" in title.lower() or "smart working" in title.lower()

        source_id = "randstad_" + (url.split("/")[-2] if "/" in url else hashlib.md5(url.encode()).hexdigest()[:12])

        description = title + " — " + contract + " — " + salary

        jobs.append({
            "source_id": source_id, "title": title, "company": "Randstad",
            "url": url, "location": location, "salary_raw": salary,
            "contract": contract, "description": description,
            "is_remote": is_remote, "is_part_time": is_part_time,
        })

    return jobs


def run():
    logger.info("🏢 Randstad Scraper (Firecrawl)")

    key = load_api_key()
    if not key:
        logger.error("FIRECRAWL_API_KEY not found!")
        return

    config = load_config()
    gate_config = config_for_source(config, "randstad")
    rs_config = config.get("sources", {}).get("randstad", {})
    urls = rs_config.get("urls", [BASE_URL])

    all_jobs = []
    for url in urls:
        logger.info("   🔍 %s...", url)
        md = _scrape(url, key)
        if md:
            jobs = _parse_jobs(md)
            logger.info("      → %d jobs", len(jobs))
            all_jobs.extend(jobs)
        time.sleep(REQUEST_DELAY)

    if not all_jobs:
        logger.info("   ❌ Nessun job trovato")
        return

    # Deduplicate
    seen = set()
    unique = [j for j in all_jobs if j["url"] not in seen and not seen.add(j["url"])]

    logger.info("   🎯 %d job unici (da %d raw)", len(unique), len(all_jobs))

    db_client.initialize_db()
    inserted = 0
    discarded = {}
    for j in unique:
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
            "system_id": sid, "source": "randstad", "source_id": j["source_id"],
            "title": j["title"], "company": j["company"], "url": j["url"],
            "description": j["description"][:5000],
            "publication_date": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
            "location": j["location"], "is_remote": j["is_remote"],
            "is_part_time": j["is_part_time"],
            "candidate_url": j["url"],
            "job_type": j["contract"],
            "source_raw": json.dumps({"salary": j["salary_raw"], "contract": j["contract"]}),
        })
        inserted += 1

    logger.info("   💾 DB: %d nuovi inseriti", inserted)
    if discarded:
        elenco = ", ".join(f"{k}={v}" for k, v in sorted(discarded.items()))
        logger.info("   ⛔ scartati dai gate: %d (%s)", sum(discarded.values()), elenco)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
    run()
