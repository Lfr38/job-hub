#!/usr/bin/env python3
"""
LinkedIn Job Scraper — Authenticated mode (cookies from user's browser).
Extracts full job details including description.
Uses Playwright with saved cookies, navigates directly to each job page.
"""

import sys
import os
import json
import time
import re
import hashlib
import argparse
import logging
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from config_loader import load_config
from gates import evaluate_job_gates
import db_client

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    print("❌ playwright not installed.")
    sys.exit(1)

logger = logging.getLogger("LinkedInScraper")

COOKIES_FILE = str(Path(__file__).resolve().parent.parent / "secrets" / "linkedin_cookies.json")

_CONFIG = None  # lazy-loaded

def _keywords_from_config():
    """Read LinkedIn keywords from job_search_config.yaml."""
    global _CONFIG
    if _CONFIG is None:
        _CONFIG = load_config()
    kw = _CONFIG.get("sources", {}).get("linkedin", {}).get("keywords", [])
    return kw if kw else [
        "cybersecurity", "sicurezza informatica", "guardia giurata",
        "vigilanza", "soc analyst", "junior security", "portierato",
        "penetration testing",
    ]


def _locations_from_config():
    """Read locations from config: local zone + 'Italy' fallback."""
    global _CONFIG
    if _CONFIG is None:
        _CONFIG = load_config()
    local = _CONFIG.get("search", {}).get("local", {})
    roles = local.get("roles", [])
    location = local.get("location", "Brescia")
    # Return location + Italy, with local role keywords for deeper scraping
    return [location, "Italy"]


def _get_max_pages():
    """Read max_pages from config (default 2)."""
    global _CONFIG
    if _CONFIG is None:
        _CONFIG = load_config()
    return _CONFIG.get("sources", {}).get("linkedin", {}).get("max_pages", 2)


def _get_max_total():
    """Read max_total from config (default 60)."""
    global _CONFIG
    if _CONFIG is None:
        _CONFIG = load_config()
    return _CONFIG.get("sources", {}).get("linkedin", {}).get("max_total", 60)


def _url_filters():
    """
    Filtri nativi di LinkedIn, presi dal config:
      f_WT=2      solo remoto
      f_TPR=...   pubblicati entro N (r604800 = ultima settimana, r86400 = 24h)
      f_JT=P      part-time
    Filtrare alla fonte è più economico che scartare a valle.
    """
    global _CONFIG
    if _CONFIG is None:
        _CONFIG = load_config()
    filters = _CONFIG.get("sources", {}).get("linkedin", {}).get("filters", {})

    parts = []
    if filters.get("remote_only"):
        parts.append("f_WT=2")
    published = filters.get("published_within")
    if published:
        parts.append(f"f_TPR={published}")
    if filters.get("part_time"):
        parts.append("f_JT=P")
    return ("&" + "&".join(parts)) if parts else ""


def load_cookies(path=COOKIES_FILE):
    if not os.path.exists(path):
        logger.error(f"Cookie file not found: {path}")
        return None
    with open(path) as f:
        raw = json.load(f)
    cookies = []
    for c in raw:
        c2 = {k: v for k, v in c.items() if k in ('name', 'value', 'domain', 'path', 'secure', 'httpOnly')}
        c2['sameSite'] = 'None' if c.get('sameSite') == 'no_restriction' else 'Lax'
        if 'expirationDate' in c and c['expirationDate']:
            c2['expires'] = int(c['expirationDate'])
        cookies.append(c2)
    return cookies


def get_job_urls(page, keyword, location):
    """Extract unique job URLs from LinkedIn search results page.
    Scrolls to load infinite-scroll results before extracting."""
    try:
        page.wait_for_selector('a[href*="/jobs/view/"]', timeout=10000)
        time.sleep(1)
        
        # Scroll per caricare più risultati (LinkedIn usa infinite scroll)
        prev_count = 0
        for scroll_pass in range(4):
            page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            time.sleep(1.5)
            # Conta i link visibili per capire se ci sono nuovi risultati
            current = page.evaluate("document.querySelectorAll('a[href*=\"/jobs/view/\"]').length")
            if current == prev_count:
                break  # Nessun nuovo risultato — smetti di scrollare
            prev_count = current
        
        urls = page.evaluate('''() => {
            const links = document.querySelectorAll('a[href*="/jobs/view/"]');
            const seen = new Set();
            return Array.from(links)
                .map(a => a.href.split('?')[0])
                .filter(h => { 
                    if (seen.has(h)) return false;
                    seen.add(h);
                    return true;
                });
        }''')
        
        logger.debug(f"   📜 {len(urls)} URL dopo scroll")
        return urls
    except Exception as e:
        logger.warning(f"   Errore estrazione URL: {e}")
        return []


def extract_job_from_page(page, url):
    """Navigate to a single job page and extract all details."""
    try:
        page.goto(url, wait_until='domcontentloaded', timeout=15000)
        time.sleep(2)  # Attendi redirect JS (LinkedIn può reindirizzare tardi)
        
        # Controllo URL: se LinkedIn ci ha portato a login/signup, skippa
        current_url = page.url
        if any(x in current_url for x in ('/login', '/signup', '/checkpoint', 'authwall')):
            logger.debug(f"   ⏭ URL login: {current_url[:80]}")
            return None
        
        # Controllo testo: fallback per pagine che non cambiano URL
        page_text = page.evaluate("document.body.innerText.substring(0, 300)")
        login_markers = ['Iscriviti a LinkedIn', 'Join LinkedIn', 'Sign in', 'Welcome to your professional community']
        if any(marker.lower() in page_text.lower() for marker in login_markers):
            logger.debug(f"   ⏭ Pagina login/signup per {url.split('/')[-1][:30]}")
            return None
        
        info = page.evaluate('''() => {
            const g = (sel) => {
                const el = document.querySelector(sel);
                return el ? el.textContent.trim() : '';
            };
            
            // Cerca in vari selettori possibili
            const title = g('h1') || g('.topcard__title') || 
                          g('.job-details-jobs-unified-top-card__job-title') || '';
            
            const company = g('.topcard__org-name-link') || 
                            g('.job-details-jobs-unified-top-card__company-name') ||
                            g('.jobs-unified-top-card__company-name') || '';
            
            const location = g('.topcard__flavor') || 
                             g('.job-details-jobs-unified-top-card__primary-description') ||
                             g('.jobs-unified-top-card__primary-description') || '';
            
            // Descrizione
            const descEl = document.querySelector('.show-more-less-html__markup') || 
                          document.querySelector('.description__text') ||
                          document.querySelector('.jobs-description-content__text');
            const desc = descEl ? descEl.innerText.trim() : '';
            
            // Stipendio
            const salary = g('.job-details-jobs-unified-top-card__salary-info') ||
                          g('.jobs-unified-top-card__salary-info') || '';

            // Data di pubblicazione: LinkedIn la mostra come testo relativo.
            // Se non c'è, meglio vuota che "oggi" (prima tutti i job sembravano nuovi).
            const postedEl = document.querySelector('.job-details-jobs-unified-top-card__primary-description time') ||
                             document.querySelector('span.posted-time-ago__text') ||
                             document.querySelector('.job-details-jobs-unified-top-card__posted-date');
            const posted = postedEl ? postedEl.textContent.trim() : '';

            return JSON.stringify({ title, company, location, desc: desc.substring(0, 3000), salary, posted });
        }''')
        
        data = json.loads(info)
        return data
        
    except Exception as e:
        logger.debug(f"   Errore su {url.split('/')[-1][:30]}: {e}")
        return None


def scrape_linkedin(cookies, keywords=None, locations=None, max_pages=1, 
                    max_jobs=8, max_total=30, dry_run=False, on_batch=None):
    """Main scraper with authentication."""
    if keywords is None:
        keywords = _keywords_from_config()
    if locations is None:
        locations = _locations_from_config()
    
    all_jobs = []
    seen_urls = set()
    total_new = 0
    iter_count = 0
    MAX_ITER_PER_BROWSER = 5  # Restart browser every N keyword×location iterations
    
    logger.info(f"🔍 LinkedIn Auth Scraper — {len(keywords)} keywords × {len(locations)} locations")
    logger.info(f"   Keywords: {', '.join(keywords[:5])}{'...' if len(keywords) > 5 else ''}")
    logger.info(f"   Max: {max_jobs} job/keyword | Totale max: {max_total}")
    logger.info(f"   Browser restart ogni {MAX_ITER_PER_BROWSER} iterazioni")
    
    # Avvia Playwright UNA SOLA VOLTA (non si può chiamare sync_playwright().start() due volte)
    _pw = sync_playwright().start()
    
    for keyword in keywords:
        if total_new >= max_total:
            logger.info(f"🏁 Raggiunto limite di {max_total} job — fermo")
            break
        
        for location in locations:
            if total_new >= max_total:
                break
            
            iter_count += 1
            
            # Riavvia browser ogni MAX_ITER_PER_BROWSER iterazioni
            if iter_count % MAX_ITER_PER_BROWSER == 1:
                if iter_count > 1:
                    logger.info(f"🔄 Riavvio browser (iterazione {iter_count})...")
                    try:
                        page.close()
                        browser.close()
                    except:
                        pass
                # Avvia nuovo browser (riusa _pw, non chiamare sync_playwright().start() di nuovo!)
                browser = _pw.chromium.launch(
                    headless=True,
                    args=['--no-sandbox', '--disable-setuid-sandbox', '--disable-dev-shm-usage']
                )
                context = browser.new_context(
                    user_agent='Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0.0.0 Safari/537.36',
                    viewport={'width': 1920, 'height': 1080},
                    locale='it-IT',
                )
                context.add_cookies(cookies)
                page = context.new_page()
            
            # Raccolta URL dalla pagina di ricerca (multi-pagina con scroll)
            all_keyword_urls = []
            for page_num in range(max_pages):
                start = page_num * 25
                search_url = (
                    f"https://www.linkedin.com/jobs/search/?"
                    f"keywords={keyword.replace(' ', '%20')}"
                    f"&location={location.replace(' ', '%20')}"
                    f"&position=1&pageNum=0&start={start}"
                    f"{_url_filters()}"
                )
                
                logger.info(f"🔎 [{keyword}] @ {location} (pagina {page_num+1}/{max_pages})")
                
                try:
                    page.goto(search_url, wait_until='domcontentloaded', timeout=15000)
                    time.sleep(2)  # LinkedIn carica lentamente
                    
                    # Rifiuta cookie se compaiono (solo prima pagina)
                    if page_num == 0:
                        try:
                            reject = page.query_selector('button:has-text("Rifiuta")')
                            if reject and reject.is_visible():
                                reject.click()
                                time.sleep(0.3)
                        except:
                            pass
                    
                    page_urls = get_job_urls(page, keyword, location)
                    all_keyword_urls.extend(page_urls)
                    
                    # Se la pagina non ha risultati, smetti
                    if len(page_urls) == 0:
                        break
                        
                except Exception as e:
                    logger.warning(f"   ⚠️ Pagina {page_num+1} fallita: {e}")
                    continue
            
            urls = all_keyword_urls
            
            # Filtra già visti
            new_urls = [u for u in urls if u not in seen_urls]
            for u in new_urls:
                seen_urls.add(u)
            
            logger.info(f"   {len(urls)} job trovati, {len(new_urls)} nuovi")
            
            if not new_urls:
                continue
            
            # Estrai dettagli dai primi N job (rispetta il limite totale)
            remaining = max_total - total_new
            to_extract = new_urls[:min(max_jobs, remaining)]
            batch_start = len(all_jobs)
            for idx, job_url in enumerate(to_extract):
                try:
                    data = extract_job_from_page(page, job_url)
                    if not data:
                        continue
                except Exception as e:
                    # Se il browser crashat, riavvia e riprova
                    if 'EPIPE' in str(e) or 'Target closed' in str(e):
                        logger.warning(f"   ⚠️ Browser crash — riavvio...")
                        try:
                            page.close()
                            browser.close()
                        except:
                            pass
                        browser = _pw.chromium.launch(
                            headless=True,
                            args=['--no-sandbox', '--disable-setuid-sandbox', '--disable-dev-shm-usage']
                        )
                        context = browser.new_context(
                            user_agent='Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0.0.0 Safari/537.36',
                            viewport={'width': 1920, 'height': 1080},
                            locale='it-IT',
                        )
                        context.add_cookies(cookies)
                        page = context.new_page()
                        # Riprova
                        try:
                            data = extract_job_from_page(page, job_url)
                            if not data:
                                continue
                        except Exception as e2:
                            logger.warning(f"   ⚠️ Riprovato fallito: {e2}")
                            continue
                    else:
                        logger.debug(f"   Errore estrazione: {e}")
                        continue
                
                # Pulisci località (formato LinkedIn: "Brescia, Lombardia · 2 settimane fa")
                loc_raw = data.get('location', '')
                loc_clean = loc_raw.split('·')[0].strip() if '·' in loc_raw else loc_raw
                
                job_entry = {
                    'title': data.get('title', ''),
                    'company': data.get('company', ''),
                    'location': loc_clean,
                    'description': data.get('desc', ''),
                    'salary': data.get('salary', ''),
                    'posted': data.get('posted', ''),
                    'url': job_url,
                    'keyword': keyword,
                    'search_location': location,
                    'source': 'linkedin',
                }
                all_jobs.append(job_entry)
                total_new += 1
                
                if (idx + 1) % 5 == 0:
                    logger.info(f"   ... {idx+1}/{len(to_extract)}")

            # Persistenza incrementale: prima si salvava solo alla fine, quindi un
            # timeout (o un crash del browser) buttava via tutto il lavoro — misurato:
            # 17 minuti di scraping, 0 righe in DB. Così ogni keyword×sede salva subito.
            batch = all_jobs[batch_start:]
            if on_batch is not None and batch:
                try:
                    on_batch(batch)
                except Exception as e:                      # noqa: BLE001
                    logger.warning(f"   ⚠️ Salvataggio incrementale fallito: {e}")

            time.sleep(0.3)
    
    # Chiudi browser finale
    try:
        page.close()
        browser.close()
        _pw.stop()
    except:
        pass
    
    logger.info(f"\n📊 TOTALE: {len(all_jobs)} job unici estratti")
    return all_jobs


def save_to_db(jobs):
    """Save jobs to DB."""
    if not jobs:
        return 0
    db_client.initialize_db()
    config = load_config()
    inserted = 0
    discarded = {}

    for job in jobs:
        dedup_key = job.get('url') or f"{job['title']}|{job['company']}"
        system_id = hashlib.md5(dedup_key.encode()).hexdigest()
        if db_client.is_job_processed(system_id):
            continue

        text = (
            f"{job['title']} {job.get('description', '')} {job.get('location', '')}"
        ).lower()
        is_remote = any(k in text for k in (
            "remote", "remoto", "da remoto", "smart working", "work from home",
        ))
        is_part_time = any(k in text for k in (
            "part-time", "part time", "parttime", "mezza giornata",
            "20 ore", "20 hours", "30 ore",
        ))

        ok, reason = evaluate_job_gates({
            "title": job["title"],
            "description": job.get('description', ''),
            "location": job.get('location', ''),
        }, config)
        if not ok:
            key_reason = reason.split("(")[0].split(":")[0].strip()
            discarded[key_reason] = discarded.get(key_reason, 0) + 1
            continue

        source_raw = json.dumps({
            'keyword': job.get('keyword', ''),
            'salary': job.get('salary', ''),
            'search_location': job.get('search_location', ''),
            'posted': job.get('posted', ''),
        })

        db_client.save_job({
            'system_id': system_id,
            'source': job.get('source', 'linkedin'),
            'source_id': job.get('url', '').split('/')[-1].split('?')[0],
            'title': job['title'],
            'company': job['company'],
            'url': job.get('url', ''),
            'description': job.get('description', ''),
            # Data reale dell'annuncio; se LinkedIn non la espone resta vuota,
            # non "oggi" (prima tutti i job sembravano pubblicati il giorno stesso)
            'publication_date': job.get('posted') or '',
            'location': job.get('location', ''),
            'candidate_url': job.get('url', ''),
            'is_remote': is_remote,
            'is_part_time': is_part_time,
            'source_raw': source_raw,
        })
        inserted += 1
    
    logger.info(f"💾 DB: {inserted} nuovi inseriti")
    if discarded:
        elenco = ", ".join(f"{k}={v}" for k, v in sorted(discarded.items()))
        logger.info(f"   ⛔ scartati dai gate: {sum(discarded.values())} ({elenco})")
    return inserted


def main():
    parser = argparse.ArgumentParser(description="LinkedIn Auth Scraper")
    parser.add_argument('--keywords', type=str, help='Comma-separated keywords')
    parser.add_argument('--locations', type=str, default='Brescia,Italy',
                        help='Comma-separated locations')
    parser.add_argument('--max-jobs', type=int, default=8, help='Max jobs to extract per keyword/location')
    parser.add_argument('--max-total', type=int, default=None,
                        help='Global max jobs to collect (default: sources.linkedin.max_total)')
    parser.add_argument('--dry-run', action='store_true', help='Print without saving')
    parser.add_argument('--cookies', type=str, default=COOKIES_FILE)
    args = parser.parse_args()
    
    logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
    
    keywords = args.keywords.split(',') if args.keywords else _keywords_from_config()
    locations = args.locations.split(',') if args.locations else _locations_from_config()
    
    cookies = load_cookies(args.cookies)
    if not cookies:
        logger.error("❌ Cookie non trovati! Esporta i cookie con Cookie-Editor da linkedin.com")
        return
    
    logger.info("🍪 Cookie LinkedIn caricati ✅")

    counters = {"saved": 0}

    def _persist(batch):
        counters["saved"] += save_to_db(batch)

    jobs = scrape_linkedin(
        cookies=cookies, keywords=keywords, locations=locations,
        max_pages=_get_max_pages(),
        max_jobs=args.max_jobs, max_total=args.max_total or _get_max_total(),
        dry_run=args.dry_run,
        on_batch=None if args.dry_run else _persist,
    )

    if not args.dry_run and jobs:
        # Il salvataggio è già avvenuto per batch: qui si riporta il totale effettivo
        # (dedup incluso), non si risalva.
        logger.info(f"\n✅ Completato: {counters['saved']} nuovi job salvati su {len(jobs)} estratti")
    
    # Highlights Brescia
    brescia = [j for j in jobs if 'brescia' in j.get('location', '').lower() or 
               'brescia' in j.get('description', '').lower()]
    if brescia:
        logger.info(f"\n📍 A BRESCIA ({len(brescia)}):")
        for j in brescia[:10]:
            logger.info(f"  • {j['title'][:45]} — {j['company'][:20]}")
    
    # Dry run mostra risultati
    if args.dry_run:
        print(f"\n📋 PRIMI {len(jobs)} JOB:")
        for j in jobs:
            desc = j.get('description', '')[:100].replace('\n', ' ')
            print(f"  [{j['title'][:40]}] {j['company'][:20]} | {j['location'][:20]}")
            if desc:
                print(f"    📄 {desc}...")


if __name__ == '__main__':
    main()
