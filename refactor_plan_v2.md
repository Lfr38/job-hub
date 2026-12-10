# Piano di Refactoring v2 — `WorkResearch / Job Hub`

> **Istruzioni per l'agente (Orchestratore):** esegui le fasi **in ordine 0 → 10**. Ogni fase
> termina con un commit; non si passa alla successiva se i criteri di accettazione non sono
> soddisfatti. Lavora su un branch (`git checkout -b refactor/v2`): **mai push su `main`**, il
> merge lo autorizza il proprietario del repo. L'architettura a 3 layer (`AGENTS.md`) e lo schema a stati del DB
> restano invariati, con l'unica aggiunta dello stato `notified`.

**Data:** 2026-12-10 · **Sostituisce:** `piano_di_refactoring_job_hub.md` (v1, non eseguire)

---

## 0. Cosa cambia rispetto alla v1

| # | v1 | v2 | Perché |
|---|---|---|---|
| 1 | Reorg cartelle in Fase 1, prima dei fix | Reorg in **Fase 8**, ultima e opzionale | Sposta ~40 import senza test di copertura su filtro/evaluator: si perde la rete di sicurezza prima delle modifiche che contano, e non migliora l'output di una riga |
| 2 | `else: status = filtered_pass` → `filtered_reject` come "una riga" | **Fase 2 + dry-run numerico obbligatorio** | Attivare la soglia 25 così com'è scarta 1.673 job passati oltre il filtro, di cui **20 degli 82 `ai_pass`** (24%). Va tarata insieme al fix delle keyword negative, misurando prima/dopo |
| 3 | Hard reject (geo, residenza, fuso, lingua, gig) **nel prompt** | Gate **deterministici in Python** (campi API + regex) + **fallback leggero** nel prompt | `AGENTS.md`: la complessità va nel codice deterministico. `gpt-oss-20b` non è affidabile sull'inferenza dei fusi, e una regola nel prompt non è testabile. Il fallback LLM resta per i vincoli nascosti nel testo libero (nota operativa 1) |
| 4 | Test in Fase 4, alla fine | **Fase 1, prima di toccare la logica** | Rosso prima del verde: i contratti nuovi (`negative solo sul titolo`, `soglia attiva`, gate) devono fallire sul codice attuale |
| 5 | Web UI non menzionata | **Fase 5** dedicata a `notified` (`STATUS_LABELS`, `BADGE_CLASSES`, `get_stats`, filtri) | Senza questo, i job notificati gonfiano il "Total" e sfalsano i contatori |
| 6 | SQL interpolato non menzionato | **Fase 2.3** | `get_jobs_by_conditions` / `get_jobs_by_status` sono **senza chiamanti**: si eliminano. `update_job` si protegge con whitelist di colonne |
| 7 | `ai_pass_threshold` invariato (nome fuorviante) | **Rinominato** `heuristic_pass_threshold` + nuovo `llm_pass_threshold` | Il vecchio nome fa credere che sia la soglia dell'AI: è la soglia dell'euristico, e oggi è inerte |
| 8 | `publication_date`, `expiryDate`, descrizioni vuote non coperti | **Fase 3** | 189 job con descrizione vuota sono scarti silenziosi garantiti; `himalayas` espone `expiryDate` e nessuna fonte scarta gli scaduti |

---

## 1. Obiettivi di ricerca (invariati dalla v1)

**Profilo:** IT Support (3 anni), Python automation, MySQL, networking, Linux, AD, pfSense;
certificazioni Google Cybersecurity & IT Support. Italiano madrelingua, Inglese B2.

**Ruoli:** entry-level / junior in IT, Cybersecurity, AI/Python, Technical Support, Operations.

**Requisiti tassativi:**
- **Lingua:** inglese o italiano. Scartare annunci che richiedono tedesco, francese, olandese o altre lingue.
- **Geografia:** remoto da Italia / UE / worldwide. Scartare US-only, "US work authorization", "W-2 only", "UK right to work", on-site all'estero.
- **Orario:**
  - part-time 15–30h/settimana o 100% async → **ideale** (85–100)
  - full-time nella fascia **05:00–13:00 / 06:00–14:00 CET** (turni mattutini EU, fusi ME/APAC, full-async) → accettabile (80–90)
  - full-time standard 09:00–18:00 CET o fuso USA → scartare (max 45)
  - crowdsourcing / gig a task / commission-only (modello Peroptyx) → scartare (max 30)
- **Eccezione locale:** portierato/vigilanza accettabili **solo** in provincia di Brescia.

**Nota operativa 2 (accettata):** il volume atteso è **5–15 job puliti a settimana**. Un'inbox
vuota per qualche giorno non è un bug e non va compensata abbassando le soglie.

---

## 2. Principio architetturale: due livelli di difesa

| Vincolo | Dove si applica | Autorità |
|---|---|---|
| Residenza/visto/geo (campi strutturati API) | `ingest_*.py`, prima del salvataggio | **Python — deterministica** |
| Scadenza annuncio (`expiryDate`) | `ingest_*.py` | **Python** |
| Descrizione troppo corta (non valutabile) | `ingest_*.py` | **Python** |
| Fascia oraria dalle restrizioni di fuso (`timezoneRestrictions`) | `ingest_*.py` | **Python** |
| Residenza/visto/lingua da **testo libero** | `heuristic_filter.py` (regex) + fallback LLM | Python = primario, LLM = rete |
| Blacklist stage/tirocinio/minijob | `heuristic_filter.py` | **Python** |
| Fascia oraria da testo libero ("9-5 EST", "must overlap 4h with PST") | prompt LLM (fallback) | **LLM — solo questo** |
| Fit complessivo 0–100 | prompt LLM | **LLM** |

Regola: **nessun gate di esclusione vive solo nel prompt.** Il prompt contiene una sola regola di
fallback (§7.2) per intercettare ciò che le regex non vedono.

---

## 3. Fase 0 — Sicurezza, backup, base pulita (P0)

1. **Branch di lavoro:** `git checkout -b refactor/v2`.
2. **Commit di backup** di tutto il lavoro non committato (5 script nuovi + 4 file modificati):
   `git add -A && git commit -m "backup: lavoro giugno prima del refactor v2"`.
   ⚠️ Prima di committare verificare che `.env`, `credentials.json`, `token.json`,
   `execution/linkedin_cookies.json` siano ignorati (`git status --short | grep -E 'env|credential|cookie'` deve essere vuoto). Sono già in `.gitignore`.
3. **Archiviazione DB:** `mv .tmp/jobs.db .tmp/jobs_archive_2026.db` (72 MB, fermo a luglio).
   Il nuovo `.tmp/jobs.db` si ricrea vuoto al primo ingest. **Non cancellare l'archivio**: serve
   al dry-run di §13.1 e alla riproiezione di verifica.
4. **`webui.py:719`:** `debug=True` → `debug=False`. Il debugger Werkzeug su `0.0.0.0:8080`
   senza autenticazione è esecuzione di codice in LAN.
5. **`execution/db_client.py:36`:** `sqlite3.connect(DB_PATH, check_same_thread=False, timeout=30)`
   e subito dopo `conn.execute("PRAGMA busy_timeout = 5000")`. Evita `database is locked` quando
   Web UI e pipeline girano insieme.
6. **Segreti:** creare `secrets/`, aggiungerla a `.gitignore`, spostarci
   `execution/linkedin_cookies.json` e `credentials.json`. **Rimuovere
   `client_secret_416668602684-*.json`**: verificato byte-identico a `credentials.json`
   (md5 `acd452a05b11eccdeae184f505166518`), è un doppione.
   Aggiornare i path che si rompono:
   - `execution/ingest_linkedin.py:32` → `COOKIES_FILE` (nuova posizione + `--cookies` default)
   - `execution/generate_report.py:30` → `creds_path`
   - `README.md` §"LinkedIn (solo autenticato)" → path cookie
7. **`requirements.txt` completo:** aggiungere `flask`, `pyyaml`, `playwright`, `openai`
   (oggi mancano: un `pip install -r` da zero non funziona).
8. **Pulizia:** rimuovere `execution/__pycache__/` (contiene `.pyc` di Python 3.10, 3.11 e 3.14).
9. **`execution/config_loader.py:54-60`:** rimuovere il blocco `import yaml` con
   `pip install` a runtime (installazione lazy dentro un import, in un progetto con venv).

**Accettazione Fase 0:** `.tmp/jobs.db` nuovo e vuoto · `python -c "import webui"` ok ·
`./venv/bin/python -m pytest tests/ -q` → 16 passed · nessun segreto in `git status`.

---

## 4. Fase 1 — Test harness (prima di toccare la logica)

I test si scrivono **ora**, devono **fallire** sul codice attuale (red) e passare dopo le Fasi 2–5
(green). Runner: `./venv/bin/python -m pytest tests/ -q` (progetto standalone, non usa `scripts/run_tests.sh` di Hermes).

| File | Casi |
|---|---|
| `tests/test_heuristic_filter.py` **(estendere)** | ① keyword negativa **solo nella descrizione** ("*report to the manager*") → il job **passa** ② keyword negativa nel titolo ("*Project Manager*") → `filtered_reject` ③ score 1–24 con soglia 25 → `filtered_reject` (oggi passa: deve fallire prima del fix) ④ score ≥ 25 → `filtered_pass` ⑤ `local_override` Brescia raggiungibile con `remote.required: true` (oggi è codice morto) ⑥ blacklist `werkstudent` / `working student` / `minijob` / `ausbildung` / `praktikum` / `stage` / `tirocinio` / `intern` → `filtered_reject` |
| `tests/test_llm_evaluator.py` **(nuovo)** | ① JSON puro, JSON in ```` ```json ````, JSON seguito da commento, content vuoto → 4 casi ② soglia letta da `scoring.llm_pass_threshold`, non da `60` hardcoded (mock client, nessuna chiamata reale) ③ `description` passata al prompt = 3800 caratteri max |
| `tests/test_gates.py` **(nuovo)** | ① `locationRestrictions = ["United States"]` → scartato ② `locationRestrictions = ["Europe"]` / `[]` → passa ③ `timezoneRestrictions = [-10,-9,-8,-7,-6,-5,14]` (job US-only) → scartato ④ `timezoneRestrictions = [-1,0,1,2,3]` (Europa) → passa ⑤ `expiryDate` nel passato → scartato ⑥ descrizione < `min_description_chars` → scartato ⑦ descrizione con "must reside in the US" / "W-2 only" / "UK right to work" → scartato |
| `tests/test_db_client.py` **(nuovo)** | ① `dedup_key` stabile: stesso `(title, company)` con maiuscole/spazi diversi → stesso hash ② `save_job` due volte con stesso `dedup_key` → 1 riga ③ `update_job(system_id, colonna_inesistente=1)` → solleva `ValueError`, non esegue SQL ④ `busy_timeout` attivo |
| `tests/test_email_notifier.py` **(nuovo)** | ① job `ai_pass` **vecchi** (>8h) vengono notificati (il `LOOKBACK_HOURS` non deve più esistere) ② dopo l'invio lo stato diventa `notified` ③ `EMAIL_PASSWORD` assente → log d'errore e uscita pulita, **nessuna eccezione** (oggi fa crashare il cron per `set -e`) |

**Accettazione Fase 1:** i test nuovi falliscono; i 16 esistenti passano. Commit `fase-1: contratti di test (rosso)`.

---

## 5. Fase 2 — Core: filtri, dedup, SQL (P0)

### 5.1 `execution/heuristic_filter.py` + `job_search_config.yaml`

1. **Soglia attiva.** In `calculate_heuristic_score()` (`:141-149`) l'`else` finale diventa
   `status = "filtered_reject"`.
   ⚠️ **Prima di committare** eseguire il dry-run di §13.1: con soglia 25 e negative-sul-titolo
   attive insieme, i volumi cambiano in entrambe le direzioni. Se il dry-run mostra che si
   perdono job validi, **si abbassa la soglia** (20), non si lascia il ramo morto.
2. **Keyword negative solo sul titolo.** Il check `:59-69` passa da `text_to_search` a
   `title_lower`. Recupera **722 job su 4.344** (17%) oggi scartati per frasi come
   "*report to the manager*", "*senior team*", "*leading edge*" nella descrizione.
   ⚠️ **Deroga emersa in Fase 1:** gli anni di esperienza (`5+ years`, `10+ years`…) *devono*
   continuare a valere su titolo **+** descrizione, altrimenti `tests/test_heuristic_filter.py:109`
   (`test_five_plus_years_matches`) diventa un falso negativo e si perdono gli annunci che
   chiedono esperienza nel corpo del testo. Quindi le keyword si dividono in due liste:
   - `search.negative_keywords` → **solo titolo**: `senior`, `lead`, `principal`, `staff`,
     `manager`, `director`, `head of`
   - `search.experience_blocklist` → **titolo + descrizione**: `5+ years`, `10+ years`,
     `7+ years`, `8+ years`
   Contratto già codificato in `tests/test_heuristic_filter.py::test_esperienza_in_descrizione_blocca`.
3. **`local_override` raggiungibile.** Spostare il blocco `local_config` **prima** dei `return`
   anticipati di `pt_required` (`:77-78`) e `remote_required` (`:86-87`), così la compensazione
   `score += 50` (`:129-131`) non è più codice morto.
4. **Blacklist rumore** in `search.negative_keywords` (solo titolo, dopo il punto 2):
   `werkstudent`, `working student`, `minijob`, `ausbildung`, `praktikum`, `stage`, `tirocinio`,
   `intern`, `internship`, `unpaid`, `volunteer`, `gig`, `commission only`, `crowdsourc`.
   Motivo misurato: 32 degli 82 `ai_pass` attuali sono stage/Werkstudent tedeschi.
5. **Regex residenza/lingua sulla descrizione** (nuovo blocco `search.residency_blocklist`,
   applicato a `text_to_search`): `must reside in the us`, `us work authorization`,
   `w-2 only`, `uk right to work`, `only candidates based in the us`,
   `fluent in german`, `deutschkenntnisse`, `c1 german`, `french required`, `dutch required`.
6. **Rename soglie:** `scoring.ai_pass_threshold` → **`scoring.heuristic_pass_threshold`**
   (25). Aggiungere **`scoring.llm_pass_threshold: 65`** per l'AI. Aggiornare i lettori in
   `heuristic_filter.py:142` e `llm_evaluator.py:437`, `:482`.
   ⚠️ `config_loader._default_config()` (`:44-50`) va allineato, altrimenti il fallback continua
   a leggere la chiave vecchia.

### 5.2 Deduplicazione stabile — `execution/db_client.py`

Problema misurato: `ingest_arbeitnow.py:51-52` usa lo slug come `system_id`, ma lo slug di
Arbeitnow **non è stabile** → **642 gruppi duplicati, 1.536 righe ridondanti** (caso peggiore: lo
stesso annuncio 44 volte).

- Nuova colonna `dedup_key TEXT` + indice `UNIQUE` (aggiunta via migrazione in `initialize_db()`,
  stesso pattern delle `new_columns` a `:69-85`).
- `dedup_key = md5(normalize(title) + "|" + normalize(company))` con
  `normalize = lower → strip → collapse whitespace → rimozione punteggiatura`.
- `save_job()` calcola il `dedup_key` e fa `INSERT OR IGNORE`; se esiste, aggiorna solo
  `url`/`candidate_url` se erano vuoti (non sovrascrive niente altro).
- Le righe esistenti hanno `dedup_key` NULL: il DB è archiviato in Fase 0, quindi il problema
  non si trascina.

### 5.3 Fix SQL — `execution/db_client.py`

- **Eliminare** `get_jobs_by_conditions()` (`:156-163`): interpola una `WHERE` arbitraria e non ha
  nessun chiamante (verificato).
- **Eliminare** `get_jobs_by_status()` (`:146-153`): nessun chiamante.
- **`update_job()` (`:166-180`):** whitelist delle colonne ammesse (le chiavi di `PRAGMA
  table_info(jobs)` meno `system_id`, `ingested_at`); chiave non ammessa → `ValueError` prima di
  costruire la query. Chiamanti attuali: `llm_evaluator.py:439`, `webui.py:622`,
  `generate_report.py:111` — tutti con nomi di colonna legittimi, nessuna regressione attesa.

**Accettazione Fase 2:** dry-run di §13.1 eseguito e documentato nel commit · test Fase 1 per
`heuristic_filter` e `db_client` verdi · nessun chiamante rotto
(`grep -r "get_jobs_by_conditions\|get_jobs_by_status"` → vuoto).

---

## 6. Fase 3 — Gate deterministici negli ingestor (P1)

Regola generale: gli scarti avvengono **prima** di `db_client.save_job()`, con `logger.info` del
motivo e un contatore per fonte (`scartati: residenza=3, fuso=2, scaduti=5, desc_corta=1`).

### 6.1 `execution/ingest_himalayas.py`

Campi verificati sull'API live (2026-12-10): `locationRestrictions`, `timezoneRestrictions`,
`expiryDate`, `employmentType`, `minSalary`/`maxSalary`/`currency`.

1. **Residenza:** se `locationRestrictions` non è vuoto e nessun elemento contiene
   `italy|europe|emea|eu|worldwide|anywhere|remote` → scarta.
2. **Fuso:** se `timezoneRestrictions` non è vuoto, calcola `mean(offset)`. Se
   `mean <= -4` → scarta ("residenze ammesse solo Americhe"). Esempio reale: un job US-only
   restituisce `[-10,-9,-8,-7,-6,-5,14]` → mean `-4.43` → scartato senza LLM.
3. **Fuso utile:** scrivere `timezoneRestrictions` in `source_raw` e aggiungere una riga
   `- Timezones: ...` al testo della descrizione: è il dato più prezioso per il fallback LLM.
4. **Scadenza:** `expiryDate` nel passato → scarta.
5. **`_detect_part_time()` (`:44-54`):** controllare anche il `title`, non solo la descrizione.

### 6.2 `execution/ingest_remoteok.py`

Campi verificati: `salary_min`, `salary_max`, `tags`, `location`, `date` — **nessun campo
part-time** (va dedotto).

1. `is_remote = True` (il board è remote-only: oggi resta `0`/NULL).
2. `is_part_time` dedotto dalla descrizione (stesse keyword del config).
3. Pulire l'HTML dalla descrizione (oggi finisce grezzo nel DB).
4. Scrivere `salary_min`/`salary_max` nelle colonne dedicate.

### 6.3 `execution/ingest_wwr.py`

- `_detect_part_time()`: controllare `f"{position} {description_clean}"` e rimuovere il
  `"part-time"` duplicato nella lista (`:106-110`).

### 6.4 `execution/ingest_remotive.py`

- ⚠️ **Premessa smentita (verificata live il 2026-12-10):** l'API pubblica **ignora** il parametro
  `category` — `software-dev`, `devops-sysadmin`, `customer-support` e `qa` restituiscono gli
  stessi **14** annunci. Non si estendono le categorie: un solo fetch (un loop sarebbe lo stesso
  payload ripetuto 4 volte), limite documentato nel codice e nel YAML. Remotive è una fonte
  marginale (~14 annunci totali): non ci si investe.
- Pulire e troncare l'HTML della descrizione (fatto: `_clean_html()`).

### 6.5 `execution/ingest_linkedin.py`

1. **Tetto che affama le keyword:** `scripts/run_full_pipeline.sh:45-46` passa
   `--max-total 30` con 14 keyword × 2 location. Il tetto si esaurisce nelle prime 4-5 iterazioni:
   `python developer`, `prompt engineer`, `machine learning`, `ai developer` **non vengono mai
   cercate**. → `--max-total 60` (o rimuovere il parametro e affidarsi a `max_pages`), e fare in
   modo che le keyword avanzino a rotazione.
2. **Filtri nativi nella URL di ricerca:** `f_WT=2` (solo remoto), `f_TPR=r604800` (ultimi 7
   giorni), `f_JT=P` (part-time) configurabili da YAML.
3. **Date false:** `:386` scrive `publication_date = datetime.now()`. Va letta la data reale dalla
   pagina (`time` del top-card, già nel DOM) e salvata; se non disponibile → stringa vuota, non
   "oggi". Ora tutti i job LinkedIn sembrano pubblicati oggi.
4. **`save_to_db()` (`:378-390`):** valorizzare `is_remote` e `is_part_time` (oggi sempre 0/NULL).

### 6.6 `execution/ingestors` con Firecrawl (wellfound / randstad / manpower)

- **Nuovo `execution/firecrawl_client.py`**: `_load_key()` + `_scrape(url, wait_ms)` centralizzati.
  Oggi la stessa logica è copiata in 3 file (`ingest_wellfound.py:23-50`,
  `ingest_randstad.py:20-46`, `ingest_manpower.py:19-43`).
- La chiave non va mai stampata: se `urlopen` solleva, filtrare l'eccezione prima del log.

### 6.7 Regola comune a tutti gli ingestor

Se `len(description) < search.min_description_chars` (default **200**) → non salvare l'annuncio,
log del motivo. Misurato: **189 annunci hanno descrizione vuota**, 270 sotto i 200 caratteri: sono
scarti silenziosi garantiti (score 0, mai valutabili dall'AI).

**Accettazione Fase 3:** `tests/test_gates.py` verde · ogni ingestor stampa il riepilogo degli
scarti · un run su `himalayas` non inserisce più job US-only.

---

## 7. Fase 4 — LLM: prompt v2 e gestione Groq (P1)

### 7.1 Cambi tecnici (`execution/llm_evaluator.py`)

1. **Più testo analizzato:** `job['description'][:1200]` (`:145`) → `[:3800]`. I vincoli di fuso,
   residenza e lingua stanno quasi sempre nella seconda metà dell'annuncio.
   Costo: ~1.650 token per chiamata. **Vincolante con il punto 3.**
2. **Soglia dal config:** `60` hardcoded (`:437`, `:482`) → `scoring.llm_pass_threshold` (65).
3. **Concorrenza Groq:** se `provider == "groq"` → `max_workers = 1` (oggi `ThreadPoolExecutor`
   a **4 worker** su un tier da 6.000 TPM: con 1.650 token per chiamata sono 429 a cascata,
   gestiti con backoff fino a 5 minuti per job). `gemini`/`deepseek` possono restare a 4.
   Nota: il pacing calcolato a `:294-298` non viene mai applicato — o lo si usa, o si elimina la
   variabile `min_pause` (non lasciare codice che finge di fare rate limiting).

### 7.2 Prompt v2 — `build_evaluation_prompt()`

Il JSON di output resta **identico** (`score`, `pros`, `cons`, `summary`, `fit_reason`): la Web UI
e `generate_report.py` lo parsano.

Riscrivere la sezione regole così:

- **Rimuovere** le vecchie `Rule A` / `Rule B` e la tabella "REALISTIC MAXIMUMS" basata sul
  part-time.
- **Fascia oraria (Schedule Ceiling), resta all'LLM perché richiede lettura del testo:**
  - part-time 15–30h o 100% async → fino a 90-100
  - full-time con orario compatibile con **05:00–14:00 CET** (turni mattutini EU, fusi ME/APAC,
    full-async, "flexible hours", "async-first") → fino a 80-90
  - full-time standard 09:00–18:00 CET o sovrapposizione pomeridiana/serale USA → **max 45**
  - crowdsourcing / gig a task / commission-only → **max 30**
- **Fallback leggero (nota operativa 1)** — da includere **testualmente**, in coda alle regole:

  > *Se l'annuncio, nel testo libero, impone un vincolo non deducibile dai campi strutturati
  > (residenza o autorizzazione al lavoro fuori UE, oppure orari che cadono interamente fuori
  > dalla fascia 05:00–14:00 CET), allora `score = 0` e spiega il vincolo in `fit_reason`.
  > Non inventare vincoli che l'annuncio non dichiara.*

- **Non duplicare nel prompt** ciò che i gate Python già scartano (residenza US, scadenze,
  descrizioni corte): il modello non li vedrà mai. Il prompt resta corto e la latenza bassa.

**Accettazione Fase 4:** `tests/test_llm_evaluator.py` verde · con `provider: groq` il log mostra
1 worker · nessuna chiamata reale nei test.

---

## 8. Fase 5 — Notifica affidabile, stato `notified`, Web UI (P1)

### 8.1 `execution/email_notifier.py` + assorbimento di `notify_new_jobs.py`

Oggi: `LOOKBACK_HOURS = 8` su `ingested_at` (`notify_new_jobs.py:20`) → un job valutato in ritardo
non viene **mai** emailato. Il file si dichiara "Telegram notification" (`:2`) ma fa solo `print`.

1. Spostare `get_new_passed_jobs()` dentro `email_notifier.py` (o `db_client.py`); eliminare
   `notify_new_jobs.py`.
2. Nuova query: tutti i job `status = 'ai_pass'` con `notified_at IS NULL`, senza finestra
   temporale. `ORDER BY llm_score DESC`.
3. Nuova colonna `notified_at TEXT` (migrazione come §5.2). Dopo l'invio riuscito: `notified_at =
   now()` e `status = 'notified'`.
4. **`EMAIL_PASSWORD` assente** → `logger.error` e `return` pulito. Oggi `smtplib.login(None)`
   solleva e, per `set -e` in `run_full_pipeline.sh:3`, uccide lo script prima delle statistiche.
5. `EMAIL_FROM`, `EMAIL_TO`, `DASHBOARD_URL` fuori dal codice: `DASHBOARD_URL` è duplicata in
   `email_notifier.py:26` e `notify_new_jobs.py:81`. Vanno in `job_search_config.yaml`
   (`notifications.email_from/email_to/dashboard_url`); la password resta in `.env`.
6. Invio SMTP dentro `try/except` con log esplicito: un errore di rete non deve mai interrompere
   la pipeline.

### 8.2 Stato `notified` nella Web UI — `webui.py`

Lo stato nuovo rompe tre punti se non aggiornati:

| Punto | Cosa aggiungere |
|---|---|
| `:461` `STATUS_LABELS` | `"notified": "📨 Notified"` |
| `:473` `BADGE_CLASSES` | `"notified": "reported"` (riusa lo stile blu) |
| `:487-494` `get_stats()` | card "Notified" **oppure** includere `notified` in `Passed` — decidere una sola semantica e non contarlo due volte nel `Total` |
| `:498-511` `get_filter_links()` | filtro `Notified` |
| `:242-246` bulk actions | opzione "Hide all Notified" |

Nota: la Web UI filtra `status != 'hidden'` (`:483`, `:529`); `notified` deve restare visibile.

### 8.3 `generate_report.py` fuori dalla pipeline

`get_google_sheets_service()` (`:49-50`) usa `InstalledAppFlow.run_local_server(port=0)`: su
server headless **va in hang** se `token.json` manca. Rimuovere la chiamata da `run_pipeline.py`
(oggi `:99`, Step 4). Lo script resta disponibile a mano.

**Accettazione Fase 5:** `tests/test_email_notifier.py` verde · un job `ai_pass` con
`notified_at IS NULL` compare nella dashboard come `Notified` dopo l'invio · `grep -r notify_new_jobs` → vuoto.

---

## 9. Fase 6 — Orchestratore unico (P0)

### 9.1 `run_pipeline.py` = unica fonte di verità

Oggi ci sono **tre orchestratori divergenti**:

| Orchestratore | Fonti | Note |
|---|---|---|
| `scripts/run_full_pipeline.sh` (cron) | remotive, remoteok, arbeitnow, linkedin | mancano 5 fonti |
| `run_pipeline.py` (pulsante Web UI, `webui.py:673`) | remotive, arbeitnow, custom, linkedin | **più vecchio e più corto**: il pulsante lancia la pipeline sbagliata |
| README | 2 fonti | disallineato |

1. `run_pipeline.py` legge `sources` dal YAML, e per ogni fonte con `enabled: true` esegue
   `ingestors → heuristic_filter → llm_evaluator → email_notifier`.
2. **Dispatch a tabella**, non `if`-ladder: `{"remotive": ingest_remotive.run, ...}` — aggiungere
   una fonte deve essere una riga di YAML + una voce di tabella.
3. Fail-soft per fonte: eccezione in un ingestor → log e si continua (gli ingestor sono già
   isolati, l'orchestratore non deve annullare tutto).
4. **Rimuovere** la fase Google Sheets (§8.3).
5. **`scripts/run_full_pipeline.sh`** diventa un wrapper: attiva `venv`, carica `.env`
   (`set -a; source .env; set +a`), `exec python run_pipeline.py`. Niente più `python -c
   "sys.path.insert(0,'execution')..."` inline (5 occorrenze, `:17-83`).
6. `webui.py:690` (`run-ai`): sostituire la stringa `sys.path.insert(0,'execution')` con una
   chiamata al modulo.

**Accettazione:** `python run_pipeline.py` esegue tutte le fonti abilitate · il pulsante della
dashboard e il cron lanciano lo stesso codice.

---

## 10. Fase 7 — Fonti: configurazione e attivazioni (P1)

In `job_search_config.yaml`:

- **`arbeitnow: enabled: false`** — 6.920 righe = **84,8% del DB**, di cui 6.081 on-site (87,9%),
  quasi tutte in Germania.
  ⚠️ **Correzione dopo la misura** (la versione precedente di questo piano diceva "0,7% degli
  `ai_pass` utili": era **falso**). Sull'archivio, arbeitnow ha prodotto il **70,7% degli
  `ai_pass` storici** (58 su 82). Il punto è che quegli `ai_pass` **non sono più raggiungibili**:
  col filtro di oggi dei 58 sopravvivono in 17, e quei 17 sono **tutti full-time, nessuno
  part-time, tutti tedeschi**. Con il tetto orario della Fase 4 (classe C ⇒ max 45, soglia 65)
  nessuno può tornare `ai_pass`: restano 17 chiamate Groq per zero risultati su 6.920 righe di
  rumore. La fonte si spegne per **costo/resa**, non perché fosse sterile.
- **`scraper_custom: enabled: false`** (già off, rate-limited).
- **Attive:** `himalayas`, `wwr`, `remoteok`, `remotive`, `linkedin`, più `manpower`/`randstad`
  (Brescia) se interessano ancora ruoli locali.
- Aggiungere le chiavi nuove: `search.min_description_chars`, `search.residency_blocklist`,
  `scoring.heuristic_pass_threshold`, `scoring.llm_pass_threshold`, `notifications.*`,
  `linkedin.filters` (`f_WT`, `f_TPR`, `f_JT`).

**Accettazione Fase 7:** una run senza `arbeitnow` non inserisce job tedeschi on-site, e
l'orchestratore non la esegue (verificabile dai log: la fonte non compare tra le "Fonti attive").

---

## 11. Fase 8 — Nuove fonti (P2)

Tutte in `execution/` (→ `execution/ingestors/` se si fa la Fase 8), stesso contratto degli altri:
`run()` + riepilogo scarti.

1. **`ingest_jobicy.py`** — API pubblica con filtri nativi `geo=europe` e `geo=anywhere`.
   Campi verificati live: `jobGeo`, `jobType`, `jobLevel`, `pubDate`, `expiryDate`, `jobDescription`.
   Il filtro geo nativo taglia il rumore alla fonte.
2. **`ingest_euremotejobs.py`** — solo aziende che assumono residenti UE, prevalentemente in inglese.
3. **`ingest_workingnomads.py`** — API JSON pubblica, buona per tech/support/operations.

Ogni fonte nuova: una voce nel tabella di dispatch di §9.1 (Fase 6), una in `job_search_config.yaml`, un
test di parsing in `tests/`.

**Accettazione Fase 8:** le tre fonti girano in una run completa e producono righe con
`dedup_key` valorizzata.

---

## 12. Fase 9 — Riorganizzazione cartelle (P2, ULTIMA e opzionale)

Solo dopo che tutte le fasi precedenti sono verdi. Se il tempo è poco, **questa fase si salta**:
non cambia l'output.

```
execution/
├── core/        config_loader.py, db_client.py, heuristic_filter.py, llm_evaluator.py
├── ingestors/   firecrawl_client.py + tutti gli ingest_*.py
└── notifiers/   email_notifier.py
```

Rotture da correggere tutte insieme (verificate):

- `execution/ingest_linkedin.py:19-20` — doppio `sys.path.insert`
- `execution/ingest_manpower.py:9`, `ingest_randstad.py:9`, `ingest_himalayas.py:21`,
  `ingest_wwr.py:24`, `ingest_wellfound.py:9`, `ingest_remoteok.py:28` — `sys.path.insert` + flat import
- `execution/heuristic_filter.py:4-5`, `llm_evaluator.py:9-10`, `generate_report.py:6`,
  `ingest_remotive.py:7`, `ingest_arbeitnow.py:7-8`, `scraper_custom.py:15-16` — import flat
- `execution/email_notifier.py:14-16`
- `tests/test_heuristic_filter.py:8`, `tests/test_ingest_remoteok.py:4` — `sys.path` + import
- `check_jobs.py:1` — `from execution.db_client import`
- `webui.py:14`, `webui.py:690`
- `run_pipeline.py:11-18`
- `README.md` — struttura cartelle
- `execution/__init__.py`, `execution/core/__init__.py`, ecc. — **nuovi**

**Accettazione Fase 9:** `pytest` verde dopo la reorg, nessun `sys.path.insert` residuo,
`grep -rn "sys.path.insert" execution/ tests/ *.py` → vuoto.

---

## 13. Fase 10 — Verifica e riattivazione

### 13.1 Dry-run di calibrazione (obbligatorio, prima della Fase 2.1)

Sul DB archiviato, senza toccare quello nuovo:

1. Applicare le nuove regole ai **4.344 `filtered_reject`**: quanti recuperano (atteso ~722)?
2. Applicare la soglia 25: quanti degli attuali `filtered_pass`/`ai_pass` con score 1–24
   (**1.673**, di cui **20 `ai_pass`**) vengono scartati?
3. Riproiettare i **82 `ai_pass`** archiviati attraverso i gate della Fase 3: **criterio di
   accettazione: ≤ 2 devono passare**. Oggi 41 sono on-site all'estero e 32 sono stage/Werkstudent:
   se ne restano più di 2, un gate è scritto male.
4. Il numero che conta: quanti job **al giorno** arriverebbero all'AI. Deve stare in 5–15 a
   settimana (nota operativa 2). Se è 0 per tutte le fonti, la finestra 05:00–14:00 CET o la
   blacklist sono troppo aggressive: si allentano, non si abbassano le soglie.

Il risultato del dry-run va scritto nel messaggio di commit della Fase 2.1.

#### Risultato misurato (2026-12-10, fine Fase 2)

Script: `scripts/dry_run_calibration.py` (read-only sull'archivio).

| Misura | Valore |
|---|---|
| `filtered_reject` storici recuperati | **573 / 4.344 (13,2%)** — non 722: la soglia 25 si mangia la differenza, i due fix interagiscono e vanno letti insieme |
| Job verso l'AI | 1.158 (storico: 107) → **63,8/settimana** |
| Senza `arbeitnow`/`scraper_custom` | 497 → **27,4/settimana**, prima dei gate di Fase 3 |
| Per fonte (senza arbeitnow) | linkedin 11,0 · remoteok 7,6 · himalayas 4,2 · wwr 3,1 · remotive 1,2 · randstad/manpower 0,2 |
| `ai_pass` storici che il nuovo filtro scarta | **47 / 82** (35 restano): la maggioranza sono stage/Werkstudent tedeschi, cioè esattamente il rumore da togliere |

**Decisione:** `heuristic_pass_threshold: 25` **confermata**. Il volume residuo (27,4/sett) è sopra i 5-15 attesi, ma la riduzione deve venire dai **gate deterministici della Fase 3** (residenza, fusi, scadenze, descrizioni vuote) e dalla disattivazione di `arbeitnow` — non da una soglia alzata a naso. Da rivalutare dopo la Fase 3 con lo stesso script, esteso ai gate.

Nota di merito: 2 dei 47 scartati sono job remoti potenzialmente validi (`Data Engineer`, `Forward Deployed Engineer`) caduti per punteggio sotto soglia, non per una regola esplicita. Accettato: sono 2 su 82, e l'obiettivo è 5-15 job/settimana puliti.

#### Risultato misurato dopo la Fase 4 (LLM, 2026-12-10)

Campione reale su Groq, 20 job su 81 in `filtered_pass`:

| Già valutati | Esito |
|---|---|
| Primo giro, prompt v1 (tetto orario come linea guida) | 1 job su 2 con 80 punti, pur dichiarando *"likely full-time standard hours"* → tetto non applicato |
| Dopo il tetto meccanico (Step 1: classificare l'orario prima di valutare) | quello stesso job **80 → 40**; tetto C rispettato su tutti |
| Campione di 15 job con il prompt v2 | **0 PASS**, media 25, massimo 45 · 9 classe C, 1 classe A, 5 senza classe dichiarata |

**Lettura:** con la soglia 65 e il tetto C a 45, un full-time standard non può passare per definizione. Il campione però è dominato da full-time: il tasso reale su questi board è ~0-2/settimana, **sotto** il target 5-15. Non è un bug del filtro ma una conseguenza dei requisiti: i board usati sono pieni di full-time e le offerte part-time/async europee stanno altrove. La leva per alzare il rendimento è la **Fase 8 (nuove fonti: Jobicy con filtro `geo=europe`, EU Remote Jobs, Working Nomads)**, non abbassare il tetto.

**Buco trovato misurando** (corretto): le fonti senza `locationRestrictions` (RemoteOK) mettono il vincolo nella `location` — "US Only", "UK Only", "Canada Only". Passavano i gate e li fermava solo l'LLM. Ora `_location_excluded()` tratta anche la `location` come restrizione: **29 righe** del DB attuale ricadono nella regola.

### 13.2 Run manuale

- `python run_pipeline.py` a DB vuoto: tutte le fonti abilitate girano, il riepilogo per fonte
  mostra inseriti/scartati per motivo.
- Controllo in dashboard: i job nuovi compaiono, `notified` si popola dopo l'email, i contatori
  tornano.

### 13.3 Riattivazione

- Riattivare il cron `linkedin-jobs-daily` (id `16f5abd7e94e`, oggi `state: paused` dal 23/08)
  puntandolo a `scripts/run_full_pipeline.sh`, schedule `0 8,14 * * *`.
- Primo ciclo monitorato: verificare che l'email arrivi e che il DB non cresca di più di qualche
  centinaio di righe per run.

---

## Appendice A — Baseline misurata (per verificare i fix)

| Metrica | Valore al 2026-07-10 |
|---|---|
| Job totali in DB | 8.163 |
| `filtered_reject` | 4.344 (53%) |
| `ai_pass` | 82 |
| `ai_pass` on-site all'estero | **41 / 82 (50%)** |
| `ai_pass` stage / Werkstudent / Minijob | **32 / 82 (39%)** |
| `ai_pass` a Brescia | **0** |
| `ai_pass` in Italia | 2 |
| `filtered_reject` recuperabili (negative sul titolo) | 722 / 4.344 (17%) |
| Job oltre il filtro con score 1–24 | 1.673 (di cui 20 `ai_pass`) |
| Righe duplicate intra-fonte | 1.536 (642 gruppi, max 44 copie) |
| Annunci con descrizione vuota / < 200 char | 189 / 270 |
| `filtered_pass` in attesa di AI | 25 |
| `applied` | 1 |
| Dimensione DB | 72 MB · ultimo ingest 2026-07-10 |

## Appendice B — Cosa NON toccare

- L'architettura a 3 layer: `directives/` → orchestratore → `execution/`. Ogni ingestor resta
  isolato e fail-soft.
- Lo schema a stati `new → filtered_pass → ai_pass → applied/dismissed/hidden` (+ `notified` in
  Fase 5): è la spina dorsale della Web UI.
- La Web UI stessa: mobile-first, filtri, score bar, azioni bulk. Il problema non è la UI, è cosa
  ci finisce dentro. Niente restyling in questo refactor.
- Il formato JSON della valutazione LLM (`score`/`pros`/`cons`/`summary`/`fit_reason`): lo parsano
  `webui.py` e `generate_report.py`.
- `directives/job_hunt_remotive.md` va **aggiornato** alla fine (descrive 2 fonti e Google Sheets),
  ma è l'ultima cosa: un SOP che descrive un sistema in movimento è peggio di uno vecchio.
