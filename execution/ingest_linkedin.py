#!/usr/bin/env python3
"""
LinkedIn — due livelli, nessun browser e nessun cookie.

**Livello 1 (primario): Apify** — actor `bebity/linkedin-jobs-scraper`, chiamato in modo
sincrono (`run-sync-get-dataset-items`). Nessun cookie di sessione: l'actor fa il lavoro
e restituisce gli annunci già strutturati. Token da `APIFY_TOKEN` in `.env`.

**Livello 2 (fallback automatico): endpoint pubblici "guest"** — quelli che il sito usa
per i visitatori non autenticati:
    /jobs-guest/jobs/api/seeMoreJobPostings/search   (risultati di ricerca, HTML)
    /jobs-guest/jobs/api/jobPosting/{id}            (dettaglio, HTML)
Si attiva se `APIFY_TOKEN` manca, se Apify risponde 401/402/403 o per quota esaurita, o
se `mode: guest` è forzato nel config.

Perché è stato riscritto: la versione Playwright+cookie impiegava ~19 minuti per 28
ricerche e, fino alla Fase 7b, perdeva tutto se veniva interrotta (salvataggio solo alla
fine). Gli endpoint guest rispondono in millisecondi e non richiedono autenticazione.

Protezioni del fallback, dettate dal piano v3: attesa casuale 2.5-5.0s tra le richieste,
**stop immediato al primo 429**, tetto di 20 annunci per run (configurabile).

Nota sullo schema Apify: senza un token non è verificabile a runtime, quindi
`parse_apify_item()` accetta i nomi di campo alternativi usati dalle diverse versioni
dell'actor (`link`/`url`, `postedAt`/`publishedAt`, `descriptionHtml`/`descriptionText`,
`contractType`/`employmentType`). Se l'actor cambia schema, il parser non esplode: al
massimo lascia un campo vuoto e lo si vede nel riepilogo.

Config (`job_search_config.yaml`, `sources.linkedin`):
    mode: auto | apify | guest
    maxRowsPerUrl: 25
    maxTotalChargeUsd: 0.15
    guest_max_jobs: 20
    search_urls: [{url, label}, ...]        # consigliato: URL completi di filtri
    keywords / locations                     # alternativa: gli URL si costruiscono qui
    filters: {remote_only, published_within, part_time}
"""
import argparse
import hashlib
import json
import logging
import os
import random
import re
import sys
import time
from datetime import datetime, timezone
from html import unescape
from html.parser import HTMLParser
from typing import Any, Optional
from urllib.parse import parse_qs, quote, unquote, urlencode, urlsplit

import requests
from dotenv import load_dotenv

sys.path.insert(0, os.path.dirname(__file__))
from config_loader import load_config
from gates import evaluate_job_gates
import db_client

load_dotenv()

logger = logging.getLogger("LinkedIn")

APIFY_ACTOR = "bebity~linkedin-jobs-scraper"
# Flusso a due passi (avvio run → attesa → lettura dataset). NON si usa
# `run-sync-get-dataset-items`: verificato live il 2026-12-10 che su questo actor
# risponde 201 con body VUOTO mentre il dataset contiene gli annunci (l'actor scrive
# dopo la chiusura del container). Il body sincrono è una corsa, il dataset è la verità.
APIFY_RUNS_URL = f"https://api.apify.com/v2/acts/{APIFY_ACTOR}/runs"
APIFY_RUN_STATUS_URL = "https://api.apify.com/v2/actor-runs/{run_id}"
APIFY_DATASET_ITEMS_URL = "https://api.apify.com/v2/datasets/{dataset_id}/items"
GUEST_SEARCH = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
GUEST_DETAIL = "https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{job_id}"

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

DEFAULT_MODE = "auto"
DEFAULT_GUEST_CAP = 20
DEFAULT_ROWS = 12
DEFAULT_MAX_CHARGE_USD = 0.20
DEFAULT_RUN_TIMEOUT = 300
POLL_SECONDS = 5
GUEST_SLEEP_RANGE = (2.5, 5.0)

# Codici degli enum dello schema dell'actor (letti dall'API, non indovinati)
WORK_TYPE_REMOTE = "2"          # 1=On-site, 2=Remote, 3=Hybrid
CONTRACT_PART_TIME = "P"        # F=Full-time, P=Part-time, C=Contract, T=Temp, I=Internship, V=Volunteer
PUBLISHED_LAST_24H = "r86400"   # r86400=24h, r604800=settimana, r2592000=mese

TERMINAL_STATUSES = ("SUCCEEDED", "FAILED", "ABORTED", "TIMED-OUT")

PART_TIME_KEYWORDS = [
    "part-time", "part time", "parttime", "mezza giornata",
    "20 hours", "25 hours", "30 hours", "4-hour", "half day",
]

VOID_TAGS = {
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
}


# ── Configurazione ──────────────────────────────────────────────────────────────

def load_apify_token() -> str:
    """
    Token Apify, cercato in ordine:
      1. `APIFY_TOKEN` nell'ambiente
      2. `APIFY` / `MCP_APIFY_API_KEY` nell'ambiente — `MCP_APIFY_API_KEY` è la chiave
         canonica dell'MCP server di Hermes, `APIFY` è quella già presente nel `.env`:
         con una sola di queste **un solo token serve all'agente e alla pipeline**
      3. i file `.env` noti (progetto, poi `~/.hermes/.env`)

    Ritorna stringa vuota se non c'è: il chiamante passa al livello guest.
    """
    for name in ("APIFY_TOKEN", "APIFY", "MCP_APIFY_API_KEY"):
        value = (os.environ.get(name) or "").strip()
        if value:
            return value

    project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    accepted = ("APIFY_TOKEN", "APIFY", "MCP_APIFY_API_KEY", "APIFY_API_TOKEN")
    for env_path in (os.path.join(project_root, ".env"), os.path.expanduser("~/.hermes/.env")):
        if not os.path.exists(env_path):
            continue
        try:
            with open(env_path) as handle:
                for line in handle:
                    stripped = line.strip()
                    if stripped.startswith("#") or "=" not in stripped:
                        continue
                    name, value = stripped.split("=", 1)
                    if name.strip() in accepted:
                        value = value.strip().strip('"').strip("'")
                        if value:
                            return value
        except OSError as e:
            logger.warning(f"Impossibile leggere {env_path}: {e}")
    return ""


def linkedin_config(config: Optional[dict] = None) -> dict:
    config = config or load_config()
    return config.get("sources", {}).get("linkedin", {}) or {}


def _url_filters(cfg: dict) -> str:
    """
    Filtri nativi di LinkedIn:
      f_WT=2    solo remoto
      f_TPR=... pubblicati entro N (r86400 = ultime 24h)
      f_JT=P    solo part-time
    """
    filters = cfg.get("filters") or {}
    parts = []
    if filters.get("remote_only", True):
        parts.append("f_WT=2")
    published = filters.get("published_within", "r86400")
    if published:
        parts.append(f"f_TPR={published}")
    if filters.get("part_time"):
        parts.append("f_JT=P")
    return ("&" + "&".join(parts)) if parts else ""


def search_urls(cfg: dict) -> list:
    """
    Le ricerche da eseguire. Se il YAML dichiara `search_urls` si usano quelli (e si
    aggiungono i filtri se mancano); altrimenti si costruiscono da keywords × locations.
    """
    filters = _url_filters(cfg)
    declared = cfg.get("search_urls") or []
    urls = []
    for entry in declared:
        if isinstance(entry, dict):
            url = (entry.get("url") or "").strip()
            label = entry.get("label") or entry.get("url") or ""
        else:
            url, label = str(entry).strip(), str(entry)
        if not url:
            continue
        if "f_TPR=" not in url and filters:
            url = f"{url}{'&' if '?' in url else '/' + '?'}{filters.lstrip('&')}"
        urls.append({"url": url, "label": label})

    if urls:
        return urls

    keywords = cfg.get("keywords") or ["cybersecurity", "python", "IT support", "AI"]
    locations = cfg.get("locations") or ["European Union"]
    for keyword in keywords:
        for location in locations:
            urls.append({
                "url": (
                    "https://www.linkedin.com/jobs/search/"
                    f"?keywords={quote(str(keyword))}&location={quote(str(location))}"
                    f"&position=1&pageNum=0{filters}"
                ),
                "label": f"{keyword} @ {location}",
            })
    return urls


# ── Utilità di parsing ─────────────────────────────────────────────────────────

def _first(source: dict, *keys, default=None):
    """Primo valore non vuoto tra le chiavi: lo schema Apify varia tra le versioni."""
    for key in keys:
        value = source.get(key)
        if value not in (None, "", [], {}):
            return value
    return default


def clean_html(html_text: Any) -> str:
    """Rimuove i tag, decodifica le entità e normalizza gli spazi."""
    text = re.sub(r"<[^>]+>", " ", str(html_text or ""))
    return re.sub(r"\s+", " ", unescape(text)).strip()


def iso_to_date(value: Any) -> str:
    """ISO 8601 o timestamp → 'YYYY-MM-DD'. Vuoto se non interpretabile (mai 'oggi')."""
    if value in (None, ""):
        return ""
    if isinstance(value, (int, float)):
        try:
            stamp = value / 1000 if value > 1e11 else value      # millisecondi
            return datetime.fromtimestamp(stamp, tz=timezone.utc).strftime("%Y-%m-%d")
        except (OverflowError, OSError, ValueError):
            return ""
    text = str(value).strip()
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).strftime("%Y-%m-%d")
    except ValueError:
        return ""


def _is_part_time(types_text: str, title: str, description: str) -> bool:
    if "part" in (types_text or "").lower():
        return True
    haystack = f"{title} {description}".lower()
    return any(kw in haystack for kw in PART_TIME_KEYWORDS)


class _ClassTextExtractor(HTMLParser):
    """
    Raccoglie il testo dell'elemento che porta una certa classe, gestendo il nesting.

    Serve per la descrizione del dettaglio guest: è un `<div>` con `<p>` e `<ul>` dentro,
    e una regex non-greedy si fermerebbe al primo `</div>` interno.
    """

    def __init__(self, class_token: str):
        super().__init__(convert_charrefs=True)
        self.class_token = class_token
        self.depth = 0
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in VOID_TAGS:
            return
        classes = (dict(attrs).get("class") or "").split()
        if self.depth:
            self.depth += 1
        elif self.class_token in classes:
            self.depth = 1

    def handle_endtag(self, tag):
        if tag in VOID_TAGS:
            return
        if self.depth:
            self.depth -= 1

    def handle_data(self, data):
        if self.depth:
            self.parts.append(data)

    def text(self) -> str:
        return re.sub(r"\s+", " ", " ".join(self.parts)).strip()


def _text_of_class(html: str, class_token: str) -> str:
    parser = _ClassTextExtractor(class_token)
    try:
        parser.feed(html or "")
    except Exception:                                            # noqa: BLE001 — HTML rotto
        return ""
    return parser.text()


def _match_text(block: str, pattern: str) -> str:
    match = re.search(pattern, block, re.S)
    return clean_html(match.group(1)) if match else ""


# ── Livello 1: Apify ──────────────────────────────────────────────────────────

def parse_apify_item(item: dict) -> dict:
    """
    Normalizza un elemento del dataset Apify nei campi del DB. Pura, testabile offline.

    I nomi principali sono quelli documentati dall'actor (42 campi): `jobUrl`, `id`,
    `title`, `companyName`, `location`, `workType`, `contractType`, `salary`,
    `salaryMin/Max/Currency`, `publishedAt`, `description` (testo semplice) e
    `descriptionHtml`. Restano accettati i sinonimi delle versioni precedenti.

    `description` in testo semplice è preferito all'HTML: costa meno token e il prompt
    dell'AI non ha bisogno del markup.
    """
    url = str(_first(item, "jobUrl", "link", "url", "applyUrl", default="") or "")
    job_id = str(_first(item, "id", "jobId", default="") or "")
    if not job_id and url:
        job_id = url.rstrip("/").split("-")[-1].split("?")[0]

    title = str(_first(item, "title", "jobTitle", default="") or "").strip()
    company = str(_first(item, "companyName", "company", "companyLinkedinName", default="") or "").strip()
    description = clean_html(_first(item, "description", "descriptionText", "descriptionHtml", default=""))

    types_raw = _first(item, "contractType", "employmentType", "jobType", default="")
    types_text = ", ".join(types_raw) if isinstance(types_raw, list) else str(types_raw or "")

    # workType ("Remote"/"Hybrid"/"On-site") viene dai risultati base, non da enrichCompany
    work_type = str(_first(item, "workType", default="") or "").strip()
    is_remote = (work_type.lower() == "remote") if work_type else True

    salary_raw = item.get("salary")
    salary = salary_raw if isinstance(salary_raw, dict) else {}
    salary_min = _first(item, "salaryMin") if _first(item, "salaryMin") is not None else _first(salary, "min", "minAmount")
    salary_max = _first(item, "salaryMax") if _first(item, "salaryMax") is not None else _first(salary, "max", "maxAmount")
    currency = _first(item, "salaryCurrency", "currency") or _first(salary, "currency", "currencyCode")

    location_parsed = item.get("locationParsed") or {}
    location = str(
        _first(item, "location", default="")
        or (location_parsed.get("formatted") if isinstance(location_parsed, dict) else "")
        or ""
    ).strip()

    published = _first(item, "publishedAt", "postedAt", "postedAtTimestamp", "publishedAtTimestamp")

    return {
        "system_id": hashlib.md5(f"linkedin_{job_id or url}".encode()).hexdigest(),
        "source": "linkedin",
        "source_id": job_id,
        "title": title,
        "company": company,
        "url": url,
        "description": description[:5000],
        "publication_date": iso_to_date(published),
        "salary_min": salary_min,
        "salary_max": salary_max,
        "currency": currency,
        "location": location or "Remote",
        "remote_type": work_type.lower() or "remote",
        "job_type": types_text,
        "is_remote": is_remote,
        "is_part_time": _is_part_time(types_text, title, description),
        "candidate_url": str(_first(item, "applyUrl", default="") or url),
        "source_raw": json.dumps({
            "provider": "apify",
            "id": job_id,
            "workType": work_type,
            "contractType": types_text,
            "experienceLevel": _first(item, "experienceLevel", default=""),
            "sector": _first(item, "sector", default=""),
            "publishedAt": str(published),
            "jobState": _first(item, "jobState", default=""),
            "salary": _first(item, "salary", default=""),
        }),
    }


def apify_searches(cfg: dict) -> list:
    """
    Le ricerche strutturate da eseguire (lista `apify.searches` del YAML).

    Verificato live il 2026-12-10 su questa build dell'actor (v2.1.3): `startUrls` è
    accettato dallo schema ma **non produce nessun annuncio** (run SUCCEEDED in 6s,
    dataset vuoto, log fermo al "run plan"); la ricerca strutturata `titles` × `locations`
    con i filtri funziona (3 annunci, $0,0046). Quindi l'input Apify usa solo i filtri.
    """
    apify_cfg = cfg.get("apify") or {}
    searches = []
    for entry in apify_cfg.get("searches") or []:
        if not isinstance(entry, dict):
            continue
        titles = entry.get("titles") or cfg.get("keywords") or []
        locations = entry.get("locations") or cfg.get("locations") or []
        if not titles or not locations:
            continue
        searches.append({
            "label": entry.get("label") or ", ".join(map(str, titles[:2])),
            "titles": [str(t) for t in titles],
            "locations": [str(l) for l in locations],
            "rows": int(entry.get("rows", apify_cfg.get("rows", DEFAULT_ROWS))),
            "workTypes": entry.get("workTypes", [WORK_TYPE_REMOTE]),
            "contractTypes": entry.get("contractTypes") or [],
            "experienceLevels": entry.get("experienceLevels") or [],
            "publishedAt": entry.get("publishedAt", PUBLISHED_LAST_24H),
            "easyApply": bool(entry.get("easyApply", False)),
            "under10Applicants": bool(entry.get("under10Applicants", False)),
        })
    return searches


def _apify_payload(search: dict, apify_cfg: dict) -> dict:
    """Body della run: solo chiavi dell'input schema dell'actor (letto dall'API)."""
    payload = {
        "titles": search["titles"],
        "locations": search["locations"],
        "rows": search["rows"],
        "companyProfile": bool(apify_cfg.get("companyProfile", True)),
        "enrichCompany": bool(apify_cfg.get("enrichCompany", False)),
    }
    for key in ("workTypes", "contractTypes", "experienceLevels"):
        if search.get(key):
            payload[key] = search[key]
    if search.get("publishedAt"):
        payload["publishedAt"] = search["publishedAt"]
    for key in ("easyApply", "under10Applicants"):
        if search.get(key):
            payload[key] = True
    return payload


def _start_run(payload: dict, apify_cfg: dict, token: str) -> tuple:
    """Avvia la run. Ritorna (run, motivo)."""
    params = {"token": token, "timeout": int(apify_cfg.get("timeout_seconds", DEFAULT_RUN_TIMEOUT))}
    charge = apify_cfg.get("maxTotalChargeUsd", DEFAULT_MAX_CHARGE_USD)
    if charge:
        params["maxTotalChargeUsd"] = float(charge)

    try:
        response = requests.post(
            APIFY_RUNS_URL,
            params=params,
            json=payload,
            headers={"Content-Type": "application/json"},
            timeout=60,
        )
    except requests.RequestException as e:
        return {}, f"Apify irraggiungibile: {e}"

    if response.status_code in (401, 402, 403):
        return {}, f"Apify HTTP {response.status_code}: credito/quota/token non utilizzabile"
    if response.status_code == 429:
        return {}, "Apify HTTP 429: rate limit"
    if response.status_code >= 400:
        return {}, f"Apify HTTP {response.status_code}: {response.text[:120]}"

    try:
        run = (response.json() or {}).get("data") or {}
    except ValueError:
        return {}, "Apify: risposta non JSON"
    if not run.get("id"):
        return {}, "Apify: nessun id di run nella risposta"
    return run, ""


def _wait_run(run_id: str, apify_cfg: dict, token: str) -> tuple:
    """Attende la fine della run (poll). Ritorna (status, motivo)."""
    timeout = int(apify_cfg.get("timeout_seconds", DEFAULT_RUN_TIMEOUT))
    deadline = time.time() + timeout + 60
    url = APIFY_RUN_STATUS_URL.format(run_id=run_id)
    status = "READY"

    while time.time() < deadline:
        try:
            data = (requests.get(url, params={"token": token}, timeout=30).json() or {}).get("data") or {}
        except (requests.RequestException, ValueError) as e:
            return "ERROR", f"Apify: stato della run non leggibile ({e})"
        status = data.get("status") or status
        if status in TERMINAL_STATUSES:
            return status, ""
        time.sleep(POLL_SECONDS)

    return status, f"Apify: run non conclusa entro {timeout}s (stato {status})"


def _dataset_items(dataset_id, token: str) -> tuple:
    """
    Legge gli annunci dal dataset della run.

    Non si usa il body di `run-sync-get-dataset-items`: il 2026-12-10 ha restituito
    201 con `[]` mentre lo stesso dataset conteneva 3 annunci.
    """
    if not dataset_id:
        return [], "Apify: la run non ha dataset"
    try:
        response = requests.get(
            APIFY_DATASET_ITEMS_URL.format(dataset_id=dataset_id),
            params={"token": token, "limit": 1000},
            timeout=60,
        )
        response.raise_for_status()
        data = response.json()
    except (requests.RequestException, ValueError) as e:
        return [], f"Apify: dataset non leggibile ({e})"
    return (data if isinstance(data, list) else []), ""


def _apify_items(cfg: dict, token: str) -> tuple:
    """
    Esegue le ricerche strutturate su Apify. Ritorna (items, motivo).

    Al primo errore di credito/quota/token si ferma e lascia il turno al livello guest.
    """
    apify_cfg = cfg.get("apify") or {}
    searches = apify_searches(cfg)
    if not searches:
        return [], "Apify: nessuna ricerca configurata (sources.linkedin.apify.searches)"

    items, motivo = [], ""
    for search in searches:
        logger.info(
            f"   Apify: «{search['label']}» — {len(search['titles'])} titoli × "
            f"{len(search['locations'])} sedi, max {search['rows']}/ricerca"
        )
        run, motivo = _start_run(_apify_payload(search, apify_cfg), apify_cfg, token)
        if motivo:
            logger.warning(f"   Apify: {motivo}")
            return items, motivo

        status, motivo = _wait_run(run["id"], apify_cfg, token)
        if status != "SUCCEEDED":
            logger.warning(f"   Apify: run {run['id']} {status} — {motivo or 'nessun esito'}")
            return items, motivo or f"Apify: run {status}"

        found, motivo = _dataset_items(run.get("defaultDatasetId"), token)
        if motivo:
            return items, motivo
        logger.info(
            f"   Apify: {len(found)} annunci (run {run['id']}, costo {run.get('usageTotalUsd')})"
        )
        items.extend(found)

    return items, ""


# ── Livello 2: endpoint guest ─────────────────────────────────────────────────

def parse_guest_search(html_page: str) -> list:
    """Estrae gli annunci dalla pagina di ricerca guest (HTML)."""
    if not html_page:
        return []

    cards = []
    matches = list(re.finditer(r'data-entity-urn="urn:li:jobPosting:(\d+)"', html_page))
    for index, match in enumerate(matches):
        start = match.start()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(html_page)
        block = html_page[start:end]

        title = _match_text(block, r'class="base-search-card__title"[^>]*>(.*?)</h3>')
        company = _match_text(block, r'class="base-search-card__subtitle"[^>]*>(.*?)</h4>')
        location = _match_text(block, r'class="job-search-card__location"[^>]*>(.*?)</span>')

        date_match = re.search(r'<time[^>]*datetime="([\d-]{8,12})"', block)
        href_match = re.search(r'class="base-card__full-link"[^>]*href="([^"]+)"', block) \
            or re.search(r'href="(https://[a-z.]*linkedin\.com/jobs/view/[^"]+)"', block)

        cards.append({
            "job_id": match.group(1),
            "title": title,
            "company": company,
            "location": location,
            "publication_date": date_match.group(1) if date_match else "",
            "url": unquote(unescape(href_match.group(1))) if href_match else "",
        })

    return [card for card in cards if card["title"]]


def parse_guest_detail(html_page: str) -> dict:
    """Estrae la descrizione dal dettaglio guest (HTML)."""
    return {
        "description": _text_of_class(html_page, "description__text")[:5000],
    }


def to_guest_url(url: str) -> str:
    """
    Da URL di ricerca "browser" a endpoint guest.

    Nel config gli URL si scrivono come li si vede nel browser
    (`/jobs/search/?keywords=...&location=...&f_WT=2`), ma il livello guest usa un altro
    percorso: `/jobs-guest/jobs/api/seeMoreJobPostings/search` con gli stessi parametri.
    Qui si traduce, così l'utente configura una cosa sola.
    """
    if not url or "jobs-guest" in url:
        return url

    query = parse_qs(urlsplit(url).query, keep_blank_values=True)
    params = {
        "keywords": (query.get("keywords") or [""])[0],
        "location": (query.get("location") or [""])[0],
        "start": "0",
    }
    for key in ("f_WT", "f_TPR", "f_JT", "f_E", "f_C"):
        if key in query:
            params[key] = query[key][0]

    return f"{GUEST_SEARCH}?{urlencode(params)}"


def _guest_job_fields(card: dict) -> dict:
    """Normalizza una card guest nei campi del DB (stessa forma di parse_apify_item)."""
    title = card.get("title", "")
    description = card.get("description", "")
    job_id = card.get("job_id", "")
    url = card.get("url") or (f"https://www.linkedin.com/jobs/view/{job_id}" if job_id else "")

    return {
        "system_id": hashlib.md5(f"linkedin_{job_id or url}".encode()).hexdigest(),
        "source": "linkedin",
        "source_id": job_id,
        "title": title,
        "company": card.get("company", ""),
        "url": url,
        "description": description,
        "publication_date": card.get("publication_date", ""),
        "location": card.get("location") or "Remote",
        "remote_type": "remote",
        "job_type": "",
        "is_remote": True,
        "is_part_time": _is_part_time("", title, description),
        "candidate_url": url,
        "source_raw": json.dumps({
            "provider": "guest",
            "job_id": job_id,
            "location": card.get("location", ""),
            "publication_date": card.get("publication_date", ""),
        }),
    }


def _guest_items(cfg: dict) -> tuple:
    """Scrape del livello guest. Ritorna (cards, motivo): motivo non vuoto = problema."""
    cap = int(cfg.get("guest_max_jobs", DEFAULT_GUEST_CAP))
    cards, seen, motivo = [], set(), ""

    for entry in search_urls(cfg):
        if len(cards) >= cap:
            break
        try:
            response = requests.get(
                to_guest_url(entry["url"]),
                headers={"User-Agent": USER_AGENT},
                timeout=20,
            )
        except requests.RequestException as e:
            motivo = f"guest: errore di rete ({e})"
            break

        if response.status_code == 429:
            motivo = "HTTP 429 dal guest endpoint: stop immediato"
            break
        if response.status_code != 200:
            motivo = f"guest: HTTP {response.status_code} su {entry['label'][:40]}"
            continue

        for card in parse_guest_search(response.text):
            if len(cards) >= cap:
                break
            if card["job_id"] in seen:
                continue
            seen.add(card["job_id"])

            time.sleep(random.uniform(*GUEST_SLEEP_RANGE))
            try:
                detail = requests.get(
                    GUEST_DETAIL.format(job_id=card["job_id"]),
                    headers={"User-Agent": USER_AGENT},
                    timeout=20,
                )
            except requests.RequestException:
                cards.append(card)
                continue

            if detail.status_code == 429:
                motivo = "HTTP 429 dal guest endpoint: stop immediato"
                return cards, motivo
            if detail.status_code == 200:
                card.update(parse_guest_detail(detail.text))
            cards.append(card)

    return cards, motivo


# ── Orchestrazione del modulo ─────────────────────────────────────────────────

def _is_closed(fields: dict) -> bool:
    """
    `jobState` arriva solo con `enrichCompany: true` (LISTED / CLOSED).
    Se c'è e dice CLOSED, l'annuncio non è più candidabile: scartarlo qui costa zero,
    valutarlo con l'AI costa una chiamata.
    """
    try:
        raw = json.loads(fields.get("source_raw") or "{}")
    except (TypeError, ValueError):
        return False
    return str(raw.get("jobState") or "").strip().upper() == "CLOSED"


def run(apify_token: Optional[str] = None) -> dict:
    """
    Entry point. `apify_token` esplicito serve ai test; di default legge APIFY_TOKEN.
    Ritorna un riepilogo: quali livelli hanno girato, quanti annunci, cosa è stato scartato.
    """
    config = load_config()
    cfg = linkedin_config(config)
    mode = str(cfg.get("mode") or DEFAULT_MODE).lower()
    token = load_apify_token() if apify_token is None else apify_token

    summary = {
        "mode": mode,
        "sources": {
            "apify": {"annunci": 0, "motivo": ""},
            "guest": {"annunci": 0, "motivo": ""},
        },
        "saved": 0,
        "discarded": {},
    }

    logger.info("🔗 LinkedIn — Apify con fallback guest (nessun browser)")

    items = []
    if mode != "guest":
        if token:
            items, motivo = _apify_items(cfg, token)
            summary["sources"]["apify"] = {"annunci": len(items), "motivo": motivo}
            logger.info(f"   Apify: {len(items)} annunci" + (f" — {motivo}" if motivo else ""))
        else:
            summary["sources"]["apify"]["motivo"] = "APIFY_TOKEN non impostato"
            logger.info("   Apify: saltato (APIFY_TOKEN non impostato)")

    if not items and mode != "apify":
        fallback_reason = summary["sources"]["apify"]["motivo"] or "fallback richiesto dal config"
        cards, guest_error = _guest_items(cfg)
        summary["sources"]["guest"] = {"annunci": len(cards), "motivo": guest_error or fallback_reason}
        logger.info(
            f"   Guest: {len(cards)} annunci "
            f"(motivo: {guest_error or fallback_reason})"
        )
        items = [_guest_job_fields(card) for card in cards]
    elif not items:
        logger.warning(f"   Nessun annuncio: {summary['sources']['apify']['motivo']}")
        return summary

    if not items:
        return summary

    # Normalizzazione uniforme: Apify restituisce elementi grezzi, il guest card normalizzate
    normalized = [
        parse_apify_item(item) if summary["sources"]["apify"]["annunci"] else item
        for item in items
    ]

    db_client.initialize_db()
    discarded = {}
    for fields in normalized:
        if not fields.get("title"):
            continue
        if _is_closed(fields):
            discarded["annuncio chiuso"] = discarded.get("annuncio chiuso", 0) + 1
            continue
        if db_client.is_job_processed(fields["system_id"]):
            continue

        # Nessun location_restrictions: gli URL portano già f_WT=2 (solo remoto) e la
        # ricerca è ristretta a EU/EMEA o a part-time. Il campo `location` di LinkedIn
        # è la sede dell'azienda, non un vincolo di residenza: passarlo ai gate come
        # tale scarterebbe ogni annuncio remoto con sede estera.
        ok, reason = evaluate_job_gates({
            "title": fields["title"],
            "description": fields.get("description", ""),
            "location": fields.get("location", ""),
        }, config)
        if not ok:
            key = reason.split("(")[0].split(":")[0].strip()
            discarded[key] = discarded.get(key, 0) + 1
            continue

        db_client.save_job(fields)                     # type: ignore[arg-type]
        summary["saved"] += 1

    summary["discarded"] = discarded
    logger.info(f"   💾 DB: {summary['saved']} nuovi inseriti")
    if discarded:
        elenco = ", ".join(f"{k}={v}" for k, v in sorted(discarded.items()))
        logger.info(f"   ⛔ scartati dai gate: {sum(discarded.values())} ({elenco})")
    return summary


def main():
    parser = argparse.ArgumentParser(description="LinkedIn — Apify con fallback guest")
    parser.add_argument("--mode", choices=["auto", "apify", "guest"], default=None)
    parser.add_argument("--dry-run", action="store_true", help="estrai senza salvare")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")

    if args.mode:
        cfg = linkedin_config()
        cfg["mode"] = args.mode
        # run() rilegge il config: lo si forza per questa esecuzione
        load_config()["sources"]["linkedin"]["mode"] = args.mode

    summary = run()
    print(json.dumps(summary, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
