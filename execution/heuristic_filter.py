import logging
import re
from typing import List, Dict, Any
from db_client import _get_connection
from config_loader import get_config

logger = logging.getLogger(__name__)


def _matches_word(keyword: str, text: str) -> bool:
    """Match su parola intera: 'principal' non matcha 'principali', 'lead' non 'leading'."""
    if not keyword:
        return False
    return re.search(r'\b' + re.escape(keyword.lower()) + r'\b', text) is not None


def get_unscored_jobs() -> List[Dict[str, Any]]:
    """Retrieves jobs that have not been scored yet (heuristic_score = 0)."""
    conn = _get_connection()
    cursor = conn.cursor()
    cursor.execute('''
        SELECT system_id, title, description, source, location,
               remote_type, job_type, is_remote, is_part_time
        FROM jobs
        WHERE status = 'new' AND heuristic_score = 0
    ''')
    rows = cursor.fetchall()
    conn.close()

    jobs = []
    for row in rows:
        jobs.append({
            "system_id": row["system_id"],
            "title": row["title"] or "",
            "description": row["description"] or "",
            "source": row["source"] or "",
            "location": row["location"] or "",
            "remote_type": row["remote_type"] or "",
            "job_type": row["job_type"] or "",
            "is_remote": bool(row["is_remote"]),
            "is_part_time": bool(row["is_part_time"]),
        })
    return jobs


def calculate_heuristic_score(
    title: str,
    description: str,
    is_remote: bool = False,
    is_part_time: bool = False,
    location: str = "",
) -> tuple:
    """
    Calculates a score based on the YAML config rules.
    Returns: (score, status, details_dict)

    Ordine dei controlli (refactor v2):
      1. keyword negative  → solo sul TITOLO (ruoli di seniority)
      2. experience_blocklist → titolo + descrizione (anni di esperienza richiesti)
      3. residency_blocklist  → titolo + descrizione (residenza / visto / lingua)
      4. match locale (Brescia) calcolato PRIMA dei gate, così non è codice morto
      5. gate part-time / remote, bypassati da un match locale
      6. punteggio positivo e soglia scoring.heuristic_pass_threshold
    """
    config = get_config()
    search = config.get("search", {})
    scoring = config.get("scoring", {})

    title_lower = (title or "").lower()
    desc_lower = (description or "").lower()
    text_to_search = f"{title_lower} {desc_lower}"

    # ── 1. Keyword negative: SOLO titolo ──
    # Un annuncio buono parla naturalmente di "manager", "senior team" o "leading"
    # nella descrizione: cercarle lì scartava annunci validi (722 su 4.344 nel DB archivio).
    for kw in search.get("negative_keywords", []):
        if _matches_word(kw, title_lower):
            return -1, "filtered_reject", {"reason": f"keyword negativa nel titolo: {kw}"}

    # ── 2. Anni di esperienza: titolo + descrizione ──
    # A differenza dei ruoli, "5+ years" vive nel corpo dell'annuncio.
    for kw in search.get("experience_blocklist", []):
        if _matches_word(kw, text_to_search):
            return -1, "filtered_reject", {"reason": f"esperienza richiesta: {kw}"}

    # ── 3. Vincoli di residenza / lingua nel testo libero ──
    # I campi strutturati (locationRestrictions, timezoneRestrictions) sono gestiti
    # dai gate degli ingestor; qui resta il testo che le regex dell'API non vedono.
    for phrase in search.get("residency_blocklist", []):
        phrase_clean = (phrase or "").lower().strip()
        if phrase_clean and phrase_clean in text_to_search:
            return -1, "filtered_reject", {"reason": f"vincolo residenza/lingua: {phrase}"}

    # ── 4. Match locale (Brescia) — PRIMA dei gate, così il bypass è raggiungibile ──
    local_config = search.get("local", {})
    local_match = False
    if local_config.get("enabled", False):
        haystack = f"{title_lower} {desc_lower} {location.lower()}"
        is_local_role = any(role.lower() in haystack for role in local_config.get("roles", []))
        is_local_area = any(kw.lower() in haystack for kw in local_config.get("keywords", []))
        local_match = is_local_role and is_local_area

    # ── 5. Gate part-time / remote (un match locale li bypassa per definizione) ──
    pt_config = search.get("part_time", {})
    pt_required = pt_config.get("required", False)
    pt_kw = pt_config.get("keywords", [])
    found_pt = any(kw.lower() in text_to_search for kw in pt_kw) or is_part_time

    if pt_required and not found_pt and not local_match:
        return -1, "filtered_reject", {"reason": "not part-time"}

    remote_config = search.get("remote", {})
    remote_required = remote_config.get("required", False)
    remote_kw = remote_config.get("keywords", [])
    found_remote = any(kw.lower() in text_to_search for kw in remote_kw) or is_remote

    if remote_required and not found_remote and not local_match:
        return -1, "filtered_reject", {"reason": "not remote"}

    # ── 6. Punteggio positivo ──
    score = 0
    details = {}

    # Title match (biggest signal)
    target_roles = search.get("target_roles", [])
    matched_titles = [r for r in target_roles if r.lower() in title_lower]
    if matched_titles:
        score += scoring.get("title_match", 30)
    details["title_match"] = matched_titles

    # Keyword match (in title + description)
    keyword_matches = []
    for kw in search.get("required_keywords", []):
        if kw.lower() in text_to_search:
            keyword_matches.append(kw)
            score += scoring.get("keyword_match", 10)
    details["keyword_matches"] = keyword_matches

    # Local bonus
    if local_match:
        score += scoring.get("local_bonus", 15)
        details["local_match"] = True

    # Bonuses
    if found_remote:
        score += scoring.get("remote_bonus", 20)
        details["remote_bonus"] = True
    if found_pt:
        score += scoring.get("part_time_bonus", 25)
        details["part_time_bonus"] = True

    # ── 7. Status ──
    threshold = scoring.get("heuristic_pass_threshold", 25)
    if local_match:
        # Un match locale è una categoria a sé (portierato/vigilanza a Brescia):
        # non deve essere ucciso dalla soglia pensata per i ruoli IT.
        status = "filtered_pass"
    elif score <= 0:
        status = "filtered_reject"
    elif score >= threshold:
        status = "filtered_pass"
    else:
        status = "filtered_reject"

    logger.debug(f"Score: {score}, Status: {status}, Details: {details}")
    return score, status, details


def update_job_score(system_id: str, new_score: int, new_status: str) -> None:
    """Updates the heuristic score and status of a specific job."""
    try:
        conn = _get_connection()
        cursor = conn.cursor()
        cursor.execute('''
            UPDATE jobs
            SET heuristic_score = ?, status = ?
            WHERE system_id = ?
        ''', (new_score, new_status, system_id))
        conn.commit()
    except Exception as e:
        logger.error(f"Error updating score for {system_id}: {e}")
    finally:
        conn.close()


def run_filters() -> None:
    """Main execution block for heuristic filtering."""
    logger.info("Starting heuristic filtering phase...")
    jobs = get_unscored_jobs()

    if not jobs:
        logger.info("No new jobs to filter.")
        return

    logger.info(f"Found {len(jobs)} jobs to filter.")
    rejected_count = 0
    approved_count = 0
    local_count = 0

    for job in jobs:
        score, status, details = calculate_heuristic_score(
            title=job["title"],
            description=job["description"],
            is_remote=job["is_remote"],
            is_part_time=job["is_part_time"],
            location=job["location"],
        )

        # Conta sullo status, non sul segno dello score: un punteggio positivo
        # sotto soglia è comunque uno scarto.
        if status == "filtered_pass":
            approved_count += 1
            if details.get("local_match"):
                local_count += 1
        else:
            rejected_count += 1

        update_job_score(job["system_id"], score, status)

    logger.info(
        f"Filtering complete. Processed: {len(jobs)}. "
        f"Passed: {approved_count}. Rejected: {rejected_count}. "
        f"Local matches: {local_count}."
    )


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s")
    run_filters()
