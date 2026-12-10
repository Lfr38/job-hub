"""
Contratti di `execution/llm_evaluator.py` per il refactor v2 (Fase 4).

Coprono: parsing del JSON del modello (4 forme), soglia AI letta dal config,
troncamento della descrizione. Nessuna chiamata di rete: client finti.
"""
import os
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'execution'))

import llm_evaluator as le


# ── Client finto: imita la forma minina di openai.ChatCompletion ──

class _FakeClient:
    def __init__(self, content):
        self._content = content
        self.chat = SimpleNamespace(
            completions=SimpleNamespace(create=self._create)
        )

    def _create(self, **kwargs):
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(content=self._content),
                    finish_reason="stop",
                )
            ],
            model="fake-model",
            usage=None,
        )


def _job(description="Descrizione del ruolo. " * 10):
    return {
        "system_id": "test_1",
        "title": "Junior SOC Analyst",
        "company": "Acme Srl",
        "description": description,
        "location": "Remote",
        "remote_type": "remote",
        "job_type": None,
        "is_remote": True,
        "is_part_time": False,
        "salary_min": None,
        "salary_max": None,
        "currency": None,
    }


# ── Parsing del JSON restituito dal modello ──

def test_json_puro():
    client = _FakeClient('{"score": 77, "pros": [], "cons": [], "summary": "ok", "fit_reason": "ok"}')
    result = le.evaluate_with_groq(client, _job())
    assert result is not None
    assert result["score"] == 77


def test_json_in_blocco_markdown():
    client = _FakeClient('```json\n{"score": 72, "pros": ["a"], "cons": [], "summary": "s", "fit_reason": "f"}\n```')
    result = le.evaluate_with_groq(client, _job())
    assert result is not None
    assert result["score"] == 72


def test_json_seguito_da_commento():
    """Groq a volte appende testo dopo la parentesi graffa di chiusura."""
    client = _FakeClient('{"score": 68, "pros": [], "cons": [], "summary": "s", "fit_reason": "f"}\nSpero sia utile.')
    result = le.evaluate_with_groq(client, _job())
    assert result is not None, "il JSON valido seguito da prosa deve essere recuperato"
    assert result["score"] == 68


def test_content_vuoto_restituisce_none():
    """Groq restituisce occasionalmente content vuoto: non deve sollevare."""
    client = _FakeClient("")
    assert le.evaluate_with_groq(client, _job()) is None


def test_content_non_json_restituisce_none():
    client = _FakeClient("Mi dispiace, non posso valutare questo annuncio.")
    assert le.evaluate_with_groq(client, _job()) is None


# ── Soglia AI letta dal config (oggi 60 hardcoded in due punti) ──

def test_soglia_ai_da_config_sopra_soglia(monkeypatch):
    captured = {}
    monkeypatch.setattr(le, "update_job", lambda sid, **kw: captured.update(kw))
    monkeypatch.setattr(le, "get_config", lambda: {"scoring": {"llm_pass_threshold": 65}})

    le.update_job_evaluation("test_1", {"score": 66})
    assert captured.get("status") == "ai_pass"


def test_soglia_ai_da_config_sotto_soglia(monkeypatch):
    """62 con soglia 65 è un reject: con il 60 hardcoded sarebbe passato."""
    captured = {}
    monkeypatch.setattr(le, "update_job", lambda sid, **kw: captured.update(kw))
    monkeypatch.setattr(le, "get_config", lambda: {"scoring": {"llm_pass_threshold": 65}})

    le.update_job_evaluation("test_1", {"score": 62})
    assert captured.get("status") == "ai_reject", (
        "la soglia deve venire da scoring.llm_pass_threshold, non da un 60 nel codice"
    )


# ── Troncamento della descrizione (i vincoli di fuso/residenza stanno in fondo) ──

def test_descrizione_troncata_a_3800_caratteri():
    # Il marker sta a 3000 caratteri: oltre i 1200 che il codice attuale legge,
    # dentro il limite di 3800 che deve leggere dopo la Fase 4.
    desc = ("A" * 3000) + "MARKER_IN_FONDO_DELL_ANNUNCIO" + ("B" * 2000)
    prompt = le.build_evaluation_prompt(_job(description=desc))

    assert "MARKER_IN_FONDO_DELL_ANNUNCIO" in prompt, (
        "il testo oltre i 1200 caratteri deve essere valutato: i vincoli di orario "
        "e residenza sono quasi sempre nella seconda metà dell'annuncio"
    )
    assert prompt.count("B") > 0, "la coda entro i 3800 caratteri va inclusa"
    assert prompt.count("B") < 2000, "la descrizione va comunque troncata a 3800 caratteri"


# ── Concorrenza (oggi 4 worker su un tier Groq da 6000 TPM) ──

def test_max_workers_groq_e_uno():
    """Con Groq un solo worker: 1650 token per chiamata x 4 concorrenti = 429 a cascata."""
    assert hasattr(le, "get_max_workers"), (
        "llm_evaluator deve esporre get_max_workers(provider) per rendere la "
        "concorrenza verificabile (Fase 4.1)"
    )
    assert le.get_max_workers("groq") == 1
    assert le.get_max_workers("gemini") >= 2
