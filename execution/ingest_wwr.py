#!/usr/bin/env python3
"""
We Work Remotely Job Scraper — RSS-based (no browser, no API key).
Attribution required: link back to We Work Remotely (https://weworkremotely.com).
"""
import sys
import os
import json
import hashlib
import logging
import re
import time
from datetime import datetime, timezone
from xml.etree import ElementTree as ET
from typing import Dict, Any, Optional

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

logger = logging.getLogger("WWR")

# RSS feeds by category
RSS_FEEDS = [
    "https://weworkremotely.com/categories/remote-programming-jobs.rss",
    "https://weworkremotely.com/categories/remote-devops-sysadmin-jobs.rss",
    "https://weworkremotely.com/categories/remote-customer-support-jobs.rss",
]

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; JobSearchBot/1.0; +https://weworkremotely.com)"
}
REQUEST_DELAY = 2  # seconds between feeds


def _detect_job_type(feed_url: str) -> str:
    """Return a human-readable category from the RSS feed URL."""
    if "programming" in feed_url:
        return "programming"
    elif "devops" in feed_url:
        return "devops-sysadmin"
    elif "support" in feed_url:
        return "customer-support"
    return "other"


def _parse_title(title: str) -> tuple[str, str]:
    """Parse 'Company: Position' or 'Company: Position (Region)' into (company, position)."""
    if ": " in title:
        parts = title.split(": ", 1)
        company = parts[0].strip()
        position = parts[1].strip()
        return company, position
    return "Unknown", title


def _clean_html(html_text: str) -> str:
    """Strip HTML tags and normalize whitespace."""
    text = re.sub(r"<[^>]+>", " ", html_text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _extract_details(description: str) -> Dict[str, str]:
    """Extract headquarters, URL, and apply link from description HTML."""
    details = {
        "headquarters": "",
        "company_url": "",
        "apply_url": "",
        "description_clean": _clean_html(description),
    }

    # Extract headquarters
    hq_match = re.search(
        r"<strong>Headquarters:</strong>\s*(.*?)(?:<br|</p>)", description, re.DOTALL
    )
    if hq_match:
        details["headquarters"] = _clean_html(hq_match.group(1))

    # Extract company URL
    url_match = re.search(
        r'<strong>URL:</strong>\s*<a href="([^"]+)"', description, re.DOTALL
    )
    if url_match:
        details["company_url"] = url_match.group(1)

    # Extract apply link
    apply_match = re.search(
        r'<strong>To apply:</strong>\s*<a href="([^"]+)"', description, re.DOTALL
    )
    if apply_match:
        details["apply_url"] = apply_match.group(1)

    return details


def _detect_part_time(text: str) -> bool:
    """Check if the job text mentions part-time."""
    pt_keywords = [
        "part-time", "part time", "parttime",
        "mezza giornata", "20 hour", "25 hour",
        "30 hour", "4-hour", "half day",
    ]
    lower = text.lower()
    return any(kw in lower for kw in pt_keywords)


def _detect_remote(text: str) -> bool:
    """All WWR jobs are remote by definition, but check for explicit markers."""
    remote_keywords = [
        "remote", "work from home", "wfh", "anywhere",
        "worldwide", "100% remote", "fully remote",
    ]
    lower = text.lower()
    return any(kw in lower for kw in remote_keywords)


def fetch_feed(url: str) -> list[Dict[str, Any]]:
    """Fetch and parse a WWR RSS feed into a list of job dicts."""
    jobs = []
    try:
        resp = requests.get(url, headers=HEADERS, timeout=20)
        resp.raise_for_status()

        root = ET.fromstring(resp.content)
        ns = {"dc": "http://purl.org/dc/elements/1.1/", "media": "http://search.yahoo.com/mrss"}
        category_type = _detect_job_type(url)

        for item in root.findall(".//item"):
            title_raw = item.findtext("title", "")
            company, position = _parse_title(title_raw)

            link = item.findtext("link", "")
            guid = item.findtext("guid", "")

            # Use guid as unique ID; fallback to link
            source_id = guid if guid else link

            pub_date = item.findtext("pubDate", "")
            region = item.findtext("region", "")
            category = item.findtext("category", "")
            description = item.findtext("description", "")

            details = _extract_details(description)

            jobs.append({
                "title_raw": title_raw,
                "company": company,
                "position": position,
                "link": link,
                "guid": source_id,
                "pub_date": pub_date,
                "region": region or details.get("headquarters", ""),
                "category": category,
                "category_type": category_type,
                "description_html": description,
                "description_clean": details["description_clean"],
                "company_url": details["company_url"],
                "apply_url": details["apply_url"] or link,
            })

        logger.info(f"   {category_type:20s} → {len(jobs)} jobs")
        return jobs

    except requests.RequestException as e:
        logger.warning(f"   {url}: request error: {e}")
        return []
    except ET.ParseError as e:
        logger.warning(f"   {url}: XML parse error: {e}")
        return []
    except Exception as e:
        logger.warning(f"   {url}: unexpected error: {e}")
        return []


def run():
    """Main entry point: fetch all feeds and save new jobs to DB."""
    logger.info("🌍 We Work Remotely Scraper (RSS)")

    config = load_config()
    wwr_config = config.get("sources", {}).get("wwr", {})
    feeds = wwr_config.get("feeds", RSS_FEEDS)

    all_jobs = []
    for feed_url in feeds:
        jobs = fetch_feed(feed_url)
        for j in jobs:
            j["_feed"] = feed_url
        all_jobs.extend(jobs)
        if feed_url != feeds[-1]:
            time.sleep(REQUEST_DELAY)

    if not all_jobs:
        logger.info("   ❌ Nessun job trovato")
        return

    logger.info(f"   🎯 {len(all_jobs)} job totali")

    # Save to DB
    db_client.initialize_db()
    inserted = 0
    discarded = {}

    for j in all_jobs:
        system_id = hashlib.md5(f"wwr_{j['guid']}".encode()).hexdigest()
        if db_client.is_job_processed(system_id):
            continue

        is_part_time = _detect_part_time(f"{j['position']} {j['description_clean']}")
        # All WWR jobs are remote
        is_remote = True

        # Il campo region è spesso "USA Only" / "Europe Only": quando contiene "only"
        # è un vincolo geografico vero e va passato ai gate.
        region = j.get("region", "") or ""
        restrictions = [region] if "only" in region.lower() else []

        ok, reason = evaluate_job_gates({
            "title": j["position"],
            "description": j["description_clean"],
            "location": region,
            "location_restrictions": restrictions,
        }, config)
        if not ok:
            key = reason.split("(")[0].split(":")[0].strip()
            discarded[key] = discarded.get(key, 0) + 1
            logger.debug(f"   ⛔ {j['position'][:45]}: {reason}")
            continue

        source_raw = json.dumps({
            "feed": j.get("_feed", ""),
            "guid": j["guid"],
            "region": j["region"],
            "category": j["category"],
            "company_url": j.get("company_url", ""),
        })

        db_client.save_job({
            "system_id": system_id,
            "source": "wwr",
            "source_id": j["guid"],
            "title": j["position"],
            "company": j["company"],
            "url": j["link"],
            "description": j["description_clean"][:5000],
            "publication_date": j.get("pub_date", datetime.now(timezone.utc).strftime("%Y-%m-%d")),
            "location": j["region"] or "Remote",
            "remote_type": "remote",
            "job_type": j.get("category_type"),
            "is_remote": is_remote,
            "is_part_time": is_part_time,
            "candidate_url": j["apply_url"],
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
