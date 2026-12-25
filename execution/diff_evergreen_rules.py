"""Extract and diff evergreen (green) FRC rules using PyMuPDF color spans.

Implements the deterministic stage of the Hybrid diff workflow:
1. Extract every rule ID, title, body, and RGB color hex from chunk PDFs.
2. Classify each rule as evergreen (green), season_specific (bold-blue),
   or unclassified based on RGB color spans (plus records the '*' marker).
3. Exclude season-specific rules from the evergreen diff.
4. Diff evergreen rules across years (added, removed, modified, unchanged)
   and emit structured JSON + Markdown reports for downstream LLM ranking.
"""

from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
from collections import Counter
from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

try:
    import fitz  # PyMuPDF
except ImportError as exc:  # pragma: no cover
    print(
        "ERROR: 'pymupdf' (fitz) is required to run diff_evergreen_rules.py.\n"
        "Install it with: pip install pymupdf",
        file=sys.stderr,
    )
    raise SystemExit(1) from exc


RULE_START_RE = re.compile(r"^\s*(\*?)([GQRITCE]\d{3})\b(.*)$")
SECTION_BREAK_RE = re.compile(r"^\s*(\d{1,2}\.\d{1,2}(?:\.\d+)?)\s+[A-Z]")
MAJOR_SECTION_RE = re.compile(
    r"^\s*(?:1[0-5]|[1-9])\s+(?:Introduction|FIRST|Game|ARENA|ROBOT|Inspection|"
    r"Tournaments|District|Regional|Event|Glossary)\b"
)
PAGE_FOOTER_RE = re.compile(r"^\s*\d{1,3}\s+of\s+\d{1,3}\s*$", re.IGNORECASE)
HEADER_NOISE_RE = re.compile(
    r"^\s*(?:V\d+|Section\s+\d+|\d{1,3}\s+\d{1,3}\s+of\s+\d{1,3}|"
    r"REBUILT|REEFSCAPE|202\d\s+FIRST)\b",
    re.IGNORECASE,
)


@dataclass
class ExtractedRule:
    rule_id: str
    has_star: bool
    title_line: str
    body_text: str
    chunk_file: str
    page_start: int
    rule_id_color_hex: str
    is_bold: bool
    classification: str  # evergreen | season_specific | unclassified

    @property
    def normalized_text(self) -> str:
        return normalize_for_diff(f"{self.title_line} {self.body_text}")


def int_color_to_rgb(color_int: int) -> Tuple[int, int, int]:
    r = (color_int >> 16) & 0xFF
    g = (color_int >> 8) & 0xFF
    b = color_int & 0xFF
    return r, g, b


def rgb_to_hex(rgb: Tuple[int, int, int]) -> str:
    return f"#{rgb[0]:02x}{rgb[1]:02x}{rgb[2]:02x}"


def classify_rgb(rgb: Tuple[int, int, int]) -> str:
    """Classify a rule ID span color as evergreen (green) or season_specific (blue)."""
    r, g, b = rgb
    # Green-dominant text (evergreen marker in FRC manuals)
    if g - r >= 20 and g - b >= 20:
        return "evergreen"
    # Blue-dominant text (season-specific marker in FRC manuals)
    if b - r >= 20 and b - g >= 15:
        return "season_specific"
    return "unclassified"


def normalize_for_diff(text: str) -> str:
    """Normalize whitespace and line-wrap hyphens so trivial layout shifts don't diff."""
    # Fix soft line-break hyphenations like "CONSTRUC- TION" -> "CONSTRUCTION"
    text = re.sub(r"([A-Za-z])-\s+([a-z])", r"\1\2", text)
    # Remove duplicate spaces and normalize quotes/dashes
    text = (
        text.replace("\u2019", "'")
        .replace("\u2018", "'")
        .replace("\u201c", '"')
        .replace("\u201d", '"')
        .replace("\u2013", "-")
        .replace("\u2014", "-")
        .replace("\u00a0", " ")
    )
    return re.sub(r"\s+", " ", text).strip()


def _is_noise_line(text: str) -> bool:
    stripped = text.strip()
    if not stripped:
        return True
    if PAGE_FOOTER_RE.match(stripped):
        return True
    if re.match(r"^\d{1,3}$", stripped):
        return True
    if re.match(r"^\d{1,3}\s+\d{1,3}\s+of\s+\d{1,3}$", stripped, re.IGNORECASE):
        return True
    return False


def _extract_lines_from_page(page: fitz.Page) -> List[Tuple[str, List[dict]]]:
    """Return ordered (full_line_text, spans) tuples for a PDF page."""
    data = page.get_text("dict")
    lines: List[Tuple[str, List[dict]]] = []
    for block in data.get("blocks", []):
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            spans = [s for s in line.get("spans", []) if s.get("text", "")]
            if not spans:
                continue
            full_text = "".join(s.get("text", "") for s in spans)
            lines.append((full_text, spans))
    return lines


def _span_for_rule_id(spans: Sequence[dict], rule_id: str) -> Tuple[int, bool]:
    """Find color int and bold flag for the span containing rule_id."""
    for s in spans:
        t = s.get("text", "")
        if rule_id in t:
            color = int(s.get("color", 0))
            is_bold = bool(int(s.get("flags", 0)) & 16) or "bold" in str(
                s.get("font", "")
            ).lower()
            return color, is_bold
    # Fallback to first non-empty span
    for s in spans:
        if s.get("text", "").strip():
            color = int(s.get("color", 0))
            is_bold = bool(int(s.get("flags", 0)) & 16) or "bold" in str(
                s.get("font", "")
            ).lower()
            return color, is_bold
    return 0, False


def extract_rules_from_dir(chunks_dir: Path) -> Tuple[Dict[str, ExtractedRule], dict]:
    """Scan all chunk_*.pdf files in chunks_dir and extract classified rules."""
    if not chunks_dir.is_dir():
        raise FileNotFoundError(f"Chunks directory not found: {chunks_dir}")

    chunk_files = sorted(chunks_dir.glob("chunk_*.pdf"))
    if not chunk_files:
        raise FileNotFoundError(f"No chunk_*.pdf files found in {chunks_dir}")

    rules: Dict[str, ExtractedRule] = {}
    color_counts: Counter = Counter()
    class_counts: Counter = Counter()
    total_pages = 0

    for chunk_path in chunk_files:
        doc = fitz.open(str(chunk_path))
        current_rule: Optional[ExtractedRule] = None
        body_parts: List[str] = []

        def flush_current() -> None:
            nonlocal current_rule, body_parts
            if current_rule is not None:
                current_rule.body_text = " ".join(body_parts).strip()
                # Keep first complete occurrence if a rule ID repeats as a ref
                if current_rule.rule_id not in rules:
                    rules[current_rule.rule_id] = current_rule
                    class_counts[current_rule.classification] += 1
                    color_counts[
                        f"{current_rule.classification}:{current_rule.rule_id_color_hex}"
                    ] += 1
                current_rule = None
                body_parts = []

        try:
            for page_idx in range(len(doc)):
                total_pages += 1
                page = doc[page_idx]
                for line_text, spans in _extract_lines_from_page(page):
                    stripped = line_text.strip()
                    if _is_noise_line(stripped):
                        continue

                    m = RULE_START_RE.match(stripped)
                    if m:
                        lead_star, rule_id, rest = m.group(1), m.group(2), m.group(3).strip()
                        # Ignore bare cross-references or table cells without rule text
                        # (real rules almost always have a title/period or '*' marker)
                        has_star = bool(lead_star) or rest.startswith("*")
                        is_likely_def = has_star or (
                            len(rest) >= 12 and not rest.startswith(")")
                        )
                        if is_likely_def and rule_id not in rules:
                            flush_current()
                            color_int, is_bold = _span_for_rule_id(spans, rule_id)
                            rgb = int_color_to_rgb(color_int)
                            hex_color = rgb_to_hex(rgb)
                            classification = classify_rgb(rgb)

                            # If rule ID span itself is neutral/black, check if the
                            # '*' / title span carries green or blue color!
                            if classification == "unclassified" and len(spans) > 1:
                                for sp in spans[1:4]:
                                    sp_rgb = int_color_to_rgb(int(sp.get("color", 0)))
                                    sp_cls = classify_rgb(sp_rgb)
                                    if sp_cls != "unclassified":
                                        classification = sp_cls
                                        hex_color = rgb_to_hex(sp_rgb)
                                        break

                            current_rule = ExtractedRule(
                                rule_id=rule_id,
                                has_star=has_star,
                                title_line=rest.lstrip("*").strip(),
                                body_text="",
                                chunk_file=chunk_path.name,
                                page_start=page_idx + 1,
                                rule_id_color_hex=hex_color,
                                is_bold=is_bold,
                                classification=classification,
                            )
                            body_parts = []
                            continue

                    # Stop collecting body if a new section heading starts
                    if current_rule is not None and (
                        SECTION_BREAK_RE.match(stripped)
                        or MAJOR_SECTION_RE.match(stripped)
                    ):
                        flush_current()
                        continue

                    if current_rule is not None:
                        body_parts.append(stripped)
            flush_current()
        finally:
            doc.close()

    stats = {
        "chunks_scanned": len(chunk_files),
        "pages_scanned": total_pages,
        "total_rules_extracted": len(rules),
        "classification_counts": dict(class_counts),
        "color_histogram": dict(color_counts.most_common(15)),
    }
    return rules, stats


def build_diff_report(
    current_rules: Dict[str, ExtractedRule],
    previous_rules: Dict[str, ExtractedRule],
    current_stats: dict,
    previous_stats: dict,
    include_unchanged: bool = False,
) -> dict:
    """Compare evergreen rules between current and previous seasons."""
    curr_evg = {
        rid: r for rid, r in current_rules.items() if r.classification == "evergreen"
    }
    prev_evg = {
        rid: r for rid, r in previous_rules.items() if r.classification == "evergreen"
    }

    curr_ids = set(curr_evg.keys())
    prev_ids = set(prev_evg.keys())

    added = []
    for rid in sorted(curr_ids - prev_ids):
        r = curr_evg[rid]
        added.append(asdict(r))

    removed = []
    for rid in sorted(prev_ids - curr_ids):
        r = prev_evg[rid]
        removed.append(asdict(r))

    modified = []
    unchanged = []
    for rid in sorted(curr_ids & prev_ids):
        rc = curr_evg[rid]
        rp = prev_evg[rid]
        nc = rc.normalized_text
        np = rp.normalized_text
        if nc == np:
            if include_unchanged:
                unchanged.append(
                    {
                        "rule_id": rid,
                        "chunk_file": rc.chunk_file,
                        "page_start": rc.page_start,
                        "title_line": rc.title_line,
                    }
                )
            else:
                unchanged.append(rid)
            continue

        ratio = round(difflib.SequenceMatcher(None, np, nc).ratio(), 4)
        # Word-level diff summary lines for compact LLM consumption
        prev_words = np.split()
        curr_words = nc.split()
        diff_lines = list(
            difflib.unified_diff(
                prev_words,
                curr_words,
                fromfile=f"prev:{rid}",
                tofile=f"curr:{rid}",
                n=3,
                lineterm="",
            )
        )
        # Keep compact snippet if huge
        diff_preview = " ".join(diff_lines[:120])
        modified.append(
            {
                "rule_id": rid,
                "similarity_ratio": ratio,
                "current_chunk": rc.chunk_file,
                "current_page": rc.page_start,
                "previous_chunk": rp.chunk_file,
                "previous_page": rp.page_start,
                "title_line": rc.title_line,
                "rule_id_color_hex": rc.rule_id_color_hex,
                "previous_text": np,
                "current_text": nc,
                "diff_preview": diff_preview,
            }
        )

    # Sort modified rules with biggest substantive changes first
    modified.sort(key=lambda item: item["similarity_ratio"])

    unclassified_current = sorted(
        rid for rid, r in current_rules.items() if r.classification == "unclassified"
    )
    unclassified_previous = sorted(
        rid for rid, r in previous_rules.items() if r.classification == "unclassified"
    )

    return {
        "meta": {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "current_stats": current_stats,
            "previous_stats": previous_stats,
        },
        "summary": {
            "evergreen_current_count": len(curr_evg),
            "evergreen_previous_count": len(prev_evg),
            "excluded_season_specific_current": sum(
                1 for r in current_rules.values() if r.classification == "season_specific"
            ),
            "excluded_season_specific_previous": sum(
                1 for r in previous_rules.values() if r.classification == "season_specific"
            ),
            "unclassified_current": len(unclassified_current),
            "unclassified_previous": len(unclassified_previous),
            "added_count": len(added),
            "removed_count": len(removed),
            "modified_count": len(modified),
            "unchanged_count": len(unchanged),
        },
        "added": added,
        "removed": removed,
        "modified": modified,
        "unchanged": unchanged,
        "unclassified_ids": {
            "current": unclassified_current,
            "previous": unclassified_previous,
        },
    }


def render_markdown_report(report: dict) -> str:
    s = report["summary"]
    cs = report["meta"]["current_stats"]
    ps = report["meta"]["previous_stats"]

    lines = [
        "# Evergreen Rules Diff Report",
        "",
        f"- Generated: `{report['meta']['generated_at']}`",
        f"- Current chunks scanned: `{cs['chunks_scanned']}` ({cs['pages_scanned']} pages, {cs['total_rules_extracted']} rules)",
        f"- Previous chunks scanned: `{ps['chunks_scanned']}` ({ps['pages_scanned']} pages, {ps['total_rules_extracted']} rules)",
        "",
        "## Classification Summary",
        f"- Evergreen rules: **{s['evergreen_current_count']}** (current) vs **{s['evergreen_previous_count']}** (previous)",
        f"- Excluded season-specific (blue): **{s['excluded_season_specific_current']}** (current) / **{s['excluded_season_specific_previous']}** (previous)",
        f"- Unclassified: **{s['unclassified_current']}** (current) / **{s['unclassified_previous']}** (previous)",
        "",
        "## Evergreen Change Summary",
        f"- **Added:** {s['added_count']}",
        f"- **Removed:** {s['removed_count']}",
        f"- **Modified:** {s['modified_count']}",
        f"- **Unchanged:** {s['unchanged_count']}",
        "",
        "### Added Evergreen Rules",
    ]
    if report["added"]:
        for r in report["added"]:
            lines.append(
                f"- **{r['rule_id']}** (`{r['chunk_file']}` p.{r['page_start']}, color `{r['rule_id_color_hex']}`): {r['title_line']}"
            )
    else:
        lines.append("- None")

    lines.extend(["", "### Removed Evergreen Rules"])
    if report["removed"]:
        for r in report["removed"]:
            lines.append(
                f"- **{r['rule_id']}** (`{r['chunk_file']}` p.{r['page_start']}, color `{r['rule_id_color_hex']}`): {r['title_line']}"
            )
    else:
        lines.append("- None")

    lines.extend(["", "### Modified Evergreen Rules (Sorted by Largest Change)"])
    if report["modified"]:
        for m in report["modified"]:
            lines.append(
                f"- **{m['rule_id']}** (similarity `{m['similarity_ratio']}`, `{m['current_chunk']}` p.{m['current_page']}): {m['title_line']}"
            )
    else:
        lines.append("- None")

    if report["unclassified_ids"]["current"] or report["unclassified_ids"]["previous"]:
        lines.extend(
            [
                "",
                "### Unclassified Rule IDs (Spot-Check Colors)",
                f"- Current: `{', '.join(report['unclassified_ids']['current']) or 'None'}`",
                f"- Previous: `{', '.join(report['unclassified_ids']['previous']) or 'None'}`",
            ]
        )

    lines.append("")
    return "\n".join(lines)


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Diff evergreen (green) FRC rules using PyMuPDF color detection."
    )
    parser.add_argument(
        "--current-dir",
        type=Path,
        default=Path(".tmp/chunks/current"),
        help="Directory containing current season chunk_*.pdf files.",
    )
    parser.add_argument(
        "--previous-dir",
        type=Path,
        default=Path(".tmp/chunks/previous"),
        help="Directory containing previous season chunk_*.pdf files.",
    )
    parser.add_argument(
        "--output-json",
        type=Path,
        default=Path(".tmp/evergreen_diff.json"),
        help="Output JSON report path.",
    )
    parser.add_argument(
        "--output-md",
        type=Path,
        default=Path(".tmp/evergreen_diff.md"),
        help="Output Markdown summary path.",
    )
    parser.add_argument(
        "--include-unchanged",
        action="store_true",
        help="Include metadata for unchanged evergreen rules instead of IDs only.",
    )
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)

    current_rules, current_stats = extract_rules_from_dir(args.current_dir)
    previous_rules, previous_stats = extract_rules_from_dir(args.previous_dir)

    report = build_diff_report(
        current_rules=current_rules,
        previous_rules=previous_rules,
        current_stats=current_stats,
        previous_stats=previous_stats,
        include_unchanged=args.include_unchanged,
    )

    args.output_json.parent.mkdir(parents=True, exist_ok=True)
    args.output_json.write_text(json.dumps(report, indent=2), encoding="utf-8")

    args.output_md.parent.mkdir(parents=True, exist_ok=True)
    args.output_md.write_text(render_markdown_report(report), encoding="utf-8")

    s = report["summary"]
    print(
        f"Evergreen diff complete: "
        f"curr_evg={s['evergreen_current_count']} "
        f"(excluded_blue={s['excluded_season_specific_current']}, "
        f"unclassified={s['unclassified_current']}) | "
        f"prev_evg={s['evergreen_previous_count']} "
        f"(excluded_blue={s['excluded_season_specific_previous']}, "
        f"unclassified={s['unclassified_previous']})"
    )
    print(
        f"Changes -> added={s['added_count']}, removed={s['removed_count']}, "
        f"modified={s['modified_count']}, unchanged={s['unchanged_count']}"
    )
    print(f"JSON: {args.output_json}")
    print(f"Markdown: {args.output_md}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
