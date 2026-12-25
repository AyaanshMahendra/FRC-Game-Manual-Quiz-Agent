"""Merge, patch, audit, and validate FRC quiz segment JSONs into one master JSON.

Supports canonical v2.0 envelopes (with meta inheritance) and legacy v1.0 flat
arrays. Enforces the project_specs.md stop gate: skip invalid individual items
and log them; halt if 0 valid questions remain or >10% fail validation.
"""

from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

IGNORED_FILENAMES = {
    "session_ledger.json",
    "audit_patch.json",
}

SPOILER_RE = re.compile(
    r"\b(?:\*?[GQRITCE]\d{3}|SEASON_SPECIFIC|EVERGREEN_INTERACTION|TU\d{2}|QA\d{2})\b"
)
FORBIDDEN_OPTION_RE = re.compile(r"\b(?:all|none)\s+of\s+the\s+above\b", re.IGNORECASE)


def _norm_prompt(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9\s]", " ", text.lower())).strip()


def load_segment_questions(questions_dir: Path) -> Tuple[List[dict], List[dict], List[str]]:
    """Load and merge all segment JSON files (v2.0 envelope or v1.0 flat array)."""
    if not questions_dir.is_dir():
        raise FileNotFoundError(f"Questions directory not found: {questions_dir}")

    files = sorted(
        p
        for p in questions_dir.glob("*.json")
        if p.name not in IGNORED_FILENAMES and not p.name.startswith("master_")
    )
    if not files:
        raise FileNotFoundError(f"No segment JSON files found in {questions_dir}")

    loaded: List[dict] = []
    source_metas: List[dict] = []
    warnings: List[str] = []

    for fpath in files:
        raw = json.loads(fpath.read_text(encoding="utf-8"))
        if isinstance(raw, list):
            # Legacy v1.0 flat array
            meta = {"schema_version": "1.0", "output_filename": fpath.name, "track": "UNKNOWN"}
            source_metas.append(meta)
            for item in raw:
                if isinstance(item, dict):
                    loaded.append(dict(item))
        elif isinstance(raw, dict) and isinstance(raw.get("questions"), list):
            meta = raw.get("meta", {}) if isinstance(raw.get("meta"), dict) else {}
            source_metas.append(meta)
            for item in raw["questions"]:
                if not isinstance(item, dict):
                    warnings.append(f"{fpath.name}: skipped non-object question entry.")
                    continue
                q = dict(item)
                # Inherit segment meta defaults when absent on the question
                if "segment_id" not in q and meta.get("segment_id"):
                    q["segment_id"] = meta["segment_id"]
                if "evergreen_status" not in q and meta.get("track") == "EVERGREEN":
                    q["evergreen_status"] = "EVERGREEN"
                loaded.append(q)
        else:
            warnings.append(f"{fpath.name}: unrecognized JSON structure; skipped.")

    return loaded, source_metas, warnings


def deduplicate_by_id(questions: Sequence[dict]) -> Tuple[List[dict], List[str]]:
    seen = set()
    unique: List[dict] = []
    dupes: List[str] = []
    for q in questions:
        qid = str(q.get("id", "")).strip()
        if qid and qid in seen:
            dupes.append(qid)
            continue
        if qid:
            seen.add(qid)
        unique.append(q)
    return unique, dupes


def apply_audit_patch(
    questions: List[dict],
    patch_file: Optional[Path],
) -> Tuple[List[dict], dict]:
    """Apply optional audit_patch.json: delete_ids first, then update_patches."""
    stats = {"applied": False, "deleted": [], "updated": []}
    if not patch_file or not patch_file.is_file():
        return questions, stats

    patch = json.loads(patch_file.read_text(encoding="utf-8"))
    delete_ids = set(patch.get("delete_ids", []))
    update_patches = patch.get("update_patches", {}) or {}

    kept: List[dict] = []
    for q in questions:
        qid = str(q.get("id", ""))
        if qid in delete_ids:
            stats["deleted"].append(qid)
            continue
        if qid in update_patches and isinstance(update_patches[qid], dict):
            updated_q = dict(q)
            updated_q.update(update_patches[qid])
            kept.append(updated_q)
            stats["updated"].append(qid)
        else:
            kept.append(q)

    stats["applied"] = True
    return kept, stats


def validate_question(q: dict, idx: int) -> List[str]:
    qid = str(q.get("id", f"<idx:{idx}>")).strip() or f"<idx:{idx}>"
    errs: List[str] = []

    prompt = str(q.get("prompt", "")).strip()
    if not prompt:
        errs.append("empty prompt")
    elif SPOILER_RE.search(prompt):
        errs.append(f"spoiler leaked in prompt: {SPOILER_RE.findall(prompt)}")

    options = q.get("options")
    if not isinstance(options, dict) or len(options) < 2:
        errs.append("options must be a dict with >=2 entries")
    else:
        for k, v in options.items():
            vs = str(v).strip()
            if not vs:
                errs.append(f"option {k} is empty")
            elif FORBIDDEN_OPTION_RE.search(vs):
                errs.append(f"option {k} uses forbidden 'all/none of the above'")

    correct = q.get("correct_answers")
    if not isinstance(correct, list) or not correct:
        errs.append("correct_answers must be a non-empty list")
    elif isinstance(options, dict):
        missing = [k for k in correct if k not in options]
        if missing:
            errs.append(f"correct_answers not in options: {missing}")

    if q.get("question_type") == "multi_select":
        if "select all that apply" not in prompt.lower():
            errs.append("multi_select prompt missing 'Select ALL that apply.'")

    if not str(q.get("explanation", "")).strip():
        errs.append("empty explanation")

    return errs


def find_near_duplicate_prompts(
    questions: Sequence[dict],
    threshold: float = 0.85,
) -> List[Tuple[str, str, float]]:
    normed = [(str(q.get("id", "")), _norm_prompt(str(q.get("prompt", "")))) for q in questions]
    dupes: List[Tuple[str, str, float]] = []
    for i in range(len(normed)):
        id_a, text_a = normed[i]
        if not text_a:
            continue
        for j in range(i + 1, len(normed)):
            id_b, text_b = normed[j]
            if not text_b:
                continue
            ratio = difflib.SequenceMatcher(None, text_a, text_b).ratio()
            if ratio >= threshold:
                dupes.append((id_a, id_b, round(ratio, 3)))
    return dupes


def build_coverage_matrix(questions: Sequence[dict]) -> dict:
    by_segment: Dict[str, int] = Counter()
    by_section: Dict[str, int] = Counter()
    rules_covered = set()
    deferred_refs = set()
    subteams: Dict[str, int] = Counter()
    diff_counts: Dict[str, int] = Counter()
    type_counts: Dict[str, int] = Counter()
    answer_counts: Dict[str, int] = Counter()
    rules_to_ids: Dict[str, List[str]] = defaultdict(list)

    for q in questions:
        qid = str(q.get("id", ""))
        by_segment[str(q.get("segment_id", "UNKNOWN"))] += 1
        by_section[str(q.get("section", "UNKNOWN"))] += 1
        for r in q.get("rule_refs", []) or []:
            rules_covered.add(str(r))
            rules_to_ids[str(r)].append(qid)
        for d in q.get("deferred_cross_refs", []) or []:
            deferred_refs.add(str(d))
        for t in q.get("subteam_tags", []) or []:
            subteams[str(t)] += 1
        diff_counts[str(q.get("difficulty", "UNKNOWN"))] += 1
        type_counts[str(q.get("question_type", "UNKNOWN"))] += 1
        for a in q.get("correct_answers", []) or []:
            answer_counts[str(a)] += 1

    # Check if any deferred cross-ref was actually covered in another segment
    resolved_cross_refs = sorted(deferred_refs & rules_covered)
    still_deferred = sorted(deferred_refs - rules_covered)

    return {
        "by_segment": dict(sorted(by_segment.items())),
        "by_section": dict(sorted(by_section.items())),
        "unique_rules_covered_count": len(rules_covered),
        "unique_rules_covered": sorted(rules_covered),
        "subteam_tag_counts": dict(sorted(subteams.items())),
        "difficulty_counts": dict(sorted(diff_counts.items())),
        "question_type_counts": dict(sorted(type_counts.items())),
        "answer_key_counts": dict(sorted(answer_counts.items())),
        "resolved_cross_refs": resolved_cross_refs,
        "still_deferred_cross_refs": still_deferred,
    }


def render_audit_markdown(
    master_meta: dict,
    coverage: dict,
    invalid_items: List[dict],
    duplicate_ids: List[str],
    near_dupes: List[Tuple[str, str, float]],
    patch_stats: dict,
    warnings: List[str],
) -> str:
    total = master_meta["question_count"]
    lines = [
        "# Master Quiz Audit Report",
        "",
        f"- Generated: `{master_meta['generated_at']}`",
        f"- Track: `{master_meta['track']}` | Season: `{master_meta['season_year']} {master_meta['game_name']}` ({master_meta['manual_version_or_tu']})",
        f"- Valid questions in master JSON: **{total}**",
        f"- Invalid items skipped: **{len(invalid_items)}**",
        f"- Duplicate IDs dropped: **{len(duplicate_ids)}**",
        f"- Near-duplicate prompt pairs (`>=0.85`): **{len(near_dupes)}**",
        f"- Audit patch applied: `{patch_stats['applied']}` (deleted={len(patch_stats['deleted'])}, updated={len(patch_stats['updated'])})",
        "",
        "## Balance Summary",
        f"- **Difficulty:** `{coverage['difficulty_counts']}`",
        f"- **Question Types:** `{coverage['question_type_counts']}`",
        f"- **Answer Keys (A–D):** `{coverage['answer_key_counts']}`",
        f"- **Subteam Tags:** `{coverage['subteam_tag_counts']}`",
        "",
        "## Coverage Matrix",
        f"- **Unique rules/terms covered:** **{coverage['unique_rules_covered_count']}**",
        f"- **By Segment:** `{coverage['by_segment']}`",
        f"- **By Section:** `{coverage['by_section']}`",
        f"- **Cross-refs resolved in other segments:** `{coverage['resolved_cross_refs']}`",
        f"- **Cross-refs still outside evergreen quiz scope:** `{coverage['still_deferred_cross_refs']}`",
        "",
    ]

    if near_dupes:
        lines.append("## Near-Duplicate Prompt Warnings")
        for a, b, ratio in near_dupes:
            lines.append(f"- `{a}` ↔ `{b}` (similarity `{ratio}`)")
        lines.append("")

    if invalid_items:
        lines.append("## Invalid Items Skipped")
        for item in invalid_items:
            lines.append(f"- `{item['id']}`: {', '.join(item['errors'])}")
        lines.append("")

    if warnings:
        lines.append("## Loader Warnings")
        for w in warnings:
            lines.append(f"- {w}")
        lines.append("")

    lines.extend(
        [
            "## Approval Gate",
            "- Status: **PASS — Awaiting explicit user approval before running `create_google_form`.**",
            "",
        ]
    )
    return "\n".join(lines)


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Merge and audit quiz segment JSONs into one master JSON."
    )
    parser.add_argument("--questions-dir", type=Path, default=Path(".tmp/questions"))
    parser.add_argument(
        "--patch-file",
        type=Path,
        default=Path(".tmp/questions/audit_patch.json"),
    )
    parser.add_argument(
        "--output-master",
        type=Path,
        default=Path(".tmp/master_evergreen_quiz.json"),
    )
    parser.add_argument(
        "--output-report",
        type=Path,
        default=Path(".tmp/audit_report.md"),
    )
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    loaded, source_metas, warnings = load_segment_questions(args.questions_dir)
    deduped, duplicate_ids = deduplicate_by_id(loaded)
    patched, patch_stats = apply_audit_patch(deduped, args.patch_file)

    valid_questions: List[dict] = []
    invalid_items: List[dict] = []
    for idx, q in enumerate(patched, start=1):
        errs = validate_question(q, idx)
        if errs:
            invalid_items.append({"id": str(q.get("id", f"<idx:{idx}>")), "errors": errs})
        else:
            valid_questions.append(q)

    # Sort deterministically by question ID
    valid_questions.sort(key=lambda item: str(item.get("id", "")))

    total_checked = len(valid_questions) + len(invalid_items)
    fail_rate = (len(invalid_items) / total_checked) if total_checked else 1.0

    # Stop gate: halt if 0 valid OR >10% fail validation
    if len(valid_questions) == 0 or fail_rate > 0.10:
        print(
            f"STOP GATE TRIGGERED: valid={len(valid_questions)}, "
            f"invalid={len(invalid_items)} ({fail_rate:.1%} failure rate).",
            file=sys.stderr,
        )
        for item in invalid_items:
            print(f" - {item['id']}: {', '.join(item['errors'])}", file=sys.stderr)
        return 1

    near_dupes = find_near_duplicate_prompts(valid_questions)
    coverage = build_coverage_matrix(valid_questions)

    first_meta = source_metas[0] if source_metas else {}
    tracks = {m.get("track") for m in source_metas if m.get("track")}
    track_label = next(iter(tracks)) if len(tracks) == 1 else "FULL_BLENDED"

    master_meta = {
        "schema_version": "2.0",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "season_year": first_meta.get("season_year", "2026"),
        "game_name": first_meta.get("game_name", "REBUILT"),
        "track": track_label,
        "manual_version_or_tu": first_meta.get("manual_version_or_tu", ""),
        "source_segments": [m.get("segment_id") for m in source_metas if m.get("segment_id")],
        "source_files": [m.get("output_filename") for m in source_metas if m.get("output_filename")],
        "question_count": len(valid_questions),
        "invalid_skipped_count": len(invalid_items),
        "duplicate_ids_dropped": duplicate_ids,
        "approval_status": "AWAITING_USER_APPROVAL",
    }

    master_payload = {
        "meta": master_meta,
        "coverage": coverage,
        "questions": valid_questions,
    }

    args.output_master.parent.mkdir(parents=True, exist_ok=True)
    args.output_master.write_text(json.dumps(master_payload, indent=2), encoding="utf-8")

    args.output_report.parent.mkdir(parents=True, exist_ok=True)
    args.output_report.write_text(
        render_audit_markdown(
            master_meta=master_meta,
            coverage=coverage,
            invalid_items=invalid_items,
            duplicate_ids=duplicate_ids,
            near_dupes=near_dupes,
            patch_stats=patch_stats,
            warnings=warnings,
        ),
        encoding="utf-8",
    )

    print(
        f"MERGE & AUDIT PASSED: valid={len(valid_questions)}, "
        f"invalid_skipped={len(invalid_items)}, dupes={len(duplicate_ids)}, "
        f"near_dupes={len(near_dupes)}"
    )
    print(f"Rules covered: {coverage['unique_rules_covered_count']}")
    print(f"Master JSON: {args.output_master}")
    print(f"Audit Report: {args.output_report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
