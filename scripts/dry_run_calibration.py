#!/usr/bin/env python3
"""
Dry-run di calibrazione del filtro euristico (refactor_plan_v2 §13.1).

Rigioca il filtro euristico NUOVO su tutte le righe del DB archivio e confronta
lo status calcolato con quello storico, per misurare l'effetto delle modifiche
prima di applicarle al DB di produzione.

Sola lettura: apre l'archivio in modalità read-only e non scrive nulla.

Uso:
    ./venv/bin/python scripts/dry_run_calibration.py
    ./venv/bin/python scripts/dry_run_calibration.py --db .tmp/jobs.db
"""
import argparse
import json
import os
import sqlite3
import sys
from collections import Counter, defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "execution"))

from heuristic_filter import calculate_heuristic_score  # noqa: E402

DEFAULT_DB = os.path.join(ROOT, ".tmp", "jobs_archive_2026.db")


def load_rows(db_path):
    if not os.path.exists(db_path):
        sys.exit(f"DB non trovato: {db_path}")
    # read-only: nessuna possibilità di modificare l'archivio
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        """
        SELECT system_id, source, title, description, location,
               is_remote, is_part_time, status, heuristic_score, llm_score, ingested_at
        FROM jobs
        """
    ).fetchall()
    conn.close()
    return rows


def replay(rows):
    """Ricalcola (score, status, details) per ogni riga con il filtro attuale."""
    out = Counter()
    go_to_ai = []          # righe che ora arriverebbero all'AI
    recovered = []         # filtered_reject storico → filtered_pass nuovo
    lost = []              # filtered_pass/ai_pass storico → filtered_reject nuovo
    reasons = Counter()

    for r in rows:
        score, status, details = calculate_heuristic_score(
            title=r["title"] or "",
            description=r["description"] or "",
            is_remote=bool(r["is_remote"]),
            is_part_time=bool(r["is_part_time"]),
            location=r["location"] or "",
        )
        old = r["status"] or "new"
        out[(old, status)] += 1

        if status == "filtered_pass":
            go_to_ai.append(r)
        elif old in ("filtered_pass", "ai_pass", "applied", "dismissed"):
            lost.append((r, score, details.get("reason", "")))
            if details.get("reason"):
                reasons[details["reason"].split(":")[0]] += 1

        if old in ("filtered_reject", "hidden") and status == "filtered_pass":
            recovered.append((r, score))
        elif old == "filtered_reject" and status == "filtered_pass":
            recovered.append((r, score))

    return out, go_to_ai, recovered, lost, reasons


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=DEFAULT_DB)
    args = ap.parse_args()

    rows = load_rows(args.db)
    if not rows:
        sys.exit("archivio vuoto")

    out, go_to_ai, recovered, lost, reasons = replay(rows)

    print(f"DB: {args.db}")
    print(f"righe: {len(rows)}\n")

    # ── 1. Quanti filtered_reject recuperano ──
    hist_reject = sum(n for (old, _), n in out.items() if old == "filtered_reject")
    print("── 1. Recupero dei reject storici ──")
    print(f"  filtered_reject storici : {hist_reject}")
    print(f"  recuperati (→ filtered_pass): {len(recovered)}"
          f"  ({len(recovered) / hist_reject * 100:.1f}%)" if hist_reject else "")
    for r, score in recovered[:5]:
        print(f"    · [{score:>3}] {r['title'][:60]}")

    # ── 2. Quanti mestieri persi dalla soglia ──
    print("\n── 2. Effetto della soglia heuristic_pass_threshold ──")
    print(f"  che arrivano all'AI adesso: {len(go_to_ai)}")
    hist_ai = sum(n for (old, _), n in out.items() if old in ("filtered_pass", "ai_pass"))
    print(f"  arrivavano all'AI prima   : {hist_ai}")
    print(f"  scartati che prima passavano: {len(lost)}")
    for reason, n in reasons.most_common():
        print(f"    · {reason:40s} {n}")

    print("\n  ai_pass storici che il nuovo filtro scarterebbe:")
    ai_pass_lost = [(r, s, why) for r, s, why in lost if r["status"] == "ai_pass"]
    print(f"    totale: {len(ai_pass_lost)} su "
          f"{sum(1 for r in rows if r['status'] == 'ai_pass')}")
    for r, score, why in ai_pass_lost[:12]:
        print(f"    ✗ [{r['llm_score']:>3}] {r['title'][:48]:48s} | {why[:38]}")

    # ── 3. Throughput stimato ──
    print("\n── 3. Throughput verso l'AI ──")
    dates = sorted(r["ingested_at"] for r in rows if r["ingested_at"])
    if dates:
        from datetime import datetime
        giorni = max(1, (datetime.fromisoformat(dates[-1]) -
                         datetime.fromisoformat(dates[0])).days)
        per_settimana = len(go_to_ai) / giorni * 7
        print(f"  periodo archivio: {dates[0][:10]} → {dates[-1][:10]} ({giorni} giorni)")
        print(f"  job/settimana verso l'AI: {per_settimana:.1f}"
              f"  (target 5-15 — nota operativa 2)")

        print("\n  per fonte (attive nel refactor):")
        by_source = Counter(r["source"] for r in go_to_ai)
        total_by_source = Counter(r["source"] for r in rows)
        for source, n in by_source.most_common():
            weekly = n / giorni * 7
            flag = "  ← da disattivare" if source in ("arbeitnow", "scraper_custom") else ""
            print(f"    {source:<14} {n:>5} ({n / total_by_source[source] * 100:4.1f}% "
                  f"della fonte) → {weekly:5.1f}/sett{flag}")

        senza_arbeitnow = sum(n for s, n in by_source.items()
                              if s not in ("arbeitnow", "scraper_custom"))
        print(f"\n  senza arbeitnow/scraper_custom: {senza_arbeitnow} job "
              f"→ {senza_arbeitnow / giorni * 7:.1f}/settimana")
        print("  (i gate della Fase 3 ridurranno ulteriormente: residenza, fusi, "
              "scadenze, descrizioni vuote)")

    # ── 4. Matrice vecchio → nuovo ──
    print("\n── 4. Matrice di transizione (vecchio → nuovo) ──")
    olds = sorted({o for (o, _) in out})
    news = ["filtered_pass", "filtered_reject"]
    print(f"  {'vecchio':<16}" + "".join(f"{n:>18}" for n in news))
    for o in olds:
        print(f"  {o:<16}" + "".join(f"{out.get((o, n), 0):>18}" for n in news))

    print("\nNota: i gate strutturati (residenza, fusi, scadenza, descrizione minima)")
    print("non sono in questo dry-run: arrivano con execution/gates.py (Fase 3).")


if __name__ == "__main__":
    main()
