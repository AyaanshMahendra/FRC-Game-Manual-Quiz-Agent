"""Create an auto-graded Google Form from an approved master quiz JSON.

Runs locally via Python and the Google Forms API v1 (Desktop App OAuth 2.0,
no MCP server required). Supports --dry-run to preview batched API payloads
without credentials or network access.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import OrderedDict
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

SCOPES = ["https://www.googleapis.com/auth/forms.body"]

POINTS_BY_DIFFICULTY = {
    "core": 1,
    "foundation": 1,
    "applied": 2,
    "edge_case": 3,
    "trap": 3,
}

# Google Forms API text safety limits (conservative caps)
MAX_FEEDBACK_CHARS = 1900
MAX_TITLE_CHARS = 950

OPTION_PREFIX_RE = re.compile(r"^[A-Da-d][\)\.]\s+")
MARKDOWN_BOLD_RE = re.compile(r"\*\*(.+?)\*\*")


def strip_markdown_clean(text: str) -> str:
    """Strip **bold** and backticks while preserving leading '*' on rule IDs (e.g. *R501)."""
    cleaned = MARKDOWN_BOLD_RE.sub(r"\1", text or "")
    cleaned = cleaned.replace("`", "")
    # Remove any stray double-newlines that bloat Forms UI
    cleaned = re.sub(r"[ \t]+", " ", cleaned).strip()
    return cleaned


def truncate_clean(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 3].rstrip() + "..."


def build_feedback_text(prefix: str, q: dict) -> str:
    refs = ", ".join(str(r) for r in q.get("rule_refs", []) or [])
    update_src = str(q.get("update_source", "") or "").strip()
    status_or_type = str(
        q.get("evergreen_status") or q.get("rule_type") or ""
    ).strip()

    rules_parts = [p for p in [refs, update_src if update_src and update_src != "BASE_MANUAL" else "", status_or_type] if p]
    rules_line = " | ".join(rules_parts) or "N/A"

    why_line = strip_markdown_clean(str(q.get("explanation", "")))
    trap_val = q.get("common_trap") or q.get("distractor_notes") or ""
    trap_line = strip_markdown_clean(str(trap_val))
    anchor_line = strip_markdown_clean(str(q.get("source_quote_anchor", "")))
    watch_line = strip_markdown_clean(str(q.get("future_season_watch", "")))

    segments = [
        f"{prefix}Rules: {rules_line}",
        f"Why: {why_line}",
    ]
    if trap_line:
        segments.append(f"Common Trap: {trap_line}")
    if anchor_line:
        segments.append(f"Manual Search Anchor: {anchor_line}")
    if watch_line:
        segments.append(f"Next Season Watch: {watch_line}")

    full_text = "\n".join(segments)
    return truncate_clean(full_text, MAX_FEEDBACK_CHARS)


def group_questions(
    questions: Sequence[dict],
    group_by: str,
) -> "OrderedDict[str, List[dict]]":
    groups: "OrderedDict[str, List[dict]]" = OrderedDict()
    if group_by == "NONE":
        groups["All Questions"] = list(questions)
        return groups

    key_field = "segment_id" if group_by == "SEGMENT" else "section"
    for q in questions:
        label = str(q.get(key_field) or "General").strip()
        if group_by == "SECTION":
            label = f"Section {label}"
        groups.setdefault(label, []).append(q)
    return groups


def build_form_requests(
    master: dict,
    form_mode: str,
    group_by: str,
    shuffle_choices: bool,
) -> Tuple[dict, List[dict]]:
    """Build create-body and ordered batchUpdate requests for Google Forms API."""
    meta = master.get("meta", {})
    questions = master.get("questions", [])
    if not questions:
        raise ValueError("Master JSON contains 0 questions.")

    season = meta.get("season_year", "2026")
    game = meta.get("game_name", "REBUILT")
    track = meta.get("track", "EVERGREEN")
    form_title = f"{season} {game} FRC Quiz — {track.replace('_', ' ').title()}"

    create_body = {
        "info": {
            "title": form_title,
            "documentTitle": form_title,
        }
    }

    requests: List[dict] = []
    # Enable quiz mode + description (no mode label)
    intro_desc = (
        f"Auto-graded {len(questions)}-question {track} quiz grounded in the "
        f"{season} {game} Game Manual ({meta.get('manual_version_or_tu', '')}).\n"
        + (
            "Practice freely and review feedback after submitting."
            if form_mode == "STUDY_MODE"
            else "1 attempt by default (retries allowed only with manual team lead approval); results released per team lead instructions."
        )
        + "\nIMPORTANT: Checkbox ('Select ALL that apply') items require selecting ALL exact correct answers for credit."
    )
    requests.append(
        {
            "updateSettings": {
                "settings": {"quizSettings": {"isQuiz": True}},
                "updateMask": "quizSettings.isQuiz",
            }
        }
    )
    requests.append(
        {
            "updateFormInfo": {
                "info": {"description": intro_desc},
                "updateMask": "description",
            }
        }
    )

    # Track insertion index for items
    idx = 0

    def add_item(item_dict: dict) -> None:
        nonlocal idx
        requests.append(
            {
                "createItem": {
                    "item": item_dict,
                    "location": {"index": idx},
                }
            }
        )
        idx += 1

    # Intake block (before Q1 + Page Break)
    primary_subsystems = [
        "Programming",
        "Business",
        "Media",
        "Scouting/Strategy",
        "Design",
        "Fabrication",
        "Electrical",
        "Inventory",
        "Awards",
    ]
    experience_levels = [
        "Rookie",
        "Veteran",
        "Leadership (Team Lead/Officer)",
    ]

    add_item(
        {
            "title": "Full Name",
            "questionItem": {
                "question": {
                    "required": True,
                    "textQuestion": {"paragraph": False},
                }
            },
        }
    )
    add_item(
        {
            "title": "Experience Level",
            "questionItem": {
                "question": {
                    "required": True,
                    "choiceQuestion": {
                        "type": "RADIO",
                        "options": [{"value": lvl} for lvl in experience_levels],
                    },
                }
            },
        }
    )
    add_item(
        {
            "title": "Primary Subteam / Role",
            "questionItem": {
                "question": {
                    "required": True,
                    "choiceQuestion": {
                        "type": "DROP_DOWN",
                        "options": [{"value": st} for st in primary_subsystems],
                    },
                }
            },
        }
    )
    add_item(
        {
            "title": "Scoring Notice",
            "description": (
                "Checkbox questions ('Select ALL that apply') require selecting ALL exact correct "
                "answers to earn credit. Multiple-choice questions have 1 correct answer."
            ),
            "textItem": {},
        }
    )

    grouped = group_questions(questions, group_by=group_by)

    for group_name, group_qs in grouped.items():
        if group_by != "NONE":
            add_item(
                {
                    "title": group_name,
                    "description": f"{len(group_qs)} question(s)",
                    "pageBreakItem": {},
                }
            )

        for q in group_qs:
            qid = str(q.get("id", "")).strip()
            prompt_clean = strip_markdown_clean(str(q.get("prompt", "")))
            correct_keys = [str(k) for k in (q.get("correct_answers") or [])]
            is_checkbox = q.get("question_type") == "multi_select" or len(correct_keys) > 1

            if is_checkbox and "select all that apply" not in prompt_clean.lower():
                prompt_clean = f"{prompt_clean} (Select ALL that apply)"

            title = truncate_clean(f"[{qid}] {prompt_clean}", MAX_TITLE_CHARS)

            # Help text: Subteams ONLY (no difficulty, spoilers, rule refs, or anchors)
            diff = str(q.get("difficulty", "applied"))
            tags_str = ", ".join(str(t) for t in (q.get("subteam_tags") or []))
            help_text = f"Subteams: {tags_str}"

            options_map: Dict[str, str] = q.get("options", {})
            choice_options = []
            correct_values = []
            for key in sorted(options_map.keys()):
                val = strip_markdown_clean(str(options_map[key]))
                if shuffle_choices:
                    val = OPTION_PREFIX_RE.sub("", val).strip()
                choice_options.append({"value": val})
                if key in correct_keys:
                    correct_values.append({"value": val})

            points = POINTS_BY_DIFFICULTY.get(diff, 1)
            when_right = build_feedback_text("Correct. ", q)
            when_wrong = build_feedback_text("Review needed. ", q)

            add_item(
                {
                    "title": title,
                    "description": help_text,
                    "questionItem": {
                        "question": {
                            "required": True,
                            "grading": {
                                "pointValue": points,
                                "correctAnswers": {"answers": correct_values},
                                "whenRight": {"text": when_right},
                                "whenWrong": {"text": when_wrong},
                            },
                            "choiceQuestion": {
                                "type": "CHECKBOX" if is_checkbox else "RADIO",
                                "options": choice_options,
                                "shuffle": shuffle_choices,
                            },
                        }
                    },
                }
            )

    return create_body, requests


def chunk_requests(requests: Sequence[dict], batch_size: int) -> List[List[dict]]:
    return [list(requests[i : i + batch_size]) for i in range(0, len(requests), batch_size)]


def build_settings_checklist(form_mode: str, shuffle_choices: bool) -> List[str]:
    is_cert = form_mode == "CERTIFICATION_MODE"
    return [
        "Settings -> Responses -> Collect email addresses: "
        + ("ON (Verified or Responder input)" if is_cert else "OPTIONAL"),
        "Settings -> Responses -> Limit to 1 response: "
        + (
            "ON by default (manually delete prior response or temporarily toggle OFF to grant an approved retry)"
            if is_cert
            else "OFF (allow retries in STUDY_MODE)"
        ),
        "Settings -> Quizzes -> Release grades: "
        + ("Later, after manual review" if is_cert else "Immediately after each submission"),
        "Settings -> Quizzes -> Respondent settings: "
        + (
            "Hide Correct answers until testing closes; optional Point values"
            if is_cert
            else "Enable Missed questions, Correct answers, and Point values"
        ),
        f"Spot-check Shuffle option order in Editor: expected shuffle={shuffle_choices}",
        "Optional: Responses -> Link to Sheets to store live quiz submissions.",
    ]


def get_forms_service(credentials_path: Path, token_path: Path):
    try:
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow
        from googleapiclient.discovery import build
    except ImportError as exc:
        print(
            "ERROR: Missing Google API packages.\n"
            "Install with: pip install google-api-python-client google-auth-httplib2 google-auth-oauthlib",
            file=sys.stderr,
        )
        raise SystemExit(1) from exc

    if not credentials_path.is_file():
        print(
            f"ERROR: OAuth credentials file not found: {credentials_path}\n"
            "Download a Desktop App OAuth 2.0 JSON from Google Cloud Console (Google Forms API enabled)\n"
            "and save it as 'credentials.json' in the project root.",
            file=sys.stderr,
        )
        raise SystemExit(1)

    creds = None
    if token_path.is_file():
        creds = Credentials.from_authorized_user_file(str(token_path), SCOPES)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file(str(credentials_path), SCOPES)
            creds = flow.run_local_server(port=0)
        token_path.write_text(creds.to_json(), encoding="utf-8")

    return build("forms", "v1", credentials=creds)


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Create an auto-graded Google Form from master quiz JSON."
    )
    parser.add_argument(
        "--master-json",
        type=Path,
        default=Path(".tmp/master_evergreen_quiz.json"),
    )
    parser.add_argument(
        "--form-mode",
        choices=("STUDY_MODE", "CERTIFICATION_MODE"),
        default="STUDY_MODE",
    )
    parser.add_argument(
        "--group-by",
        choices=("SEGMENT", "SECTION", "NONE"),
        default="SEGMENT",
    )
    parser.add_argument("--shuffle", choices=("YES", "NO"), default="YES")
    parser.add_argument("--batch-size", type=int, default=35)
    parser.add_argument("--credentials", type=Path, default=Path("credentials.json"))
    parser.add_argument("--token", type=Path, default=Path("token.json"))
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--preview-out",
        type=Path,
        default=Path(".tmp/form_payload_preview.json"),
    )
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    if not args.master_json.is_file():
        print(f"ERROR: Master JSON not found: {args.master_json}", file=sys.stderr)
        return 1

    master = json.loads(args.master_json.read_text(encoding="utf-8"))
    shuffle_bool = args.shuffle == "YES"
    create_body, requests = build_form_requests(
        master=master,
        form_mode=args.form_mode,
        group_by=args.group_by,
        shuffle_choices=shuffle_bool,
    )
    batches = chunk_requests(requests, args.batch_size)
    checklist = build_settings_checklist(args.form_mode, shuffle_bool)

    if args.dry_run:
        preview = {
            "create_body": create_body,
            "total_requests": len(requests),
            "batch_count": len(batches),
            "batch_sizes": [len(b) for b in batches],
            "manual_settings_checklist": checklist,
            "sample_requests_first_6": requests[:6],
        }
        args.preview_out.parent.mkdir(parents=True, exist_ok=True)
        args.preview_out.write_text(json.dumps(preview, indent=2), encoding="utf-8")
        print(
            f"DRY RUN PASSED: title='{create_body['info']['title']}' | "
            f"requests={len(requests)} in {len(batches)} batches ({[len(b) for b in batches]})"
        )
        print(f"Preview written: {args.preview_out}")
        return 0

    service = get_forms_service(args.credentials, args.token)
    created = service.forms().create(body=create_body).execute()
    form_id = created["formId"]

    for b_idx, batch in enumerate(batches, start=1):
        service.forms().batchUpdate(formId=form_id, body={"requests": batch}).execute()
        print(f"Batch {b_idx}/{len(batches)} applied ({len(batch)} requests).")

    form_info = service.forms().get(formId=form_id).execute()
    responder_url = form_info.get(
        "responderUri", f"https://docs.google.com/forms/d/{form_id}/viewform"
    )
    edit_url = f"https://docs.google.com/forms/d/{form_id}/edit"

    result = {
        "form_id": form_id,
        "edit_url": edit_url,
        "responder_url": responder_url,
        "form_mode": args.form_mode,
        "group_by": args.group_by,
        "shuffle": shuffle_bool,
        "manual_settings_checklist": checklist,
    }
    out_result = Path(".tmp/created_google_form.json")
    out_result.parent.mkdir(parents=True, exist_ok=True)
    out_result.write_text(json.dumps(result, indent=2), encoding="utf-8")

    print("\nGOOGLE FORM CREATED:")
    print(f"  Form ID:       {form_id}")
    print(f"  Edit URL:      {edit_url}")
    print(f"  Responder URL: {responder_url}")
    print("\nManual Settings Checklist:")
    for item in checklist:
        print(f"  - [ ] {item}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
