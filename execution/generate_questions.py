"""Segment validator, Session Ledger manager, and optional Gemini runner.

Enforces the canonical v2.0 JSON envelope and quality checks defined in
project_specs.md for chunk-by-chunk FRC quiz generation.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

EVERGREEN_SEGMENTS = [
    ("EVG-01", "evg_01_meta_glossary.json", "Sec 1 & 15", 5),
    ("EVG-02", "evg_02_q_g_game_safety.json", "Sec 6.7.1 Q & Sec 7 G", 10),
    ("EVG-03", "evg_03_r_construction.json", "Sec 8 R", 11),
    ("EVG-04", "evg_04_i_inspection.json", "Sec 9 I", 4),
    ("EVG-05", "evg_05_t_c_tournaments.json", "Sec 10 T & 13 C", 6),
    ("EVG-06", "evg_06_e_event_rules.json", "Sec 14 E", 4),
]

ALLOWED_EVG_SUBTEAMS = {
    "All-Hands",
    "Drive-Team",
    "Mechanical-CAD",
    "Electrical-Controls",
    "Inspection-Pit",
    "Strategy-Scouting",
    "Leadership-Safety",
}

ALLOWED_EVG_TYPES = {"single_choice", "multi_select", "scenario_ruling"}
ALLOWED_EVG_DIFF = {"core", "applied", "edge_case"}
RULE_ID_IN_PROMPT_RE = re.compile(r"\b\*?[GQRITCE]\d{3}\b")
FORBIDDEN_OPTION_RE = re.compile(r"\b(?:all|none)\s+of\s+the\s+above\b", re.IGNORECASE)


def validate_segment_data(data: dict, expected_filename: Optional[str] = None) -> List[str]:
    """Return a list of validation errors (empty list == valid)."""
    errors: List[str] = []
    if not isinstance(data, dict):
        return ["Top-level JSON must be an object with 'meta' and 'questions'."]
    meta = data.get("meta")
    questions = data.get("questions")
    if not isinstance(meta, dict):
        errors.append("Missing or invalid 'meta' object.")
        return errors
    if not isinstance(questions, list):
        errors.append("Missing or invalid 'questions' array.")
        return errors

    if meta.get("schema_version") != "2.0":
        errors.append(f"Expected meta.schema_version='2.0', got {meta.get('schema_version')!r}.")
    if meta.get("question_count") != len(questions):
        errors.append(
            f"meta.question_count ({meta.get('question_count')}) != len(questions) ({len(questions)})."
        )
    if expected_filename and meta.get("output_filename") != expected_filename:
        errors.append(
            f"meta.output_filename ({meta.get('output_filename')!r}) != {expected_filename!r}."
        )

    seen_ids = set()
    track = meta.get("track", "EVERGREEN")

    for idx, q in enumerate(questions, start=1):
        qid = q.get("id", f"<missing#{idx}>")
        if qid in seen_ids:
            errors.append(f"Duplicate id: {qid}")
        seen_ids.add(qid)

        prompt = str(q.get("prompt", "")).strip()
        if not prompt:
            errors.append(f"{qid}: empty prompt.")
        if RULE_ID_IN_PROMPT_RE.search(prompt):
            errors.append(f"{qid}: spoiler rule ID leaked in prompt.")

        options = q.get("options")
        if not isinstance(options, dict) or len(options) < 2:
            errors.append(f"{qid}: options must be a dict with >=2 keys.")
            continue
        for k, v in options.items():
            if not str(v).strip():
                errors.append(f"{qid}: option {k} is empty.")
            if FORBIDDEN_OPTION_RE.search(str(v)):
                errors.append(f"{qid}: option {k} contains forbidden 'all/none of the above'.")

        correct = q.get("correct_answers")
        if not isinstance(correct, list) or not correct:
            errors.append(f"{qid}: correct_answers must be a non-empty list.")
        else:
            for k in correct:
                if k not in options:
                    errors.append(f"{qid}: correct_answer {k!r} not in options keys.")

        qtype = q.get("question_type")
        if track == "EVERGREEN":
            if q.get("evergreen_status") != "EVERGREEN":
                errors.append(f"{qid}: evergreen_status must be 'EVERGREEN'.")
            if qtype not in ALLOWED_EVG_TYPES:
                errors.append(f"{qid}: invalid question_type {qtype!r}.")
            if q.get("difficulty") not in ALLOWED_EVG_DIFF:
                errors.append(f"{qid}: invalid difficulty {q.get('difficulty')!r}.")
            tags = q.get("subteam_tags", [])
            if not tags or any(t not in ALLOWED_EVG_SUBTEAMS for t in tags):
                errors.append(f"{qid}: invalid subteam_tags {tags!r}.")
            for req_field in ("distractor_notes", "future_season_watch"):
                if not str(q.get(req_field, "")).strip():
                    errors.append(f"{qid}: missing {req_field}.")

        if qtype == "multi_select" and "select all that apply" not in prompt.lower():
            errors.append(f"{qid}: multi_select prompt must include 'Select ALL that apply.'")
        if qtype == "multi_select" and isinstance(correct, list) and len(correct) < 2:
            errors.append(f"{qid}: multi_select should have >=2 correct_answers.")
        if qtype in ("single_choice", "scenario_ruling") and isinstance(correct, list) and len(correct) != 1:
            errors.append(f"{qid}: {qtype} must have exactly 1 correct_answer.")

        anchor = str(q.get("source_quote_anchor", "")).strip()
        word_count = len(anchor.split())
        if not (4 <= word_count <= 14):
            errors.append(
                f"{qid}: source_quote_anchor should be ~5-12 words (got {word_count}: {anchor!r})."
            )

        if not str(q.get("explanation", "")).strip():
            errors.append(f"{qid}: missing explanation.")
        if not isinstance(q.get("rule_refs"), list) or not q.get("rule_refs"):
            errors.append(f"{qid}: rule_refs must be a non-empty list.")
        if not isinstance(q.get("deferred_cross_refs"), list):
            errors.append(f"{qid}: deferred_cross_refs must be a list.")

    return errors


def build_session_ledger(questions_dir: Path) -> Tuple[dict, List[str]]:
    """Scan segment JSONs in questions_dir and emit a compact Session Ledger."""
    files = sorted(
        p for p in questions_dir.glob("*.json") if p.name != "session_ledger.json"
    )
    all_errors: List[str] = []
    entries = []
    total_q = 0
    global_diff: Counter = Counter()
    global_types: Counter = Counter()
    global_answers: Counter = Counter()
    global_subteams: Counter = Counter()
    global_deferred: List[str] = []

    for fpath in files:
        data = json.loads(fpath.read_text(encoding="utf-8"))
        errs = validate_segment_data(data, expected_filename=fpath.name)
        all_errors.extend([f"{fpath.name}: {e}" for e in errs])

        qs = data.get("questions", [])
        ids = [q.get("id", "") for q in qs]
        diff_c = Counter(q.get("difficulty", "") for q in qs)
        type_c = Counter(q.get("question_type", "") for q in qs)
        ans_c = Counter(k for q in qs for k in q.get("correct_answers", []))
        st_c = Counter(t for q in qs for t in q.get("subteam_tags", []))
        deferred = sorted({d for q in qs for d in q.get("deferred_cross_refs", [])})

        total_q += len(qs)
        global_diff.update(diff_c)
        global_types.update(type_c)
        global_answers.update(ans_c)
        global_subteams.update(st_c)
        global_deferred.extend(deferred)

        entries.append(
            {
                "filename": fpath.name,
                "segment_id": data.get("meta", {}).get("segment_id"),
                "count": len(qs),
                "id_range": f"{ids[0]} .. {ids[-1]}" if ids else "",
                "difficulty_split": dict(diff_c),
                "type_split": dict(type_c),
                "answer_distribution": dict(sorted(ans_c.items())),
                "subteams": dict(st_c),
                "deferred_cross_refs": deferred,
                "rules_deferred_or_unverified": data.get("meta", {}).get(
                    "rules_deferred_or_unverified", []
                ),
            }
        )

    ledger = {
        "total_segments": len(entries),
        "total_questions": total_q,
        "global_difficulty_split": dict(global_diff),
        "global_type_split": dict(global_types),
        "global_answer_distribution": dict(sorted(global_answers.items())),
        "global_subteam_counts": dict(global_subteams),
        "all_deferred_cross_refs": sorted(set(global_deferred)),
        "segments": entries,
        "validation_error_count": len(all_errors),
    }

    ledger_path = questions_dir / "session_ledger.json"
    ledger_path.write_text(json.dumps(ledger, indent=2), encoding="utf-8")
    return ledger, all_errors


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Validate segment JSONs and build the Session Ledger."
    )
    parser.add_argument(
        "--mode",
        choices=("validate", "ledger"),
        default="ledger",
        help="validate a single --file or rebuild session_ledger.json for --questions-dir.",
    )
    parser.add_argument("--file", type=Path, help="Segment JSON file for --mode validate.")
    parser.add_argument(
        "--questions-dir",
        type=Path,
        default=Path(".tmp/questions"),
        help="Directory holding segment JSON files.",
    )
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    if args.mode == "validate":
        if not args.file or not args.file.is_file():
            print("ERROR: Provide an existing --file for --mode validate.", file=sys.stderr)
            return 1
        data = json.loads(args.file.read_text(encoding="utf-8"))
        errs = validate_segment_data(data, expected_filename=args.file.name)
        if errs:
            print(f"INVALID ({len(errs)} errors) in {args.file.name}:")
            for e in errs:
                print(" -", e)
            return 1
        print(f"VALID: {args.file.name} ({len(data.get('questions', []))} questions)")
        return 0

    args.questions_dir.mkdir(parents=True, exist_ok=True)
    ledger, errs = build_session_ledger(args.questions_dir)
    print(
        f"Ledger rebuilt: segments={ledger['total_segments']}, "
        f"total_questions={ledger['total_questions']}, "
        f"errors={ledger['validation_error_count']}"
    )
    print("Difficulty:", ledger["global_difficulty_split"])
    print("Types:", ledger["global_type_split"])
    print("Answers:", ledger["global_answer_distribution"])
    if errs:
        print("ERRORS:")
        for e in errs:
            print(" -", e)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
