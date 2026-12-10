"""
Parsing degli annunci Working Nomads (Fase 8 del refactor_plan_v2).

Nessuna rete: il payload riproduce quello reale dell'API (verificato live 2026-12-10).

Il punto delicato è la `location`, che è testo libero e in 13 annunci su 42 dice
esattamente ciò che serve al candidato: "Time zone: CET (+/- 3 hours)". Viene passata ai
gate come vincolo di residenza, quindi deve passare — mentre "North America" e "USA"
devono cadere in modo deterministico, senza arrivare all'AI.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'execution'))

import pytest

from gates import evaluate_job_gates
from ingest_workingnomads import parse_job, _gate_payload, _is_part_time

CONFIG = {
    "search": {
        "min_description_chars": 200,
        "residency_blocklist": [],
        "experience_blocklist": [],
        "location_allowlist": ["italy", "europe", "emea", "worldwide", "anywhere", "remote", "global", "cet"],
    }
}


def _payload(**overrides):
    job = {
        "url": "https://www.workingnomads.com/job/go/2087212/",
        "title": "Senior Vue Developer",
        "description": "<div>We need a <b>Vue</b> developer.</div>" + "y" * 400,
        "company_name": "lemon.io",
        "category_name": "Development",
        "tags": "vue, javascript",
        "location": "Time zone: CET (+/- 3 hours)",
        "pub_date": "2026-12-10T08:12:10-05:00",
    }
    job.update(overrides)
    return job


def test_parse_job_estrae_i_campi_del_db():
    fields = parse_job(_payload())

    assert fields["source"] == "workingnomads"
    assert fields["title"] == "Senior Vue Developer"
    assert fields["company"] == "lemon.io"
    assert fields["job_type"] == "Development"
    assert fields["is_remote"] is True
    assert fields["publication_date"] == "2026-12-10"
    assert fields["system_id"] and len(fields["system_id"]) == 32


def test_html_della_descrizione_viene_pulito():
    fields = parse_job(_payload(description="<div>Ciao <b>mondo</b></div>"))

    assert "<div>" not in fields["description"] and "<b>" not in fields["description"]
    assert "Ciao mondo" in fields["description"]


def test_location_vuota_diventa_remote():
    fields = parse_job(_payload(location=""))

    assert fields["location"] == "Remote"
    assert fields["remote_type"] == "worldwide"


def test_part_time_riconosciuto_dal_testo():
    """Il board non ha un campo part-time: si guarda titolo + descrizione."""
    assert _is_part_time("Support Engineer", "This is a part-time role, 20 hours") is True
    assert _is_part_time("Support Engineer", "Full time, 40 hours") is False


@pytest.mark.parametrize("location, atteso", [
    ("Time zone: CET (+/- 3 hours)", True),          # il target dichiarato
    ("Global", True),
    ("Europe, LATAM, APAC, the U.S., Canada", True),
    ("Spain", False),                                 # fuori allowlist: non è Italia
    ("North America", False),
    ("USA", False),
])
def test_gate_usa_la_location_come_vincolo(location, atteso):
    job = _payload(location=location)
    ok, _ = evaluate_job_gates(_gate_payload(parse_job(job), job), CONFIG)

    assert ok is atteso


def test_descrizione_vuota_viene_scartata_dai_gate():
    job = _payload(description="")
    ok, motivo = evaluate_job_gates(_gate_payload(parse_job(job), job), CONFIG)

    assert ok is False
    assert "descrizione" in motivo.lower()
