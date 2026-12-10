#!/usr/bin/env python3
"""
Invia via SMTP gli annunci AI-passati che non sono mai stati notificati.

Regola (refactor v2): la notifica non è legata a una finestra temporale ma allo
stato. Un annuncio `ai_pass` con `notified_at IS NULL` viene mandato, e solo dopo
un invio riuscito passa a `notified`. La vecchia finestra `LOOKBACK_HOURS = 8`
perdeva per sempre gli annunci valutati in ritardo (i 25 filtered_pass del 10/07
non sarebbero mai stati emailati).

La password SMTP arriva dal `.env` condiviso di Hermes (`~/.hermes/.env`), letta da
`config_loader.load_shared_env()`: la stessa credenziale serve agli altri progetti.
Mittente, destinatario e URL della dashboard da `job_search_config.yaml` (`notifications.*`).
"""
import json
import logging
import os
import smtplib
import sqlite3
import ssl
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(__file__))
from config_loader import get_config, load_shared_env

load_shared_env()

logger = logging.getLogger(__name__)

DB_PATH = os.path.join(os.path.dirname(__file__), '..', '.tmp', 'jobs.db')

SMTP_SERVER = "smtp.gmail.com"
SMTP_PORT = 465


def _resolve(config_value, *env_names: str) -> str:
    """
    Valore dalla config YAML se compilato, altrimenti dal primo nome d'ambiente presente.

    Nel YAML i campi sono vuoti perché quel file è versionato: recapiti e IP stanno
    nell'ambiente, che non finisce in git. `""` se non c'è niente da nessuna delle due parti.
    """
    for candidate in (config_value, *(os.getenv(n) for n in env_names)):
        if candidate and str(candidate).strip():
            return str(candidate).strip()
    return ""


_notifications = (get_config().get("notifications") or {})

# Nessun indirizzo di default nel codice: il repo non deve contenere recapiti di nessuno.
EMAIL_FROM = _resolve(_notifications.get("email_from"), "EMAIL_ADDRESS")
EMAIL_TO = _resolve(_notifications.get("email_to"), "NOTIFY_EMAIL_TO")
DASHBOARD_URL = _resolve(_notifications.get("dashboard_url"), "NOTIFY_DASHBOARD_URL")

# Segreto: solo da ambiente, letto a runtime (non congelato in un default)
EMAIL_PASSWORD = os.getenv("EMAIL_PASSWORD")


def get_new_passed_jobs():
    """Annunci `ai_pass` mai notificati, senza finestra temporale."""
    if not os.path.exists(DB_PATH):
        return []

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    rows = conn.execute('''
        SELECT system_id, title, company, location, url, llm_score, llm_evaluation,
               description, source, ingested_at
        FROM jobs
        WHERE status = 'ai_pass' AND notified_at IS NULL
        ORDER BY llm_score DESC
    ''').fetchall()
    conn.close()
    return rows


def mark_notified(system_ids):
    """Porta i job a `notified` solo dopo un invio riuscito."""
    if not system_ids:
        return
    conn = sqlite3.connect(DB_PATH)
    try:
        now = datetime.now().isoformat()
        conn.executemany(
            "UPDATE jobs SET status = 'notified', notified_at = ? WHERE system_id = ?",
            [(now, sid) for sid in system_ids],
        )
        conn.commit()
    finally:
        conn.close()


def build_email_body(jobs):
    """Build HTML email body with top 5 jobs and summary."""
    now = datetime.now()
    date_str = now.strftime("%d/%m/%Y")
    time_str = now.strftime("%H:%M")

    # Stats
    conn = sqlite3.connect(DB_PATH)
    total = conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
    aipass = conn.execute("SELECT COUNT(*) FROM jobs WHERE status='ai_pass'").fetchone()[0]
    pending = conn.execute("SELECT COUNT(*) FROM jobs WHERE status='filtered_pass'").fetchone()[0]
    rejected = conn.execute("SELECT COUNT(*) FROM jobs WHERE status='ai_reject'").fetchone()[0]
    conn.close()

    # Build HTML
    html = f"""
    <html><body style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;background:#0d1117;color:#e6edf3;padding:20px">
    <div style="max-width:600px;margin:0 auto;background:#161b22;border:1px solid #30363d;border-radius:12px;padding:24px">

    <h2 style="color:#58a6ff;margin:0 0 4px">🧑‍💻 Job Hub — Report</h2>
    <p style="color:#8b949e;font-size:13px;margin:0 0 20px">{date_str} alle {time_str}</p>

    <div style="display:flex;gap:8px;margin-bottom:20px">
      <div style="flex:1;text-align:center;background:#0d1117;border:1px solid #30363d;border-radius:8px;padding:10px">
        <div style="font-size:22px;font-weight:700;color:#58a6ff">{total}</div>
        <div style="font-size:11px;color:#8b949e">Totale DB</div>
      </div>
      <div style="flex:1;text-align:center;background:#0d1117;border:1px solid #30363d;border-radius:8px;padding:10px">
        <div style="font-size:22px;font-weight:700;color:#3fb950">{aipass}</div>
        <div style="font-size:11px;color:#8b949e">AI Pass</div>
      </div>
      <div style="flex:1;text-align:center;background:#0d1117;border:1px solid #30363d;border-radius:8px;padding:10px">
        <div style="font-size:22px;font-weight:700;color:#d29922">{pending}</div>
        <div style="font-size:11px;color:#8b949e">In attesa</div>
      </div>
      <div style="flex:1;text-align:center;background:#0d1117;border:1px solid #30363d;border-radius:8px;padding:10px">
        <div style="font-size:22px;font-weight:700;color:#f85149">{rejected}</div>
        <div style="font-size:11px;color:#8b949e">Rifiutati</div>
      </div>
    </div>
    """

    if jobs:
        html += f'<h3 style="color:#e6edf3;margin:0 0 12px">🏆 Top {min(5, len(jobs))} — Nuovi AI Pass</h3>'
        for j in jobs[:5]:
            score = j["llm_score"]
            color = "#3fb950" if score >= 70 else "#d29922"
            ev = {}
            if j["llm_evaluation"]:
                try:
                    ev = json.loads(j["llm_evaluation"])
                except (json.JSONDecodeError, TypeError):
                    pass
            summary = (ev.get("summary") or "")[:120]
            fit_reason = (ev.get("fit_reason") or "")[:160]
            url = j["url"] or "#"

            html += f"""
            <div style="background:#0d1117;border:1px solid #30363d;border-radius:8px;padding:12px;margin-bottom:8px">
              <div style="display:flex;justify-content:space-between;align-items:center">
                <div>
                  <div style="font-weight:600;font-size:14px">
                    <a href="{url}" style="color:#e6edf3;text-decoration:none">{j['title'][:70]}</a>
                  </div>
                  <div style="color:#8b949e;font-size:12px">{j['company'][:40]} · {j['location'] or 'N/A'}</div>
                </div>
                <div style="font-size:18px;font-weight:700;color:{color}">{score}</div>
              </div>
              {f'<div style="color:#8b949e;font-size:12px;margin-top:4px">{summary}</div>' if summary else ''}
              {f'<div style="color:#58a6ff;font-size:11px;margin-top:4px">{fit_reason}</div>' if fit_reason else ''}
            </div>
            """

    if DASHBOARD_URL:
        html += f"""
    <div style="margin-top:20px;text-align:center">
      <a href="{DASHBOARD_URL}?status=ai_pass" style="display:inline-block;padding:10px 24px;border-radius:8px;background:#238636;color:#fff;text-decoration:none;font-size:14px;font-weight:600">
        📊 Vedi tutti su Dashboard
      </a>
    </div>
"""

    # Senza URL configurato il pulsante non esiste: un link rotto è peggio di nessun link.
    link_dashboard = (
        f' · <a href="{DASHBOARD_URL}" style="color:#58a6ff">Dashboard</a>' if DASHBOARD_URL else ""
    )
    firma = EMAIL_FROM or "Job Hub"

    html += f"""
    <p style="color:#8b949e;font-size:11px;margin-top:20px;text-align:center">
      Job Hub · {firma}{link_dashboard}
    </p>
    </div></body></html>
    """
    return html


def send_email(subject, html_body):
    """Invia l'email. Ritorna True solo se l'invio è riuscito davvero."""
    password = EMAIL_PASSWORD          # letta a runtime, così un test la può sostituire
    if not password:
        logger.error("EMAIL_PASSWORD assente: nessuna email inviata (controlla .env)")
        return False

    if not EMAIL_FROM or not EMAIL_TO:
        logger.error(
            "Mittente o destinatario mancante: imposta EMAIL_ADDRESS e NOTIFY_EMAIL_TO "
            "nell'ambiente (oppure notifications.email_from/email_to nel YAML)."
        )
        return False

    from email.mime.multipart import MIMEMultipart
    from email.mime.text import MIMEText

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = f"Job Hub <{EMAIL_FROM}>"
    msg["To"] = EMAIL_TO
    msg.attach(MIMEText(html_body, "html"))

    context = ssl.create_default_context()
    try:
        with smtplib.SMTP_SSL(SMTP_SERVER, SMTP_PORT, context=context, timeout=15) as server:
            server.login(EMAIL_FROM, password)
            server.sendmail(EMAIL_FROM, [EMAIL_TO], msg.as_string())
    except (smtplib.SMTPException, OSError) as e:
        # Un problema di rete non deve mai interrompere la pipeline
        logger.error(f"Invio email fallito: {e}")
        return False

    logger.info(f"✅ Email inviata: {subject}")
    return True


def main():
    jobs = get_new_passed_jobs()

    if not jobs:
        logger.info("Nessun nuovo AI Pass da notificare.")
        return

    now = datetime.now()
    subject = f"Lavori trovati {now.strftime('%d/%m/%Y')} {now.strftime('%H:%M')}"

    if not send_email(subject, build_email_body(jobs)):
        logger.error(
            "Notifica non inviata: gli annunci restano ai_pass e verranno riproposti "
            "al prossimo giro."
        )
        return

    mark_notified([j["system_id"] for j in jobs])
    logger.info(f"Notificati {len(jobs)} annunci (stato → notified).")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
    main()
