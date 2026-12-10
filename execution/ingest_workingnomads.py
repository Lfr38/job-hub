#!/usr/bin/env python3
"""
Working Nomads Job Scraper — API JSON pubblica.

API: https://www.workingnomads.com/api/exposed_jobs/

Perché questa fonte (Fase 8): è forte su tech / support / operations (verificato live
2026-12-10: 42 annunci, di cui Development 25, Administration 11) e la `location` è
testo libero che dice spesso esattamente ciò che serve al candidato: 13 annunci su 42
dichiarano "Time zone: CET (+/- 3 hours)".

Campi verificati live: url, title, description (HTML), company_name, category_name,
tags, location, pub_date (ISO 8601). Non c'è un campo di scadenza.

La `location` è eterogenea: "Global", "North America", "USA", "Spain",
"Europe, LATAM, APAC, the U.S., Canada", "Time zone: CET (+/- 3 hours)". Viene passata
ai gate come location_restrictions: "North America"/"USA" cadono in modo deterministico,
"Global"/"Europe"/"CET" passano (vedi DEFAULT_LOCATION_ALLOWLIST in gates.py).
"""
import hashlib
import json
import logging
import os
import re
import sys
from datetime import datetime
from typing import Any, cast

import requests

sys.path.insert(0, os.path.dirname(__file__))
from config_loader import load_config
from gates import evaluate_job_gates
import db_client

logger = logging.getLogger("WorkingNomads")

API_URL = "https://www.workingnomads.com/api/exposed_jobs/"
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; JobSearchBot/1.0)"}

# Stesse soglie di Himalayas: il board non ha un campo part-time, quindi si guarda il testo
PART_TIME_KEYWORDS = [
    "part-time", "part time", "parttime", "mezza giornata",
    "20 hours", "25 hours", "30 hours", "4-hour", "half day",
]


def _clean_html(html_text: str) -> str:
    """Rimuove i tag e normalizza gli spazi."""
    text = re.sub(r"<[^>]+>", " ", html_text or "")
    return re.sub(r"\s+", " ", text).strip()


def _iso_to_date(value: Any) -> str:
    """'2026-12-10T08:12:10-05:00' → '2026-12-10'. Fallback: oggi."""
    try:
        return datetime.fromisoformat(value).strftime("%Y-%m-%d")
    except (TypeError, ValueError):
        return datetime.now().strftime("%Y-%m-%d")


def _location_restrictions(location: str) -> list:
    """La location è una lista di eleggibilità separata da virgole."""
    return [part.strip() for part in (location or "").split(",") if part.strip()]


def _is_part_time(title: str, description: str) -> bool:
    text = f"{title} {description}".lower()
    return any(kw in text for kw in PART_TIME_KEYWORDS)


def parse_job(job: dict) -> dict:
    """Normalizza un annuncio Working Nomads nei campi del DB. Pura, testabile offline."""
    url = job.get("url") or ""
    title = (job.get("title") or "").strip()
    description = _clean_html(job.get("description") or "")
    location = (job.get("location") or "").strip()

    return {
        "system_id": hashlib.md5(f"workingnomads_{url}".encode()).hexdigest(),
        "source": "workingnomads",
        "source_id": url,
        "title": title,
        "company": (job.get("company_name") or "").strip(),
        "url": url,
        "description": description[:5000],
        "publication_date": _iso_to_date(job.get("pub_date")),
        # Working Nomads pubblica solo ruoli remoti
        "location": location or "Remote",
        "remote_type": "restricted" if location else "worldwide",
        "job_type": (job.get("category_name") or "").strip(),
        "is_remote": True,
        "is_part_time": _is_part_time(title, description),
        "candidate_url": url,
        "source_raw": json.dumps({
            "category_name": job.get("category_name"),
            "tags": job.get("tags"),
            "location": job.get("location"),
            "pub_date": job.get("pub_date"),
        }),
    }


def _gate_payload(fields: dict, job: dict) -> dict:
    """Input per evaluate_job_gates: la location fa da vincolo di residenza."""
    return {
        "title": fields["title"],
        "description": fields["description"],
        "location": fields["location"],
        "location_restrictions": _location_restrictions(job.get("location") or ""),
    }


def fetch() -> list:
    """Scarica l'elenco completo (l'API espone tutti gli annunci attivi in una chiamata)."""
    try:
        resp = requests.get(API_URL, headers=HEADERS, timeout=25)
        resp.raise_for_status()
        data = resp.json()
    except (requests.RequestException, json.JSONDecodeError) as e:
        logger.warning(f"   errore API: {e}")
        return []

    if isinstance(data, dict):
        for key in ("jobs", "data", "results"):
            if isinstance(data.get(key), list):
                return data[key]
        return []
    return data if isinstance(data, list) else []


def run():
    """Entry point: scarica, applica i gate, salva."""
    logger.info("💼 Working Nomads Scraper (API)")

    config = load_config()
    raw_jobs = fetch()
    if not raw_jobs:
        logger.info("   ❌ Nessun annuncio raccolto")
        return

    logger.info(f"   🎯 {len(raw_jobs)} annunci raccolti")

    db_client.initialize_db()
    inserted, discarded = 0, {}

    for job in raw_jobs:
        fields = parse_job(job)
        if not fields["title"]:
            continue
        if db_client.is_job_processed(fields["system_id"]):
            continue

        ok, reason = evaluate_job_gates(_gate_payload(fields, job), config)
        if not ok:
            key = reason.split("(")[0].split(":")[0].strip()
            discarded[key] = discarded.get(key, 0) + 1
            logger.debug(f"   ⛔ {fields['title'][:45]}: {reason}")
            continue

        db_client.save_job(cast(db_client.JobData, fields))
        inserted += 1

    logger.info(f"   💾 DB: {inserted} nuovi inseriti")
    if discarded:
        elenco = ", ".join(f"{k}={v}" for k, v in sorted(discarded.items()))
        logger.info(f"   ⛔ scartati dai gate: {sum(discarded.values())} ({elenco})")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
    run()
