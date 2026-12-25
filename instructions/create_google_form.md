# Workflow: `create_google_form`

## Purpose
Create a single, auto-graded **Google Form** directly from the approved master JSON via the **Google Forms API** (run locally in Python — no MCP server required).

## Matching Script
- `execution/create_google_form.py`

## Prerequisites (Local OAuth 2.0 — No MCP Server)
1. In **Google Cloud Console**, create/select a project and enable the **Google Forms API**.
2. Configure **OAuth consent screen** (External → add your Google email as a **Test User**).
3. Go to **Credentials → Create Credentials → OAuth client ID** and choose **Desktop app**.
4. Download the JSON file, rename it to **`credentials.json`**, and save it in the project root (`d:\Game Manual Quiz Agent\credentials.json` — already gitignored).
5. Install Google API client libraries:
   ```powershell
   pip install google-api-python-client google-auth-httplib2 google-auth-oauthlib
   ```
6. First live run opens a browser sign-in prompt once and caches `token.json` locally (also gitignored).

## Config Flags
- `--master-json <path>` (default: `.tmp/master_evergreen_quiz.json`)
- `--form-mode STUDY_MODE | CERTIFICATION_MODE` (default: `STUDY_MODE`)
- `--group-by SEGMENT | SECTION | NONE` (default: `SEGMENT`)
- `--shuffle YES | NO` (default: `YES`)
- `--batch-size <int>` (default: `35` items per `batchUpdate` call)
- `--credentials <path>` (default: `credentials.json`)
- `--token <path>` (default: `token.json`)
- `--dry-run` — validate and write `.tmp/form_payload_preview.json` without calling Google APIs or needing `credentials.json`.

## Intake Block & Display Defaults
- **Form Title:** `<year> <game> FRC Quiz — <track>` (no `"Mode:"` or `"Certification Mode"` label in title/description).
- **Intake questions (before Q1):**
  1. `Full Name` (required short answer)
  2. `Experience Level` (required multiple choice: `Rookie`, `Veteran`, `Leadership (Team Lead/Officer)`)
  3. `Primary Subteam / Role` (required dropdown: `Programming`, `Business`, `Media`, `Scouting/Strategy`, `Design`, `Fabrication`, `Electrical`, `Inventory`, `Awards`)
  4. Scoring Notice text block
- **Grouping:** `SEGMENT` page breaks (`EVG-01` → `EVG-06`) preserved.
- **Question help text:** `Subteams: <tags>` only (difficulty label omitted from visible help text; grading points still use difficulty internally).

## Form Mode Differences
| Setting | `STUDY_MODE` | `CERTIFICATION_MODE` |
| :--- | :--- | :--- |
| Goal | Practice & training | Official readiness sign-off |
| Grading & feedback | Same auto-grading (`core=1, applied=2, edge_case=3`) & full feedback stored | Same auto-grading & full feedback stored |
| Checklist: Email collection | Optional | Required |
| Checklist: Limit to 1 response | Off (allow retries) | On by default (retries allowed with manual approval) |
| Checklist: Grade release | Immediately after submission | Later, after manual review |
| Checklist: Respondent visibility | Show missed Qs, correct answers, point values | Hide correct answers until testing closes |

*(The Google Forms API v1 sets `isQuiz`, points, answer keys, feedback, and choice shuffling automatically; the Settings listed above must be toggled manually in the Form Editor using the printed checklist.)*

## Example Usage
```powershell
# Local preview (no credentials required)
python execution/create_google_form.py --master-json .tmp/master_evergreen_quiz.json --form-mode STUDY_MODE --group-by SEGMENT --shuffle YES --dry-run

# Live form creation (after credentials.json is placed in project root)
python execution/create_google_form.py --master-json .tmp/master_evergreen_quiz.json --form-mode STUDY_MODE --group-by SEGMENT --shuffle YES
```
