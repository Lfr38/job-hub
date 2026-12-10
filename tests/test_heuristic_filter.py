"""
Test per heuristic_filter — regressione keyword negative (RED).
Verifica che 'principal' non matchi 'principali', che 'lead' non matchi
'leading', ecc.
"""
import sys
import os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'execution'))

import heuristic_filter as hf
from heuristic_filter import calculate_heuristic_score


class TestNegativeKeywordWordBoundary:
    """Verifica che le keyword negative usino word boundary (RED)."""

    def test_principal_does_not_match_principali(self):
        """'principal' come parola inglese NON deve matchare l'italiano 'principali'."""
        score, status, details = calculate_heuristic_score(
            title="Cybersecurity Analyst",
            description="Responsabilità principali: monitoraggio reti, analisi incidenti, "
                         "gestione strumenti di sicurezza. Requisiti: conoscenza Python, "
                         "certificazioni Security+. Sede: Brescia.",
        )
        assert score >= 0, (
            f"ERRORE: 'principali' ha matchato la keyword 'principal'. "
            f"Score={score}, status={status}, reason={details.get('reason')}"
        )

    def test_principal_matches_standalone_english(self):
        """'Principal Engineer' deve MATCHARE la keyword 'principal'."""
        score, status, details = calculate_heuristic_score(
            title="Principal Security Engineer",
            description="Looking for a principal engineer to lead our security team.",
        )
        assert score == -1, (
            f"'Principal Engineer' deve essere rejected. Score={score}, status={status}"
        )

    def test_lead_does_not_match_leading(self):
        """'lead' come parola NON deve matchare 'leading' (gerundio o verbo)."""
        score, status, details = calculate_heuristic_score(
            title="Cybersecurity Analyst",
            description="You will be leading incident response and threat hunting activities.",
        )
        assert score >= 0, (
            f"ERRORE: 'leading' ha matchato 'lead'. Score={score}, status={status}"
        )

    def test_lead_matches_standalone(self):
        """'Lead Engineer' deve MATCHARE la keyword 'lead'."""
        score, status, details = calculate_heuristic_score(
            title="Lead Security Engineer",
            description="We are looking for a lead engineer.",
        )
        assert score == -1, (
            f"'Lead Engineer' deve essere rejected. Score={score}, status={status}"
        )

    def test_manager_does_not_match_management(self):
        """'manager' NON deve matchare 'management'."""
        score, status, details = calculate_heuristic_score(
            title="IT Support Specialist",
            description="Support the IT management team with daily operations.",
        )
        assert score >= 0, (
            f"ERRORE: 'management' ha matchato 'manager'. Score={score}, status={status}"
        )

    def test_manager_matches_standalone(self):
        """'Project Manager' deve MATCHARE 'manager'."""
        score, status, details = calculate_heuristic_score(
            title="Project Manager",
            description="Looking for a project manager.",
        )
        assert score == -1, (
            f"'Project Manager' deve essere rejected. Score={score}, status={status}"
        )

    def test_senior_does_not_match_seniority(self):
        """'senior' NON deve matchare 'seniority'."""
        score, status, details = calculate_heuristic_score(
            title="SOC Analyst",
            description="Great opportunity for growth in seniority.",
        )
        assert score >= 0, (
            f"ERRORE: 'seniority' ha matchato 'senior'. Score={score}, status={status}"
        )

    def test_senior_matches_standalone(self):
        """'Senior Developer' deve MATCHARE 'senior'."""
        score, status, details = calculate_heuristic_score(
            title="Senior Developer",
            description="Senior developer needed.",
        )
        assert score == -1, (
            f"'Senior Developer' deve essere rejected. Score={score}, status={status}"
        )

    def test_director_does_not_match_directory(self):
        """'director' NON deve matchare 'directory'."""
        score, status, details = calculate_heuristic_score(
            title="IT Support",
            description="Maintain Active Directory infrastructure.",
        )
        assert score >= 0, (
            f"ERRORE: 'directory' ha matchato 'director'. Score={score}, status={status}"
        )

    def test_five_plus_years_matches(self):
        """'5+ years' deve MATCHARE come keyword."""
        score, status, details = calculate_heuristic_score(
            title="Security Analyst",
            description="We require 5+ years of experience in cybersecurity.",
        )
        assert score == -1, (
            f"'5+ years' deve essere rejected. Score={score}, status={status}"
        )

    def test_five_years_without_plus_does_not_match(self):
        """'5 years' senza '+' NON deve matchare '5+ years'."""
        score, status, details = calculate_heuristic_score(
            title="Cybersecurity Analyst",
            description="Minimum 5 years experience required.",
        )
        # '5+ years' è la keyword → '5 years' senza '+' non dovrebbe matchare
        # (dipende dall'implementazione, ma con \b il '+' è richiesto)
        assert score >= 0, (
            f"'5 years' ha matchato '5+ years'. Score={score}, status={status}"
        )

    def test_junior_cybersecurity_passes(self):
        """'Junior Cyber Security' senza keyword negative deve passare."""
        score, status, details = calculate_heuristic_score(
            title="Junior Cyber Security Analyst",
            description="Junior position in cybersecurity. Python, SIEM, EDR. "
                         "Great team, mentorship, training provided. Brescia area.",
        )
        assert score > 0, (
            f"'Junior Cyber Security' deve avere score positivo. Score={score}, status={status}"
        )

    def test_head_of_does_not_match_heard_of(self):
        """'head of' NON deve matchare 'heard of'."""
        score, status, details = calculate_heuristic_score(
            title="Security Analyst",
            description="You might have heard of our company.",
        )
        assert score >= 0, (
            f"ERRORE: 'heard of' ha matchato 'head of'. Score={score}, status={status}"
        )

    def test_head_of_matches_standalone(self):
        """'Head of Security' deve MATCHARE 'head of'."""
        score, status, details = calculate_heuristic_score(
            title="Head of Security",
            description="Looking for a head of security.",
        )
        assert score == -1, (
            f"'Head of Security' deve essere rejected. Score={score}, status={status}"
        )


# ══════════════════════════════════════════════════════════════════
# Contratti refactor v2 (Fase 2) — scritti PRIMA dell'implementazione.
# Devono fallire sul codice attuale e passare dopo la Fase 2.
# ══════════════════════════════════════════════════════════════════

def _config(**overrides):
    """Config minima, sovrascrivibile per singolo test."""
    cfg = {
        "search": {
            "target_roles": [],
            "required_keywords": [],
            "negative_keywords": [],
            "experience_blocklist": [],
            "residency_blocklist": [],
            "part_time": {"required": False, "keywords": ["part-time"]},
            "remote": {"required": False, "keywords": ["remote"]},
            "local": {"enabled": False, "roles": [], "keywords": []},
        },
        "scoring": {
            "title_match": 30,
            "keyword_match": 10,
            "remote_bonus": 20,
            "part_time_bonus": 25,
            "local_bonus": 15,
            "heuristic_pass_threshold": 25,
        },
    }
    for section, values in overrides.items():
        cfg[section].update(values)
    return cfg


class TestRefactorV2Filtri:
    """Contratti della Fase 2 del refactor_plan_v2."""

    def test_keyword_negativa_solo_in_descrizione_non_blocca(self, monkeypatch):
        """Caso misurato: 722 job su 4.344 scartati per 'report to the manager' nella descrizione."""
        monkeypatch.setattr(hf, "get_config", lambda: _config(search={
            "negative_keywords": ["manager", "lead"],
            "required_keywords": ["python"],
        }))
        score, status, details = calculate_heuristic_score(
            title="SOC Analyst",
            description="You will report to the manager and lead the SOC team. Python required.",
        )
        assert score >= 0, (
            "le keyword negative devono valere solo sul titolo: la descrizione di un "
            f"annuncio buono parla naturalmente di manager e team. reason={details.get('reason')}"
        )

    def test_keyword_negativa_nel_titolo_blocca(self, monkeypatch):
        monkeypatch.setattr(hf, "get_config", lambda: _config(search={
            "negative_keywords": ["manager"],
        }))
        score, status, _ = calculate_heuristic_score(
            title="Project Manager",
            description="Looking for a project manager. Python a plus.",
        )
        assert score == -1
        assert status == "filtered_reject"

    def test_soglia_config_attiva(self, monkeypatch):
        """Oggi tutti i rami positivi danno filtered_pass: la soglia del config è inerte."""
        monkeypatch.setattr(hf, "get_config", lambda: _config(search={
            "required_keywords": ["python"],
        }))
        score, status, details = calculate_heuristic_score(
            title="Specialista sicurezza informatica",
            description="Richiesta conoscenza di python.",
        )
        assert score == 10, f"score inatteso: {score} ({details})"
        assert status == "filtered_reject", (
            "score 10 con soglia 25 deve essere scartato: oggi passa perché l'else "
            "finale restituisce filtered_pass"
        )

    def test_score_sopra_soglia_passa(self, monkeypatch):
        monkeypatch.setattr(hf, "get_config", lambda: _config(search={
            "required_keywords": ["python", "docker", "kubernetes"],
        }))
        score, status, _ = calculate_heuristic_score(
            title="Specialista sicurezza informatica",
            description="Richiesta conoscenza di python, docker e kubernetes.",
        )
        assert score == 30
        assert status == "filtered_pass"

    def test_esperienza_in_descrizione_blocca(self, monkeypatch):
        """Gli anni di esperienza non sono un ruolo: vanno cercati anche in descrizione."""
        monkeypatch.setattr(hf, "get_config", lambda: _config(search={
            "negative_keywords": ["senior"],
            "experience_blocklist": ["5+ years", "10+ years"],
        }))
        score, status, details = calculate_heuristic_score(
            title="SOC Analyst",
            description="We require 5+ years of experience in cybersecurity.",
        )
        assert score == -1, (
            "la blocklist di esperienza (search.experience_blocklist) deve valere su "
            f"titolo + descrizione. reason={details.get('reason')}"
        )

    def test_portierato_brescia_non_ha_piu_scorciatoie(self, monkeypatch):
        """v3 "Solo Estero": il bypass locale per Brescia è stato rimosso."""
        monkeypatch.setattr(hf, "get_config", lambda: _config(
            search={
                "remote": {"required": True, "keywords": ["remote"]},
                # la chiave `local` non esiste più: se restasse nel config va ignorata,
                # non deve riportare in vita la compensazione
                "local": {
                    "enabled": True,
                    "roles": ["portierato"],
                    "keywords": ["brescia"],
                },
            },
        ))
        score, status, _ = calculate_heuristic_score(
            title="Portierato notturno",
            description="Portierato condominiale a Brescia, turno notturno.",
            location="Brescia",
        )
        assert status == "filtered_reject", (
            "un ruolo on-site a Brescia non è più un'eccezione: senza 'remote' deve "
            f"essere scartato. score={score}, status={status}"
        )
        assert score == -1

    def test_blacklist_stage_blocca(self, monkeypatch):
        """32 degli 82 ai_pass attuali sono stage/Werkstudent tedeschi."""
        monkeypatch.setattr(hf, "get_config", lambda: _config(search={
            "negative_keywords": [
                "werkstudent", "working student", "minijob",
                "ausbildung", "praktikum", "tirocinio",
            ],
            "required_keywords": ["python", "docker"],
        }))
        score, status, _ = calculate_heuristic_score(
            title="Werkstudent (m/w/d) Softwareentwicklung",
            description="Python und Docker. 20 Stunden pro Woche.",
        )
        assert score == -1, "un annuncio per studenti tedeschi non deve arrivare all'AI"
        assert status == "filtered_reject"

    def test_residenza_usa_in_descrizione_blocca(self, monkeypatch):
        monkeypatch.setattr(hf, "get_config", lambda: _config(search={
            "required_keywords": ["python"],
            "residency_blocklist": [
                "must reside in the us",
                "us work authorization",
                "w-2 only",
                "uk right to work",
            ],
        }))
        score, status, details = calculate_heuristic_score(
            title="Junior Security Analyst",
            description="Python required. Must reside in the US and hold US work authorization.",
        )
        assert score == -1, (
            "search.residency_blocklist deve scartare i vincoli di residenza nel testo "
            f"libero. reason={details.get('reason')}"
        )


class TestRefactorV2Config:
    """Le soglie sono due, con nomi distinti (Fase 2.1.6)."""

    def test_soglie_rinominate_nel_config(self):
        from config_loader import load_config
        scoring = load_config()["scoring"]

        assert "heuristic_pass_threshold" in scoring, (
            "ai_pass_threshold va rinominato heuristic_pass_threshold: è la soglia "
            "del filtro euristico, non dell'AI"
        )
        assert "ai_pass_threshold" not in scoring
        assert "llm_pass_threshold" in scoring, (
            "manca scoring.llm_pass_threshold (sostituisce il 60 hardcoded in llm_evaluator)"
        )
