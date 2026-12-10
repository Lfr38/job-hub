"""
Contratti di `execution/config_loader.py`: da dove arrivano i segreti, in che ordine.

Le credenziali comuni ai progetti (SMTP) stanno in `~/.hermes/.env`, quelle specifiche
nel `.env` del progetto. L'ordine deve essere: ambiente già impostato > progetto > condiviso.
Sbagliarlo non fa crashare niente: `EMAIL_PASSWORD` manca e la pipeline non manda email,
in silenzio. Per questo va fissato con un test.

Nessun test legge i `.env` veri: i percorsi sono sostituiti con file temporanei.
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'execution'))

import config_loader


@pytest.fixture
def env_files(tmp_path, monkeypatch):
    """Un `.env` condiviso e uno di progetto, isolati."""
    shared = tmp_path / "hermes.env"
    shared.write_text("EMAIL_PASSWORD=password-condivisa\nSOLO_CONDIVISO=1\n", encoding="utf-8")
    project = tmp_path / "project.env"
    project.write_text("EMAIL_PASSWORD=password-del-progetto\n", encoding="utf-8")

    monkeypatch.setattr(config_loader, "_SHARED_ENV_PATH", str(shared))
    monkeypatch.setattr(config_loader, "_PROJECT_ENV_PATH", str(project))
    monkeypatch.delenv("EMAIL_PASSWORD", raising=False)
    monkeypatch.delenv("SOLO_CONDIVISO", raising=False)
    return shared, project


def test_il_progetto_vince_sull_ambiente_condiviso(env_files):
    config_loader.load_shared_env()

    assert os.environ["EMAIL_PASSWORD"] == "password-del-progetto"


def test_le_chiavi_solo_condivise_arrivano_comunque(env_files):
    """Regressione: Gmail sta solo nel `.env` di Hermes, deve arrivare lo stesso."""
    config_loader.load_shared_env()

    assert os.environ["SOLO_CONDIVISO"] == "1"


def test_ambiente_gia_impostato_non_viene_sovrascritto(env_files, monkeypatch):
    """L'export a mano (o il servizio) ha l'ultima parola sui file."""
    monkeypatch.setenv("EMAIL_PASSWORD", "password-da-ambiente")

    config_loader.load_shared_env()

    assert os.environ["EMAIL_PASSWORD"] == "password-da-ambiente"


def test_file_mancante_non_solleva(tmp_path, monkeypatch):
    monkeypatch.setattr(config_loader, "_SHARED_ENV_PATH", str(tmp_path / "assente.env"))
    monkeypatch.setattr(config_loader, "_PROJECT_ENV_PATH", str(tmp_path / "assente2.env"))

    assert config_loader.read_env_file(str(tmp_path / "assente.env")) == {}
    config_loader.load_shared_env()          # non deve alzare


def test_read_env_file_non_tocca_l_ambiente(tmp_path):
    path = tmp_path / "x.env"
    path.write_text("SOLO_NEL_FILE=si\n", encoding="utf-8")
    os.environ.pop("SOLO_NEL_FILE", None)

    valori = config_loader.read_env_file(str(path))

    assert valori == {"SOLO_NEL_FILE": "si"}
    assert "SOLO_NEL_FILE" not in os.environ
