import os
import json
import logging
import time
import re
from typing import List, Dict, Any, Optional, Tuple, Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dotenv import load_dotenv
from db_client import _get_connection, update_job
from config_loader import get_config

import sqlite3  # ← FIX: needed for row_factory in get_jobs_to_evaluate()

load_dotenv()

logger = logging.getLogger(__name__)

# ── Rate Limit Handling ──

# Default token budgets per provider per minute (free tiers)
PROVIDER_LIMITS = {
    "groq": {"tpm": 6000, "model": "openai/gpt-oss-20b"},
    "gemini": {"tpm": 1_000_000},  # effectively unlimited
    "deepseek": {"tpm": 500_000},
    "openai": {"tpm": 200_000},
    "claude": {"tpm": 200_000},
}


def get_max_workers(provider: str) -> int:
    """
    Quanti job valutare in parallelo.

    Groq free tier = 6.000 token/minuto e il prompt v2 pesa ~1.650 token: con 4
    worker le richieste si sovrappongono, partono 429 a cascata e il backoff arriva
    a 5 minuti per job. Un solo worker resta sotto il limite.
    """
    return 1 if (provider or "").lower() == "groq" else 4


def parse_retry_after(error_msg: str) -> Optional[float]:
    """Extract retry-after seconds from Groq 429 error messages."""
    # "Please try again in 160ms."
    m = re.search(r'try again in ([\d.]+)\s*(ms|s|milliseconds|seconds)', error_msg, re.IGNORECASE)
    if m:
        value = float(m.group(1))
        unit = m.group(2).lower()
        if unit in ("ms", "milliseconds"):
            return value / 1000.0
        return value
    return None


def call_with_retry(
    fn: Callable, job_title: str, max_retries: int = 5, base_delay: float = 5.0
) -> Optional[Dict[str, Any]]:
    """Call an evaluation function with exponential backoff on 429 errors."""
    import openai

    for attempt in range(max_retries + 1):
        try:
            return fn()
        except openai.RateLimitError as e:
            error_text = str(e)
            retry_in = parse_retry_after(error_text)

            if retry_in:
                wait = retry_in + 2.0  # add a small buffer
                logger.warning(
                    f"   ⏳ Rate limit per '{job_title}'. Attendo {wait:.1f}s "
                    f"(tentativo {attempt + 1}/{max_retries + 1})"
                )
                time.sleep(wait)
            else:
                # Exponential backoff
                wait = base_delay * (2 ** attempt)
                logger.warning(
                    f"   ⏳ Rate limit per '{job_title}'. Backoff {wait:.0f}s "
                    f"(tentativo {attempt + 1}/{max_retries + 1})"
                )
                time.sleep(wait)

        except Exception as e:
            # Non-rate-limit error — log and give up
            logger.error(f"   ❌ Errore per '{job_title}': {e}")
            return None

    logger.error(f"   ❌ Troppi tentativi per '{job_title}'. Salto.")
    return None

# ── AI Provider Registry ──


def get_jobs_to_evaluate() -> List[Dict[str, Any]]:
    """Retrieves jobs that passed the heuristic filter and haven't been evaluated."""
    conn = _get_connection()
    cursor = conn.cursor()
    cursor.execute('''
        SELECT system_id, title, company, description, location,
               remote_type, job_type, is_remote, is_part_time,
               salary_min, salary_max, currency
        FROM jobs
        WHERE status = 'filtered_pass' AND llm_score = 0
    ''')
    rows = cursor.fetchall()
    conn.close()

    jobs = []
    for row in rows:
        jobs.append({
            "system_id": row["system_id"],
            "title": row["title"],
            "company": row["company"],
            "description": row["description"],
            "location": row["location"],
            "remote_type": row["remote_type"],
            "job_type": row["job_type"],
            "is_remote": bool(row["is_remote"]),
            "is_part_time": bool(row["is_part_time"]),
            "salary_min": row["salary_min"],
            "salary_max": row["salary_max"],
            "currency": row["currency"],
        })
    return jobs


def build_evaluation_prompt(job: Dict[str, Any]) -> str:
    """Builds the evaluation prompt based on the candidate's profile."""
    salary_info = ""
    if job.get("salary_min") and job.get("salary_max"):
        sal_curr = job.get("currency", "$")
        salary_info = f"- Salary: {sal_curr}{job['salary_min']} - {sal_curr}{job['salary_max']}\n"
    elif job.get("salary_min"):
        sal_curr = job.get("currency", "$")
        salary_info = f"- Salary: {sal_curr}{job['salary_min']}\n"

    location_info = f"- Location: {job.get('location', 'Not specified')}\n"
    remote_info = f"- Remote: {'Yes' if job.get('is_remote') else 'Not specified'}\n"
    pt_info = f"- Part-time: {'Yes' if job.get('is_part_time') else 'Not specified'}\n"

    prompt = f"""You are a career coach evaluating job listings for the candidate, an Italian IT professional.

**the candidate's Profile:**
- Background: 3 years Help Desk IT support, Python automation, MySQL, networking
- Certifications: Google Cybersecurity & IT Support Professional
- Skills: Python, Django, Node.js, Linux, AD, pfSense
- Languages: Italian (native), English (B2)
- Seeking: Entry-level / junior — IT, Cybersecurity, AI/Python
- Open to: part-time (ideal) or full-time with compatible hours

**Job to evaluate:**
Title: {job['title']}
Company: {job['company']}
{salary_info}{location_info}{remote_info}{pt_info}
Description:
{job['description'][:3800]}

**Already filtered in code — do not re-check these:**
- listings restricted to residents outside the EU, expired listings and non-job pages never reach you;
- the working window of the candidate is **05:00–14:00 CET**.

**Step 1 — classify the schedule BEFORE scoring (this decides the cap):**
- **A** = part-time 15-30h/week, or 100% async → cap 100
- **B** = full-time compatible with 05:00-14:00 CET (early EU shift, Middle East / APAC timezones, explicitly "flexible hours" / "async-first") → cap 90
- **C** = full-time standard 09:00-18:00 CET, or any role requiring US-hours overlap in the afternoon/evening, or with no explicit schedule (assume the employer's local business hours) → **cap 45**
- **D** = crowdsourcing / task-gig / commission-only (Peroptyx-style) → **cap 30**

If the listing does not mention part-time, async or flexible hours, the role is **C**. State the class you
chose in `fit_reason`. The cap is hard: a class C role never scores above 45, however good the rest is.

**Step 2 — score (0-100 total, then apply the cap from Step 1):**

1. Career match (0-20): Cybersecurity / AI / Python dev → 15-20, IT Support / Operations → 8-14, other → 0-7
2. Entry-level friendly (0-15): truly junior/trainee, or realistic for 3 years of help desk?
3. Remote work (0-15): full remote → 12-15, hybrid Italy → 8-11, on-site Italy → 4-7, on-site abroad → 0-3
4. Language bonus (0-10): Italian or English as working language → bonus
5. Red flags: subtract 0-10 if ambiguous, scammy or unrealistic

**Fallback rule — constraints hidden in free text:**
If the listing states in prose a constraint that the structured fields cannot express — residency,
work authorisation or visa outside the EU, a mandatory language other than Italian or English, or
hours falling entirely outside 05:00-14:00 CET — then set `score = 0` and explain it in `fit_reason`.
Do not invent constraints the listing does not state.

Return ONLY a valid JSON object:
{{
  "score": <integer 0-100>,
  "pros": ["list of 1-3 specific pros for the candidate"],
  "cons": ["list of 1-3 specific cons for the candidate"],
  "summary": "<1-sentence summary>",
  "fit_reason": "<why this fits the candidate or doesn't>"
}}
"""

    return prompt


def evaluate_with_gemini(client: Any, job: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Evaluate using Google Gemini."""
    from google import genai
    from google.genai import types

    prompt = build_evaluation_prompt(job)
    try:
        response = client.models.generate_content(
            model='gemini-2.5-flash',
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                temperature=0.2,
            ),
        )
        if response.text:
            return json.loads(response.text)
        return None
    except Exception as e:
        logger.error(f"Gemini evaluation failed for {job['system_id']}: {e}")
        return None


def evaluate_with_deepseek(client: Any, job: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Evaluate using DeepSeek."""
    import openai
    prompt = build_evaluation_prompt(job)
    try:
        response = client.chat.completions.create(
            model="deepseek-chat",
            messages=[
                {"role": "system", "content": "You are a career coach evaluating job listings. Return ONLY valid JSON."},
                {"role": "user", "content": prompt},
            ],
            temperature=0.2,
        )
        if response.choices:
            return json.loads(response.choices[0].message.content)
        return None
    except Exception as e:
        logger.error(f"DeepSeek evaluation failed for {job['system_id']}: {e}")
        return None


def evaluate_with_openai(client: Any, job: Dict[str, Any], model: str = "gpt-4o-mini") -> Optional[Dict[str, Any]]:
    """Evaluate using OpenAI-compatible API with rate limit retry."""
    prompt = build_evaluation_prompt(job)
    
    def _call():
        return client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": "You are a career coach evaluating job listings. Return ONLY valid JSON."},
                {"role": "user", "content": prompt},
            ],
            temperature=0.2,
        )
    
    result = call_with_retry(_call, job['title'])
    if result and result.choices:
        content = result.choices[0].message.content
        if not content:
            logger.warning(
                f"   ⚠️ Empty content per '{job['title']}' "
                f"(finish={result.choices[0].finish_reason}, "
                f"model={result.model}, usage={result.usage})"
            )
            return None
        try:
            # Strip markdown code blocks if LLM wraps JSON in ```
            text = content
            if '```' in text:
                parts = text.split('```')
                if len(parts) >= 3:
                    text = parts[1].strip()
                    if text.startswith('json'):
                        text = text[4:].strip()
            
            # Groq sometimes appends commentary after the JSON closing brace
            parsed = None
            for end in range(len(text), 0, -1):
                candidate = text[:end].strip()
                if not candidate:
                    continue
                try:
                    parsed = json.loads(candidate)
                    break
                except json.JSONDecodeError as e:
                    if 'Extra data' not in str(e) and 'Expecting value' not in str(e):
                        break
            if parsed is None:
                parsed = json.loads(text)
            return parsed
        except (json.JSONDecodeError, AttributeError) as e:
            logger.error(f"   ❌ JSON parse error per '{job['title']}': {e} | content[:100]={content[:100]!r}")
            return None
    return None


def evaluate_with_groq(client: Any, job: Dict[str, Any], model: str = "openai/gpt-oss-20b") -> Optional[Dict[str, Any]]:
    """Evaluate using Groq with rate limit handling and pacing between jobs."""
    prompt = build_evaluation_prompt(job)

    # Concorrenza gestita da get_max_workers() (1 worker su Groq).
    # Il vecchio "pacing" calcolava min_pause e non lo applicava mai: rimosso.
    estimated_tokens = len(prompt) // 4
    logger.debug(f"   Groq: ~{estimated_tokens} token stimati")

    def _call():
        return client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": "You are a career coach evaluating job listings. Return ONLY valid JSON."},
                {"role": "user", "content": prompt},
            ],
            temperature=0.2,
        )
    
    result = call_with_retry(_call, job['title'])
    if result and result.choices:
        content = result.choices[0].message.content
        if not content:
            # Groq occasionally returns empty content (intermittent)
            logger.warning(
                f"   ⚠️ Empty content per '{job['title']}' "
                f"(finish={result.choices[0].finish_reason}, "
                f"model={result.model}, usage={result.usage})"
            )
            return None
        try:
            # Strip markdown code blocks if LLM wraps JSON in ```
            text = content
            if '```' in text:
                parts = text.split('```')
                if len(parts) >= 3:
                    text = parts[1].strip()
                    if text.startswith('json'):
                        text = text[4:].strip()
            
            # Groq sometimes appends commentary after the JSON closing brace
            # Try progressively shorter substrings until parse succeeds
            parsed = None
            for end in range(len(text), 0, -1):
                candidate = text[:end].strip()
                if not candidate:
                    continue
                try:
                    parsed = json.loads(candidate)
                    break  # Found valid JSON
                except json.JSONDecodeError as e:
                    if 'Extra data' not in str(e) and 'Expecting value' not in str(e):
                        break  # Structural error, give up
            if parsed is None:
                parsed = json.loads(text)  # Last resort
            # Pacing removed — concurrency is managed by ThreadPoolExecutor
            return parsed
        except (json.JSONDecodeError, AttributeError) as e:
            logger.error(f"   ❌ JSON parse error per '{job['title']}': {e} | content[:100]={content[:100]!r}")
            return None
    return None


def evaluate_with_claude(client: Any, job: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Evaluate using Anthropic Claude."""
    prompt = build_evaluation_prompt(job)
    try:
        response = client.messages.create(
            model="claude-sonnet-4-20250514",
            max_tokens=1024,
            system="You are a career coach evaluating job listings. Return ONLY valid JSON without markdown formatting.",
            messages=[{"role": "user", "content": prompt}],
        )
        text = response.content[0].text
        # Strip markdown code blocks if present
        if "```json" in text:
            text = text.split("```json")[1].split("```")[0].strip()
        elif "```" in text:
            text = text.split("```")[1].split("```")[0].strip()
        return json.loads(text)
    except Exception as e:
        logger.error(f"Claude evaluation failed for {job['system_id']}: {e}")
        return None


def get_evaluator(provider: str):
    """Returns the appropriate evaluation function and client for the chosen provider."""
    provider = provider.lower()

    if provider == "gemini":
        from google import genai
        api_key = os.getenv("GOOGLE_API_KEY") or os.getenv("GEMINI_API_KEY")
        if not api_key:
            logger.error("GOOGLE_API_KEY not set in .env")
            return None, None
        client = genai.Client(api_key=api_key)
        return evaluate_with_gemini, client

    elif provider == "deepseek":
        import openai
        api_key = os.getenv("DEEPSEEK_API_KEY")
        if not api_key:
            logger.error("DEEPSEEK_API_KEY not set in .env")
            return None, None
        client = openai.OpenAI(api_key=api_key, base_url="https://api.deepseek.com")
        return evaluate_with_deepseek, client

    elif provider == "groq":
        import openai
        api_key = os.getenv("GROQ_API_KEY")
        if not api_key:
            logger.error("GROQ_API_KEY not set in .env")
            return None, None
        client = openai.OpenAI(
            api_key=api_key,
            base_url="https://api.groq.com/openai/v1"
        )
        return evaluate_with_groq, client

    elif provider == "openai":
        import openai
        api_key = os.getenv("OPENAI_API_KEY")
        if not api_key:
            logger.error("OPENAI_API_KEY not set in .env")
            return None, None
        client = openai.OpenAI(api_key=api_key)
        return evaluate_with_openai, client

    elif provider == "claude":
        from anthropic import Anthropic
        api_key = os.getenv("ANTHROPIC_API_KEY")
        if not api_key:
            logger.error("ANTHROPIC_API_KEY not set in .env")
            return None, None
        client = Anthropic(api_key=api_key)
        return evaluate_with_claude, client

    else:
        logger.error(f"Unknown AI provider: {provider}. Falling back to Gemini.")
        return get_evaluator("gemini")


def update_job_evaluation(system_id: str, evaluation: Dict[str, Any]) -> None:
    """Updates the database with the LLM's evaluation."""
    score = evaluation.get('score', 0)
    eval_text = json.dumps(evaluation)
    # Soglia dal config: era un 60 hardcoded in due punti diversi del file
    threshold = get_config().get("scoring", {}).get("llm_pass_threshold", 65)
    status = "ai_pass" if score >= threshold else "ai_reject"

    update_job(system_id, llm_score=score, llm_evaluation=eval_text, status=status)


def run_evaluation() -> None:
    """Main execution block for LLM evaluation — parallelized with ThreadPoolExecutor."""
    config = get_config()
    provider = config.get("ai", {}).get("provider", "gemini")
    threshold = config.get("scoring", {}).get("llm_pass_threshold", 65)
    max_workers = get_max_workers(provider)
    logger.info(
        f"Starting LLM evaluation phase (provider: {provider}, "
        f"worker: {max_workers}, soglia: {threshold})..."
    )

    # Get evaluator
    evaluate_fn, client = get_evaluator(provider)
    if not evaluate_fn:
        logger.error(f"Could not initialize AI provider '{provider}'. Check your .env file.")
        return

    jobs = get_jobs_to_evaluate()

    if not jobs:
        logger.info("No jobs waiting for AI evaluation.")
        return

    logger.info(f"Found {len(jobs)} jobs to evaluate with {provider}.")

    processed = 0
    passed = 0

    # ── Esecuzione parallela: 1 worker su Groq, 4 sugli altri provider ──
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        # Submit all jobs with a small stagger to avoid burst
        futures = {}
        for i, job in enumerate(jobs):
            futures[executor.submit(evaluate_fn, client, job)] = job
            if i > 0 and i % 4 == 0:
                time.sleep(0.5)  # 0.5s stagger every 4 submissions

        # Collect results as they complete
        for future in as_completed(futures):
            job = futures[future]
            try:
                evaluation = future.result()
                if evaluation:
                    update_job_evaluation(job['system_id'], evaluation)
                    processed += 1
                    if evaluation.get('score', 0) >= threshold:
                        passed += 1
                    logger.info(
                        f"  ✅ {job['title'][:40]} → Score: {evaluation.get('score')}/100 "
                        f"- {'PASS' if evaluation.get('score', 0) >= threshold else 'REJECT'}"
                    )
                else:
                    logger.warning(f"  ⚠️ Evaluation failed for {job['system_id']}")
            except Exception as e:
                logger.error(f"  ❌ {job['title'][:40]}: {e}")

    logger.info(f"Evaluation complete. Processed: {processed}. Passed AI filter: {passed}.")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s")
    run_evaluation()
