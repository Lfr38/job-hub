import hashlib
import json
import logging
import os
import re
import sqlite3
from datetime import datetime
from typing import TypedDict, Optional, List

logger = logging.getLogger(__name__)


class JobData(TypedDict, total=False):
    system_id: str
    source: str
    source_id: str
    title: str
    company: str
    url: str
    description: str
    publication_date: str
    salary_min: Optional[int]
    salary_max: Optional[int]
    currency: Optional[str]
    location: Optional[str]
    remote_type: Optional[str]
    job_type: Optional[str]           # full-time, part-time, contract, etc.
    is_remote: bool
    is_part_time: bool
    candidate_url: Optional[str]
    source_raw: Optional[str]


DB_PATH = os.path.join(os.path.dirname(__file__), "..", ".tmp", "jobs.db")

# Colonne che identificano una riga e non possono essere cambiate da update_job()
IMMUTABLE_COLUMNS = {"system_id", "ingested_at", "dedup_key"}


def compute_dedup_key(title: Optional[str], company: Optional[str]) -> str:
    """
    Chiave di deduplicazione stabile su (titolo, azienda).

    Non si può usare lo slug della fonte come identità: su Arbeitnow cambia a ogni
    refresh dell'annuncio, e lo stesso annuncio è entrato fino a 44 volte
    (1.536 righe ridondanti su 8.163 nel DB archivio).
    """
    def normalize(value: Optional[str]) -> str:
        text = (value or "").lower().strip()
        text = re.sub(r"[^\w\s]", " ", text)   # punteggiatura → spazio
        text = re.sub(r"\s+", " ", text).strip()
        return text

    return hashlib.md5(f"{normalize(title)}|{normalize(company)}".encode()).hexdigest()


def _get_connection() -> sqlite3.Connection:
    """Returns a connection to the SQLite database, creating the directory if needed."""
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH, check_same_thread=False, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    # Evita "database is locked" quando Web UI e pipeline scrivono insieme
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def initialize_db() -> None:
    """Creates/upgrades the jobs table with migrations."""
    conn = _get_connection()
    cursor = conn.cursor()

    # Base table
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS jobs (
            system_id TEXT PRIMARY KEY,
            source TEXT,
            source_id TEXT,
            title TEXT,
            company TEXT,
            url TEXT,
            description TEXT,
            publication_date TEXT,
            ingested_at TEXT,
            status TEXT DEFAULT 'new',
            heuristic_score INTEGER DEFAULT 0,
            llm_score INTEGER DEFAULT 0,
            llm_evaluation TEXT
        )
    ''')

    # ── Migration: add new columns if they don't exist ──
    existing_cols = {row[1] for row in cursor.execute("PRAGMA table_info(jobs)")}

    new_columns = {
        "salary_min": "INTEGER",
        "salary_max": "INTEGER",
        "currency": "TEXT",
        "location": "TEXT",
        "remote_type": "TEXT",
        "job_type": "TEXT",
        "is_remote": "INTEGER DEFAULT 0",
        "is_part_time": "INTEGER DEFAULT 0",
        "candidate_url": "TEXT",
        "source_raw": "TEXT",    # raw JSON from the source (for debugging)
        "dedup_key": "TEXT",     # hash stabile title+company (refactor v2)
        "notified_at": "TEXT",   # ultima notifica riuscita (refactor v2, Fase 5)
    }

    for col_name, col_type in new_columns.items():
        if col_name not in existing_cols:
            logger.info(f"Migrating DB: adding column {col_name}")
            cursor.execute(f"ALTER TABLE jobs ADD COLUMN {col_name} {col_type}")

    # UNIQUE su dedup_key: blocca i duplicati intra-fonte e cross-fonte.
    # In SQLite più NULL sono ammessi, quindi le righe storiche non danno conflitto.
    cursor.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_jobs_dedup ON jobs(dedup_key)")

    conn.commit()
    conn.close()
    logger.info(f"Database ready at: {DB_PATH}")


def is_job_processed(system_id: str) -> bool:
    """Checks if a job with the given system_id already exists."""
    conn = _get_connection()
    cursor = conn.cursor()
    cursor.execute('SELECT 1 FROM jobs WHERE system_id = ?', (system_id,))
    result = cursor.fetchone()
    conn.close()
    return result is not None


def save_job(job_data: JobData) -> None:
    """Saves a job, ignorando i duplicati (stesso titolo + stessa azienda)."""
    conn = _get_connection()
    cursor = conn.cursor()

    ingested_at = datetime.now().isoformat()
    dedup_key = compute_dedup_key(job_data.get('title'), job_data.get('company'))

    try:
        cursor.execute('''
            INSERT OR IGNORE INTO jobs
            (system_id, source, source_id, title, company, url, description,
             publication_date, ingested_at, salary_min, salary_max, currency,
             location, remote_type, job_type, is_remote, is_part_time,
             candidate_url, source_raw, dedup_key)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', (
            job_data['system_id'],
            job_data['source'],
            job_data['source_id'],
            job_data['title'],
            job_data['company'],
            job_data['url'],
            job_data['description'],
            job_data.get('publication_date', ''),
            ingested_at,
            job_data.get('salary_min'),
            job_data.get('salary_max'),
            job_data.get('currency'),
            job_data.get('location'),
            job_data.get('remote_type'),
            job_data.get('job_type'),
            1 if job_data.get('is_remote') else 0,
            1 if job_data.get('is_part_time') else 0,
            job_data.get('candidate_url'),
            job_data.get('source_raw'),
            dedup_key,
        ))

        if cursor.rowcount == 0:
            # Annuncio già noto: completa solo gli URL mancanti, senza sovrascrivere
            # stato, punteggi o valutazione già presenti.
            cursor.execute('''
                UPDATE jobs SET
                    url = COALESCE(NULLIF(url, ''), ?),
                    candidate_url = COALESCE(NULLIF(candidate_url, ''), ?)
                WHERE dedup_key = ?
            ''', (job_data.get('url'), job_data.get('candidate_url'), dedup_key))
            logger.debug(f"Duplicato ignorato: {job_data.get('title')} @ {job_data.get('company')}")
        conn.commit()
    except sqlite3.IntegrityError:
        logger.debug(f"Job already exists, ignoring: {job_data.get('system_id')}")
        pass
    finally:
        conn.close()


def update_job(system_id: str, **kwargs) -> None:
    """
    Generic update: pass column=value pairs.

    I nomi di colonna finiscono nella query per necessità (SQL non parametrizza gli
    identificatori), quindi vanno validati contro lo schema reale: un kwarg sbagliato
    solleva ValueError invece di produrre SQL arbitrario.
    """
    if not kwargs:
        return
    conn = _get_connection()
    try:
        updatable = {row[1] for row in conn.execute("PRAGMA table_info(jobs)")} - IMMUTABLE_COLUMNS
        invalid = sorted(set(kwargs) - updatable)
        if invalid:
            raise ValueError(f"Colonne non aggiornabili: {', '.join(invalid)}")

        set_clause = ", ".join(f"{k} = ?" for k in kwargs)
        values = list(kwargs.values()) + [system_id]
        try:
            conn.execute(f'UPDATE jobs SET {set_clause} WHERE system_id = ?', values)
            conn.commit()
        except sqlite3.Error as e:
            logger.error(f"Error updating {system_id}: {e}")
    finally:
        conn.close()


def get_stats() -> dict:
    """Returns summary stats about the jobs database."""
    conn = _get_connection()
    cursor = conn.cursor()
    stats = {}
    for row in cursor.execute('SELECT status, COUNT(*) as cnt FROM jobs GROUP BY status'):
        stats[row['status']] = row['cnt']
    stats['total'] = sum(stats.values()) if stats else 0
    conn.close()
    return stats


# Quick test when run directly
if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s")
    initialize_db()
    logger.info(f"Database initialized at: {DB_PATH}")

    # Show current stats
    print("Stats:", get_stats())
