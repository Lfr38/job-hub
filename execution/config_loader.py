"""Load and provide access to the job_search_config.yaml file."""
import os
import yaml
import logging
from typing import Dict, Any

from dotenv import dotenv_values

logger = logging.getLogger(__name__)

_CONFIG: Dict[str, Any] = None
_CONFIG_PATH = os.path.join(os.path.dirname(__file__), "..", "job_search_config.yaml")

# Segreti: il `.env` del progetto ha la precedenza, l'ambiente condiviso di Hermes fa da
# base comune. Gmail (`EMAIL_ADDRESS`/`EMAIL_PASSWORD`) vive solo nell'ambiente condiviso,
# così la stessa credenziale serve a questo e agli altri progetti invece di essere copiata.
_SHARED_ENV_PATH = os.path.join(
    os.path.expandvars(os.environ.get("HERMES_HOME") or "~/.hermes"), ".env"
)
_PROJECT_ENV_PATH = os.path.join(os.path.dirname(__file__), "..", ".env")


def read_env_file(path: str) -> Dict[str, str]:
    """Legge un `.env` in un dizionario senza toccare `os.environ`. `{}` se manca."""
    if not path or not os.path.exists(path):
        return {}
    try:
        return {k: v for k, v in (dotenv_values(path) or {}).items() if v is not None}
    except OSError as e:                      # permessi/encoding: non fermare la pipeline
        logger.warning(f"Impossibile leggere {path}: {e}")
        return {}


def load_shared_env() -> None:
    """
    Porta i segreti nel processo: prima il `.env` del progetto, poi l'ambiente condiviso di
    Hermes come riempimento. Precedenza: `os.environ` (mai sovrascritto) > progetto >
    condiviso — il segreto specifico batte quello generico.

    Sostituisce `load_dotenv()`, che guardava un file solo: le credenziali comuni ai
    progetti (SMTP) stanno in `~/.hermes/.env` e senza questo passaggio la pipeline le
    perdeva in silenzio — `EMAIL_PASSWORD` assente significa nessuna email, senza errore.
    """
    for path in (_PROJECT_ENV_PATH, _SHARED_ENV_PATH):
        for name, value in read_env_file(path).items():
            os.environ.setdefault(name, value)


def load_config() -> Dict[str, Any]:
    """Load the YAML config file. Cached after first call."""
    global _CONFIG
    if _CONFIG is not None:
        return _CONFIG

    if not os.path.exists(_CONFIG_PATH):
        logger.warning(f"Config file not found at {_CONFIG_PATH}, using defaults")
        _CONFIG = _default_config()
        return _CONFIG

    with open(_CONFIG_PATH, "r") as f:
        _CONFIG = yaml.safe_load(f)

    logger.info(f"Loaded config from {_CONFIG_PATH}")
    return _CONFIG


def get_config() -> Dict[str, Any]:
    """Get the config, loading it if needed."""
    return load_config()


def _default_config() -> Dict[str, Any]:
    """Fallback default config if YAML file is missing."""
    return {
        "ai": {"provider": "gemini"},
        "search": {
            "part_time": {"required": True, "keywords": ["part-time", "part time"]},
            "remote": {"required": True, "keywords": ["remote", "work from home", "anywhere"]},
            "negative_keywords": ["senior", "lead", "manager"],
            "experience_blocklist": ["5+ years"],
            "residency_blocklist": [],
            "min_description_chars": 200,
        },
        "scoring": {
            "title_match": 30,
            "keyword_match": 10,
            "remote_bonus": 20,
            "part_time_bonus": 25,
            "local_bonus": 15,
            "heuristic_pass_threshold": 25,
            "llm_pass_threshold": 65,
        },
    }
