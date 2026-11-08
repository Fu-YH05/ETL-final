"""Build blind second-round annotation sheets for consistency assessment.

The outputs deliberately omit first-round labels, model scores, candidate ranks,
features and sampling strata.  Formal samples are deterministic and stratified
by first-round label, but that stratification is not exposed to the annotator.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import random
from collections import defaultdict
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
EVAL_DIR = ROOT / "data" / "evaluation"
OUTPUT_DIR = EVAL_DIR / "round2"
SEED = "round2-consistency-v1"
ANNOTATION_FIELDS = ("gold_label", "annotator", "annotation_rationale")
VISIBLE_FIELDS = {
    "movie": (
        "evaluation_id", "asin", "amazon_title", "candidate_tconst",
        "candidate_title", "candidate_year", "candidate_type",
    ),
    "person": (
        "evaluation_id", "asin", "amazon_title", "role", "amazon_raw_name",
        "candidate_nconst", "candidate_name", "candidate_profession",
        "candidate_birth_year",
    ),
}


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        return [dict(row) for row in csv.DictReader(handle)]


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def blind_rows(rows: list[dict[str, str]], kind: str) -> list[dict[str, str]]:
    fields = VISIBLE_FIELDS[kind] + ANNOTATION_FIELDS
    return [
        {field: ("" if field in ANNOTATION_FIELDS else row.get(field, "")) for field in fields}
        for row in rows
    ]


def stratified_sample(
    rows: list[dict[str, str]], quotas: dict[str, int], rng: random.Random
) -> list[dict[str, str]]:
    grouped: dict[str, list[dict[str, str]]] = defaultdict(list)
    for row in rows:
        label = row.get("gold_label", "").strip()
        if label not in {"match", "not_match", "uncertain"}:
            raise ValueError(f"formal row {row.get('evaluation_id')} is not fully labeled")
        grouped[label].append(row)
    selected: list[dict[str, str]] = []
    for label, count in quotas.items():
        if len(grouped[label]) < count:
            raise ValueError(f"not enough {label} rows: need {count}, have {len(grouped[label])}")
        selected.extend(rng.sample(grouped[label], count))
    rng.shuffle(selected)
    return selected


def write_csv(path: Path, rows: list[dict[str, str]], kind: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = list(VISIBLE_FIELDS[kind] + ANNOTATION_FIELDS)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def build(
    output_dir: Path = OUTPUT_DIR,
    seed: str = SEED,
    exclude_formal_ids: set[str] | None = None,
) -> dict:
    sources = {
        "calibration_movie": EVAL_DIR / "calibration_movie_v1.csv",
        "calibration_person": EVAL_DIR / "calibration_person_v1.csv",
        "formal_movie": EVAL_DIR / "movie_pairs_v1.csv",
        "formal_person": EVAL_DIR / "person_pairs_v1.csv",
    }
    loaded = {name: read_csv(path) for name, path in sources.items()}
    if len(loaded["calibration_movie"]) != 10 or len(loaded["calibration_person"]) != 10:
        raise ValueError("calibration inputs must contain exactly 10 rows each")
    if len(loaded["formal_movie"]) != 100 or len(loaded["formal_person"]) != 100:
        raise ValueError("formal inputs must contain exactly 100 rows each")

    excluded = exclude_formal_ids or set()
    formal_movie_pool = [
        row for row in loaded["formal_movie"] if row["evaluation_id"] not in excluded
    ]
    formal_person_pool = [
        row for row in loaded["formal_person"] if row["evaluation_id"] not in excluded
    ]
    rng = random.Random(seed)
    formal_movie = stratified_sample(
        formal_movie_pool, {"match": 4, "not_match": 6, "uncertain": 0}, rng
    )
    formal_person = stratified_sample(
        formal_person_pool, {"match": 5, "not_match": 4, "uncertain": 1}, rng
    )
    outputs = {
        "calibration_movie_v1.csv": (blind_rows(loaded["calibration_movie"], "movie"), "movie"),
        "calibration_person_v1.csv": (blind_rows(loaded["calibration_person"], "person"), "person"),
        "formal_movie_v1.csv": (blind_rows(formal_movie, "movie"), "movie"),
        "formal_person_v1.csv": (blind_rows(formal_person, "person"), "person"),
    }
    for name, (rows, kind) in outputs.items():
        write_csv(output_dir / name, rows, kind)

    manifest = {
        "version": "round2-consistency-v1",
        "seed": seed,
        "excluded_formal_evaluation_ids": sorted(excluded),
        "source_sha256": {name: sha256(path) for name, path in sources.items()},
        "counts": {name: len(rows) for name, (rows, _) in outputs.items()},
        "formal_sample_evaluation_ids": {
            "movie": [row["evaluation_id"] for row in outputs["formal_movie_v1.csv"][0]],
            "person": [row["evaluation_id"] for row in outputs["formal_person_v1.csv"][0]],
        },
        "blinding": {
            "excluded": [
                "first-round gold_label", "first-round annotator", "first-round rationale",
                "system_score", "candidate_rank", "features", "sampling stratum",
            ]
        },
    }
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", default=str(OUTPUT_DIR))
    parser.add_argument("--seed", default=SEED)
    parser.add_argument("--exclude-manifest")
    args = parser.parse_args()
    output_dir = Path(args.output_dir)
    if not output_dir.is_absolute():
        output_dir = ROOT / output_dir
    excluded: set[str] = set()
    if args.exclude_manifest:
        manifest_path = Path(args.exclude_manifest)
        if not manifest_path.is_absolute():
            manifest_path = ROOT / manifest_path
        prior = json.loads(manifest_path.read_text(encoding="utf-8"))
        for ids in prior.get("formal_sample_evaluation_ids", {}).values():
            excluded.update(ids)
    manifest = build(output_dir, seed=args.seed, exclude_formal_ids=excluded)
    print(json.dumps(manifest["counts"], ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
