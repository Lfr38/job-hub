"""
Orchestratore unico del Job Hub.

Regola del refactor v2: **questo file è l'unica fonte di verità della pipeline**.
Il cron (`scripts/run_full_pipeline.sh`) e i pulsanti della dashboard lanciano
questo stesso script, e le fonti si scelgono da `sources.*.enabled` nel YAML —
prima esistevano tre orchestratori con tre set di fonti diversi.

    python run_pipeline.py                # pipeline completa
    python run_pipeline.py --only ingest  # solo ingestion
    python run_pipeline.py --only filter  # solo filtro euristico
    python run_pipeline.py --only ai      # solo valutazione AI (backlog)

Ogni fase regge il fallimento delle altre: un ingestor rotto non ferma il filtro,
una valutazione AI fallita non impedisce la notifica di quello che c'è.
L'exit code è 1 se qualche fase ha fallito, così il cron non resta silenzioso.
"""
import argparse
import logging
import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "execution"))

# Import "piatti": tutti i moduli in execution/ condividono un solo modulo
# `db_client`. Importarli come `execution.x` ne creerebbe una seconda istanza
# (stesso file, due `DB_PATH` da tenere in sincrono a mano: trappola già presa).
from config_loader import get_config
from db_client import get_stats, initialize_db
from email_notifier import main as send_notifications
from heuristic_filter import run_filters
from ingest_arbeitnow import run as ingest_arbeitnow
from ingest_himalayas import run as ingest_himalayas
from ingest_jobicy import run as ingest_jobicy
from ingest_manpower import run as ingest_manpower
from ingest_randstad import run as ingest_randstad
from ingest_remoteok import run as ingest_remoteok
from ingest_remotive import run as ingest_remotive
from ingest_wellfound import run as ingest_wellfound
from ingest_workingnomads import run as ingest_workingnomads
from ingest_wwr import run as ingest_wwr
from llm_evaluator import run_evaluation
from scraper_custom import run as scraper_custom

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger("Pipeline")

# Tabella di dispatch: aggiungere una fonte = una voce qui + un blocco nel YAML.
INGESTORS = {
    "remotive":       ("API Remotive", ingest_remotive),
    "remoteok":       ("API RemoteOK", ingest_remoteok),
    "wwr":            ("RSS We Work Remotely", ingest_wwr),
    "himalayas":      ("API Himalayas", ingest_himalayas),
    "jobicy":         ("API Jobicy (geo=europe)", ingest_jobicy),
    "workingnomads":  ("API Working Nomads", ingest_workingnomads),
    "arbeitnow":      ("API Arbeitnow", ingest_arbeitnow),
    "wellfound":      ("Firecrawl Wellfound", ingest_wellfound),
    "randstad":       ("Firecrawl Randstad", ingest_randstad),
    "manpower":       ("Firecrawl Manpower", ingest_manpower),
    "custom_scraper": ("Scraper custom", scraper_custom),
}

# LinkedIn gira in un processo separato: Playwright con browser headless è la parte
# più fragile della pipeline, e un crash del browser non deve portarsi dietro
# l'orchestratore (né lasciare il DB a metà).
LINKEDIN_SCRIPT = os.path.join(ROOT, "execution", "ingest_linkedin.py")


def _run_linkedin(cfg):
    """Esegue lo scraper LinkedIn come sottoprocesso, con timeout dal config."""
    timeout = int(cfg.get("timeout_seconds", 300))
    cmd = [sys.executable, LINKEDIN_SCRIPT, "--max-jobs", str(cfg.get("max_jobs", 8))]
    if cfg.get("max_total"):
        cmd += ["--max-total", str(cfg["max_total"])]

    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        logger.warning(f"   LinkedIn: timeout {timeout}s, proseguo senza")
        return False

    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip().splitlines()
        last = detail[-1][:200] if detail else "nessun output"
        logger.warning(f"   LinkedIn: exit {result.returncode} — {last}")
        return False
    return True


def run_ingestion(config):
    """Esegue tutte le fonti abilitate. Ritorna la lista delle fonti fallite."""
    sources = config.get("sources", {})
    enabled = [name for name in INGESTORS if (sources.get(name) or {}).get("enabled")]
    disabled = [name for name in INGESTORS if name not in enabled]

    logger.info(f"Fonti attive: {', '.join(enabled) or 'nessuna'}")
    if disabled:
        logger.info(f"Fonti disattivate: {', '.join(disabled)}")

    failures = []
    for name in enabled:
        label, runner = INGESTORS[name]
        logger.info(f">>> {name}: {label}")
        started = time.time()
        try:
            runner()
            logger.info(f"<<< {name} in {time.time() - started:.1f}s")
        except Exception as e:                      # noqa: BLE001 — una fonte non ferma le altre
            failures.append(name)
            logger.error(f"!!! {name} fallito ({time.time() - started:.1f}s): {e}")

    linkedin_cfg = sources.get("linkedin") or {}
    if linkedin_cfg.get("enabled"):
        logger.info(">>> linkedin: Playwright (cookie)")
        started = time.time()
        if _run_linkedin(linkedin_cfg):
            logger.info(f"<<< linkedin in {time.time() - started:.1f}s")
        else:
            failures.append("linkedin")
    else:
        logger.info(">>> linkedin: disattivato")

    return failures


def _phase(name, fn, failures):
    """Esegue una fase della pipeline; un'eccezione viene registrata, non propagata."""
    logger.info(f"\n─── {name} ───")
    started = time.time()
    try:
        fn()
        logger.info(f"<<< {name} in {time.time() - started:.1f}s")
    except Exception as e:                          # noqa: BLE001 — le fasi sono indipendenti
        failures.append(name)
        logger.error(f"!!! {name} fallito dopo {time.time() - started:.1f}s: {e}")
        logger.debug("traceback", exc_info=True)


def run_pipeline(only="full"):
    """
    Esegue la pipeline. `only` ∈ {full, ingest, filter, ai}.
    Ritorna (stats, failures).
    """
    config = get_config()
    initialize_db()
    failures = []

    logger.info("═" * 55)
    logger.info("        JOB HUNT PIPELINE" + ("" if only == "full" else f" — {only}"))
    logger.info("═" * 55)

    if only in ("full", "ingest"):
        logger.info("\n─── STEP 1: INGESTION ───")
        failures.extend(run_ingestion(config))

    if only in ("full", "filter"):
        _phase("STEP 2: HEURISTIC FILTER", run_filters, failures)

    if only in ("full", "ai"):
        _phase("STEP 3: AI EVALUATION", run_evaluation, failures)

    if only == "full":
        _phase("STEP 4: EMAIL NOTIFICATION", send_notifications, failures)

    stats = get_stats()

    logger.info("\n" + "═" * 55)
    if failures:
        logger.warning(f"        PIPELINE COMPLETATA CON ERRORI: {', '.join(str(f) for f in failures)}")
    else:
        logger.info("        PIPELINE COMPLETED SUCCESSFULLY")
    logger.info("═" * 55)
    logger.info(f"Database stats: {stats}")

    return stats, failures


def run_ingestion_only():
    """Compatibilità con il README: ingestion soltanto."""
    return run_pipeline("ingest")


def main():
    parser = argparse.ArgumentParser(description="Job Hub — orchestratore unico")
    parser.add_argument(
        "--only",
        choices=["full", "ingest", "filter", "ai"],
        default="full",
        help="esegui una sola fase (default: pipeline completa)",
    )
    args = parser.parse_args()

    _, failures = run_pipeline(args.only)
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
