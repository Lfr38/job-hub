"""
Client Firecrawl condiviso.

Le tre fonti che passano da Firecrawl (Wellfound, Randstad, Manpower) avevano
ognuna la propria copia di `_load_key()` e `_scrape()`: stessa logica, tre posti
dove correggere un bug. Qui vive una volta sola.

La chiave non viene mai stampata: se la richiesta fallisce si logga solo il
messaggio dell'eccezione, senza gli header.
"""
import json
import logging
import os
import urllib.error
import urllib.request

logger = logging.getLogger(__name__)

FIRECRAWL_SCRAPE_API = "https://api.firecrawl.dev/v2/scrape"
DEFAULT_WAIT_MS = 12000


def load_api_key() -> str:
    """
    Cerca FIRECRAWL_API_KEY nell'ambiente e poi nei file .env noti.
    Ritorna stringa vuota se non la trova (il chiamante decide cosa fare).
    """
    key = os.environ.get("FIRECRAWL_API_KEY", "").strip()
    if key:
        return key

    project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    candidates = [
        os.path.join(project_root, ".env"),
        os.path.expanduser("~/.hermes/.env"),
    ]
    for env_path in candidates:
        if not os.path.exists(env_path):
            continue
        try:
            with open(env_path) as handle:
                for line in handle:
                    stripped = line.strip()
                    if stripped.startswith("#") or "=" not in stripped:
                        continue
                    name, value = stripped.split("=", 1)
                    if name.strip() in ("FIRECRAWL_API_KEY", "FIRECRAWL_KEY"):
                        value = value.strip().strip('"').strip("'")
                        if value:
                            return value
        except OSError as e:
            logger.warning(f"Impossibile leggere {env_path}: {e}")
    return ""


def scrape_markdown(url: str, api_key: str, wait_ms: int = DEFAULT_WAIT_MS,
                    timeout: int = 90) -> str:
    """
    Ritorna il markdown della pagina, o stringa vuota in caso di errore.
    Non solleva: un sito lento non deve fermare la pipeline.
    """
    if not api_key:
        logger.error("FIRECRAWL_API_KEY assente: impossibile scrapare %s", url)
        return ""

    payload = json.dumps({
        "url": url,
        "formats": ["markdown"],
        "waitFor": wait_ms,
    }).encode()
    request = urllib.request.Request(
        FIRECRAWL_SCRAPE_API,
        data=payload,
        headers={
            "Authorization": "Bearer " + api_key,
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = json.loads(response.read())
    except urllib.error.HTTPError as e:
        logger.warning("Firecrawl HTTP %s su %s", e.code, url)
        return ""
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
        logger.warning("Firecrawl errore su %s: %s", url, e)
        return ""

    if not data.get("success"):
        logger.warning("Firecrawl risposta senza successo per %s", url)
        return ""
    return (data.get("data") or {}).get("markdown", "") or ""
