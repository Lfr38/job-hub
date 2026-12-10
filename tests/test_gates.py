"""
Contratti dei gate deterministici (Fase 3 del refactor_plan_v2).

`execution/gates.py` non esiste ancora: questi test sono scritti PRIMA
dell'implementazione e devono fallire finché il modulo non c'è.

Contratto: un'unica funzione pubblica

    evaluate_job_gates(job: dict, config: dict) -> tuple[bool, str]

che risponde a una domanda sola: *questo annuncio può entrare nel DB?*
Il secondo elemento è il motivo dello scarto (stringa vuota se passa).

Chiavi attese nel dict `job` (tutte opzionali, provenienti dagli ingestor):
    title, description, location,
    location_restrictions  list[str]   (es. Himalayas: ['United States'])
    timezone_restrictions  list[int]   (offset UTC, es. [-10, -5, 14])
    expiry_epoch           int | None

Nessuna chiamata di rete: solo dati in ingresso.
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'execution'))

MIN_DESC = 200

CONFIG = {
    "search": {
        "min_description_chars": MIN_DESC,
        "residency_blocklist": [
            "must reside in the us",
            "us work authorization",
            "w-2 only",
            "uk right to work",
        ],
    },
}


def _gates():
    """Importa il modulo gates o fallisce con un messaggio utile."""
    try:
        import gates
    except ImportError:
        pytest.fail(
            "execution/gates.py non esiste ancora: va creato nella Fase 3 "
            "(gate deterministici: residenza, fuso, scadenza, descrizione minima)"
        )
    return gates


def _job(**overrides):
    job = {
        "title": "Junior SOC Analyst",
        "description": "Cerchiamo un analista SOC junior. " * 12,
        "location": "Remote",
        "location_restrictions": [],
        "timezone_restrictions": [],
        "expiry_epoch": None,
    }
    job.update(overrides)
    return job


# ── Residenza (dati strutturati) ──

def test_location_usa_esclusiva_viene_scartata():
    """Un annuncio riservato agli Stati Uniti non deve entrare nel DB."""
    gates = _gates()
    ok, reason = gates.evaluate_job_gates(
        _job(location_restrictions=["United States"]), CONFIG
    )
    assert ok is False
    assert reason


def test_location_europa_passa():
    gates = _gates()
    ok, reason = gates.evaluate_job_gates(
        _job(location_restrictions=["Europe"]), CONFIG
    )
    assert ok is True, f"atteso pass, motivo: {reason}"


def test_location_senza_restrizioni_passa():
    """Lista vuota = worldwide / nessun vincolo."""
    gates = _gates()
    ok, _ = gates.evaluate_job_gates(_job(location_restrictions=[]), CONFIG)
    assert ok is True


def test_location_italia_passa():
    gates = _gates()
    ok, _ = gates.evaluate_job_gates(
        _job(location_restrictions=["Italy", "Germany"]), CONFIG
    )
    assert ok is True


def test_location_only_senza_campo_strutturato_viene_scartata():
    """RemoteOK non ha locationRestrictions: mette il vincolo nella location ("US Only")."""
    gates = _gates()
    ok, reason = gates.evaluate_job_gates(
        _job(location="US Only", location_restrictions=[]), CONFIG
    )
    assert ok is False, "un annuncio 'US Only' non deve arrivare all'AI"
    assert reason


def test_location_remote_generica_passa():
    gates = _gates()
    ok, _ = gates.evaluate_job_gates(
        _job(location="Remote", location_restrictions=[]), CONFIG
    )
    assert ok is True


# ── Fuso orario (dati strutturati) ──

def test_fuso_solo_americhe_viene_scartato():
    """Caso reale Himalayas: job US-only → timezoneRestrictions [-10..-5, 14]."""
    gates = _gates()
    ok, reason = gates.evaluate_job_gates(
        _job(timezone_restrictions=[-10, -9, -8, -7, -6, -5, 14], location_restrictions=[]),
        CONFIG,
    )
    assert ok is False, "residenze ammesse solo in Americhe: incompatibile con 05:00-14:00 CET"
    assert reason


def test_fuso_europa_passa():
    gates = _gates()
    ok, reason = gates.evaluate_job_gates(
        _job(timezone_restrictions=[-1, 0, 1, 2, 3]), CONFIG
    )
    assert ok is True, f"fuso europeo compatibile, motivo scarto: {reason}"


def test_fuso_asia_passa():
    """UTC+4 / UTC+8 = turni mattutini compatibili con la fascia 05:00-14:00 CET."""
    gates = _gates()
    ok, _ = gates.evaluate_job_gates(_job(timezone_restrictions=[4, 8]), CONFIG)
    assert ok is True


# ── Scadenza ──

def test_annuncio_scaduto_viene_scartato():
    gates = _gates()
    ok, reason = gates.evaluate_job_gates(_job(expiry_epoch=1_600_000_000), CONFIG)
    assert ok is False
    assert reason


def test_annuncio_futuro_passa():
    gates = _gates()
    ok, _ = gates.evaluate_job_gates(_job(expiry_epoch=4_000_000_000), CONFIG)
    assert ok is True


# ── Descrizione minima ──

def test_descrizione_troppo_corta_viene_scartata():
    """189 annunci nel DB archivio avevano descrizione vuota: scarti silenziosi garantiti."""
    gates = _gates()
    ok, reason = gates.evaluate_job_gates(_job(description="Apply now!"), CONFIG)
    assert ok is False
    assert reason


def test_descrizione_vuota_viene_scartata():
    gates = _gates()
    ok, _ = gates.evaluate_job_gates(_job(description=""), CONFIG)
    assert ok is False


# ── Residenza / lingua da testo libero ──

def test_testo_richiede_residenza_usa():
    gates = _gates()
    ok, reason = gates.evaluate_job_gates(
        _job(description="Great role. Must reside in the US. " * 8), CONFIG
    )
    assert ok is False
    assert reason


def test_testo_richiede_work_authorization():
    gates = _gates()
    ok, _ = gates.evaluate_job_gates(
        _job(description="US work authorization required for this position. " * 6), CONFIG
    )
    assert ok is False


def test_annuncio_pulito_passa():
    gates = _gates()
    ok, reason = gates.evaluate_job_gates(_job(), CONFIG)
    assert ok is True, f"un annuncio pulito non deve essere scartato: {reason}"
