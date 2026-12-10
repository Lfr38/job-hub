# Piano di Refactoring & Riorganizzazione — `WorkResearch / Job Hub`

> **Istruzioni per l'agente (Orchestratore):** Esegui questo piano in ordine sequenziale (Fase 0 → Fase 4). Prima di modificare qualsiasi file, verifica lo stato di Git. Mantieni intatta l'architettura a 3 layer e lo schema a stati del DB (`new → filtered_pass → ai_pass → applied/dismissed`).

---

## Obiettivi di Ricerca (Target di riferimento)

* **Profilo:** IT Support (3 anni), Python automation, MySQL, networking, Linux, AD, pfSense; certificazioni Google Cybersecurity & IT Support. Lingue: Italiano (madrelingua), Inglese (B2).
* **Ruoli target:** Entry-level / Junior in IT, Cybersecurity, AI/Python, Technical Support, Operations.
* **Requisiti tassativi per lavori remoti (Italia o Estero):**
  * **Lingua:** Inglese (main language) o Italiano. Scartare annunci che richiedono tedesco, francese, olandese, ecc.
  * **Idoneità geografica:** Remoto da Italia / UE / Worldwide. Scartare "US-only", "US work authorization", "W-2 only", "UK right to work", on-site all'estero.
  * **Orario e Contratto:**
    * **Part-time** (15–30h/settimana) o **100% Async/Flessibile** → **IDEALE** (score 85–100).
    * **Full-time** → **ACCETTABILE SOLO SE** rientra nella fascia **05:00–13:00 o 06:00–14:00 ora italiana (CET)** (es. fusi Medio Oriente/Dubai UTC+4, APAC/Singapore, turni mattutini EU o full-async) (score 80–90).
    * **Full-time standard** (09:00–18:00 CET o sovrapposizione pomeridiana/serale USA) → **SCARTARE** (max score 45).
    * **Crowdsourcing / Gig a task / Commission-only** (es. modelli tipo Peroptyx) → **SCARTARE** (max score 30).
* **Eccezione locale:** Portierato/Vigilanza accettabili **solo** in provincia di Brescia.

---

## Fase 0 — Sicurezza, Backup e Pulizia Iniziale (P0)

1. **Salvataggio stato attuale:**
   * Eseguire un commit di backup su Git di tutti i file modificati/non tracciati prima di iniziare il refactoring.
2. **Archiviazione DB sporco:**
   * Rinominare `.tmp/jobs.db` (72 MB, fermo a luglio, 84% rumore tedesco) in `.tmp/jobs_archive_2026.db` per ripartire da un database pulito.
3. **Sicurezza `webui.py` e SQLite:**
   * In `webui.py`: cambiare `debug=True` in `debug=False` (il debugger Werkzeug su `0.0.0.0:8080` è una vulnerabilità RCE in LAN).
   * In `db_client.py`: aggiungere `timeout=30` in `sqlite3.connect()` e `PRAGMA busy_timeout = 5000;` per evitare errori `database is locked` tra Web UI e pipeline.
4. **Pulizia segreti e variabili d'ambiente:**
   * Creare la cartella `secrets/` (aggiunta al `.gitignore`) e spostarci `execution/linkedin_cookies.json` e `credentials.json`.
   * Rimuovere il file duplicato `client_secret_416668602684-*.json` dalla root.
   * In `email_notifier.py`: spostare `EMAIL_FROM`, `EMAIL_TO` e `DASHBOARD_URL` nel `.env` / `job_search_config.yaml`, aggiungendo un controllo se `EMAIL_PASSWORD` manca (evita crash del cron).

---

## Fase 1 — Riorganizzazione Struttura Progetto & Orchestratore Unico (P0)

### 1.1 Nuova struttura cartelle (più pulita e modulare)
Riorganizzare `execution/` in 3 sottopacchetti (aggiornando i relativi import e aggiungendo `__init__.py`):

```text
WorkResearch/
├── execution/
│   ├── core/
│   │   ├── config_loader.py
│   │   ├── db_client.py
│   │   ├── heuristic_filter.py
│   │   └── llm_evaluator.py
│   ├── ingestors/
│   │   ├── firecrawl_client.py      # NUOVO: client condiviso (elimina duplicazione)
│   │   ├── ingest_himalayas.py
│   │   ├── ingest_wwr.py
│   │   ├── ingest_remoteok.py
│   │   ├── ingest_remotive.py
│   │   ├── ingest_linkedin.py
│   │   ├── ingest_wellfound.py
│   │   ├── ingest_arbeitnow.py      # Disabilitato di default nel YAML
│   │   ├── ingest_manpower.py
│   │   └── ingest_randstad.py
│   └── notifiers/
│       └── email_notifier.py        # Assorbe la query di notify_new_jobs.py
├── secrets/                         # In .gitignore (cookies, credentials)
├── scripts/
│   └── run_full_pipeline.sh         # Wrapper minimale che chiama run_pipeline.py
├── tests/
├── job_search_config.yaml
├── run_pipeline.py                  # UNICO orchestratore (usato da cron e Web UI)
├── webui.py
└── requirements.txt                 # Completato con flask, pyyaml, playwright, openai
```

### 1.2 Unificazione Orchestratore
* **Unica fonte di verità:** `run_pipeline.py` legge da `job_search_config.yaml` quali fonti sono `enabled: true` ed esegue in sequenza: `ingestors → heuristic_filter → llm_evaluator → email_notifier`.
* **Disabilitare Google Sheets dalla pipeline automatica:** rimuovere la chiamata a `generate_report.py` da `run_pipeline.py` (evita hang da OAuth interattivo su server headless).
* **Semplificare `scripts/run_full_pipeline.sh`:** deve solo attivare il `venv` e lanciare `python run_pipeline.py`.
* **Rimuovere codice morto:** eliminare `notify_new_jobs.py` (spostando `get_new_passed_jobs()` in `email_notifier.py` o `db_client.py`) e rimuovere i `pip install` a runtime da `config_loader.py`, `ingest_wwr.py`, `ingest_himalayas.py`, `ingest_remoteok.py`.

---

## Fase 2 — Fix Critici su Filtri, LLM e DB (P1)

### 2.1 `execution/core/db_client.py` (Deduplicazione stabile)
* Aggiungere una funzione di deduplicazione basata su hash normalizzato di `(company.lower().strip(), title.lower().strip())` prima di salvare un nuovo annuncio, per eliminare sia i duplicati intra-fonte (slug instabili) sia quelli cross-fonte.

### 2.2 `execution/core/heuristic_filter.py`
1. **Riparare la soglia:** nell'`else` finale di `calculate_heuristic_score()`, cambiare `status = "filtered_pass"` in `status = "filtered_reject"` (attualmente la soglia nel config è inerte).
2. **Keyword negative SOLO sul titolo:** spostare il check `negative_keywords` da `text_to_search` al solo `title_lower` (recupera ~17% di annunci validi scartati per frasi come *"report to the manager"* nella descrizione).
3. **Spostare `local_override` (Brescia):** eseguire il controllo `local_config` *prima* dei `return` anticipati di `pt_required` e `remote_required`, così non resta codice morto.
4. **Blacklist anti-rumore (`job_search_config.yaml`):**
   * Aggiungere ai titoli negativi: `werkstudent`, `working student`, `minijob`, `ausbildung`, `praktikum`, `stage`, `tirocinio`, `intern`, `internship`, `unpaid`, `volunteer`.
   * Aggiungere filtro lingua leggero (o blacklist geografica/fiscale su descrizione per `us work authorization`, `must reside in the us`, `w-2 only`, `uk right to work`, `commission only`).

### 2.3 `execution/core/llm_evaluator.py`
1. **Aumentare testo analizzato:** portare `job['description'][:1200]` a `[:3800]` (i vincoli di fuso orario, residenza e lingua sono spesso nella seconda metà dell'annuncio).
2. **Leggere soglia AI dal config:** sostituire il `60` hardcoded con un parametro da `job_search_config.yaml` (es. `scoring.llm_pass_threshold: 65`).
3. **Concorrenza Groq:** se `provider == "groq"`, forzare `max_workers=1` (o passare a `gemini`/`deepseek` nel config) per evitare errori `429` a cascata.
4. **Aggiornare `build_evaluation_prompt()`:**
   * Mantenere identico il JSON di output (`score`, `pros`, `cons`, `summary`, `fit_reason`).
   * **Hard Reject (`score = 0`):** residenza/visto richiesti fuori UE (USA/UK/Canada), on-site all'estero, oppure lingua principale diversa da Inglese/Italiano.
   * **Schedule Ceiling:**
     * Part-time (15–30h) o 100% Async → fino a 90–100.
     * Full-time nella fascia **05:00–13:00 / 06:00–14:00 CET** (fusi Dubai/APAC, early shift EU, async) → fino a 80–90.
     * Full-time standard (09:00–18:00 CET o fuso USA) → max score 45 (reject).
     * Crowdsourcing / gig a task / solo commissione → max score 30 (reject).

### 2.4 `execution/notifiers/email_notifier.py`
* Sostituire la finestra rigida `LOOKBACK_HOURS = 8` su `ingested_at` con un flag/stato (es. notificare tutti gli `ai_pass` non ancora notificati e marcarli come `notified` o salvare `notified_at`), così nessun annuncio valutato in ritardo va perso.

---

## Fase 3 — Ottimizzazione Fonti Esistenti & Nuove Fonti Estere (P1/P2)

### 3.1 Attivazione/Disattivazione fonti in `job_search_config.yaml`
* **Disabilitare:** `arbeitnow` (84% del DB, quasi tutto on-site Germania), `scraper_custom` (già off).
* **Abilitare di default:** `himalayas`, `wwr`, `remoteok`, `remotive`, `linkedin` (più `manpower`/`randstad` solo se interessano ancora ruoli locali a Brescia).

### 3.2 Fix sugli ingestor esistenti
* **`ingest_himalayas.py`:**
  * Se `locationRestrictions` non è vuoto e non include `Italy`, `Europe`, `EMEA` o `Worldwide` (es. solo `United States`), scartare l'annuncio a monte.
  * Includere `timezoneRestrictions` nella descrizione/location (oro puro per l'LLM sulla fascia 05:00–14:00 CET).
  * Controllare `title` oltre a `description` in `_detect_part_time()`.
* **`ingest_wwr.py`:**
  * Controllare `f"{j['position']} {j['description_clean']}"` in `_detect_part_time()` e rimuovere il duplicato `"part-time"`.
* **`ingest_remoteok.py`:**
  * Impostare `is_remote = True`, calcolare `is_part_time`, pulire l'HTML dalla descrizione e salvare `salary_min`/`salary_max` nelle colonne DB dedicate.
* **`ingest_remotive.py`:**
  * Estendere le categorie oltre `software-dev` (aggiungere `devops-sysadmin`, `customer-support`, `qa` configurabili da YAML) e pulire/troncare l'HTML della descrizione.
* **`ingest_linkedin.py`:**
  * Rimuovere o alzare il tetto `--max-total 30` (oggi blocca le keyword in coda).
  * Aggiungere filtri URL nativi per le ricerche remote: `f_WT=2` (Solo Remoto), `f_TPR=r86400` (ultime 24h), opzionale `f_JT=P` (Part-time).
  * Valorizzare `is_remote` e `is_part_time` in `save_to_db()`.
* **`firecrawl_client.py`:** centralizzare `_load_key()` e `_scrape()` usati da `wellfound`, `manpower`, `randstad`.

### 3.3 Nuove fonti estere da aggiungere (Fase 4 — P2)
Creare nuovi ingestor in `execution/ingestors/` (API JSON / RSS pubblici, zero anti-bot):
1. **`ingest_jobicy.py`** — API JSON gratuita con filtri nativi `geo=europe` e `geo=anywhere`.
2. **`ingest_euremotejobs.py`** — Solo aziende che assumono residenti UE, prevalentemente in inglese.
3. **`ingest_workingnomads.py`** — API JSON pubblica, ottima per ruoli tech/support/operations.

---

## Fase 4 — Verifica & Riattivazione
* [ ] Aggiornare `requirements.txt` e i test in `tests/` (aggiungere test per `heuristic_filter` su titoli negativi e per il parsing JSON di `llm_evaluator`).
* [ ] Eseguire un run completo manuale: `python run_pipeline.py` e verificare i risultati nella Web UI.
* [ ] Riattivare il cron `linkedin-jobs-daily` puntandolo al nuovo `scripts/run_full_pipeline.sh`.