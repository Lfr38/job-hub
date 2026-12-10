"""
LinkedIn a due livelli — Apify primario, endpoint guest come fallback (Fase 8b, piano v3).

Nessuna rete: le risposte HTTP sono finte, ma con la STRUTTURA reale (verificata live
2026-12-10 sui guest endpoint: `base-search-card`, `data-entity-urn`, `description__text`).

Contratti che questi test difendono:
 1. La risposta Apify viene normalizzata nei campi del DB (data reale, salario, part-time).
 2. Senza `APIFY_TOKEN` si passa SUBITO al livello guest, senza chiamare Apify.
 3. Un errore di credito/quota Apify (402/403) fa scattare il fallback guest.
 4. Un 429 di LinkedIn ferma il fallback in modo pulito, senza eccezioni.
"""
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'execution'))

import pytest

import ingest_linkedin as li


# ── Payload Apify: tollerante sui nomi dei campi, perché lo schema dell'actor non è
#    verificabile senza token (vedi docstring del modulo) ──────────────────────────

APIFY_ITEM = {
    "id": "4500414455",
    "link": "https://www.linkedin.com/jobs/view/4500414455",
    "title": "Junior Cybersecurity Engineer",
    "companyName": "Ceva Santé Animale",
    "location": "European Union (Remote)",
    "descriptionHtml": "<p>We need a <b>cybersecurity</b> engineer.</p>" + "z" * 400,
    "postedAt": "2026-12-09T10:15:00.000Z",
    "contractType": "Part-time",
    "salary": {"min": 30000, "max": 45000, "currency": "EUR"},
}


# ── HTML guest: riproduce la struttura reale della ricerca e del dettaglio ────────

GUEST_SEARCH_HTML = """
<li>
  <div class="base-card base-search-card job-search-card" data-entity-urn="urn:li:jobPosting:4500414455">
    <a class="base-card__full-link" href="https://hu.linkedin.com/jobs/view/cybersecurity-engineer-at-ceva-4500414455?position=1"></a>
    <div class="base-search-card__info">
      <h3 class="base-search-card__title">Junior Cybersecurity Engineer</h3>
      <h4 class="base-search-card__subtitle"><a class="hidden-nested-link">Ceva Santé Animale</a></h4>
      <div class="base-search-card__metadata">
        <span class="job-search-card__location">European Union</span>
        <time class="job-search-card__listdate" datetime="2026-12-09">1 day ago</time>
      </div>
    </div>
  </div>
</li>
<li>
  <div class="base-card base-search-card job-search-card" data-entity-urn="urn:li:jobPosting:4498387830">
    <a class="base-card__full-link" href="https://hu.linkedin.com/jobs/view/soc-analyst-at-qualco-4498387830"></a>
    <div class="base-search-card__info">
      <h3 class="base-search-card__title">SOC Analyst</h3>
      <h4 class="base-search-card__subtitle"><a class="hidden-nested-link">Qualco Group</a></h4>
      <div class="base-search-card__metadata">
        <span class="job-search-card__location">Athens, Greece</span>
        <time class="job-search-card__listdate--new" datetime="2026-12-10">today</time>
      </div>
    </div>
  </div>
</li>
"""

GUEST_DETAIL_HTML = """
<section class="top-card-layout">
  <h1 class="top-card-layout__title font-sans text-lg">Junior Cybersecurity Engineer</h1>
  <a class="topcard__org-name-link topcard__flavor--black-link" href="#">Ceva Santé Animale</a>
  <span class="topcard__flavor topcard__flavor--bullet">European Union</span>
  <span class="posted-time-ago__text posted-time-ago__text--new">1 day ago</span>
  <div class="description__text description__text--rich">
    <p>We need a <strong>cybersecurity</strong> engineer for our SOC team. You will monitor
    the SIEM, triage alerts and take part in incident response for a veterinary pharma group
    present in more than forty countries. The team works fully remote across the European
    Union, with an on-call rotation and a strong focus on automation.</p>
    <ul><li>Python for tooling and automation</li><li>SIEM, EDR and network fundamentals</li>
    <li>Italian and English, written and spoken</li></ul>
    <p>This is a junior-friendly role: three years of help desk or IT support experience is
    enough. We provide mentoring, certification budget and a part-time option (20-24 hours
    per week) for candidates who need it.</p>
  </div>
</section>
"""


class _Resp:
    """Risposta HTTP finta."""
    def __init__(self, status_code=200, json_data=None, text=""):
        self.status_code = status_code
        self._json = json_data
        self.text = text

    def json(self):
        if self._json is None:
            raise ValueError("no json")
        return self._json

    def raise_for_status(self):
        if self.status_code >= 400:
            raise li.requests.HTTPError(f"HTTP {self.status_code}")


@pytest.fixture
def cattura(monkeypatch):
    """Isola DB e rete: registra cosa sarebbe stato salvato."""
    salvati = []

    monkeypatch.setattr(li.db_client, "initialize_db", lambda: None)
    monkeypatch.setattr(li.db_client, "is_job_processed", lambda sid: False)
    monkeypatch.setattr(li.db_client, "save_job", lambda job: salvati.append(dict(job)))
    monkeypatch.setattr(li.time, "sleep", lambda *_: None)   # niente attese nei test
    return salvati


# ── 1. Normalizzazione della risposta Apify ─────────────────────────────────────

def test_parse_apify_item_estrae_i_campi_del_db():
    fields = li.parse_apify_item(APIFY_ITEM)

    assert fields["source"] == "linkedin"
    assert fields["title"] == "Junior Cybersecurity Engineer"
    assert fields["company"] == "Ceva Santé Animale"
    assert "<b>" not in fields["description"] and "cybersecurity" in fields["description"]
    assert fields["is_remote"] is True
    assert fields["system_id"] and len(fields["system_id"]) == 32


def test_parse_apify_item_usa_la_data_reale_non_oggi():
    """Il difetto del vecchio scraper: `publication_date = now()` per ogni annuncio."""
    fields = li.parse_apify_item(APIFY_ITEM)

    assert fields["publication_date"] == "2026-12-09"
    assert fields["publication_date"] != datetime.now().strftime("%Y-%m-%d")


def test_parse_apify_item_accetta_nomi_campo_alternativi():
    """Lo schema dell'actor non è verificabile senza token: il parser è tollerante."""
    alternativo = {
        "id": "123",
        "url": "https://www.linkedin.com/jobs/view/123",
        "title": "IT Support Specialist",
        "company": "Acme",
        "descriptionText": "Supporto IT. " * 30,
        "publishedAt": "2026-12-01T08:00:00Z",
        "employmentType": "Full-time",
    }
    fields = li.parse_apify_item(alternativo)

    assert fields["title"] == "IT Support Specialist"
    assert fields["company"] == "Acme"
    assert fields["publication_date"] == "2026-12-01"


def test_parse_apify_item_salario_e_part_time():
    pt = li.parse_apify_item(APIFY_ITEM)
    assert pt["is_part_time"] is True
    assert pt["salary_min"] == 30000 and pt["salary_max"] == 45000
    assert pt["currency"] == "EUR"

    ft = li.parse_apify_item({**APIFY_ITEM, "contractType": "Full-time"})
    assert ft["is_part_time"] is False


# ── 2. Livello 1 → livello 2 ────────────────────────────────────────────────────

def test_senza_token_apify_usa_subito_il_guest(cattura, monkeypatch):
    chiamate = {"post": 0}

    def finto_post(*a, **k):
        chiamate["post"] += 1
        return _Resp(200, json_data=[])

    monkeypatch.setattr(li.requests, "post", finto_post)
    monkeypatch.setattr(li.requests, "get", lambda url, **k: (
        _Resp(200, text=GUEST_SEARCH_HTML) if "seeMoreJobPostings" in url
        else _Resp(200, text=GUEST_DETAIL_HTML)
    ))

    esito = li.run(apify_token="")

    assert chiamate["post"] == 0, "senza token non si deve nemmeno chiamare Apify"
    assert esito["sources"]["guest"]["annunci"] >= 1
    assert cattura, "gli annunci guest devono arrivare al salvataggio"


@pytest.mark.parametrize("status", [402, 403])
def test_apify_senza_credito_fa_scattare_il_guest(cattura, monkeypatch, status):
    def finto_post(*a, **k):
        return _Resp(status, text='{"error": {"type": "insufficient-credit"}}')

    monkeypatch.setattr(li.requests, "post", finto_post)
    monkeypatch.setattr(li.requests, "get", lambda url, **k: (
        _Resp(200, text=GUEST_SEARCH_HTML) if "seeMoreJobPostings" in url
        else _Resp(200, text=GUEST_DETAIL_HTML)
    ))

    esito = li.run(apify_token="fake-token")

    assert esito["sources"]["apify"]["annunci"] == 0
    assert esito["sources"]["guest"]["annunci"] >= 1
    assert esito["sources"]["guest"]["motivo"], "il motivo del fallback deve essere tracciato"


# ── 3. Il fallback si ferma da solo ────────────────────────────────────────────

def test_guest_si_ferma_su_429_senza_eccezioni(cattura, monkeypatch):
    richieste = {"n": 0}

    def finto_get(url, **k):
        richieste["n"] += 1
        return _Resp(429, text="Too Many Requests")

    monkeypatch.setattr(li.requests, "post", lambda *a, **k: _Resp(402))
    monkeypatch.setattr(li.requests, "get", finto_get)

    esito = li.run(apify_token="fake-token")   # non deve sollevare

    assert richieste["n"] == 1, "al primo 429 si smette, non si insiste"
    assert esito["sources"]["guest"]["annunci"] == 0
    assert "429" in esito["sources"]["guest"]["motivo"]


# ── 4. Parser degli endpoint guest ─────────────────────────────────────────────

def test_parse_guest_search_estrae_gli_annunci():
    annunci = li.parse_guest_search(GUEST_SEARCH_HTML)

    assert len(annunci) == 2
    assert annunci[0]["job_id"] == "4500414455"
    assert annunci[0]["title"] == "Junior Cybersecurity Engineer"
    assert annunci[0]["company"] == "Ceva Santé Animale"
    assert annunci[0]["location"] == "European Union"
    assert annunci[0]["publication_date"] == "2026-12-09"
    assert annunci[1]["job_id"] == "4498387830"


def test_parse_guest_detail_estrae_la_descrizione():
    dettaglio = li.parse_guest_detail(GUEST_DETAIL_HTML)

    assert "cybersecurity" in dettaglio["description"]
    assert "<p>" not in dettaglio["description"]
    assert "Python" in dettaglio["description"]


def test_parse_guest_search_regge_html_vuoto():
    assert li.parse_guest_search("") == []
    assert li.parse_guest_search("<html>niente</html>") == []


# ── 5. Contratti verso l'actor, presi dalla documentazione ufficiale ─────────────
# Schema di input documentato (apify.com/bebity/linkedin-jobs-scraper).
ACTOR_INPUT_SCHEMA = {
    "titles", "locations", "rows", "companyName", "companyId", "companyUrls",
    "publishedAt", "easyApply", "under10Applicants", "workTypes", "contractTypes",
    "experienceLevels", "industry", "startUrls", "maxRowsPerUrl",
    "companyProfile", "enrichCompany",
}

# Item con i nomi di campo documentati dell'output (42 campi, qui i più utili).
DOCUMENTED_ITEM = {
    "id": "4459772101",
    "title": "Junior IT Support",
    "companyName": "Example GmbH",
    "location": "Berlin, Germany",
    "workType": "Remote",
    "contractType": "Part-time",
    "experienceLevel": "Entry level",
    "sector": "Software Development",
    "salary": "€30,000 - €45,000 per year",
    "salaryMin": 30000,
    "salaryMax": 45000,
    "salaryCurrency": "EUR",
    "salaryPeriod": "year",
    "postedTime": "3 days ago",
    "publishedAt": "2026-12-05T09:30:00.000Z",
    "jobUrl": "https://www.linkedin.com/jobs/view/4459772101",
    "applyUrl": "https://example.com/apply",
    "description": "Supporto IT per utenti interni. " * 20,
    "descriptionHtml": "<p>Supporto IT per utenti interni.</p>",
    "jobState": "LISTED",
}


CATURATO = {}


@pytest.fixture
def cfg_apify(monkeypatch):
    """Una sola ricerca strutturata: i test non dipendono da quante ne ha il YAML."""
    cfg = {
        "mode": "auto",     # auto = Apify primario, guest se Apify non produce nulla
        "apify": {
            "searches": [{
                "label": "test",
                "titles": ["cybersecurity"],
                "locations": ["Italy"],
                "rows": 3,
                "workTypes": ["2"],
                "publishedAt": "r86400",
            }],
            "timeout_seconds": 5,
            "maxTotalChargeUsd": 0.2,
        },
    }
    monkeypatch.setattr(li, "linkedin_config", lambda config=None: cfg)
    monkeypatch.setattr(li, "POLL_SECONDS", 0)
    return cfg


def _apify_finto(monkeypatch, items, status="SUCCEEDED"):
    """Apify finto: POST avvia la run, GET dà stato e dataset, guest risponde 429."""
    def finto_post(url, **kwargs):
        CATURATO["url"] = url
        CATURATO["params"] = kwargs.get("params") or {}
        CATURATO["json"] = kwargs.get("json") or {}
        return _Resp(201, json_data={"data": {
            "id": "run-1", "defaultDatasetId": "ds-1", "status": "READY",
        }})

    def finto_get(url, **kwargs):
        if "actor-runs" in url:
            return _Resp(200, json_data={"data": {"status": status}})
        if "/datasets/" in url:
            return _Resp(200, json_data=items)
        return _Resp(429)          # endpoint guest

    monkeypatch.setattr(li.requests, "post", finto_post)
    monkeypatch.setattr(li.requests, "get", finto_get)


def test_payload_apify_rispetta_lo_schema_documentato(cattura, cfg_apify, monkeypatch):
    """
    Il body della run può contenere SOLO chiavi dell'input schema dell'actor:
    una chiave in più fa rifiutare la run dalla validazione.
    `maxTotalChargeUsd` è un parametro di run e deve viaggiare nei query param.
    """
    _apify_finto(monkeypatch, [DOCUMENTED_ITEM])

    li.run(apify_token="tok-123")

    body = CATURATO["json"]
    extra = set(body) - ACTOR_INPUT_SCHEMA
    assert not extra, f"chiavi non previste dallo schema dell'actor: {sorted(extra)}"
    assert "maxTotalChargeUsd" not in body, (
        "maxTotalChargeUsd non è un input dell'actor: va nei query param della run"
    )
    assert CATURATO["params"]["maxTotalChargeUsd"] == 0.2
    assert CATURATO["params"]["token"] == "tok-123"
    assert body["titles"] == ["cybersecurity"]
    assert body["workTypes"] == ["2"], "codice enum 2 = Remote, letto dallo schema"
    assert "startUrls" not in body, (
        "startUrls è accettato ma non produce annunci in questa build dell'actor: "
        "verificato live (run SUCCEEDED, dataset vuoto)"
    )


def test_parse_apify_item_con_i_nomi_documentati():
    fields = li.parse_apify_item(DOCUMENTED_ITEM)

    assert fields["url"] == DOCUMENTED_ITEM["jobUrl"]
    assert fields["candidate_url"] == DOCUMENTED_ITEM["applyUrl"]
    assert fields["publication_date"] == "2026-12-05"
    assert fields["salary_min"] == 30000 and fields["currency"] == "EUR"
    assert fields["is_remote"] is True
    assert fields["is_part_time"] is True
    # `description` (testo semplice) è preferito all'HTML: meno token per l'AI
    assert "<p>" not in fields["description"]
    assert "Supporto IT per utenti interni" in fields["description"]


def test_worktype_non_remoto_imposta_is_remote_false():
    fields = li.parse_apify_item({**DOCUMENTED_ITEM, "workType": "On-site"})

    assert fields["is_remote"] is False
    assert fields["remote_type"] == "on-site"


def test_annuncio_chiuso_viene_scartato(cattura, cfg_apify, monkeypatch):
    """`jobState: CLOSED` (con enrichCompany) = non più candidabile: zero chiamate AI."""
    _apify_finto(monkeypatch, [{**DOCUMENTED_ITEM, "jobState": "CLOSED"}])

    esito = li.run(apify_token="tok-123")

    assert cattura == [], "un annuncio chiuso non deve essere salvato"
    assert esito["discarded"].get("annuncio chiuso") == 1


def test_apify_run_fallita_lascia_il_turno_al_guest(cattura, cfg_apify, monkeypatch):
    """Una run FAILED non deve sembrare 'zero annunci': deve attivare il fallback."""
    def finto_post(url, **kwargs):
        return _Resp(201, json_data={"data": {"id": "run-1", "defaultDatasetId": "ds-1"}})

    def finto_get(url, **kwargs):
        if "actor-runs" in url:
            return _Resp(200, json_data={"data": {"status": "FAILED"}})
        if "/datasets/" in url:
            return _Resp(200, json_data=[])
        return _Resp(200, text=GUEST_SEARCH_HTML) if "seeMoreJobPostings" in url else _Resp(200, text=GUEST_DETAIL_HTML)

    monkeypatch.setattr(li.requests, "post", finto_post)
    monkeypatch.setattr(li.requests, "get", finto_get)

    esito = li.run(apify_token="tok-123")

    assert esito["sources"]["apify"]["annunci"] == 0
    assert "FAILED" in esito["sources"]["apify"]["motivo"]
    assert esito["sources"]["guest"]["annunci"] >= 1, "il fallback deve coprire il buco"
    assert cattura
