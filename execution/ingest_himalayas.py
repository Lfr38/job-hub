#!/usr/bin/env python3
"""
Himalayas Job Scraper — public JSON API (no key needed).
API: https://himalayas.app/jobs/api
"""
import sys
import os
import json
import hashlib
import logging
import time
from datetime import datetime, timezone

try:
    import requests
except ImportError:
    import subprocess
    subprocess.check_call([sys.executable, "-m", "pip", "install", "requests", "-q"])
    import requests  # noqa: F811

sys.path.insert(0, os.path.dirname(__file__))
from config_loader import load_config
from gates import evaluate_job_gates
import db_client

logger = logging.getLogger("Himalayas")

API_URL = "https://himalayas.app/jobs/api"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; JobSearchBot/1.0)"
}
PAGE_SIZE = 20
MAX_PAGES = 10  # 200 jobs per run max
REQUEST_DELAY = 1.5  # seconds between pages


def _clean_html(html_text: str) -> str:
    """Strip HTML tags and normalize whitespace."""
    import re
    text = re.sub(r"<[^>]+>", " ", html_text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _detect_part_time(employment_type: str, description: str) -> bool:
    """Check if the job is part-time from employmentType or description."""
    if employment_type and "part" in employment_type.lower():
        return True
    lower = description.lower()
    pt_keywords = [
        "part-time", "part time", "parttime",
        "mezza giornata", "20 hours", "25 hours",
        "30 hours", "4-hour", "half day",
    ]
    return any(kw in lower for kw in pt_keywords)


def _detect_remote(location_restrictions: list[str], description: str) -> bool:
    """Check if the job is remote. Himalayas jobs with no location restrictions are worldwide remote."""
    # Empty location restrictions = worldwide / remote
    if not location_restrictions or len(location_restrictions) == 0:
        return True
    lower = description.lower()
    remote_keywords = [
        "remote", "work from home", "wfh", "anywhere",
        "worldwide", "100% remote", "fully remote",
        "work from anywhere",
    ]
    return any(kw in lower for kw in remote_keywords)


def fetch_page(offset: int, limit: int = PAGE_SIZE) -> dict:
    """Fetch one page of jobs from the Himalayas API."""
    params = {"offset": offset, "limit": limit}
    try:
        resp = requests.get(API_URL, params=params, headers=HEADERS, timeout=20)
        resp.raise_for_status()
        return resp.json()
    except requests.RequestException as e:
        logger.warning(f"   offset={offset}: request error: {e}")
        return {"jobs": [], "totalCount": 0}
    except json.JSONDecodeError as e:
        logger.warning(f"   offset={offset}: JSON error: {e}")
        return {"jobs": [], "totalCount": 0}


def _extract_salary(job: dict) -> tuple:
    """Extract salary info from a Himalayas job object."""
    min_sal = job.get("minSalary")
    max_sal = job.get("maxSalary")
    currency = job.get("currency")
    # Convert string salaries to int if possible
    if isinstance(min_sal, str):
        try:
            min_sal = int(float(min_sal))
        except (ValueError, TypeError):
            min_sal = None
    if isinstance(max_sal, str):
        try:
            max_sal = int(float(max_sal))
        except (ValueError, TypeError):
            max_sal = None
    return min_sal, max_sal, currency


def run():
    """Main entry point."""
    logger.info("🏔️  Himalayas Scraper (API)")

    config = load_config()
    hima_config = config.get("sources", {}).get("himalayas", {})
    max_pages = hima_config.get("max_pages", MAX_PAGES)
    page_size = hima_config.get("page_size", PAGE_SIZE)

    all_jobs = []
    total_available = 0

    for page_num in range(max_pages):
        offset = page_num * page_size
        data = fetch_page(offset, page_size)

        if page_num == 0:
            total_available = data.get("totalCount", 0)
            logger.info(f"   {total_available:,} jobs totali disponibili")

        page_jobs = data.get("jobs", [])
        if not page_jobs:
            logger.info(f"   offset={offset}: nessun job")
            break

        all_jobs.extend(page_jobs)
        logger.info(f"   Pagina {page_num+1}/{max_pages}: {len(page_jobs)} jobs (offset={offset})")

        if len(page_jobs) < page_size:
            # Last page
            break

        if page_num < max_pages - 1:
            time.sleep(REQUEST_DELAY)

    if not all_jobs:
        logger.info("   ❌ Nessun job trovato")
        return

    logger.info(f"   🎯 {len(all_jobs)} job raccolti (da {total_available:,} totali)")

    # Save to DB
    db_client.initialize_db()
    inserted = 0
    discarded = {}   # motivo → numero di annunci scartati dai gate

    for j in all_jobs:
        guid = j.get("guid", j.get("applicationLink", ""))
        system_id = hashlib.md5(f"himalayas_{guid}".encode()).hexdigest()
        if db_client.is_job_processed(system_id):
            continue

        employment_type = j.get("employmentType", "")
        title = j.get("title", "")
        company = j.get("companyName", "")
        description = _clean_html(j.get("description", ""))
        location_restrictions = j.get("locationRestrictions", [])
        categories = j.get("categories", [])
        seniority = j.get("seniority", [])

        is_part_time = _detect_part_time(employment_type, title + " " + description)
        is_remote = _detect_remote(location_restrictions, description)

        min_sal, max_sal, currency = _extract_salary(j)

        # Determine remote_type
        if not location_restrictions:
            remote_type = "worldwide"
        elif len(location_restrictions) == 1:
            remote_type = f"country:{location_restrictions[0]}"
        else:
            remote_type = "restricted"

        # Location: join restrictions or "Remote"
        location = ", ".join(location_restrictions) if location_restrictions else "Remote"

        # I fusi ammessi sono il dato più utile all'LLM per la fascia 05:00-14:00 CET
        timezones = j.get("timezoneRestrictions") or []
        if timezones:
            description = f"{description}\n\nTimezones allowed (UTC offsets): {timezones}"

        # Map employmentType to job_type (standardize)
        job_type = employment_type  # "Full Time", "Part Time", "Contract", etc.

        source_raw = json.dumps({
            "guid": guid,
            "employmentType": employment_type,
            "categories": categories,
            "seniority": seniority,
            "locationRestrictions": location_restrictions,
            "timezones": timezones,
            "companySlug": j.get("companySlug", ""),
        })

        # ── Gate deterministici: descrizione minima, scadenza, residenza, fuso ──
        ok, reason = evaluate_job_gates({
            "title": title,
            "description": description,
            "location": location,
            "location_restrictions": location_restrictions,
            "timezone_restrictions": timezones,
            "expiry_epoch": j.get("expiryDate"),
        }, config)
        if not ok:
            key = reason.split("(")[0].split(":")[0].strip()
            discarded[key] = discarded.get(key, 0) + 1
            logger.debug(f"   ⛔ {title[:45]}: {reason}")
            continue

        db_client.save_job({
            "system_id": system_id,
            "source": "himalayas",
            "source_id": guid,
            "title": title,
            "company": company,
            "url": j.get("applicationLink", ""),
            "description": description[:5000],
            "publication_date": datetime.fromtimestamp(
                j.get("pubDate", time.time()), tz=timezone.utc
            ).strftime("%Y-%m-%d"),
            "salary_min": min_sal,
            "salary_max": max_sal,
            "currency": currency,
            "location": location,
            "remote_type": remote_type,
            "job_type": job_type,
            "is_remote": is_remote,
            "is_part_time": is_part_time,
            "candidate_url": j.get("applicationLink", ""),
            "source_raw": source_raw,
        })
        inserted += 1

    logger.info(f"   💾 DB: {inserted} nuovi inseriti")
    if discarded:
        elenco = ", ".join(f"{k}={v}" for k, v in sorted(discarded.items()))
        logger.info(f"   ⛔ scartati dai gate: {sum(discarded.values())} ({elenco})")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
    run()
