"""Trigger-recall benchmark runner for evaluating skill search accuracy."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .index import SkillGateIndex


def run_eval(index: SkillGateIndex, dataset_path: Path) -> dict[str, Any]:
    """Run Recall@1, Recall@3, Recall@5, and MRR over a labeled prompt dataset."""
    cases = json.loads(dataset_path.read_text(encoding="utf-8"))
    index.ensure_skills_fresh()

    total = len(cases)
    hit1 = hit3 = hit5 = 0
    rr_sum = 0.0
    misses: list[dict[str, Any]] = []

    for case in cases:
        prompt = case["prompt"]
        expected = set(case["expected"])
        results = index.search_skills(prompt, limit=5)
        names = [r["name"] for r in results]

        rank = None
        for idx, name in enumerate(names, start=1):
            if name in expected:
                rank = idx
                break

        if rank == 1:
            hit1 += 1
        if rank is not None and rank <= 3:
            hit3 += 1
        if rank is not None and rank <= 5:
            hit5 += 1
        if rank is not None:
            rr_sum += 1.0 / rank
        else:
            misses.append({"prompt": prompt, "expected": sorted(expected), "got": names})

    return {
        "total": total,
        "recall_at_1": round(hit1 / total, 4) if total else 0.0,
        "recall_at_3": round(hit3 / total, 4) if total else 0.0,
        "recall_at_5": round(hit5 / total, 4) if total else 0.0,
        "mrr": round(rr_sum / total, 4) if total else 0.0,
        "misses": misses,
    }
