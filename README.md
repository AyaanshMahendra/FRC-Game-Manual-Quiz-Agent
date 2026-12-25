# FRC Game Manual Quiz Agent

An agent-driven Python pipeline that turns official **FIRST® Robotics Competition (FRC) Game Manual PDFs** into validated, high-density, auto-graded **Google Forms** quizzes — with exact rule citations, cross-year evergreen rule diffs, and zero hallucinated rule references.

---

## Features

- **Lossless PDF Chunking:** Splits current and previous season Game Manuals into 10–15 page chunks using embedded bookmarks/outline (falling back to TOC detection, then fixed-size slices) while preserving vector text, colors, tables, links, and diagrams.
- **Color-Aware Evergreen Diffing (Hybrid):** Uses `PyMuPDF` RGB color span detection to isolate **evergreen** rules (`#00b050` green) and exclude **season-specific** rules (`#0083ae` / `#0080a9` blue), generating exact cross-year diffs so the LLM only spends effort judging meaningful changes.
- **Two Quiz Modes:**
  - **Evergreen-Only Quiz (40 Qs):** High-density coverage of rules that carry across seasons (`EVG-01`–`EVG-06`).
  - **Full Quiz (100 Qs):** 80 season-specific rules + 20 evergreen rules.
- **Medium-Difficulty High Test Density:** Targets applied scenario-based questions that compact multiple related rules, Glossary definitions, and blue-box exceptions into a single question rather than trivial recall.
- **Automated Audit & Approval Gate:** Merges, deduplicates, checks answer/difficulty/type balance, scans for leaked rule-ID spoilers, verifies verbatim quote anchors, and pauses for human approval before creating any Google Form.
- **One-Shot Google Forms API Builder:** Runs locally via Python with Desktop App OAuth 2.0 (no MCP server required), creating a graded quiz with intake questions, segment page breaks, shuffled choices, points, and structured feedback (`Rules`, `Why`, `Common Trap`, `Manual Search Anchor`, `Next Season Watch`).

---

## How the Agent Works (3-Layer Architecture)

This project follows [instructions.md](instructions.md) and [project_specs.md](project_specs.md):

1. **Instructions (`instructions/`):** Markdown specs defining *what* each workflow must do and *how* it behaves.
2. **Decision (Agent):** Reads `instructions.md` + `project_specs.md` first, picks the right workflow, acts as the LLM (or calls Gemini API), and stops at approval gates.
3. **Actions (`execution/`):** Deterministic Python scripts that perform the actual work. Every workflow has a matching pair (`instructions/<name>.md` + `execution/<name>.py`).

### Repository Structure

```text
Game Manual Quiz Agent/
├── instructions.md                 # Agent operating guide & rules
├── project_specs.md                # Approved project specification
├── instructions/                   # Workflow descriptions (1 per script)
│   ├── split_manuals.md
│   ├── diff_evergreen_rules.md
│   ├── generate_questions.md
│   ├── merge_and_audit.md
│   └── create_google_form.md
├── execution/                      # Deterministic Python scripts
│   ├── split_manuals.py
│   ├── diff_evergreen_rules.py
│   ├── generate_questions.py
│   ├── merge_and_audit.py
│   └── create_google_form.py
├── .tmp/                           # Gitignored intermediate chunks, diffs, JSONs, logs
├── .env                            # Gitignored secrets (optional GEMINI_API_KEY)
├── credentials.json                # Gitignored Google OAuth 2.0 Desktop App client
├── token.json                      # Gitignored cached Google OAuth token
├── .gitignore
└── README.md
```

---

## Methodology

### 1. Lossless Boundary-Aware Splitting (`split_manuals`)
- Boundary detection priority:
  1. **PDF Bookmarks / Outline** (Level 1; expands to Level 2 for oversized sections).
  2. **TOC Text Fallback** (scans pages 1–12, computes printed-vs-PDF page offset, verifies heading text on candidate start pages).
  3. **Fixed-Size Fallback** (10–15 pages/chunk).
- Groups tiny 1–3 page adjacent sections and asserts every chunk reopens cleanly with `sum(chunk_page_counts) == total_pages` (when `overlap=0`).
- Outputs `split_manifest.csv` per manual.

### 2. Hybrid Evergreen Diffing (`diff_evergreen_rules`)
- **Stage 1 (Deterministic Python, \$0 / ~17s for 330 pages):** Extracts rule IDs, titles, bodies, and RGB color spans from both manuals using `PyMuPDF`.
  - `#00b050` (green-dominant) → **evergreen**
  - `#0083ae` / `#0080a9` (blue-dominant) → **season-specific** (excluded from evergreen diff)
  - Produces `.tmp/evergreen_diff.json` and `.tmp/evergreen_diff.md` (`added`, `removed`, `modified`, `unchanged`, similarity ratios, and word-level diffs).
- **Stage 2 (LLM Prioritization):** Reviews only the changed/high-impact evergreen rules (catching renumbered `G4xx` rules vs. genuine substantive changes) to prioritize quiz coverage.

### 3. Chunk-by-Chunk Grounded Generation (`generate_questions`)
- Processes **one segment per LLM call** (capped at `<= 25–30` Qs) with a compact **Session Ledger** (`.tmp/questions/session_ledger.json`) so prior JSONs are never echoed into context.
- Every question uses the **canonical v2.0 JSON envelope** and requires:
  - Strict grounding in the extracted PDF text (no memory contamination).
  - A verbatim 5–12 word `source_quote_anchor` from the manual.
  - Zero rule-ID spoilers in `prompt` or help text.
  - `"Select ALL that apply."` on every `multi_select` question.
  - No `"All of the above"` / `"None of the above"` options.
  - Medium-heavy difficulty distribution (`applied` target ~55–65%) compacting multiple related rules into crisp scenarios.

### 4. Audit & Stop Gate (`merge_and_audit`)
- Supports v2.0 envelopes and legacy v1.0 flat arrays, applies optional `.tmp/questions/audit_patch.json` (`delete_ids`, then `update_patches`), deduplicates by `id`, checks near-duplicate prompts, verifies balance & coverage matrix, and **halts if `0` valid questions remain or `> 10%` fail validation**.
- Pauses for **explicit user approval** of the combined master JSON before touching Google Forms.

### 5. One-Shot Google Form Creation (`create_google_form`)
- Runs locally via the **Google Forms API v1** in ~35-item batches.
- Adds intake block (`Full Name`, `Experience Level`, `Primary Subteam / Role`, scoring notice), `SEGMENT` page breaks, `CHECKBOX` for multi-select / `RADIO` for single-choice, shuffled choices (stripping `"A) "`/`"A. "` prefixes only when shuffling), points by difficulty (`core=1, foundation=1, applied=2, edge_case=3, trap=3`), and full feedback on both correct and incorrect answers.

---

## Setup Guide

### 1. Python Prerequisites
- **Python 3.10+**
- Install required packages:
  ```powershell
  pip install pypdf pymupdf google-api-python-client google-auth-httplib2 google-auth-oauthlib
  ```

### 2. Add Your Game Manual PDFs
Place **two original vector PDFs downloaded directly from FIRST** in the project root (both are gitignored):
- Current season manual (e.g., `2026_Rebuilt_Game_Manual.pdf`)
- Previous season manual (e.g., `2025_Reefscape_Game_Manual.pdf`)

> **Important:** Do **not** use PDFs re-saved via *Microsoft Print To PDF* or image scanners. Printing to PDF flattens vector text, strips bookmarks, and removes RGB color spans required for evergreen diffing.

### 3. Google Cloud API Setup (for `create_google_form.py`)
This project runs locally using **OAuth 2.0 Desktop App credentials** — **no MCP server is required**.

1. Go to [Google Cloud Console](https://console.cloud.google.com/) and create or select a project.
2. Enable the **Google Forms API**:
   - **APIs & Services → Library →** search **Google Forms API → Enable**.
3. Configure the **OAuth consent screen**:
   - Go to **Google Auth platform → Audience** (or **APIs & Services → OAuth consent screen**).
   - Select **External**, fill in required app name/email fields, and save.
   - Under **Test users**, click **+ Add users** and add the exact **Google email address** you will sign in with. *(Skipping this causes an **"Access blocked"** error during sign-in.)*
4. Create the OAuth client credentials:
   - Go to **APIs & Services → Credentials → + Create Credentials → OAuth client ID**.
   - Application type: **`Desktop app`** *(important: do not choose Web application)*.
   - Download the JSON file, rename it to **`credentials.json`**, and place it in the project root:
     ```text
     ./credentials.json
     ```
5. On the first live run, your browser opens once to authorize Forms access (if Google shows *"Google hasn't verified this app"*, click **Continue**). A `token.json` file is cached locally for future runs.

### 4. Optional: Standalone Gemini API Key
- If you want an AI agent to act as the LLM directly inside your chat/IDE session, **no API key is needed**.
- If you prefer running standalone API calls later, create a key in [Google AI Studio](https://aistudio.google.com/apikey) and add it to `.env`:
  ```env
  GEMINI_API_KEY=your_api_key_here
  ```

> **Security:** `.env`, `credentials.json`, `token.json`, `*.pdf`, and `.tmp/` are all excluded by `.gitignore`. Never commit secrets or OAuth JSON files to GitHub.

---

## Running the Pipeline Step-by-Step

```powershell
# 1. Split both manuals into lossless 10-15 page chunks
python execution/split_manuals.py --current 2026_Rebuilt_Game_Manual.pdf --previous 2025_Reefscape_Game_Manual.pdf --output-dir .tmp/chunks

# 2. Diff evergreen (green) rules while excluding season-specific (blue) rules
python execution/diff_evergreen_rules.py --current-dir .tmp/chunks/current --previous-dir .tmp/chunks/previous

# 3. Validate generated segment JSONs and rebuild the Session Ledger
python execution/generate_questions.py --mode ledger --questions-dir .tmp/questions

# 4. Merge, patch (optional audit_patch.json), audit, and generate the master JSON
python execution/merge_and_audit.py --questions-dir .tmp/questions --output-master .tmp/master_evergreen_quiz.json --output-report .tmp/audit_report.md

# 5a. Preview the Google Forms API payload locally (no credentials required)
python execution/create_google_form.py --master-json .tmp/master_evergreen_quiz.json --form-mode CERTIFICATION_MODE --group-by SEGMENT --shuffle YES --dry-run

# 5b. Create the live Google Form (after approving the master JSON + adding credentials.json)
python execution/create_google_form.py --master-json .tmp/master_evergreen_quiz.json --form-mode CERTIFICATION_MODE --group-by SEGMENT --shuffle YES
```

---

## Manual Google Forms Settings Checklist

Google Forms API v1 sets `isQuiz: true`, answer keys, points, choice shuffling, and feedback automatically, but does **not** expose every Form Editor toggle. After creating a form, apply these manually in **Settings**:

- **Responses → Collect email addresses:** ON (for readiness/certification runs)
- **Responses → Limit to 1 response:** ON by default *(to grant an approved retry, delete the person's prior response or temporarily toggle OFF)*
- **Quizzes → Release grades:** *Later, after manual review* (or *Immediately* for practice)
- **Quizzes → Respondent settings:** Turn off **Correct answers** until testing closes
- **Spot-check:** Confirm option shuffling is enabled on questions
- **Optional:** **Responses → Link to Sheets** to log submissions

---

## Using This Repo With Your Own AI Agent

1. Clone the repository and complete the **Setup Guide** above.
2. Start a conversation with your AI agent and prompt:
   > *"Please read `instructions.md` and `project_specs.md`. Follow the paired workflow files (`instructions/` + `execution/`) and build/run one step at a time."*
3. Choose your mode (**Evergreen-Only 40 Qs** or **Full 100 Qs: 80 season-specific + 20 evergreen**).
4. Review and explicitly approve the combined master JSON before letting the agent run `execution/create_google_form.py`.

---

## Troubleshooting

| Symptom | Cause | Fix |
| :--- | :--- | :--- |
| `split_manuals.py` uses `method=fixed` and `extract_text()` returns 0 chars | PDF was flattened by *Microsoft Print To PDF* or scanning | Replace with the original vector PDF from FIRST |
| Browser shows **"Access blocked"** during Google OAuth | Email missing from OAuth consent screen Test users | Add your Google email under **Audience → Test users** in Google Cloud Console |
| `credentials.json not found` | OAuth JSON not saved in repo root or wrong name | Download Desktop app JSON and save as `./credentials.json` |
| `merge_and_audit.py` halts with `STOP GATE TRIGGERED` | >10% of items failed validation or 0 valid items | Check logged errors, fix via `audit_patch.json` or regenerate the segment, and re-run |
