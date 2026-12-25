# Workflow: `split_manuals`

## Purpose
Losslessly slice FRC Game Manual PDFs (current season and/or previous season) into **10–15 page** chunks using Python (`pypdf`), preserving vector text, tables, colors, hyperlinks, and diagrams (no OCR or image rasterizing).

## Matching Script
- `execution/split_manuals.py`

## Inputs
- One PDF via `--pdf <path>`, **or** two PDFs via `--current <path> --previous <path>`.
- Optional flags:
  - `--output-dir <path>` (default: `.tmp/chunks`)
  - `--min-pages <int>` (default: `10`)
  - `--max-pages <int>` (default: `15`)
  - `--overlap <0|1>` (default: `0`; `1` only when cross-page context is needed)

## Boundary Detection Priority
1. **PDF Bookmarks / Outline:** Level 1 bookmarks; expand to Level 2 for oversized sections exceeding `--max-pages`.
2. **TOC Text Fallback (pages 1–12):** Parse table-of-contents lines, compute printed-vs-PDF page offset, and verify heading text appears on each candidate start page.
3. **Fixed-Size Chunks Fallback:** Slice evenly when neither outline nor TOC yields usable boundaries.

Tiny adjacent sections (**1–3 pages**) are grouped together to fit within the **10–15 page** target range. Sections still larger than `--max-pages` are subdivided cleanly.

## Naming & Output
- Chunk filename: `chunk_01_<Short_Section_Label>_p<start>-p<end>.pdf` (zero-padded chunk number, ASCII/underscores only).
- Manifest file: `split_manifest.csv` inside each manual's output directory with columns:
  `chunk_number,filename,sections_included,pdf_page_start,pdf_page_end,printed_page_range,page_count`
- When both `--current` and `--previous` are passed, outputs go into `<output-dir>/current/` and `<output-dir>/previous/`.

## Verification Rules
- Every generated chunk PDF must reopen cleanly via `pypdf` with `page_count > 0`.
- When `overlap == 0`, assert `sum(chunk_page_counts) == total_pages`.
- Script exits non-zero if any verification assertion fails.

## Example Usage
```powershell
# Single manual
python execution/split_manuals.py --pdf "2026_GameManual.pdf" --output-dir ".tmp/chunks/current"

# Both manuals
python execution/split_manuals.py --current "2026_GameManual.pdf" --previous "2025_GameManual.pdf" --output-dir ".tmp/chunks"
```

## Dependencies
- `pypdf` (`pip install pypdf`)
