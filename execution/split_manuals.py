"""Losslessly split FRC Game Manual PDFs into 10-15 page chunks.

Uses pypdf only (no OCR or image rasterization) to preserve vector text,
tables, colors, hyperlinks, and diagrams.

Boundary detection order:
1. PDF bookmarks / outline (Level 1; Level 2 for oversized sections)
2. TOC text scan on pages 1-12 (with printed-vs-PDF offset & heading check)
3. Fixed-size chunk fallback
"""

from __future__ import annotations

import argparse
import csv
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, List, Optional, Sequence, Tuple

try:
    from pypdf import PdfReader, PdfWriter
except ImportError as exc:  # pragma: no cover - surfaced clearly to user
    print(
        "ERROR: 'pypdf' is required to run split_manuals.py.\n"
        "Install it with: pip install pypdf",
        file=sys.stderr,
    )
    raise SystemExit(1) from exc


MANIFEST_FIELDS = [
    "chunk_number",
    "filename",
    "sections_included",
    "pdf_page_start",
    "pdf_page_end",
    "printed_page_range",
    "page_count",
]


@dataclass
class SectionBoundary:
    title: str
    start_page: int  # 1-indexed inclusive PDF page
    level: int = 1


@dataclass
class PlannedChunk:
    chunk_number: int
    pdf_page_start: int  # 1-indexed inclusive
    pdf_page_end: int  # 1-indexed inclusive
    sections: List[str]
    printed_offset: int = 0  # pdf_page - printed_page

    @property
    def page_count(self) -> int:
        return self.pdf_page_end - self.pdf_page_start + 1

    @property
    def short_label(self) -> str:
        primary = self.sections[0] if self.sections else "Section"
        return slugify_label(primary)

    @property
    def filename(self) -> str:
        return (
            f"chunk_{self.chunk_number:02d}_{self.short_label}"
            f"_p{self.pdf_page_start}-p{self.pdf_page_end}.pdf"
        )

    @property
    def printed_page_range(self) -> str:
        p_start = self.pdf_page_start - self.printed_offset
        p_end = self.pdf_page_end - self.printed_offset
        if p_start < 1:
            return f"pdf:{self.pdf_page_start}-{self.pdf_page_end}"
        return f"{p_start}-{p_end}"


def slugify_label(text: str, max_len: int = 32) -> str:
    """Convert a section title into a safe ASCII/underscore filename label."""
    ascii_text = text.encode("ascii", "ignore").decode("ascii")
    cleaned = re.sub(r"[^A-Za-z0-9]+", "_", ascii_text).strip("_")
    if not cleaned:
        return "Section"
    if len(cleaned) <= max_len:
        return cleaned
    truncated = cleaned[:max_len].rstrip("_")
    return truncated or "Section"


def _normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "")).strip().lower()


def _extract_outline_entries(
    reader: PdfReader,
    outline: Sequence,
    level: int = 1,
) -> List[Tuple[str, int, int]]:
    """Recursively extract (title, 1-indexed pdf_page, level) from outline."""
    results: List[Tuple[str, int, int]] = []
    for item in outline:
        if isinstance(item, list):
            results.extend(_extract_outline_entries(reader, item, level + 1))
            continue
        title = str(getattr(item, "title", "") or "").strip()
        if not title:
            continue
        try:
            page_idx = reader.get_destination_page_number(item)
        except Exception:
            continue
        if page_idx is None or page_idx < 0 or page_idx >= len(reader.pages):
            continue
        results.append((title, page_idx + 1, level))
    return results


def detect_outline_boundaries(
    reader: PdfReader,
    max_pages: int,
) -> Tuple[List[SectionBoundary], str]:
    """Use Level 1 bookmarks, expanding to Level 2 for oversized sections."""
    total_pages = len(reader.pages)
    try:
        outline = reader.outline
    except Exception:
        return [], "none"

    if not outline:
        return [], "none"

    entries = _extract_outline_entries(reader, outline)
    if not entries:
        return [], "none"

    level1 = [SectionBoundary(t, p, 1) for t, p, lv in entries if lv == 1]
    level2 = [SectionBoundary(t, p, 2) for t, p, lv in entries if lv == 2]

    if not level1:
        # Fallback to shallowest available level
        min_lv = min(lv for _, _, lv in entries)
        level1 = [SectionBoundary(t, p, min_lv) for t, p, lv in entries if lv == min_lv]

    # Sort and deduplicate by start page (keep first title at a page)
    level1 = _dedupe_boundaries(level1, total_pages)
    if not level1:
        return [], "none"

    expanded: List[SectionBoundary] = []
    for idx, sec in enumerate(level1):
        sec_end = (level1[idx + 1].start_page - 1) if idx + 1 < len(level1) else total_pages
        span = sec_end - sec.start_page + 1
        if span > max_pages and level2:
            children = [
                c
                for c in level2
                if sec.start_page < c.start_page <= sec_end
            ]
            if children:
                expanded.append(sec)
                expanded.extend(_dedupe_boundaries(children, total_pages))
                continue
        expanded.append(sec)

    expanded = _dedupe_boundaries(expanded, total_pages)
    return expanded, "outline"


def _dedupe_boundaries(
    boundaries: Iterable[SectionBoundary],
    total_pages: int,
) -> List[SectionBoundary]:
    sorted_b = sorted(
        (b for b in boundaries if 1 <= b.start_page <= total_pages),
        key=lambda b: (b.start_page, b.level),
    )
    deduped: List[SectionBoundary] = []
    seen_pages = set()
    for b in sorted_b:
        if b.start_page in seen_pages:
            continue
        seen_pages.add(b.start_page)
        deduped.append(b)
    return deduped


_TOC_LINE_RE = re.compile(
    r"^(?P<title>(?:\d+(?:\.\d+)*\s+)?[A-Za-z][A-Za-z0-9 &/\-:()]{2,80}?)"
    r"\s*(?:\.{2,}|\s{2,})\s*(?P<page>\d{1,4})\s*$"
)


def _heading_present_on_page(reader: PdfReader, pdf_page_1idx: int, title: str) -> bool:
    if not (1 <= pdf_page_1idx <= len(reader.pages)):
        return False
    page_text = _normalize_text(reader.pages[pdf_page_1idx - 1].extract_text() or "")
    if not page_text:
        return False
    # Check full title or first 3 significant words
    norm_title = _normalize_text(re.sub(r"^\d+(?:\.\d+)*\s+", "", title))
    if norm_title and norm_title in page_text:
        return True
    words = [w for w in re.split(r"[^a-z0-9]+", norm_title) if len(w) >= 3]
    if not words:
        return False
    sample = words[:3]
    return sum(1 for w in sample if w in page_text) >= min(2, len(sample))


def detect_toc_boundaries(
    reader: PdfReader,
) -> Tuple[List[SectionBoundary], int, str]:
    """Scan pages 1-12 for TOC entries, compute page offset, verify headings."""
    total_pages = len(reader.pages)
    scan_limit = min(12, total_pages)
    candidates: List[Tuple[str, int]] = []

    for i in range(scan_limit):
        text = reader.pages[i].extract_text() or ""
        for raw_line in text.splitlines():
            line = raw_line.strip()
            m = _TOC_LINE_RE.match(line)
            if not m:
                continue
            title = re.sub(r"\s+", " ", m.group("title")).strip()
            printed_page = int(m.group("page"))
            if 1 <= printed_page <= total_pages:
                candidates.append((title, printed_page))

    if len(candidates) < 2:
        return [], 0, "none"

    # Vote on printed-vs-PDF page offset (pdf_page - printed_page)
    best_offset = 0
    best_hits = 0
    for offset in range(0, min(20, total_pages)):
        hits = 0
        for title, printed_page in candidates[:25]:
            pdf_page = printed_page + offset
            if 1 <= pdf_page <= total_pages and _heading_present_on_page(reader, pdf_page, title):
                hits += 1
        if hits > best_hits:
            best_hits = hits
            best_offset = offset

    # Require at least 2 verified headings (or >50% of small candidate list)
    min_required = min(2, len(candidates))
    if best_hits < min_required:
        return [], 0, "none"

    verified: List[SectionBoundary] = []
    for title, printed_page in candidates:
        pdf_page = printed_page + best_offset
        if 1 <= pdf_page <= total_pages and _heading_present_on_page(reader, pdf_page, title):
            verified.append(SectionBoundary(title=title, start_page=pdf_page, level=1))

    verified = _dedupe_boundaries(verified, total_pages)
    if len(verified) < 2:
        return [], 0, "none"

    return verified, best_offset, "toc"


def _boundaries_to_units(
    boundaries: Sequence[SectionBoundary],
    total_pages: int,
) -> List[Tuple[int, int, str]]:
    """Convert ordered start boundaries into contiguous (start, end, title) units."""
    units: List[Tuple[int, int, str]] = []
    if not boundaries:
        return [(1, total_pages, "Document")]

    # Cover any front-matter pages before the first boundary
    if boundaries[0].start_page > 1:
        units.append((1, boundaries[0].start_page - 1, "Front_Matter"))

    for idx, b in enumerate(boundaries):
        end_page = (
            boundaries[idx + 1].start_page - 1
            if idx + 1 < len(boundaries)
            else total_pages
        )
        if end_page >= b.start_page:
            units.append((b.start_page, end_page, b.title))
    return units


def _split_oversized_unit(
    start: int,
    end: int,
    title: str,
    min_pages: int,
    max_pages: int,
) -> List[Tuple[int, int, str]]:
    """Evenly subdivide a unit larger than max_pages into balanced sub-units."""
    length = end - start + 1
    if length <= max_pages:
        return [(start, end, title)]

    # Choose number of parts so each part is <= max_pages and as balanced as possible
    num_parts = (length + max_pages - 1) // max_pages
    base_size = length // num_parts
    remainder = length % num_parts

    parts: List[Tuple[int, int, str]] = []
    cur = start
    for part_idx in range(num_parts):
        size = base_size + (1 if part_idx < remainder else 0)
        part_end = cur + size - 1
        label = f"{title} (Part {part_idx + 1})"
        parts.append((cur, part_end, label))
        cur = part_end + 1
    return parts


def plan_chunks(
    total_pages: int,
    boundaries: Sequence[SectionBoundary],
    min_pages: int,
    max_pages: int,
    overlap: int = 0,
    printed_offset: int = 0,
) -> List[PlannedChunk]:
    """Group tiny 1-3 page sections and subdivide oversized ones into 10-15p chunks."""
    if total_pages <= 0:
        raise ValueError("PDF has 0 pages.")
    if overlap not in (0, 1):
        raise ValueError("--overlap must be 0 or 1.")
    if min_pages < 1 or max_pages < min_pages:
        raise ValueError("Invalid min/max page bounds.")

    raw_units = _boundaries_to_units(boundaries, total_pages)

    # First subdivide any single unit that exceeds max_pages
    units: List[Tuple[int, int, str]] = []
    for start, end, title in raw_units:
        units.extend(_split_oversized_unit(start, end, title, min_pages, max_pages))

    # Greedily pack contiguous units into chunks within [min_pages, max_pages]
    grouped: List[Tuple[int, int, List[str]]] = []
    cur_start, cur_end, cur_titles = units[0][0], units[0][1], [units[0][2]]

    for start, end, title in units[1:]:
        combined_len = end - cur_start + 1
        cur_len = cur_end - cur_start + 1
        unit_len = end - start + 1

        # Always merge tiny 1-3 page units when they fit; otherwise merge if
        # current chunk is below min_pages and combined size <= max_pages.
        should_merge = combined_len <= max_pages and (
            cur_len < min_pages or unit_len <= 3
        )
        if should_merge:
            cur_end = end
            cur_titles.append(title)
        else:
            grouped.append((cur_start, cur_end, cur_titles))
            cur_start, cur_end, cur_titles = start, end, [title]

    grouped.append((cur_start, cur_end, cur_titles))

    # If the trailing chunk is very small (<= 3 pages) and fits in previous chunk, merge it
    if len(grouped) >= 2:
        last_start, last_end, last_titles = grouped[-1]
        prev_start, prev_end, prev_titles = grouped[-2]
        if (last_end - last_start + 1) <= 3 and (last_end - prev_start + 1) <= max_pages:
            grouped[-2] = (prev_start, last_end, prev_titles + last_titles)
            grouped.pop()

    # Apply optional 1-page overlap for cross-page context
    chunks: List[PlannedChunk] = []
    for idx, (start, end, titles) in enumerate(grouped, start=1):
        adj_start = max(1, start - overlap) if idx > 1 else start
        chunks.append(
            PlannedChunk(
                chunk_number=idx,
                pdf_page_start=adj_start,
                pdf_page_end=end,
                sections=titles,
                printed_offset=printed_offset,
            )
        )
    return chunks


def split_pdf(
    pdf_path: Path,
    output_dir: Path,
    min_pages: int = 10,
    max_pages: int = 15,
    overlap: int = 0,
) -> Tuple[List[PlannedChunk], Path, str]:
    """Slice a single PDF into lossless chunks, write manifest CSV, and verify."""
    if not pdf_path.is_file():
        raise FileNotFoundError(f"PDF not found: {pdf_path}")

    reader = PdfReader(str(pdf_path))
    total_pages = len(reader.pages)
    if total_pages == 0:
        raise ValueError(f"PDF has 0 pages: {pdf_path}")

    # 1. Outline -> 2. TOC -> 3. Fixed-size fallback
    boundaries, method = detect_outline_boundaries(reader, max_pages=max_pages)
    printed_offset = 0
    if not boundaries:
        boundaries, printed_offset, method = detect_toc_boundaries(reader)
    if not boundaries:
        method = "fixed"

    chunks = plan_chunks(
        total_pages=total_pages,
        boundaries=boundaries,
        min_pages=min_pages,
        max_pages=max_pages,
        overlap=overlap,
        printed_offset=printed_offset,
    )

    output_dir.mkdir(parents=True, exist_ok=True)
    # Remove stale chunk PDFs from previous runs in the same output_dir
    for stale in output_dir.glob("chunk_*.pdf"):
        stale.unlink()

    manifest_rows = []
    verified_page_sum = 0

    for chunk in chunks:
        writer = PdfWriter()
        for page_num in range(chunk.pdf_page_start, chunk.pdf_page_end + 1):
            writer.add_page(reader.pages[page_num - 1])

        out_path = output_dir / chunk.filename
        with out_path.open("wb") as fh:
            writer.write(fh)

        # Verify written chunk reopens cleanly with > 0 pages
        check_reader = PdfReader(str(out_path))
        actual_pages = len(check_reader.pages)
        if actual_pages <= 0:
            raise AssertionError(f"Verification failed: {out_path.name} has 0 pages.")
        if actual_pages != chunk.page_count:
            raise AssertionError(
                f"Verification failed: {out_path.name} expected {chunk.page_count} "
                f"pages, got {actual_pages}."
            )
        verified_page_sum += actual_pages

        manifest_rows.append(
            {
                "chunk_number": chunk.chunk_number,
                "filename": chunk.filename,
                "sections_included": " | ".join(chunk.sections),
                "pdf_page_start": chunk.pdf_page_start,
                "pdf_page_end": chunk.pdf_page_end,
                "printed_page_range": chunk.printed_page_range,
                "page_count": actual_pages,
            }
        )

    if overlap == 0 and verified_page_sum != total_pages:
        raise AssertionError(
            f"Verification failed: sum(chunk_page_counts)={verified_page_sum} "
            f"!= total_pages={total_pages}."
        )

    manifest_path = output_dir / "split_manifest.csv"
    with manifest_path.open("w", newline="", encoding="utf-8") as csvfile:
        writer_csv = csv.DictWriter(csvfile, fieldnames=MANIFEST_FIELDS)
        writer_csv.writeheader()
        writer_csv.writerows(manifest_rows)

    return chunks, manifest_path, method


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Losslessly split FRC Game Manual PDFs into 10-15 page chunks."
    )
    parser.add_argument("--pdf", type=Path, help="Single PDF path to split.")
    parser.add_argument("--current", type=Path, help="Current season Game Manual PDF.")
    parser.add_argument("--previous", type=Path, help="Previous season Game Manual PDF.")
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path(".tmp/chunks"),
        help="Output directory for chunk PDFs and split_manifest.csv.",
    )
    parser.add_argument("--min-pages", type=int, default=10, help="Target min pages/chunk.")
    parser.add_argument("--max-pages", type=int, default=15, help="Target max pages/chunk.")
    parser.add_argument(
        "--overlap",
        type=int,
        choices=(0, 1),
        default=0,
        help="Optional cross-page overlap (0 or 1).",
    )
    args = parser.parse_args(argv)
    if not args.pdf and not (args.current or args.previous):
        parser.error("Provide --pdf or at least one of --current / --previous.")
    if args.pdf and (args.current or args.previous):
        parser.error("Use either --pdf OR --current/--previous, not both.")
    return args


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    jobs: List[Tuple[str, Path, Path]] = []
    if args.pdf:
        jobs.append(("single", args.pdf, args.output_dir))
    else:
        if args.current:
            jobs.append(("current", args.current, args.output_dir / "current"))
        if args.previous:
            jobs.append(("previous", args.previous, args.output_dir / "previous"))

    for label, pdf_path, out_dir in jobs:
        chunks, manifest_path, method = split_pdf(
            pdf_path=pdf_path,
            output_dir=out_dir,
            min_pages=args.min_pages,
            max_pages=args.max_pages,
            overlap=args.overlap,
        )
        total = sum(c.page_count for c in chunks)
        print(
            f"[{label}] Split {pdf_path.name} -> {len(chunks)} chunks "
            f"(method={method}, sum_pages={total}, overlap={args.overlap})"
        )
        print(f"[{label}] Manifest: {manifest_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
