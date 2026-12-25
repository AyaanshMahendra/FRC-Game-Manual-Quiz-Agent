# Project Specifications — Game Manual Quiz Agent

> Status: **Approved** — Building workflows one piece at a time per `instructions.md`.

---

## 1. User Inputs
- **Two local FRC Game Manual PDFs:** current season year + previous season year (for cross-year evergreen diffing, excluding season-specific rules).
- **Quiz mode toggle:**
  - **Full Quiz (100 Qs):** 80 season-specific + 20 evergreen.
  - **Evergreen-Only Quiz (40 Qs):** 40 evergreen rules.
- **Optional inputs:**
  - Team Updates / Q&A export notes & metadata (`season_year`, `game_name`, `manual_version_or_tu`, `qa_export_date`).
  - Google Forms API credentials.
  - Form mode (`STUDY_MODE` or `CERTIFICATION_MODE`).
  - Optional filters (`track`, `segment`, `subteam`, `difficulty`).
- **Approval gate:** Explicit user approval after inspecting the combined master JSON before creating the Google Form.

---

## 2. Workflows
Each workflow will have a matching markdown file in `instructions/<name>.md` and a Python script in `execution/<name>.py`.

### 1. `split_manuals`
- **Files:** `instructions/split_manuals.md`, `execution/split_manuals.py`
- **Behavior:** Programmatically, losslessly slice both PDFs via Python (`pypdf`, `PyMuPDF`/`fitz`, or `pikepdf`) — no OCR or image rasterizing; preserve vector text, tables, colors, hyperlinks, and diagrams.
- **Chunk size:** **10–15 pages** per chunk (0-page overlap; 1 only if needed for cross-page context).
- **Boundary detection:**
  1. PDF bookmarks/outline (Level 1; Level 2 for oversized sections)
  2. Fallback to TOC text (pages 1–12, computing printed-vs-PDF page offset and verifying heading text on each start page)
  3. Fallback to fixed-size chunks
  - Group tiny 1–3 page adjacent sections.
- **Naming & verification:**
  - Format: `chunk_01_<Short_Section_Label>_p<start>-p<end>.pdf` (zero-padded, ASCII/underscores).
  - Assert every chunk opens cleanly with `> 0` pages and `sum(chunk_page_counts) == total_pages` (when `overlap=0`).
  - Output `split_manifest.csv` with columns: `chunk_number, filename, sections_included, pdf_page_start, pdf_page_end, printed_page_range, page_count`.

### 2. `diff_evergreen_rules`
- **Files:** `instructions/diff_evergreen_rules.md`, `execution/diff_evergreen_rules.py`
- **Behavior:** Compare current vs. previous year chunks to isolate substantive changes in **non-season-specific (evergreen)** rules (leading `*` + green markers), explicitly excluding season-specific (bold-blue) rules.
- **Output:** Structured diff summary used to prioritize evergreen quiz coverage.

### 3. `generate_questions`
- **Files:** `instructions/generate_questions.md`, `execution/generate_questions.py`
- **Execution model:** Generate JSONs **one chunk/segment per LLM call** (cap `<= 25–30` Qs/call to prevent truncation and attention drift). Never echo prior JSONs into context; track progress via a compact **Session Ledger** (`filename`, count, ID range, difficulty split, A/B/C/D distribution, subteams, `deferred_cross_refs`, uncovered rules).
- **Prioritization:**
  - Select the current season's most crucial game rules for the 80 season-specific Qs (Full mode).
  - Prioritize key evergreen rules + cross-year evergreen changes for the 20 (Full) or 40 (Evergreen-only) Qs.
- **Segment map** (replace `XX` with 2-digit year, e.g., `s26` / `S26-01-001`; sub-split `A`/`B` when `> 25` Qs):
  - **Evergreen:**
    - `EVG-01` (`evg_01_meta_glossary.json`, Sec 1 & 15)
    - `EVG-02` (`evg_02_q_g_game_safety.json`, Sec 6.7.1 `Q` & Sec 7 `G`)
    - `EVG-03` (`evg_03_r_construction.json`, Sec 8 `R`)
    - `EVG-04` (`evg_04_i_inspection.json`, Sec 9 `I`)
    - `EVG-05` (`evg_05_t_c_tournaments.json`, Sec 10 `T` & 13 `C`)
    - `EVG-06` (`evg_06_e_event_rules.json`, Sec 14 `E`)
  - **Season-Specific:**
    - `SEA-01` (`sXX_01_overview_arena.json`, Sec 4 & 5)
    - `SEA-02` (`sXX_02_scoring_q.json`, Sec 6 scoring/RP math/`Q`)
    - `SEA-03` (`sXX_03_g_gameplay.json`, Sec 7 `G`)
    - `SEA-04` (`sXX_04_r_construction.json`, Sec 8 `R`)
    - `SEA-05` (`sXX_05_i_t_c_e_events.json`, Sec 9–14 season deltas only)
    - `SEA-06` (`sXX_06_glossary_tu_qa.json`, Sec 15 season Glossary + Team Updates & Q&A)
- **Grounding & IDs:**
  - Zero memory contamination — strictly ground in the current chunk PDF (+ attached Team Updates/Q&A; yellow added / strikethrough deleted overrides base manual).
  - Log out-of-chunk rule refs in `deferred_cross_refs`.
  - Immutable unique IDs: `<PREFIX>-<SEGMENT_ID>-<3-DIGIT-SEQ>`.
  - Preserve ALL-CAPS Glossary terms and current manual wording verbatim.
- **Canonical v2.0 JSON envelope:**
  ```json
  {
    "meta": {
      "schema_version": "2.0",
      "season_year": "",
      "game_name": "",
      "track": "EVERGREEN | SEASON_SPECIFIC | FULL_BLENDED",
      "segment_id": "",
      "output_filename": "",
      "manual_version_or_tu": "",
      "qa_export_date": "",
      "pages_or_sections_covered": "",
      "rules_scanned": [],
      "rules_deferred_or_unverified": [],
      "question_count": 0
    },
    "questions": []
  }
  ```
- **Question object fields:**
  - **Shared:** `id`, `segment_id`, `section`, `rule_refs`, `subteam_tags`, `prompt`, `options` (`A–D`), `correct_answers` (array of keys), `explanation`, `deferred_cross_refs`, `source_quote_anchor` (verbatim 5–12 word phrase from PDF).
  - **Evergreen adds/sets:** `evergreen_status: "EVERGREEN"`, `question_type: "single_choice | multi_select | scenario_ruling"`, `difficulty: "core | applied | edge_case"`, `distractor_notes`, `future_season_watch`.
  - **Season-Specific adds/sets:** `rule_type: "SEASON_SPECIFIC | EVERGREEN_INTERACTION"`, `update_source: "BASE_MANUAL | TU## | QA##"`, `question_type: "single_choice | multi_select | score_math | referee_call"`, `difficulty: "foundation | applied | trap"`, `common_trap`.
- **Quality & balance targets:**
  - **Difficulty & test-density policy (medium-difficulty focus):** Default target is **medium difficulty (`applied`)** so each question compacts multiple crucial related rules (e.g., rule + exception, rule + Glossary term, or two interacting rules) into a single high-density scenario instead of single-fact recall. Keep the overall mix weighted toward `applied` (medium) while retaining smaller shares of `core`/`foundation` and `edge_case`/`trap` items where needed for calibration.
  - **Evergreen:** no lazy headline recall; `>= 65%` scenario-based (rule + Glossary / blue-box exception / 2 rules); ~60% `single_choice`, ~20% `multi_select`, ~20% `scenario_ruling`; target **medium-heavy** density (e.g., ~10–20% `core` / ~55–65% `applied` / ~20–25% `edge_case`); even A–D distribution; tags from `All-Hands`, `Drive-Team`, `Mechanical-CAD`, `Electrical-Controls`, `Inspection-Pit`, `Strategy-Scouting`, `Leadership-Safety`.
  - **Season-Specific:** multi-condition scenarios (clock, zone, bumpers, phase, defined terms); `>= 30%` `score_math` in `SEA-02` with arithmetic-mistake distractors; target **medium-heavy** density (e.g., ~15% `foundation` / ~55–60% `applied` / ~25–30% `trap`); same tags plus `Human-Player`, `Software-Auto`.
  - **All items:** `multi_select` prompts must include `"Select ALL that apply."`; no `"All/None of the above"` or length giveaways; no spoilers in `prompt` (no leaked rule refs, track, or update source).

### 4. `merge_and_audit`
- **Files:** `instructions/merge_and_audit.md`, `execution/merge_and_audit.py`
- **Behavior:**
  - Ingest all chunk JSONs (support v2.0 envelope with meta inheritance + legacy v1.0 flat arrays).
  - Sort alphabetically, deduplicate by `id`, and apply optional `audit_patch.json` (`delete_ids` first, then `update_patches` keyed by `id`).
- **Validation checks:**
  - Non-empty `prompt`, `>= 2` non-empty `options`, non-empty `correct_answers` with every key present in `options`.
  - A/B/C/D, difficulty, and question type balance.
  - Cross-segment deduplication.
  - Cross-rule consistency (Glossary terms, timers, points, TU/Q&A overrides).
  - Spoiler checks and manual coverage matrix.
- **Stop gate:** Skip invalid individual items and log them; halt if `0` valid questions remain or `> 10%` fail validation.
- **Output:** Combined **master JSON** — pause for explicit user approval before running `create_google_form`.

### 5. `create_google_form`
- **Files:** `instructions/create_google_form.md`, `execution/create_google_form.py`
- **Behavior:** Run **once after approval** via the **Google Forms API** (no incremental syncing).
- **Config flags:**
  - `STUDY_MODE` vs. `CERTIFICATION_MODE`
  - `GROUP_BY_MODE` (`SECTION | SEGMENT | NONE`)
  - `SHUFFLE_CHOICE_ORDER` (`YES | NO`, stripping `"A) "`/`"A. "` only when shuffling and keeping `isCorrect` intact)
  - `POINTS_BY_DIFFICULTY` (`core=1, foundation=1, applied=2, edge_case=3, trap=3`, default `1`)
  - Chunked API batching (~35 items/batch)
- **Intake block (before Q1 + Page Break):**
  - Required `Full Name` short answer.
  - `Primary Subteam / Role` dropdown (unique `subteam_tags` + `"Other"`).
  - Notice that checkbox items require selecting ALL exact correct answers for credit.
- **Item rules:**
  - Add page breaks per group (`GROUP_BY_MODE`).
  - Map `multi_select` (or `> 1` `correct_answers`) → Checkbox; others → Multiple Choice.
  - Mark all items required with `setPoints` / grading keys.
  - Title: `[ID] <prompt>` (append `(Select ALL that apply)` for checkbox if absent).
  - Help text: `Difficulty: <difficulty> | Subteams: <tags>` only — no rule refs, track, `update_source`, `segment_id`, or `source_quote_anchor`.
  - Strip stray Markdown `**bold**` and backticks while preserving leading `*` on evergreen rule IDs (e.g., `*R501`).
- **Feedback (both correct `"Correct. "` and incorrect `"Review needed. "`):**
  - `Rules:` (`rule_refs` + non-base `update_source` + status/type)
  - `Why:` (`explanation`)
  - `Common Trap:` (`common_trap` or `distractor_notes`)
  - `Manual Search Anchor:` (`source_quote_anchor`)
  - `Next Season Watch:` (`future_season_watch`)
  - Truncate cleanly with `"..."` if exceeding Google Forms text limits.
- **Deliverables:** Form ID, Edit URL, Published Responder URL, and a manual Settings checklist (collect email addresses, limit to 1 response for `CERTIFICATION_MODE`, grade release timing, respondent visibility toggles, shuffle option spot-check, optional response Sheet link).

---

## 3. Tools & Integrations
- **Python PDF library:** `pypdf` (lossless slicing) and `PyMuPDF` (`pymupdf` / `fitz`, RGB color span extraction).
- **LLM provider:** Gemini API (`GEMINI_API_KEY` in gitignored `.env`, created in Google AI Studio) for standalone script execution — **or** the assistant can act directly as the LLM in-session to generate the chunk JSONs and prioritize evergreen diffs without requiring an API key right away.
- **Google Forms API:** Creating graded forms programmatically (note: confirm **OAuth 2.0 credentials** vs. API key requirements since creating graded Forms typically requires OAuth; store all secrets in gitignored `.env` / credential files).

---

## 4. Expected Outputs
- Chunk PDFs + `split_manifest.csv`.
- Evergreen diff report.
- Per-chunk JSON files and optional `audit_patch.json`.
- One validated, combined **master JSON** file (delivered before approval).
- Post-approval: functioning auto-graded **Google Form** (Form ID, Edit URL, Published Responder URL) + manual Settings checklist.

---

## 5. Data Storage
- **Source manuals:** Stored locally (gitignored).
- **Test/intermediate data:** `.tmp/` (chunk PDFs, CSV manifests, diff outputs, chunk JSONs, audit logs) and local JSON output directory.
- **Live data:** Google Form (with optional linked Google Sheet for quiz responses).

---

## 6. Deployment
- Local-first workflow: user places both PDFs locally, receives the combined master JSON, approves it, and triggers one-shot Google Form generation.

---

## 7. Definition of Done (v1)
- Vertically integrated local system that can:
  1. Ingest 2 local Game Manual PDFs + quiz mode toggle.
  2. Split both into 10–15 page lossless chunks with `split_manifest.csv`.
  3. Diff non-season-specific (evergreen) rule changes.
  4. Identify the current year's key game aspects.
  5. Generate **40 evergreen** OR **100 full** (80 season-specific / 20 evergreen) chunk JSONs.
  6. Audit and combine them into one validated master JSON & deliver for review.
  7. After explicit user approval, create a working auto-graded Google Form via the Google Forms API.
- `.gitignore` is created and excludes secrets, PDFs, `.tmp/`, generated chunks, and Python venv/cache files.
