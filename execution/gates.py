"""
Gate deterministici: l'annuncio può entrare nel DB?

Questo modulo risponde a una domanda sola, con dati strutturati e regex — nulla
di probabilistico. È il primo dei due livelli di difesa del refactor v2: gli
ingestor lo chiamano **prima** di `db_client.save_job()`, così i vincoli di
residenza, fuso orario, scadenza e descrizione minima non dipendono mai dalla
valutazione dell'LLM (che resta solo il punteggio di fit 0-100).

Contratto:
    evaluate_job_gates(job: dict, config: dict) -> tuple[bool, str]
    (True, "")            → l'annuncio può essere salvato
    (False, "motivo")     → va scartato, il motivo finisce nei log

Chiavi lette da `job` (tutte opzionali):
    title, description, location,
    location_restrictions   list[str]  es. Himalayas ['United States']
    timezone_restrictions   list[int]  offset UTC, es. [-10, -5, 14]
    expiry_epoch            int | None scadenza dell'annuncio (unix epoch)

Chiavi lette da `config`:
    search.min_description_chars   (default 200)
    search.residency_blocklist     frasi che indicano vincoli residenza/lingua
    search.location_allowlist      parole che rendono una restrizione accettabile
    search.timezone_max_mean_offset (default -4)
"""
import logging
import re
import time
from typing import Any, Dict, Optional, Tuple

logger = logging.getLogger(__name__)

DEFAULT_MIN_DESCRIPTION_CHARS = 200

# Una restrizione geografica è accettabile se contiene una di queste parole.
# Lista sovrascrivibile da config (search.location_allowlist).
DEFAULT_LOCATION_ALLOWLIST = [
    "italy", "italia", "europe", "europa", "emea", "eu ", " eu",
    "worldwide", "anywhere", "remote", "global",
    # "CET" non è un luogo ma è il fuso di riferimento: Working Nomads scrive
    # "Time zone: CET (+/- 3 hours)" nella location, ed è esattamente il target.
    "cet",
]

# Fuso orario: media degli offset consentiti. Sotto questa soglia le residenze
# ammesse sono solo americane, incompatibili con la fascia 05:00-14:00 CET.
# Esempio reale Himalayas per un job US-only: [-10,-9,-8,-7,-6,-5,14] → media -4.43.
DEFAULT_TIMEZONE_MAX_MEAN = -4.0


def to_epoch(value: Any) -> Optional[int]:
    """Normalizza una scadenza a epoch. Accetta int/float, stringhe numeriche e ISO."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value).strip()
    if not text:
        return None
    if re.fullmatch(r"\d{9,}", text):
        return int(text)
    # ISO 8601 (es. "2026-12-31T23:59:59Z")
    try:
        from datetime import datetime, timezone as dt_timezone
        normalized = text.replace("Z", "+00:00")
        parsed = datetime.fromisoformat(normalized)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt_timezone.utc)
        return int(parsed.timestamp())
    except (ValueError, TypeError):
        logger.debug(f"Scadenza non interpretabile: {value!r}")
        return None


def _description_too_short(description: str, config: Dict[str, Any]) -> Optional[str]:
    """Un annuncio senza testo non è valutabile: né dall'euristico né dall'AI."""
    minimum = config.get("search", {}).get("min_description_chars", DEFAULT_MIN_DESCRIPTION_CHARS)
    length = len((description or "").strip())
    if length < minimum:
        return f"descrizione troppo corta ({length} < {minimum} caratteri)"
    return None


def _expired(expiry_epoch: Any, now: Optional[float] = None) -> Optional[str]:
    expiry = to_epoch(expiry_epoch)
    if expiry is None:
        return None
    reference = time.time() if now is None else now
    if expiry < reference:
        return f"annuncio scaduto il {time.strftime('%Y-%m-%d', time.gmtime(expiry))}"
    return None


def _location_excluded(restrictions, location, config: Dict[str, Any]) -> Optional[str]:
    """
    `locationRestrictions` è la lista dei paesi in cui l'azienda assume.
    Vuota = nessun vincolo. Se c'è ma non include Italia/Europa/worldwide, l'annuncio
    è riservato altrove (tipicamente US-only, il rumore più frequente).

    Alcune fonti (RemoteOK) non hanno il campo e mettono il vincolo nel testo della
    location ("US Only", "UK Only"): in quel caso vale come restrizione.
    """
    candidates = list(restrictions or [])
    if not candidates and location and "only" in str(location).lower():
        candidates = [str(location)]
    if not candidates:
        return None

    allowlist = config.get("search", {}).get("location_allowlist", DEFAULT_LOCATION_ALLOWLIST)
    haystack = " ".join(str(item) for item in candidates).lower()
    if any(token in haystack for token in allowlist):
        return None
    return f"residenza richiesta fuori UE: {', '.join(str(x) for x in candidates)[:80]}"


def _timezone_excluded(restrictions, config: Dict[str, Any]) -> Optional[str]:
    """
    `timezoneRestrictions` (Himalayas) = offset UTC in cui il candidato può risiedere.
    Se la media è sotto la soglia, le residenze ammesse sono americane: con la fascia
    utile 05:00-14:00 CET non c'è sovrapposizione praticabile.
    Soglia non troppo stretta di proposito: i casi dubbi (es. solo -3, Brasile) passano
    e li decide il fallback LLM.
    """
    offsets = []
    for item in restrictions or []:
        try:
            offsets.append(int(item))
        except (TypeError, ValueError):
            continue
    if not offsets:
        return None
    threshold = config.get("search", {}).get(
        "timezone_max_mean_offset", DEFAULT_TIMEZONE_MAX_MEAN
    )
    mean_offset = sum(offsets) / len(offsets)
    if mean_offset <= threshold:
        return f"fuso incompatibile: residenze ammesse solo Americhe (media UTC{mean_offset:+.1f})"
    return None


def _text_excluded(text: str, config: Dict[str, Any]) -> Optional[str]:
    """Vincoli di residenza/lingua nascosti nel testo libero, dove i campi API non arrivano."""
    lowered = (text or "").lower()
    for phrase in config.get("search", {}).get("residency_blocklist", []):
        phrase_clean = (phrase or "").lower().strip()
        if phrase_clean and phrase_clean in lowered:
            return f"vincolo residenza/lingua nel testo: {phrase}"
    return None


def config_for_source(config: Dict[str, Any], source_name: str) -> Dict[str, Any]:
    """
    Copia della config con il minimo di descrizione specifico della fonte, se dichiarato
    in `sources.<nome>.min_description_chars`.

    Serve alle fonti Firecrawl (Randstad, Manpower, Wellfound): il loro campo
    "description" contiene solo i metadati della lista (titolo, contratto, sede), non
    il testo dell'annuncio. Applicare la soglia generale le scarterebbe tutte, e con
    loro i ruoli locali a Brescia.
    """
    override = config.get("sources", {}).get(source_name, {}).get("min_description_chars")
    if override is None:
        return config

    clone = dict(config)
    clone["search"] = dict(config.get("search", {}))
    clone["search"]["min_description_chars"] = override
    return clone


def evaluate_job_gates(job: Dict[str, Any], config: Dict[str, Any]) -> Tuple[bool, str]:
    """
    Applica tutti i gate in ordine di costo: prima i più economici.
    Ritorna (True, "") se l'annuncio può essere salvato, (False, motivo) altrimenti.
    """
    description = job.get("description") or ""
    text = f"{job.get('title') or ''} {description}"

    for check in (
        lambda: _description_too_short(description, config),
        lambda: _expired(job.get("expiry_epoch")),
        lambda: _location_excluded(job.get("location_restrictions"), job.get("location"), config),
        lambda: _timezone_excluded(job.get("timezone_restrictions"), config),
        lambda: _text_excluded(text, config),
    ):
        reason = check()
        if reason:
            return False, reason

    return True, ""
