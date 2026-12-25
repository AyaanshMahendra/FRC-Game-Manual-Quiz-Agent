# Workflow: `generate_questions`

## Purpose
Generate high-density, strictly grounded FRC quiz questions **one segment at a time** (capped at `<= 25–30` Qs per call) in canonical **v2.0 JSON envelope** format, tracking progress in a compact **Session Ledger** (`.tmp/questions/session_ledger.json`) so prior JSONs are never echoed back into context.

Supports two execution modes:
1. **In-session LLM mode (default when no API key is set):** The script prepares segment briefs from `.tmp/chunks/current/` + `.tmp/evergreen_diff.json`, validates each generated segment JSON, and updates the Session Ledger.
2. **Standalone Gemini API mode:** Uses `GEMINI_API_KEY` from `.env` (optional; not required for in-session mode).

## Matching Script
- `execution/generate_questions.py`

## Evergreen-Only Mode Allocation (40 Qs Total)
| Segment | Output Filename | Sections | Target Qs |
| :--- | :--- | :--- | :---: |
| `EVG-01` | `evg_01_meta_glossary.json` | Sec 1 & 15 | 5 |
| `EVG-02` | `evg_02_q_g_game_safety.json` | Sec 6.7.1 `Q` & Sec 7 `G` | 10 |
| `EVG-03` | `evg_03_r_construction.json` | Sec 8 `R` | 11 |
| `EVG-04` | `evg_04_i_inspection.json` | Sec 9 `I` | 4 |
| `EVG-05` | `evg_05_t_c_tournaments.json` | Sec 10 `T` & 13 `C` | 6 |
| `EVG-06` | `evg_06_e_event_rules.json` | Sec 14 `E` | 4 |
| **Total** | | | **40** |

## Quality & Balance Targets (Medium-Difficulty High Test Density)
- **Difficulty mix (medium-heavy):** ~15–20% `core` (6–8 Qs), ~55–65% `applied` (22–26 Qs), ~20–25% `edge_case` (8–10 Qs).
- **Question types:** ~60% `single_choice` (24 Qs), ~20% `multi_select` (8 Qs), ~20% `scenario_ruling` (8 Qs).
- **Scenario density:** `>= 65%` scenario-based, compacting multiple crucial rules (rule + exception, rule + Glossary term, or two interacting rules) into a single question.
- **No spoilers in `prompt`:** Do not leak rule IDs, track, or update source inside `prompt`.
- **`multi_select` prompt rule:** Must include `"Select ALL that apply."`
- **Answer distribution:** Even A / B / C / D balance across correct answers.
- **Grounding:** Every item includes `source_quote_anchor` (verbatim 5–12 word phrase from the 2026 PDF).
- **Subteam tags:** Allowed values: `All-Hands`, `Drive-Team`, `Mechanical-CAD`, `Electrical-Controls`, `Inspection-Pit`, `Strategy-Scouting`, `Leadership-Safety`.

## Example Usage
```powershell
# Update ledger & validate all generated segment JSONs
python execution/generate_questions.py --mode ledger --questions-dir .tmp/questions

# Validate a single segment JSON
python execution/generate_questions.py --mode validate --file .tmp/questions/evg_01_meta_glossary.json
```
