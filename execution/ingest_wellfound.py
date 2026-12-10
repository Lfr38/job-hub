#!/usr/bin/env python3
"""
Wellfound Job Scraper — via Firecrawl API (bypasses DataDome CAPTCHA).
Reads FIRECRAWL_API_KEY from ~/.hermes/.env or project .env.
"""
import sys, os, json, re, hashlib, logging, time
from datetime import datetime, timezone
from urllib.parse import quote

sys.path.insert(0, os.path.dirname(__file__))
from config_loader import load_config
from firecrawl_client import load_api_key, scrape_markdown
from gates import config_for_source, evaluate_job_gates
import db_client

logger = logging.getLogger("Wellfound")

DEFAULT_QUERIES = [
    "cybersecurity", "python developer", "security engineer",
    "IT support", "prompt engineer", "AI engineer",
]
REQUEST_DELAY = 3
WELLFOUND_WAIT_MS = 5000


def _scrape_wellfound(query: str, key: str) -> str:
    """Markdown delle offerte Wellfound per una query, via Firecrawl (bypassa DataDome)."""
    url = "https://wellfound.com/jobs?q=" + quote(query)
    return scrape_markdown(url, key, wait_ms=WELLFOUND_WAIT_MS, timeout=60)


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
    key = load_api_key()
    if not key:
        logger.error("FIRECRAWL_API_KEY not found!")
        return

    config = load_config()
    gate_config = config_for_source(config, "wellfound")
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
    if discarded:
        elenco = ", ".join(f"{k}={v}" for k, v in sorted(discarded.items()))
        logger.info("   ⛔ scartati dai gate: %d (%s)", sum(discarded.values()), elenco)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
    run()
