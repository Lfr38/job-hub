"""
Contratti di `execution/email_notifier.py` per il refactor v2 (Fase 5).

Tre garanzie:
  1. un job `ai_pass` **vecchio** viene notificato (oggi la finestra di 8h lo perde);
  2. dopo l'invio lo stato diventa `notified`;
  3. se `EMAIL_PASSWORD` manca, main() esce pulito invece di far crashare il cron.

SMTP sostituito da un finto: nessuna rete, nessuna email reale.
Nessun test tocca `.tmp/jobs.db`: ogni fixture usa un DB temporaneo.
"""
import os
import smtplib
import sqlite3
import sys
from datetime import datetime, timedelta

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'execution'))

import db_client
import email_notifier


class FakeSMTP:
    """Sostituisce smtplib.SMTP_SSL registrando gli invii."""

    sent = []

    def __init__(self, *args, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def login(self, user, password):
        FakeSMTP.authenticated = bool(user and password)

    def sendmail(self, from_addr, to_addrs, msg):
        FakeSMTP.sent.append({"from": from_addr, "to": to_addrs, "msg": msg})


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    """DB temporaneo condiviso da tutti i moduli che ne tengono un path."""
    path = str(tmp_path / "jobs.db")
    monkeypatch.setattr(db_client, "DB_PATH", path)
    monkeypatch.setattr(email_notifier, "DB_PATH", path)

    try:
        import notify_new_jobs
        if hasattr(notify_new_jobs, "DB_PATH"):
            monkeypatch.setattr(notify_new_jobs, "DB_PATH", path)
    except ImportError:
        pass  # Fase 5 lo elimina: il test deve restare valido dopo

    db_client.initialize_db()
    return path


@pytest.fixture
def smtp(monkeypatch):
    FakeSMTP.sent = []
    monkeypatch.setattr(smtplib, "SMTP_SSL", FakeSMTP)
    monkeypatch.setattr(email_notifier, "EMAIL_PASSWORD", "fake-app-password", raising=False)
    # Mittente/destinatario non hanno più default nel codice (il repo non contiene recapiti):
    # il test li fissa, com'è giusto che sia per una configurazione d'ambiente.
    monkeypatch.setattr(email_notifier, "EMAIL_FROM", "mittente@example.com", raising=False)
    monkeypatch.setattr(email_notifier, "EMAIL_TO", "destinatario@example.com", raising=False)
    monkeypatch.setattr(email_notifier, "DASHBOARD_URL", "", raising=False)
    return FakeSMTP


def _seed(path, *, status="ai_pass", score=80, hours_ago=72, title="Junior SOC Analyst"):
    """Inserisce un job con ingest nel passato. hours_ago=72 → 3 giorni fa."""
    ingested = (datetime.now() - timedelta(hours=hours_ago)).isoformat()
    conn = sqlite3.connect(path)
    conn.execute(
        """
        INSERT INTO jobs (system_id, source, source_id, title, company, url, description,
                          publication_date, ingested_at, status, heuristic_score, llm_score,
                          llm_evaluation, location)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "seed_1", "test", "seed_1", title, "Acme Srl",
            "https://example.com/1", "Descrizione del ruolo.",
            "2026-12-01", ingested, status, 40, score,
            '{"score": %d, "summary": "buon match"}' % score,
            "Remote",
        ),
    )
    conn.commit()
    conn.close()


def _status_of(path, system_id="seed_1"):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT status FROM jobs WHERE system_id = ?", (system_id,)).fetchone()
    conn.close()
    return row["status"] if row else None


def _decoded_body(raw_message):
    """Testo leggibile dell'email: il corpo HTML viaggia in base64."""
    from email import message_from_string

    parts = []
    for part in message_from_string(raw_message).walk():
        if part.get_content_maintype() == "multipart":
            continue
        payload = part.get_payload(decode=True)
        if payload:
            parts.append(payload.decode(part.get_content_charset() or "utf-8", errors="replace"))
    return "\n".join(parts)


# ── 1. La finestra di 8 ore non deve far perdere i job vecchi ──

def test_job_vecchio_viene_notificato(db_path, smtp):
    """Un ai_pass di 3 giorni fa, mai notificato, deve comparire nell'email."""
    _seed(db_path, hours_ago=72)
    email_notifier.main()

    assert len(smtp.sent) == 1, (
        "un ai_pass valutato in ritardo non deve essere perso: "
        "la finestra LOOKBACK_HOURS=8 va sostituita con notified_at IS NULL"
    )
    assert "Junior SOC Analyst" in _decoded_body(smtp.sent[0]["msg"])


def test_job_gia_notificato_non_viene_rinviato(db_path, smtp):
    _seed(db_path, hours_ago=72)
    email_notifier.main()
    email_notifier.main()

    assert len(smtp.sent) == 1, "il secondo giro non deve rimandare la stessa email"


# ── 2. Stato notified dopo l'invio ──

def test_dopo_invio_lo_stato_diventa_notified(db_path, smtp):
    _seed(db_path, hours_ago=72)
    email_notifier.main()

    assert _status_of(db_path) == "notified", (
        "dopo l'invio il job va marcato 'notified' (nuovo stato, gestito anche in webui.py)"
    )


def test_job_ai_reject_non_viene_notificato(db_path, smtp):
    _seed(db_path, status="ai_reject", score=20, hours_ago=1)
    email_notifier.main()
    assert smtp.sent == []


# ── 3. Password mancante: uscita pulita, non crash ──

def test_password_mancante_non_solleva(db_path, smtp, monkeypatch):
    monkeypatch.setattr(email_notifier, "EMAIL_PASSWORD", None, raising=False)
    _seed(db_path, hours_ago=72)

    email_notifier.main()  # non deve sollevare: oggi smtplib.login(None) fa TypeError
    assert smtp.sent == []
    assert _status_of(db_path) == "ai_pass", (
        "senza invio riuscito lo stato non deve avanzare a notified"
    )


# ── Codice morto da rimuovere ──

def test_notify_new_jobs_rimosso():
    """Si dichiara 'Telegram notification' ma fa solo print: assorbito in Fase 5."""
    with pytest.raises(ImportError):
        import notify_new_jobs  # noqa: F401


# ── 4. Nessun recapito dentro il repo: mittente e destinatario vengono dall'ambiente ──

def test_resolve_preferisce_la_config(monkeypatch):
    monkeypatch.setenv("NOTIFY_EMAIL_TO", "da-ambiente@example.com")

    assert email_notifier._resolve("da-config@example.com", "NOTIFY_EMAIL_TO") == "da-config@example.com"


def test_resolve_usa_l_ambiente_se_la_config_e_vuota(monkeypatch):
    """È il caso normale: nel YAML i campi sono vuoti perché il file è versionato."""
    monkeypatch.setenv("NOTIFY_EMAIL_TO", "da-ambiente@example.com")

    assert email_notifier._resolve("", "NOTIFY_EMAIL_TO") == "da-ambiente@example.com"


def test_resolve_vuoto_se_non_c_e_niente(monkeypatch):
    monkeypatch.delenv("NOTIFY_EMAIL_TO", raising=False)

    assert email_notifier._resolve(None, "NOTIFY_EMAIL_TO") == ""


def test_destinatario_mancante_non_invia(db_path, smtp, monkeypatch):
    """Configurazione incompleta = nessuna email e stato fermo, non un invio a vuoto."""
    monkeypatch.setattr(email_notifier, "EMAIL_TO", "", raising=False)
    _seed(db_path, hours_ago=72)

    email_notifier.main()

    assert smtp.sent == []
    assert _status_of(db_path) == "ai_pass"


def test_corpo_senza_dashboard_non_mette_link_rotti(db_path, monkeypatch):
    """Senza URL configurato il pulsante non deve esistere: meglio nessun link che uno rotto."""
    monkeypatch.setattr(email_notifier, "DASHBOARD_URL", "", raising=False)

    corpo = email_notifier.build_email_body([])

    assert "?status=ai_pass" not in corpo


def test_corpo_con_dashboard_mette_il_pulsante(db_path, monkeypatch):
    """Controprova: con l'URL configurato il pulsante c'è (altrimenti il test sopra passerebbe a vuoto)."""
    monkeypatch.setattr(email_notifier, "DASHBOARD_URL", "http://esempio:8080", raising=False)

    corpo = email_notifier.build_email_body([])

    assert "http://esempio:8080?status=ai_pass" in corpo
