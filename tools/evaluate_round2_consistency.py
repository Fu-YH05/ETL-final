"""Compare blind second-round labels with their first-round counterparts."""

from __future__ import annotations

import argparse
import csv
import json
from collections import Counter
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
EVAL_DIR = ROOT / "data" / "evaluation"
LABELS = {"match", "not_match", "uncertain"}


def pairs_for(round_dir: Path) -> dict[str, tuple[Path, Path]]:
    return {
        "calibration_movie": (EVAL_DIR / "calibration_movie_v1.csv", round_dir / "calibration_movie_v1.csv"),
        "calibration_person": (EVAL_DIR / "calibration_person_v1.csv", round_dir / "calibration_person_v1.csv"),
        "formal_movie": (EVAL_DIR / "movie_pairs_v1.csv", round_dir / "formal_movie_v1.csv"),
        "formal_person": (EVAL_DIR / "person_pairs_v1.csv", round_dir / "formal_person_v1.csv"),
    }


def read_rows(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        return [dict(row) for row in csv.DictReader(handle)]


def compare(first: list[dict[str, str]], second: list[dict[str, str]]) -> dict:
    first_by_id = {row["evaluation_id"]: row for row in first}
    completed = []
    missing_ids = []
    for row in second:
        evaluation_id = row.get("evaluation_id", "")
        if evaluation_id not in first_by_id:
            missing_ids.append(evaluation_id)
            continue
        label = row.get("gold_label", "").strip()
        if label:
            if label not in LABELS:
                raise ValueError(f"invalid second-round label {label!r} for {evaluation_id}")
            completed.append((evaluation_id, first_by_id[evaluation_id]["gold_label"].strip(), label))
    agreement = sum(old == new for _, old, new in completed)
    matrix = Counter(f"{old}->{new}" for _, old, new in completed)
    return {
        "total": len(second),
        "completed": len(completed),
        "pending": len(second) - len(completed),
        "agreement_count": agreement,
        "agreement_rate": round(agreement / len(completed), 4) if completed else None,
        "transition_counts": dict(sorted(matrix.items())),
        "disagreements": [
            {"evaluation_id": evaluation_id, "round1": old, "round2": new}
            for evaluation_id, old, new in completed if old != new
        ],
        "missing_first_round_ids": missing_ids,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--round-dir", default=str(EVAL_DIR / "round2"))
    parser.add_argument("--output")
    args = parser.parse_args()
    round_dir = Path(args.round_dir)
    if not round_dir.is_absolute():
        round_dir = ROOT / round_dir
    results = {
        name: compare(read_rows(first), read_rows(second))
        for name, (first, second) in pairs_for(round_dir).items()
    }
    formal_completed = sum(results[name]["completed"] for name in ("formal_movie", "formal_person"))
    formal_agreed = sum(results[name]["agreement_count"] for name in ("formal_movie", "formal_person"))
    results["formal_combined"] = {
        "completed": formal_completed,
        "pending": 20 - formal_completed,
        "agreement_count": formal_agreed,
        "agreement_rate": round(formal_agreed / formal_completed, 4) if formal_completed else None,
    }
    payload = json.dumps(results, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    output = Path(args.output) if args.output else round_dir / "consistency_report.json"
    if not output.is_absolute():
        output = ROOT / output
    output.write_text(payload, encoding="utf-8")
    print(payload, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
