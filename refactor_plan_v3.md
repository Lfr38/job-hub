# Piano di Upgrade & Accensione (v3) — `WorkResearch / Job Hub`

> **Stato attuale:** Fasi 0→8 completate (`89 passed`, branch `refactor/v2`, PR #5 aperta).
> **Obiettivo di questa v3:** Semplificare il progetto in modalità **Solo Estero (Remoto)**, sostituire Playwright/cookie su LinkedIn con **Apify + Guest Fallback**, e completare la **Fase 10 (Accensione)**.
> **Nota:** La Fase 9 (riorganizzazione cartelle `execution/`) viene **saltata** per ora.

---

## 1. Decisione Strategica: Solo Estero (Via Italia & Brescia)

Il mercato locale/italiano non offre i ruoli richiesti. Si semplifica l'intera pipeline rimuovendo tutte le eccezioni locali:

1. **Fonti da disabilitare in `job_search_config.yaml`:**
   * Impostare `enabled: false` per `randstad` e `manpower` (risparmio crediti Firecrawl, zero rumore locale).
   * Mantenere `enabled: false` per `arbeitnow` e `scraper_custom`.
2. **Pulizia logica locale:**
   * In `heuristic_filter.py` (e relativi test): rimuovere il blocco `local` / `local_override` per Brescia.
   * In `llm_evaluator.py`: rimuovere la *Rule A* (Portierato/Vigilanza Brescia) dal prompt v2.
3. **Rimozione cookie e Playwright:**
   * Eliminare `secrets/linkedin_cookies.json` (e rimuovere Playwright dalle dipendenze se non usato altrove).

---

## 2. Fase 8b — Nuovo `ingest_linkedin.py` (Apify + Guest Fallback)

Sostituire lo scraper Playwright con un modulo a due livelli configurabile da `job_search_config.yaml`.

### 2.1 Livello 1 (Primario): Apify `bebity/linkedin-jobs-scraper`
* **Autenticazione:** leggere `APIFY_TOKEN` da `.env`. Nessun cookie LinkedIn richiesto.
* **Configurazione input Actor:**
  * `startUrls`: lista di URL di ricerca LinkedIn configurati in `job_search_config.yaml`, tutti con `f_TPR=r86400` (ultime 24h) e `f_WT=2` (Solo Remoto):
    * **EU / EMEA (remoto):** 2–3 URL su `European Union` / `EMEA` per keyword *cybersecurity*, *python*, *IT support / help desk*, *AI*.
    * **USA / Worldwide (solo part-time):** 1–2 URL su `United States` / `Worldwide` **con `f_JT=P` obbligatorio** (evita di sprecare crediti su full-time US-only che `gates.py` scarterebbe).
  * `enrichCompany: false` (evita costi extra).
  * `maxRowsPerUrl: 25` (o configurabile da YAML).
  * Tetto di spesa di sicurezza per singola run (es. `maxTotalChargeUsd: 0.15`).
* **Campi estratti:** salvare `publication_date` reale (basta `now()`), `salary_min`, `salary_max`, `currency`, `is_remote=True`, `is_part_time` (da campo strutturato + testo).

### 2.2 Livello 2 (Fallback automatico): LinkedIn Guest Endpoints
* **Trigger:** si attiva automaticamente se `APIFY_TOKEN` manca o se la chiamata Apify fallisce per credito/quota esaurita (`HTTP 402`, `403`, `limit exceeded`).
* **Funzionamento:**
  * Interroga gli endpoint pubblici guest:
    * `https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search`
    * `https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{job_id}`
  * Applica gli stessi filtri (`f_WT=2`, `f_TPR=r86400`, e `f_JT=P` per ricerche USA/Worldwide).
  * **Protezione anti-blocco:** `time.sleep(random.uniform(2.5, 5.0))` tra le richieste, stop immediato al primo `429 Too Many Requests`, cap massimo di **20 annunci** per run.
* **Test (TDD):** aggiungere test unitari con mock HTTP che verifichino:
  1. Parsing corretto della risposta Apify (date reali + stipendi).
  2. Switch automatico al fallback guest su errore `402`/`403` di Apify.
  3. Stop pulito del fallback guest su `429`.

---

## 3. Fase 10 — Accensione e Verifica Reale

1. **Merge PR #5** su `main` (o inclusione della Fase 8b prima del merge).
2. **Switch Provider AI (per smaltire la coda):**
   * Cambiare il provider nel YAML da `groq` (6.000 TPM → ~60 min per 205 job) a `gemini` o `deepseek` per valutare la coda attuale in pochi minuti.
3. **Prima run AI completa + Email reale:**
   * Lanciare la pipeline completa (`./scripts/run_full_pipeline.sh`).
   * Verificare che `email_notifier.py` invii correttamente la mail reale e marchi i job come `notified` in DB e Web UI.
4. **Sostituzione Cron Hermes:**
   * Dismettere il vecchio job `linkedin-jobs-daily` (che era un prompt in linguaggio naturale).
   * Configurare un cron pulito che esegua `./scripts/run_full_pipeline.sh` **1 volta al giorno** (es. `30 7 * * *`, alle 07:30 CET) per ottimizzare i crediti gratuiti di Apify (5 $/mese) e avere il report pronto la mattina.
5. **Allineamento documentazione minima:**
   * Aggiornare `directives/job_hunt_remotive.md` (o rinominarla in `directives/job_hunt.md`) per riflettere le fonti attive attuali e l'orchestratore unico.