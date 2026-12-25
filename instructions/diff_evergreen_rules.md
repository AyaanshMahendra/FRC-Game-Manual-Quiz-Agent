# Workflow: `diff_evergreen_rules`

## Purpose
Compare the **current season** vs. **previous season** FRC Game Manual chunks to isolate substantive changes in **non-season-specific (evergreen)** rules while accurately excluding season-specific rules using **deterministic Python extraction + RGB color span detection (`PyMuPDF` / `fitz`)**.

This implements the first stage of the **Hybrid approach**:
1. Deterministic Python (`fitz`) extracts every rule ID, rule title, full rule body, and the RGB color of the rule ID/title span to classify each rule as `evergreen` (green), `season_specific` (bold-blue), or `unclassified`.
2. Python diffs **evergreen** rules across years (`added`, `removed`, `modified`, `unchanged`) and outputs structured JSON + Markdown reports.
3. Only the **changed / priority** evergreen rules are then passed to an LLM for semantic significance ranking (avoiding sending 330 full PDF pages).

## Matching Script
- `execution/diff_evergreen_rules.py`

## Inputs
- `--current-dir <path>` (default: `.tmp/chunks/current`)
- `--previous-dir <path>` (default: `.tmp/chunks/previous`)
- `--output-json <path>` (default: `.tmp/evergreen_diff.json`)
- `--output-md <path>` (default: `.tmp/evergreen_diff.md`)
- Optional `--include-unchanged` flag to include unchanged evergreen rule bodies in the JSON output.

## Color & Rule Classification Rules
- Each rule begins at a line matching `^[GQRITCE]\d{3}\b` (with optional `*` before the title, e.g., `R101 *ROBOT PERIMETER must be fixed.`).
- Using `PyMuPDF` span dictionaries (`page.get_text("dict")`), inspect the RGB color of the rule ID span:
  - **Green-dominant** (e.g., `G > R + 20` and `G > B + 20`) → `evergreen`
  - **Blue-dominant** (e.g., `B > R + 20` and `B > G + 20`) → `season_specific` (excluded from evergreen diff)
  - Otherwise → `unclassified` (logged in report summary for spot-checking)
- Both exact color hex codes observed in each manual are recorded in the report metadata for transparency.

## Outputs
- `.tmp/evergreen_diff.json`:
  - `meta`: counts by year & classification, color histograms, timestamp
  - `summary`: `added_count`, `removed_count`, `modified_count`, `unchanged_count`, `excluded_season_specific_current`, `excluded_season_specific_previous`
  - `added`, `removed`, `modified` (with `similarity_ratio`, `diff_lines`, `previous_text`, `current_text`, `chunk_file`, `page`, `rule_id_color_hex`)
  - Optional `unchanged` list
- `.tmp/evergreen_diff.md`: concise human- & LLM-ready Markdown summary of changed evergreen rules ready for prioritization.

## Example Usage
```powershell
python execution/diff_evergreen_rules.py --current-dir ".tmp/chunks/current" --previous-dir ".tmp/chunks/previous"
```

## Dependencies
- `PyMuPDF` (`pip install pymupdf`)
