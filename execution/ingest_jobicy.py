#!/usr/bin/env python3
"""
Jobicy Job Scraper — API JSON pubblica con filtro geografico nativo.

API: https://jobicy.com/api/v2/remote-jobs?count=50&geo=europe

Perché questa fonte (Fase 8): Jobicy accetta `geo=europe` **a monte**, quindi il
rumore "US only" viene tagliato alla fonte invece che a valle da regex. Verificato
live (2026-12-10) sui campi restituiti:
    id, url, jobTitle, companyName, jobGeo (stringa: "EMEA", "UK,  USA", "Europe"),
    jobType (LISTA: ['Full-Time']), jobLevel (stringa), pubDate / expiryDate (ISO 8601),
    jobDescription (HTML, ~6k caratteri), salaryMin / salaryMax / salaryCurrency (~40%),
    jobIndustry (lista).

`jobGeo` è l'informazione di residenza: viene passata ai gate come location_restrictions,
così "UK,  USA" viene scartato in modo deterministico e "Europe"/"EMEA" passa.
"""
import hashlib
import json
import logging
import os
import re
import sys
import time
from datetime import datetime
from typing import Any, cast

import requests

sys.path.insert(0, os.path.dirname(__file__))
from config_loader import load_config
from gates import evaluate_job_gates
import db_client

logger = logging.getLogger("Jobicy")

API_URL = "https://jobicy.com/api/v2/remote-jobs"
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; JobSearchBot/1.0)"}
DEFAULT_COUNT = 50          # massimo accettato dall'API
DEFAULT_GEOS = ["europe", "anywhere"]
REQUEST_DELAY = 1.0


def _clean_html(html_text: str) -> str:
    """Rimuove i tag e normalizza gli spazi."""
    text = re.sub(r"<[^>]+>", " ", html_text or "")
    return re.sub(r"\s+", " ", text).strip()


def _iso_to_date(value: Any) -> str:
    """'2026-12-10T07:51:02+00:00' → '2026-12-10'. Fallback: oggi."""
    try:
        return datetime.fromisoformat(value).strftime("%Y-%m-%d")
    except (TypeError, ValueError):
        return datetime.now().strftime("%Y-%m-%d")


def _geo_restrictions(job_geo: str) -> list:
    """'UK,  USA' → ['UK', 'USA']. Stringa vuota → nessun vincolo."""
    return [part.strip() for part in (job_geo or "").split(",") if part.strip()]


def _job_types(raw) -> list:
    """jobType è una lista, ma non fidarsi: l'API può restituire una stringa."""
    if isinstance(raw, list):
        return [str(x) for x in raw if x]
    if isinstance(raw, str) and raw:
        return [raw]
    return []


def parse_job(job: dict) -> dict:
    """
    Normalizza un annuncio Jobicy nei campi del DB. Funzione pura (testabile offline).

    Nota: `is_remote` è sempre True — Jobicy pubblica solo annunci remoti. Un jobGeo
    ristretto (es. "UK") toglie l'eleggibilità, non la natura remota.
    """
    job_id = str(job.get("id") or "")
    geos = _geo_restrictions(job.get("jobGeo") or "")
    types = _job_types(job.get("jobType"))
    description = _clean_html(job.get("jobDescription") or "")

    return {
        "system_id": hashlib.md5(f"jobicy_{job_id}".encode()).hexdigest(),
        "source": "jobicy",
        "source_id": job_id,
        "title": (job.get("jobTitle") or "").strip(),
        "company": (job.get("companyName") or "").strip(),
        "url": job.get("url") or "",
        "description": description[:5000],
        "publication_date": _iso_to_date(job.get("pubDate")),
        "salary_min": job.get("salaryMin"),
        "salary_max": job.get("salaryMax"),
        "currency": job.get("salaryCurrency"),
        "location": ", ".join(geos) if geos else "Remote",
        "remote_type": "restricted" if geos else "worldwide",
        "job_type": ", ".join(types),
        "is_remote": True,
        "is_part_time": any("part" in t.lower() for t in types),
        "candidate_url": job.get("url") or "",
        "source_raw": json.dumps({
            "id": job_id,
            "jobGeo": job.get("jobGeo"),
            "jobType": types,
            "jobLevel": job.get("jobLevel"),
            "jobIndustry": job.get("jobIndustry"),
            "jobSlug": job.get("jobSlug"),
            "expiryDate": job.get("expiryDate"),
        }),
    }


def _gate_payload(fields: dict, job: dict) -> dict:
    """Costruisce l'input per evaluate_job_gates da un annuncio già normalizzato."""
    return {
        "title": fields["title"],
        "description": fields["description"],
        "location": fields["location"],
        "location_restrictions": _geo_restrictions(job.get("jobGeo") or ""),
        "expiry_epoch": job.get("expiryDate"),
    }


def fetch(geo: str, count: int = DEFAULT_COUNT) -> dict:
    """Una pagina di annunci per un'area geografica."""
    try:
        resp = requests.get(
            API_URL, params={"count": count, "geo": geo}, headers=HEADERS, timeout=25
        )
        resp.raise_for_status()
        return resp.json()
    except (requests.RequestException, json.JSONDecodeError) as e:
        logger.warning(f"   geo={geo}: errore API: {e}")
        return {"jobs": []}


def run():
    """Entry point: una richiesta per ogni geo configurata, poi gate e salvataggio."""
    logger.info("🧭 Jobicy Scraper (API, filtro geo nativo)")

    config = load_config()
    jobicy_config = config.get("sources", {}).get("jobicy", {}) or {}
    count = jobicy_config.get("count", DEFAULT_COUNT)
    geos = jobicy_config.get("geos", DEFAULT_GEOS)

    raw_jobs, seen_ids = [], set()
    for geo in geos:
        data = fetch(geo, count)
        jobs = data.get("jobs") or []
        logger.info(
            f"   geo={geo}: {len(jobs)} annunci "
            f"(jobCount {data.get('jobCount', '?')}, hasMore {data.get('hasMore')})"
        )
        for job in jobs:
            job_id = str(job.get("id"))
            if job_id in seen_ids:
                continue
            seen_ids.add(job_id)
            raw_jobs.append(job)
        time.sleep(REQUEST_DELAY)

    if not raw_jobs:
        logger.info("   ❌ Nessun annuncio raccolto")
        return

    logger.info(f"   🎯 {len(raw_jobs)} annunci unici ({', '.join(geos)})")

    db_client.initialize_db()
    inserted, discarded = 0, {}

    for job in raw_jobs:
        fields = parse_job(job)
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
