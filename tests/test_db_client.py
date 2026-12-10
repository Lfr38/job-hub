"""
Contratti di `execution/db_client.py` per il refactor v2 (Fase 2).

Coprono: deduplicazione stabile, whitelist delle colonne in update_job,
busy_timeout. Ogni test usa un DB temporaneo: mai `.tmp/jobs.db` reale.
"""
import os
import sqlite3
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'execution'))

import db_client


@pytest.fixture
def tmp_db(tmp_path, monkeypatch):
    """Punta db_client su un DB temporaneo e ne crea lo schema."""
    path = tmp_path / "jobs.db"
    monkeypatch.setattr(db_client, "DB_PATH", str(path))
    db_client.initialize_db()
    return str(path)


def _job(slug, title="Junior SOC Analyst", company="Acme Srl", **extra):
    data = {
        "system_id": f"test_{slug}",
        "source": "test",
        "source_id": slug,
        "title": title,
        "company": company,
        "url": f"https://example.com/{slug}",
        "description": "Descrizione abbastanza lunga da essere valutabile. " * 5,
        "publication_date": "2026-12-01",
        "location": "Remote",
        "is_remote": True,
        "is_part_time": False,
    }
    data.update(extra)
    return data


# ── Deduplicazione (oggi: system_id = hash dello slug, che su Arbeitnow cambia) ──

def test_compute_dedup_key_normalizza_titolo_e_company(tmp_db):
    """Maiuscole, spazi doppi e punteggiatura non devono cambiare la chiave."""
    if not hasattr(db_client, "compute_dedup_key"):
        pytest.fail(
            "db_client.compute_dedup_key() non esiste: va aggiunta nella Fase 2.2 "
            "(dedup stabile su title+company, non sullo slug della fonte)"
        )
    a = db_client.compute_dedup_key("Senior Python Dev ", "ACME  Srl")
    b = db_client.compute_dedup_key("senior python dev", "acme srl")
    c = db_client.compute_dedup_key("Senior Python Dev!", "ACME srl.")
    assert a == b, "la normalizzazione deve ignorare maiuscole e spazi"
    assert a == c, "la normalizzazione deve ignorare la punteggiatura"


def test_compute_dedup_key_distingue_aziende_diverse(tmp_db):
    if not hasattr(db_client, "compute_dedup_key"):
        pytest.fail("db_client.compute_dedup_key() non esiste (Fase 2.2)")
    assert db_client.compute_dedup_key("Python Dev", "Acme") != \
           db_client.compute_dedup_key("Python Dev", "Beta")


def test_save_job_deduplica_stesso_titolo_e_azienda(tmp_db):
    """Caso reale: lo slug di Arbeitnow cambia e lo stesso annuncio entra 44 volte."""
    db_client.save_job(_job("slug-vecchio"))
    db_client.save_job(_job("slug-nuovo"))

    conn = sqlite3.connect(tmp_db)
    n = conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
    conn.close()
    assert n == 1, f"attesa 1 riga (dedup su title+company), trovate {n}"


def test_save_job_annunci_diversi_restano_separati(tmp_db):
    db_client.save_job(_job("a", title="Junior SOC Analyst"))
    db_client.save_job(_job("b", title="Python Developer"))

    conn = sqlite3.connect(tmp_db)
    n = conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
    conn.close()
    assert n == 2


# ── update_job: nomi di colonna da kwargs (interpolazione SQL) ──

def test_update_job_rifiuta_colonna_inesistente(tmp_db):
    """Oggi l'errore SQL viene inghiottito da un except generico: deve essere esplicito."""
    db_client.save_job(_job("x"))
    with pytest.raises(ValueError):
        db_client.update_job("test_x", colonna_che_non_esiste=1)


def test_update_job_aggiorna_colonna_valida(tmp_db):
    db_client.save_job(_job("y"))
    db_client.update_job("test_y", status="ai_pass", llm_score=88)

    conn = sqlite3.connect(tmp_db)
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT status, llm_score FROM jobs WHERE system_id = ?", ("test_y",)).fetchone()
    conn.close()
    assert row["status"] == "ai_pass"
    assert row["llm_score"] == 88


# ── Funzioni morte con SQL interpolato ──

@pytest.mark.parametrize("name", ["get_jobs_by_conditions", "get_jobs_by_status"])
def test_funzioni_con_sql_interpolato_rimosse(name):
    """Nessun chiamante: interpollano una WHERE/clausola arbitraria e vanno eliminate."""
    assert not hasattr(db_client, name), (
        f"db_client.{name}() interpola SQL e non ha chiamanti: va rimossa nella Fase 2.3"
    )


# ── Concorrenza ──

def test_busy_timeout_configurato(tmp_db):
    conn = db_client._get_connection()
    try:
        timeout = conn.execute("PRAGMA busy_timeout").fetchone()[0]
    finally:
        conn.close()
    assert timeout == 5000, f"busy_timeout atteso 5000ms, trovato {timeout}"
