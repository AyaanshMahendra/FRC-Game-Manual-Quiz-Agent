# Workflow: `merge_and_audit`

## Purpose
Ingest all generated segment JSONs, deduplicate, apply optional manual patches (`audit_patch.json`), run strict structural/balance/spoiler/consistency/coverage audits, enforce the **stop gate**, and emit a single validated **master JSON** for explicit user approval before creating the Google Form.

## Matching Script
- `execution/merge_and_audit.py`

## Inputs
- `--questions-dir <path>` (default: `.tmp/questions`)
- `--patch-file <path>` (optional, default: `.tmp/questions/audit_patch.json` if present)
- `--output-master <path>` (default: `.tmp/master_evergreen_quiz.json`)
- `--output-report <path>` (default: `.tmp/audit_report.md`)

## Supported Input Formats
- **Canonical v2.0 envelope:** `{ "meta": {...}, "questions": [...] }` (inherits segment-level metadata if fields are omitted on a question).
- **Legacy v1.0 flat array:** `[ {...}, {...} ]`.

## Processing Steps
1. Discover and sort all segment `*.json` files alphabetically (ignoring `session_ledger.json`, `audit_patch.json`, and master outputs).
2. Merge and deduplicate strictly by `id`.
3. Apply optional `audit_patch.json`:
   - `delete_ids` first (list of question IDs to drop).
   - `update_patches` second (object keyed by question `id` with field overrides).
4. Validate every item:
   - Non-empty `prompt`, `>= 2` non-empty `options`, non-empty `correct_answers` with every key present in `options`.
   - Spoiler check (no rule IDs, track labels, or `update_source` leaked in `prompt`).
   - Forbidden `"All/None of the above"` option check.
   - `multi_select` prompt contains `"Select ALL that apply."`
   - Cross-segment near-duplicate prompt check (via `difflib.SequenceMatcher`).
   - Answer (A/B/C/D), difficulty, and question-type balance report.
   - Manual coverage matrix (sections, rule refs, subteam tags).
5. **Stop gate:** Skip invalid individual items and log them; halt (exit code `1`) if `0` valid questions remain or `> 10%` fail validation.
6. Write the combined **master JSON** and `.tmp/audit_report.md`, then pause for explicit user approval before running `create_google_form`.

## Example Usage
```powershell
python execution/merge_and_audit.py --questions-dir .tmp/questions --output-master .tmp/master_evergreen_quiz.json
```
