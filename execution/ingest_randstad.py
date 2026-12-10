#!/usr/bin/env python3
"""
Randstad Italy Job Scraper — via Firecrawl API.
URL: https://www.randstad.it/offerte-lavoro/re-lombardia/ci-brescia/
"""
import sys, os, json, re, hashlib, logging, time, urllib.request, urllib.error
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(__file__))
from config_loader import load_config
import db_client

logger = logging.getLogger("Randstad")
FIRECRAWL_API = "https://api.firecrawl.dev/v2/scrape"

BASE_URL = "https://www.randstad.it/offerte-lavoro/re-lombardia/ci-brescia/"
REQUEST_DELAY = 3


def _load_key():
    k = os.environ.get("FIRECRAWL_API_KEY", "").strip()
    if k:
        return k
    for p in [os.path.join(os.path.dirname(__file__), "..", ".env"),
              os.path.expanduser("~/.hermes/.env")]:
        if not os.path.exists(p):
            continue
        with open(p) as f:
            for line in f:
                s = line.strip()
                if "FIRECRAWL" in s and "=" in s and not s.startswith("#"):
                    return s.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


def _scrape(url, key):
    payload = json.dumps({"url": url, "formats": ["markdown"], "waitFor": 12000}).encode()
    req = urllib.request.Request(FIRECRAWL_API, data=payload,
        headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            data = json.loads(r.read())
            return data["data"]["markdown"] if data.get("success") else ""
    except Exception as e:
        logger.warning("Error: %s", e)
        return ""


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

    key = _load_key()
    if not key:
        logger.error("FIRECRAWL_API_KEY not found!")
        return

    config = load_config()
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
    for j in unique:
        sid = hashlib.md5(j["source_id"].encode()).hexdigest()
        if db_client.is_job_processed(sid):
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


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
    run()
