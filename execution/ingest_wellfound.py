#!/usr/bin/env python3
"""
Wellfound Job Scraper — via Firecrawl API (bypasses DataDome CAPTCHA).
Reads FIRECRAWL_API_KEY from ~/.hermes/.env or project .env.
"""
import sys, os, json, re, hashlib, logging, time, urllib.request, urllib.error
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(__file__))
from config_loader import load_config
import db_client

logger = logging.getLogger("Wellfound")
FIRECRAWL_API = "https://api.firecrawl.dev/v2/scrape"

DEFAULT_QUERIES = [
    "cybersecurity", "python developer", "security engineer",
    "IT support", "prompt engineer", "AI engineer",
]
REQUEST_DELAY = 3


def _load_firecrawl_key():
    """Load Firecrawl API key, searching for FIRECRAWL_API_KEY in env files."""
    # Use os.environ first (set by Hermes or shell)
    key = os.environ.get("FIRECRAWL_API_KEY", "").strip()
    if key:
        return key

    # Search env files
    candidates = [
        os.path.join(os.path.dirname(__file__), "..", ".env"),
        os.path.expanduser("~/.hermes/.env"),
    ]
    for env_path in candidates:
        if not os.path.exists(env_path):
            continue
        try:
            with open(env_path) as f:
                for line in f:
                    s = line.strip()
                    if "FIRECRAWL" in s and "=" in s and not s.startswith("#"):
                        # Extract value after first =
                        val = s.split("=", 1)[1].strip()
                        val = val.strip('"').strip("'")
                        if val:
                            return val
        except Exception:
            pass
    return ""


def _scrape_wellfound(query, key):
    """Scrape Wellfound jobs for a query via Firecrawl."""
    url = "https://wellfound.com/jobs?q=" + urllib.request.quote(query)
    payload = json.dumps({"url": url, "formats": ["markdown"], "waitFor": 5000}).encode()
    req = urllib.request.Request(FIRECRAWL_API, data=payload,
        headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = json.loads(resp.read())
            if data.get("success"):
                return data["data"]["markdown"]
            logger.warning("Firecrawl error for '%s': %s", query, data.get("error", "unknown"))
            return ""
    except Exception as e:
        logger.warning("Error scraping '%s': %s", query, e)
        return ""


def _parse_jobs(markdown):
    """Extract job listings from Wellfound markdown."""
    jobs = []
    # Pattern: [Title](https://wellfound.com/jobs/NNN-slug) followed by details
    pattern = re.compile(
        r'\[([^\]]+)\]\((https://wellfound\.com/jobs/(\d+)-[^)]+)\)\s*\n'
        r'\s*([^\n]+)',
        re.MULTILINE
    )
    for m in pattern.finditer(markdown):
        title = m.group(1).strip()
        url = m.group(2)
        job_id = m.group(3)
        details = m.group(4).strip()

        # Parse details: Company • Location • Salary • date
        parts = [p.strip() for p in details.split("\u2022")]  # bullet char
        if len(parts) == 1:
            parts = [p.strip() for p in details.split("•")]

        company = parts[0] if parts else "Unknown"
        location = parts[1] if len(parts) > 1 else ""
        salary = parts[2] if len(parts) > 2 else ""
        date_str = parts[3] if len(parts) > 3 else ""

        dl = details.lower()
        is_remote = any(kw in dl for kw in ["remote", "onsite or remote"])
        is_part_time = any(kw in dl for kw in ["part-time", "part time"])

        jobs.append({
            "source_id": "wellfound_" + job_id,
            "title": title, "company": company, "url": url,
            "location": location, "salary_raw": salary, "date_str": date_str,
            "is_remote": is_remote, "is_part_time": is_part_time,
            "description": details,
        })
    return jobs


def run():
    logger.info("💼 Wellfound Scraper (Firecrawl)")
    key = _load_firecrawl_key()
    if not key:
        logger.error("FIRECRAWL_API_KEY not found!")
        return

    config = load_config()
    queries = config.get("sources", {}).get("wellfound", {}).get("search_queries", DEFAULT_QUERIES)
    logger.info("   Query: %s", ", ".join(queries))

    all_jobs = []
    for i, query in enumerate(queries):
        logger.info("   🔍 '%s'...", query)
        md = _scrape_wellfound(query, key)
        if md:
            jobs = _parse_jobs(md)
            logger.info("      → %d jobs", len(jobs))
            for j in jobs:
                j["_query"] = query
            all_jobs.extend(jobs)
        if i < len(queries) - 1:
            time.sleep(REQUEST_DELAY)

    if not all_jobs:
        logger.info("   ❌ Nessun job trovato")
        return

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
            "system_id": sid, "source": "wellfound", "source_id": j["source_id"],
            "title": j["title"], "company": j["company"], "url": j["url"],
            "description": j["description"][:5000],
            "publication_date": j.get("date_str", datetime.now(timezone.utc).strftime("%Y-%m-%d")),
            "location": j["location"] or "Remote",
            "remote_type": "remote" if j["is_remote"] else None,
            "job_type": None,
            "is_remote": j["is_remote"], "is_part_time": j["is_part_time"],
            "candidate_url": j["url"],
            "source_raw": json.dumps({"query": j.get("_query",""), "salary_raw": j["salary_raw"]}),
        })
        inserted += 1

    logger.info("   💾 DB: %d nuovi inseriti", inserted)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
    run()
