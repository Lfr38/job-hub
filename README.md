# 🤖 Job Hub — Pipeline di ricerca lavoro automatizzata

> Cerca, filtra e valuta offerte di lavoro su 9 fonti (LinkedIn, Remotive, RemoteOK,
> We Work Remotely, Himalayas, Arbeitnow, Wellfound, Randstad, Manpower)
> con AI, e ricevi via email solo quelle che fanno per te.

---

## Come funziona

Quattro fasi, un solo orchestratore (`run_pipeline.py`):

```
INGESTION (9 fonti)  ──>  FILTRO EURISTICO  ──>  AI EVALUATION  ──>  EMAIL
+ gate deterministici      soglia dal config      Groq, 1 worker      solo ai_pass
(geo, fuso, scadenza)     keyword/remote/PT                            mai notificati
```

1. **Ingestion** — ogni fonte ha il suo script in `execution/` e resta isolata: se una
   fallisce, le altre girano. Prima di salvare, i **gate deterministici** (`execution/gates.py`)
   scartano gli annunci non valutabili: descrizione vuota, annuncio scaduto, residenza
   obbligatoria fuori UE, fusi orari incompatibili, vincoli di lingua nel testo.
2. **Filtro euristico** — punteggio su titolo, keyword, remote, part-time, zona Brescia.
   Sotto `scoring.heuristic_pass_threshold` l'annuncio non arriva all'AI.
3. **AI evaluation** — Groq classifica prima l'orario di lavoro (part-time/async,
   compatibile con 05:00-14:00 CET, standard, gig) e poi dà un punteggio 0-100 con tetto.
   Sopra `scoring.llm_pass_threshold` diventa `ai_pass`.
4. **Notifica email** — manda gli `ai_pass` mai notificati (`notified_at IS NULL`) e li
   marca `notified`: nessun annuncio valutato in ritardo va perso.

---

## Prerequisiti

- Python 3.10+
- Un account [Groq](https://console.groq.com) (gratuito, 6000 TPM)
- Un account Gmail per l'invio email

---

## ⚡ Guida rapida

```bash
# 1. Clona
git clone https://github.com/Lfr38/job-hub.git
cd job-hub

# 2. Crea ambiente virtuale
python3 -m venv venv
source venv/bin/activate  # Windows: venv\Scripts\activate

# 3. Installa dipendenze
pip install -r requirements.txt

# 4. Configura (vedi sotto)
cp .env.example .env   # non esiste? crealo da zero
```

---

## 🔧 Configurazione

### 1. Segreti — due file, in ordine di precedenza

**Nessuno dei due va in git.**

1. **Ambiente condiviso (`~/.hermes/.env`)** — le credenziali che servono a più progetti.
   Oggi ci stanno Gmail/SMTP e il token Apify.
2. **`.env` del progetto** — solo ciò che è specifico di Job Hub (provider AI, Google).

L'ordine è: variabili già esportate nell'ambiente → `.env` del progetto → `~/.hermes/.env`.
Il segreto specifico batte quello generico, e l'export a mano batte entrambi.
Il caricamento lo fa `config_loader.load_shared_env()`: **`load_dotenv()` da solo non basta**,
vede un file solo e la pipeline perderebbe le credenziali SMTP senza dire niente.

```bash
# ~/.hermes/.env — comune a tutti i progetti
EMAIL_ADDRESS=hermnexus@gmail.com
EMAIL_PASSWORD=app_password_gmail_16_caratteri

# .env del progetto — specifico di Job Hub
GROQ_API_KEY=gsk_tua_chiave_qui
# DEEPSEEK_API_KEY=sk-...
# GOOGLE_API_KEY=AIza...
```

> **💡 Per Groq**: registrati su https://console.groq.com, API gratuita con 6000 token/minuto (abbastanza per ~6-7 valutazioni/minuto). Consigliato come provider predefinito perché veloce, stabile e con tier gratuito generoso.

> **💡 Password Gmail**: usa una [password per app](https://support.google.com/accounts/answer/185833) — non la password del tuo account.

### 2. `job_search_config.yaml` — Ricerca e filtri

Tutta la configurazione della ricerca qui:

```yaml
search:
  target_roles:        # Ruoli da cercare (match sul titolo)
    - cybersecurity
    - security analyst
    - python developer
    - ...

  required_keywords:   # Parole chiave che devono apparire
    - python
    - security
    - ai

  negative_keywords:   # Parole da escludere
    - senior
    - lead
    - 5+ years

scoring:
  title_match: 30       # Punteggio per match nel titolo
  keyword_match: 10     # Punteggio per ogni keyword trovata
  ai_pass_threshold: 25 # Soglia per passare all'AI

sources:
  linkedin:
    keywords:           # Parole cercate su LinkedIn
      - cybersecurity
      - sicurezza informatica
      - guardia giurata
      - ...
```

### 3. 🔐 LinkedIn (Apify oppure endpoint guest)

Non servono più né cookie né browser. Due livelli, in `sources.linkedin.mode`:

1. **Apify** (primario) — metti `APIFY_TOKEN` in `.env`, preso da
   [console.apify.com](https://console.apify.com). Usa l'actor
   `bebity/linkedin-jobs-scraper`, con un tetto di spesa per run
   (`maxTotalChargeUsd`, default 0.15 $).
2. **Endpoint guest** (fallback automatico) — si attiva da solo se `APIFY_TOKEN` manca o se
   Apify risponde 401/402/403. Usa gli endpoint pubblici che LinkedIn serve ai visitatori
   non autenticati: nessun account, nessun cookie. Si ferma al primo `429` e ha un tetto di
   `guest_max_jobs` annunci per run.

Le ricerche stanno in `sources.linkedin.search_urls`: URL come li vedi nel browser, con
`f_WT=2` (solo remoto) e `f_TPR=r86400` (ultime 24h). Per le ricerche USA/Worldwide va
aggiunto `f_JT=P` (solo part-time), altrimenti si consumano crediti su full-time che il
tetto orario scarterebbe comunque.

**Costo**: pay-per-event, $1,00 / 1.000 annunci. Con 8 URL × 25 = 200 annunci si spendono
~$0,20 per run; i $5 regalati ogni mese coprono ~25 run.

#### MCP server Apify (opzionale — per l'agente, non per la pipeline)

Espone l'actor come tool dell'agente (input schema auto-scoperto). Usa **lo stesso token**:

1. Crea un token su [console.apify.com/settings/integrations](https://console.apify.com/settings/integrations).
2. Salvalo in `~/.hermes/.env` come `MCP_APIFY_API_KEY=...` — la pipeline legge anche questa
   chiave, quindi un solo token basta per entrambi. (In alternativa `APIFY_TOKEN` in questo
   `.env`: ha la precedenza.)
3. `hermes mcp add apify --url "https://mcp.apify.com/?tools=actors%2Cdocs%2Cbebity%2Flinkedin-jobs-scraper" --auth header`
4. `hermes mcp test apify`

Senza token il server resta `disabled`: Apify risponde `401` e il device-OAuth
(`hermes mcp login apify --flow device`) autentica solo l'MCP, non le chiamate REST della
pipeline.

### 4. AI Provider

**Raccomandato: Groq** (tutto gratis):

| Fornitore | API key | Modello | Vantaggi |
|---|---|---|---|
| **Groq** | `GROQ_API_KEY` | openai/gpt-oss-20b | 🆓 Gratuito, velocissimo (fino a 6-7 job/minuto) |
| Google Gemini | `GOOGLE_API_KEY` | gemini-2.0-flash | 🆓 60 chiamate/minuto, ottimo per test |
| DeepSeek | `DEEPSEEK_API_KEY` | deepseek-chat | 💰 Economico, buona qualità |
| OpenAI | `OPENAI_API_KEY` | gpt-4o-mini | 💰 Più costoso, massima qualità |

Per cambiare provider modifica `job_search_config.yaml`:
```yaml
ai:
  provider: groq  # opzioni: gemini | deepseek | claude | openai | groq
```

---

## 🚀 Esecuzione

### Manuale
```bash
source venv/bin/activate
cd /mnt/code/WorkResearch
bash scripts/run_full_pipeline.sh
```

### Con cron (automatico — Hermes Agent)
```bash
hermes cronjob create \
  --name linkedin-jobs-daily \
  --schedule "0 8,14 * * *" \
  --script run_full_pipeline.sh \
  --no-agent \
  --workdir /path/to/job-hub
```

La pipeline esegue: Remotive → Arbeitnow → LinkedIn → filtro → AI → email.

> **⚠️ Nota**: lo script usa `timeout 300` su LinkedIn perché Playwright può impiegare anche 3-4 minuti con 8 keyword. Se il tuo server ha poca RAM (es. 2GB Pentium), il timeout è tuo amico.

---

## 📁 Struttura del progetto

```
job-hub/
├── .env                    # ❌ Segreti (NON in git)
├── .gitignore
├── job_search_config.yaml  # ✅ Config condivisa
├── requirements.txt
├── scripts/
│   └── run_full_pipeline.sh    # Pipeline orchestrata
├── execution/
│   ├── config_loader.py        # Carica il YAML
│   ├── db_client.py            # SQLite wrapper
│   ├── ingest_remotive.py      # Scraper Remotive
│   ├── ingest_arbeitnow.py     # Scraper Arbeitnow
│   ├── ingest_linkedin.py      # Scraper LinkedIn (cookie)
│   ├── heuristic_filter.py     # Filtro veloce
│   ├── llm_evaluator.py        # Valutazione AI (Groq)
│   ├── email_notifier.py       # Notifica email
│   └── config_loader.py        # Lettura config YAML
├── secrets/                    # ❌ NON in git
│   ├── linkedin_cookies.json   # Cookie LinkedIn
│   └── credentials.json        # OAuth Google (Sheets)
├── directives/
│   └── job_hunt_remotive.md
├── webui.py                # Web UI di consultazione
└── .tmp/
    └── jobs.db             # Database SQLite
```

---

## 📊 Database

I job vengono salvati in SQLite (`.tmp/jobs.db`). Stati possibili:

- `new` — appena inserito
- `filtered_pass` — ha superato il filtro euristico
- `filtered_reject` — scartato dal filtro
- `ai_pass` — valutato positivamente dall'AI (≥ `scoring.llm_pass_threshold`)
- `ai_reject` — scartato dall'AI
- `notified` — notificato via email (`notified_at` valorizzato, mai rinviato)
- `applied` / `dismissed` / `hidden` — azioni manuali dalla dashboard

La notifica non usa più una finestra temporale: manda tutti gli `ai_pass` con
`notified_at IS NULL`, così un annuncio valutato in ritardo non va perso.

Per statistiche rapide:
```bash
python -c "
import sqlite3
conn = sqlite3.connect('.tmp/jobs.db')
for row in conn.execute('SELECT status, COUNT(*) FROM jobs GROUP BY status'):
    print(f'{row[0]:20s} {row[1]}')
conn.close()
"
```

---

## ▶️ Come si esegue

Un solo orchestratore, che legge `sources.*.enabled` dal YAML:

```bash
python run_pipeline.py                  # pipeline completa
python run_pipeline.py --only ingest    # solo ingestion
python run_pipeline.py --only filter    # solo filtro euristico
python run_pipeline.py --only ai        # solo valutazione AI (backlog)
./scripts/run_full_pipeline.sh          # wrapper del cron: venv + .env + run_pipeline.py

# Calibrazione del filtro sul DB archivio (read-only)
python scripts/dry_run_calibration.py
```

L'exit code è `1` se una fase è fallita, così il cron non resta silenzioso.
I pulsanti della dashboard lanciano lo stesso script: non esistono più versioni
parallele della pipeline.

---

## 🤝 Fork personale o clone

Se qualcuno fork/clona questo repo:

1. Seguire la guida rapida sopra
2. Creare un **proprio** `.env` con le **proprie** API key
3. Eventualmente modificare `job_search_config.yaml` per filtri personalizzati
4. Per LinkedIn, esportare i **propri** cookie

**Niente credenziali del proprietario originale** finiscono nel repo, né nella storia git.

---

## 🧠 Note tecniche

- **Timeout LinkedIn**: Playwright con 14 keyword × 2 location può richiedere minuti. L'orchestratore lo lancia come sottoprocesso con `sources.linkedin.timeout_seconds` (default 300) e, se scade, prosegue senza.
- **Rate limit Groq**: 6000 TPM. La concorrenza è 1 worker su Groq (`get_max_workers()`), 4 sugli altri provider: il vecchio "pacing" calcolava un'attesa e non la applicava mai, quindi è stato rimosso invece di essere finto.
- **Browser restart**: dopo 5 iterazioni keyword×location, il browser Playwright viene riavviato per evitare memory leak.
- **Anti signup**: se LinkedIn restituisce la pagina "Iscriviti a LinkedIn" invece dei risultati, lo scraper salta la keyword.
