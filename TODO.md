# TODO — Job Hub (WorkResearch)

> Aggiornato: 25/06/2026 — Aggiunte 5 nuove fonti, totale 402 job

## ✅ Completato

### 1. Ricalibrare il prompt LLM per non penalizzare i full-time
→ Rimandato, non prioritario rispetto all'aggiunta fonti.

### 2. Aggiungere fonti italiane e remote ✅
| Fonte | Script | Job | Metodo |
|---|---|---|---|
| We Work Remotely | `ingest_wwr.py` | 108 | RSS |
| Himalayas | `ingest_himalayas.py` | 200 | API JSON |
| Wellfound | `ingest_wellfound.py` | 48 | Firecrawl |
| Randstad Brescia | `ingest_randstad.py` | 29 | Firecrawl |
| Manpower Brescia | `ingest_manpower.py` | 17 | Firecrawl |

**Totale nuovi job: 402**

### 3. Aggiunte agenzie interinali ✅
- Randstad: 540 offerte a Brescia, estratte 30 per run
- Manpower: 701 offerte a Brescia, estratte 18 per run
- Adecco: ❌ Bloccato — SPA che non carica risultati nemmeno con Firecrawl. Da rivalutare.

## Da fare

### 4. Esplorare piattaforme freelance (Partita IVA)
Piattaforme: Upwork, Toptal, Fiverr
Priorità: Media

### 5. Allentare il concetto di "part-time" nella ricerca
File: `job_search_config.yaml`
Aggiungere keyword come "orario flessibile", "smart working", "work-life balance"
Priorità: Media

### 6. Otta / Welcome to the Jungle
Blindata, richiede app o auth. Priorità: Bassa

### 7. Adecco
La pagina di ricerca carica i risultati solo dopo interazione JS complessa. Firecrawl con waitFor=12s non basta. Forse serve l'API interna.
