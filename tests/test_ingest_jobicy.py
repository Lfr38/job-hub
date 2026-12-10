"""
Parsing degli annunci Jobicy (Fase 8 del refactor_plan_v2).

Nessuna rete: si costruisce un payload come quello reale dell'API (verificato live
2026-12-10) e si controlla che `parse_job()` produca i campi del DB, e che i gate
scartino gli annunci con residenza vincolata fuori UE.

Il contratto che conta: `jobGeo` è una stringa ("EMEA", "UK,  USA") e `jobType` è
una LISTA — trattarla come stringa farebbe perdere il flag part-time.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'execution'))

import pytest

from gates import evaluate_job_gates
from ingest_jobicy import parse_job, _gate_payload, _geo_restrictions, _iso_to_date

CONFIG = {
    "search": {
        "min_description_chars": 200,
        "residency_blocklist": [],
        "experience_blocklist": [],
        "location_allowlist": ["italy", "europe", "emea", "worldwide", "anywhere", "remote", "global", "cet"],
    }
}


def _payload(**overrides):
    """Annuncio come lo restituisce l'API, con i campi che ci interessano."""
    job = {
        "id": 168294,
        "url": "https://jobicy.com/jobs/168294-talent-operations-coordinator",
        "jobSlug": "talent-operations-coordinator",
        "jobTitle": "Talent Operations Coordinator",
        "companyName": "Supabase",
        "jobGeo": "EMEA",
        "jobType": ["Full-Time"],
        "jobLevel": "Any",
        "jobIndustry": ["HR & Recruiting"],
        "jobDescription": "<p>We are hiring a <strong>coordinator</strong>.</p>" + "x" * 400,
        "pubDate": "2026-12-10T07:51:02+00:00",
        "expiryDate": "2027-01-09T23:59:59+00:00",
        "salaryMin": 40000,
        "salaryMax": 55000,
        "salaryCurrency": "EUR",
    }
    job.update(overrides)
    return job


def test_parse_job_estrae_i_campi_del_db():
    fields = parse_job(_payload())

    assert fields["source"] == "jobicy"
    assert fields["source_id"] == "168294"
    assert fields["title"] == "Talent Operations Coordinator"
    assert fields["company"] == "Supabase"
    assert fields["location"] == "EMEA"
    assert fields["is_remote"] is True
    assert fields["salary_min"] == 40000 and fields["salary_max"] == 55000
    assert fields["currency"] == "EUR"
    assert fields["system_id"] and len(fields["system_id"]) == 32
    assert fields["publication_date"] == "2026-12-10"


def test_html_della_descrizione_viene_pulito():
    fields = parse_job(_payload(jobDescription="<p>Ciao <b>mondo</b></p>"))

    assert "<p>" not in fields["description"]
    assert "<b>" not in fields["description"]
    assert "Ciao mondo" in fields["description"]


def test_jobtype_lista_part_time_viene_riconosciuto():
    """jobType è una lista: se la si trattasse come stringa il flag andrebbe perso."""
    fields = parse_job(_payload(jobType=["Part-Time"]))

    assert fields["is_part_time"] is True
    assert "Part-Time" in fields["job_type"]


def test_jobtype_contratto_non_e_part_time():
    fields = parse_job(_payload(jobType=["Contract"]))

    assert fields["is_part_time"] is False


def test_jobgeo_multiplo_diventa_lista_di_vincoli():
    assert _geo_restrictions("UK,  USA") == ["UK", "USA"]
    assert _geo_restrictions("") == []
    assert parse_job(_payload(jobGeo="UK,  USA"))["location"] == "UK, USA"


def test_iso_to_date_regge_formati_strani():
    assert _iso_to_date("2026-12-10T08:12:10-05:00") == "2026-12-10"
    assert _iso_to_date(None)  # fallback: oggi, non eccezione
    assert _iso_to_date("non-una-data")  # fallback: oggi, non eccezione


@pytest.mark.parametrize("job_geo, atteso", [
    ("EMEA", True),
    ("Europe", True),
    ("Worldwide", True),
    ("UK", False),
    ("UK,  USA", False),
    ("USA", False),
])
def test_gate_usa_jobgeo_come_vincolo_di_residenza(job_geo, atteso):
    """'UK, USA' non deve arrivare all'AI; 'Europe'/'EMEA' sì."""
    job = _payload(jobGeo=job_geo)
    ok, _ = evaluate_job_gates(_gate_payload(parse_job(job), job), CONFIG)

    assert ok is atteso


def test_descrizione_vuota_viene_scartata_dai_gate():
    job = _payload(jobGeo="Europe", jobDescription="")
    ok, motivo = evaluate_job_gates(_gate_payload(parse_job(job), job), CONFIG)

    assert ok is False
    assert "descrizione" in motivo.lower()
