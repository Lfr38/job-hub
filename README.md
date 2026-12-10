# 🤖 Job Hub — Pipeline di ricerca lavoro automatizzata

> Cerca, filtra e valuta offerte di lavoro da 8 fonti (LinkedIn, Remotive, RemoteOK,
> We Work Remotely, Himalayas, Jobicy, Working Nomads, Wellfound) con l'AI, e ricevi via
> email solo quelle che fanno per te. Ogni fonte si accende o si spegne dal YAML.

---

## Come funziona

Quattro fasi, un solo orchestratore (`run_pipeline.py`):

```
INGESTION (8 fonti)  ──>  FILTRO EURISTICO  ──>  AI EVALUATION  ──>  EMAIL
+ gate deterministici      soglia dal config      Groq, 1 worker      solo ai_pass
(geo, fuso, scadenza)     keyword/remote/PT                            mai notificati
```

1. **Ingestion** — ogni fonte ha il suo script in `execution/` e resta isolata: se una
   fallisce, le altre girano. Prima di salvare, i **gate deterministici** (`execution/gates.py`)
   scartano gli annunci non valutabili: descrizione vuota, annuncio scaduto, residenza
   obbligatoria fuori UE, fusi orari incompatibili, vincoli di lingua nel testo.
2. **Filtro euristico** — punteggio su titolo, keyword, remote e part-time.
   Sotto `scoring.heuristic_pass_threshold` l'annuncio non arriva all'AI.
3. **AI evaluation** — l'AI classifica prima l'orario di lavoro (part-time/async, full-time
   compatibile con la tua fascia oraria, full-time standard, gig) e solo dopo dà un punteggio
   0-100, con un tetto per classe: un full-time standard non può superare la soglia.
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

### 1. Segreti — `.env`, e un ambiente condiviso opzionale

**Nessuno di questi file va in git.**

1. **`.env` del progetto** — i segreti di Job Hub: provider AI, Gmail, Apify.
   Parti da `.env.example`: contiene solo segnaposto.
2. **Ambiente condiviso** (opzionale) — se hai già un `.env` unico per più progetti, Job Hub
   legge anche quello (`$HERMES_HOME/.env`, default `~/.hermes/.env`) e ci pesca le
   credenziali che gli servono, senza duplicarle.

Precedenza: variabili già esportate nell'ambiente → `.env` del progetto → ambiente condiviso.
Il segreto specifico batte quello generico, l'export a mano batte entrambi.
Il caricamento lo fa `config_loader.load_shared_env()`: **`load_dotenv()` da solo non basta**,
vede un file solo e la pipeline perderebbe le credenziali in silenzio.

```bash
# .env del progetto — copia .env.example e riempi
GROQ_API_KEY=gsk_tua_chiave_qui

# Gmail: mittente e password per app
EMAIL_ADDRESS=tua.email@gmail.com
EMAIL_PASSWORD=password_app_gmail_senza_spazi

# Dove arrivano i report
NOTIFY_EMAIL_TO=tuo.indirizzo@example.com

# Opzionali
# NOTIFY_DASHBOARD_URL=http://localhost:8080
# APIFY_TOKEN=apify_api_...
# DEEPSEEK_API_KEY=***
# GOOGLE_API_KEY=AIza...
```

> Mittente, destinatario e URL della dashboard **non** stanno nel YAML — quello è versionato.
> `notifications.*` in `job_search_config.yaml` resta vuoto e i valori arrivano dall'ambiente
> qui sopra; se preferisci scriverli nel YAML, il valore del YAML ha la precedenza
> (ma non committarlo).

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
  heuristic_pass_threshold: 25   # Soglia per passare all'AI
  llm_pass_threshold: 65         # Soglia per essere notificati

sources:
  linkedin:
    keywords:           # Parole cercate
      - cybersecurity
      - sicurezza informatica
      - python developer
      - ...
```

### 3. 🔐 LinkedIn (Apify oppure endpoint guest)

Non servono né cookie né browser. Due livelli, in `sources.linkedin.mode`
(`auto` | `apify` | `guest`; `auto` è il default e fa fallback da solo):

1. **Apify** (primario) — metti `APIFY_TOKEN` in `.env`, preso da
   [console.apify.com](https://console.apify.com). Usa l'actor `bebity/linkedin-jobs-scraper`,
   con un tetto di spesa **per run** in `sources.linkedin.apify.maxTotalChargeUsd`.
2. **Endpoint guest** (fallback automatico) — si attiva da solo se `APIFY_TOKEN` manca o se
   Apify risponde 401/402/403. Usa gli endpoint pubblici che LinkedIn serve ai visitatori
   non autenticati: nessun account, nessun cookie. Si ferma al primo `429` e ha un tetto di
   `guest_max_jobs` annunci per run. **In pratica regge 2-3 annunci per run**: serve solo a
   non restare a secco, non a fare volume.

**Come si configurano le ricerche.** Su Apify si usano i **filtri strutturati**
(`sources.linkedin.apify.searches`): ogni voce è una croce di `titles` × `locations`, con
`rows` per ricerca. I codici sono quelli dell'actor (letti dal suo schema):

| Campo | Valori |
|---|---|
| `workTypes` | `1` = on-site, `2` = remote, `3` = hybrid |
| `contractTypes` | `F` full-time, `P` part-time, `C` contract, `T` temp, `I` internship, `V` volunteer |
| `publishedAt` | `r86400` = 24h, `r604800` = settimana, `r2592000` = mese |

```yaml
apify:
  searches:
    - label: "remoto in UE"
      titles: [cybersecurity, python developer]
      locations: [European Union]
      rows: 12
      workTypes: ["2"]        # solo remote
      contractTypes: ["P"]    # solo part-time: non paghi full-time fuori target
      publishedAt: r86400
```

`startUrls` **non funziona** in questa build dell'actor (v2.1.3): è accettato dallo schema ma
la run finisce con il dataset vuoto. Se un giorno riprendesse a funzionare, resta più comodo
il filtro strutturato, che è anche leggibile.

**Costo**: pay-per-event, $1,00 / 1.000 annunci più un evento per ricerca. Misurato: una
run con 4 titoli × 2 sedi × 12 annunci + una con 2 × 2 × 10 costa **~$0,09** e restituisce
~60 annunci. I $5 regalati ogni mese coprono ~55 giri.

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
cd percorso/di/job-hub
./scripts/run_full_pipeline.sh
```

### Con cron

Lo scheduler lancia uno script che deve stare nella sua cartella (`$HERMES_HOME/scripts/` per
Hermes). **Fallo delegare al progetto invece di copiare i comandi**: due copie della pipeline
divergono in silenzio, e quella che gira davvero non è più quella che stai leggendo.

```bash
cat > "$HERMES_HOME/scripts/run_full_pipeline.sh" <<'EOF'
#!/bin/bash
exec /percorso/di/job-hub/scripts/run_full_pipeline.sh "$@"
EOF
chmod +x "$HERMES_HOME/scripts/run_full_pipeline.sh"

hermes cron create "30 7 * * *" \
  --name job-hub-pipeline \
  --script run_full_pipeline.sh \
  --no-agent \
  --workdir /percorso/di/job-hub \
  --timezone Europe/Rome
```

`--timezone` serve perché l'orario del cron è quello del fuso indicato: senza, un host in UTC
farebbe partire il giro un'ora o due fuori orario. Con un normale `crontab`:
`30 7 * * * /percorso/di/job-hub/scripts/run_full_pipeline.sh`.

La pipeline esegue le fasi nell'ordine di `run_pipeline.py`: ingestion di tutte le fonti
accese → filtri → AI → email. Quale fonte gira lo decide `sources.*.enabled` nel YAML.

---

## 📁 Struttura del progetto

```
job-hub/
├── .env.example            # ✅ solo segnaposto, va in git
├── .env                    # ❌ segreti (NON in git)
├── job_search_config.yaml  # ✅ config condivisa, senza dati personali
├── requirements.txt
├── run_pipeline.py             # orchestratore unico
├── scripts/
│   ├── run_full_pipeline.sh    # wrapper: venv + .env + run_pipeline.py
│   └── dry_run_calibration.py  # calibra i filtri sul DB archivio (read-only)
├── execution/
│   ├── config_loader.py        # YAML + segreti (progetto → ambiente condiviso)
│   ├── db_client.py            # wrapper SQLite
│   ├── gates.py                # gate deterministici (geo, fuso, scadenza, lingua)
│   ├── heuristic_filter.py     # filtro veloce
│   ├── llm_evaluator.py        # valutazione AI
│   ├── email_notifier.py       # notifica email
│   └── ingest_*.py             # un modulo per fonte (remotive, remoteok, jobicy, ...)
├── tests/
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

Se cloni questo repo per usarlo tu:

1. Segui la guida rapida e crea il **tuo** `.env` dalle chiavi elencate in `.env.example`.
2. Sostituisci il **tuo** profilo nel prompt di `execution/llm_evaluator.py`: ruoli cercati,
   livello di esperienza, fascia oraria, lingue. È l'unico punto che parla del candidato.
3. Adatta `job_search_config.yaml`: ruoli target, keyword, fonti accese, ricerche LinkedIn.
4. Se usi Apify, metti il **tuo** token; senza token la pipeline resta sul fallback guest.

**Nel repo non ci sono credenziali, recapiti né IP di nessuno**: segreti nell'ambiente,
config versionata con i campi sensibili vuoti. Se cambi questo file, controlla di non
avercene messi: `git grep -nE "@|192\\.168\\."` è un buon controllo prima di committare.

---

## 🧠 Note tecniche

- **LinkedIn senza browser**: due livelli in `sources.linkedin.mode`. Apify costa ~$0,09 per
  giro e regge il volume; l'endpoint guest è gratis ma si ferma a 2-3 annunci per run (429).
  Se una run Apify finisce `FAILED`, il fallback si attiva: un guasto non deve sembrare
  "zero annunci trovati".
- **Rate limit Groq**: 6000 TPM. La concorrenza è 1 worker su Groq (`get_max_workers()`),
  4 sugli altri provider: il vecchio "pacing" calcolava un'attesa e non la applicava mai,
  quindi è stato rimosso invece di essere finto.
- **Un solo orchestratore**: `run_pipeline.py`. Il wrapper, il cron e i pulsanti della
  dashboard chiamano lo stesso codice — versioni parallele della pipeline sono il modo più
  rapido per far divergere ciò che testi da ciò che gira.
- **Login wall**: se LinkedIn restituisce la pagina "Iscriviti a LinkedIn" invece dei
  risultati, il parsing non trova annunci (lista vuota) e lo scraper passa avanti: nessun
  crash, nessun annuncio inventato.
