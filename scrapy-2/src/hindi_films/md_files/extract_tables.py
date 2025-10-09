#!/usr/bin/env python3
"""
test.py -- Read year OR local HTML file and convert tables to Markdown only.
Applies HTML_EXCLUSION_RULES to skip rows with red-links / excluded patterns.

Usage:
  python test.py 1950
  python test.py "G:\scrapy\scrapy-2\data\raw_data\hindi_films\html_files\output_1950.html"
"""
import argparse
import os
import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup, NavigableString

# --------------------------
# Exclusion rules (applied to each table row)
# --------------------------
HTML_EXCLUSION_RULES = {
    # Only look at the movie title cell (first <td>)
    "css_selectors": [
        'td:first-of-type i > a.new',
        'td:first-of-type i > a[title$="(page does not exist)"]',
        'td:first-of-type > a.new',
        'td:first-of-type > a[title$="(page does not exist)"]',
    ],
    # Avoid global title checks so actor redlinks don’t exclude the row
    "exact_titles": [],
    "title_endswith": [],
    "row_text_contains": [],
}

# --------------------------
# Inclusion rule: keep only these columns (order matters)
# We removed Title_Href so output is cleaner Markdown-only.
# --------------------------
INCLUDED_COLUMNS = ["Title", "Director", "Cast", "Genre", "Notes/Music"]

# mapping of alias/lowercase header -> canonical included column
# add more aliases if you see different header text in your source tables
COLUMN_ALIASES = {
    "title": "Title",
    "film": "Title",
    "name": "Title",

    "director": "Director",
    "dir": "Director",

    "cast": "Cast",
    "starring": "Cast",
    "stars": "Cast",
    "actors": "Cast",

    "genre": "Genre",
    "category": "Genre",

    "notes": "Notes/Music",
    "music": "Notes/Music",
    "notes/music": "Notes/Music",
    "notes / music": "Notes/Music",
    "notesmusic": "Notes/Music",
    "notes & music": "Notes/Music",
    "notes &amp; music": "Notes/Music",
    "notes or music": "Notes/Music",
    "notes and music": "Notes/Music",
    "notes/music/others": "Notes/Music",
}

# --------------------------
# Default output location
# --------------------------
DEFAULT_MD_OUTDIR = r"G:\scrapy\scrapy-2\data\raw_data\hindi_films\md_files"

# --------------------------
# Helpers
# --------------------------
def infer_year_from_url(url: str, default: int = 1950) -> int:
    m = re.search(r'(19|20)\d{2}', url)
    return int(m.group(0)) if m else default

def is_local_html_path(path: str) -> bool:
    if not path:
        return False
    p = os.path.expanduser(path)
    p = os.path.abspath(p)
    return os.path.isfile(p) and p.lower().endswith((".html", ".htm"))

def row_matches_constraints(tr, rules) -> bool:
    """
    Returns True if the <tr> matches any of the exclusion rules.
    - checks CSS selectors relative to the tr
    - checks anchor title exact or endswith if provided
    - checks row_text_contains substrings in visible text
    """
    # CSS selectors applied relative to the tr
    for sel in rules.get("css_selectors", []):
        try:
            if tr.select_one(sel) is not None:
                return True
        except Exception:
            # if selector invalid for the parser, ignore
            pass

    # anchors with title checks
    for a in tr.find_all("a", title=True):
        title = a.get("title", "")
        if title in rules.get("exact_titles", []):
            return True
        if any(title.endswith(sfx) for sfx in rules.get("title_endswith", [])):
            return True

    # row text contains
    text = tr.get_text(" ", strip=True)
    if any(substr in text for substr in rules.get("row_text_contains", [])):
        return True

    return False

def compute_excluded_row_indices_for_table(table_tag, rules):
    """
    Walk rows in the table_tag and return a list of data row indices (0-based)
    that should be excluded. Header-only rows (no <td>) are skipped when counting.
    """
    excluded = []
    data_row_idx = -1
    for tr in table_tag.find_all("tr"):
        # skip header-only rows
        if tr.find("td") is None:
            continue
        data_row_idx += 1
        if row_matches_constraints(tr, rules):
            excluded.append(data_row_idx)
    return set(excluded)

# --------------------------
# Markdown conversion helpers (with inclusions)
# --------------------------
def _cell_to_markdown_text_and_first_href(td_tag, base_url: str):
    """
    Convert HTML cell -> Markdown text AND also return the first anchor href (absolute) if any.
    This version searches for anchors anywhere inside the td (nested or direct children),
    replaces every <a> with a Markdown link in a copy of the td, converts <br> to ', ',
    and returns (markdown_text, first_href_or_empty).
    """
    # Make a copy of the td HTML so we can modify it without touching original soup
    td_html = str(td_tag)
    td_copy = BeautifulSoup(td_html, "lxml")

    # convert <br> to ", " (replace with a NavigableString)
    for br in td_copy.find_all("br"):
        br.replace_with(NavigableString(", "))

    first_href = ""
    # Replace every <a> with markdown representation, capture the first href
    for a in td_copy.find_all("a"):
        href = a.get("href", "") or ""
        abs_href = urljoin(base_url, href) if href else ""
        if not first_href and abs_href:
            first_href = abs_href
        link_text = a.get_text(" ", strip=True)
        md_link = f"[{link_text}]({abs_href})" if abs_href else link_text
        a.replace_with(NavigableString(md_link))

    # After replacing anchors, get the text content (strip surrounding whitespace)
    text = td_copy.get_text(" ", strip=True)
    # collapse multiple whitespace into single spaces and return
    text = re.sub(r"\s+", " ", text).strip()
    return text, (first_href or "")

def canonicalize_header(h: str) -> str:
    """Map header text to canonical included column name (if possible)."""
    if h is None:
        return ""
    key = re.sub(r"\s+", " ", h.strip()).lower()
    key = key.replace("_", " ").strip()
    # try direct alias lookup
    if key in COLUMN_ALIASES:
        return COLUMN_ALIASES[key]
    # try more tolerant transformations
    key_simple = re.sub(r"[^\w/ ]+", "", key)
    key_simple = key_simple.strip()
    if key_simple in COLUMN_ALIASES:
        return COLUMN_ALIASES[key_simple]
    # fallback: title-case the header
    return h.strip()

def build_inclusion_index_map(headers):
    """
    Given a list of header strings (as found in the table),
    return a dict mapping canonical included column -> list of column indices in the table.
    Example return:
      { "Title": [0], "Director": [2], "Notes/Music": [4,6] }
    """
    index_map = {}
    for idx, h in enumerate(headers):
        canon = canonicalize_header(h)
        # If canon maps to one of the included columns, record it
        if canon in INCLUDED_COLUMNS:
            index_map.setdefault(canon, []).append(idx)
    return index_map

def select_and_extract_row_cells(display_cells, href_map, index_map):
    """
    Given:
      - display_cells: list of cell markdown/text strings for a row
      - href_map: dict mapping column index -> first-href-string (or "")
      - index_map: mapping canonical included column -> list of column indices in the table

    Produce an ordered list of cell values corresponding to INCLUDED_COLUMNS.
    If multiple indices map to the same included column, combine with ' | '.
    Missing columns become empty strings.
    """
    out = []
    for col in INCLUDED_COLUMNS:
        indices = index_map.get(col, [])
        if not indices:
            out.append("")  # column absent in this table
            continue

        # collect display cell texts for all mapped indices
        vals = []
        for i in indices:
            if i < len(display_cells):
                vals.append(display_cells[i].strip())
        out.append(" | ".join([v for v in vals if v]))
    return out

def table_tag_to_markdown(table_tag, base_url: str, exclusion_rules=HTML_EXCLUSION_RULES):
    """
    Convert a BeautifulSoup <table> to a Markdown table string,
    applying exclusion_rules to skip unwanted rows and applying inclusion rules
    to only keep INCLUDED_COLUMNS (in that order). Ensures Title column becomes a clickable markdown link.

    IMPORTANT: Only export the table if **all** INCLUDED_COLUMNS are present (after canonicalization).
    """
    # precompute excluded data-row indices
    excluded = compute_excluded_row_indices_for_table(table_tag, exclusion_rules)

    # find header row (list of header texts)
    # prefer <th> if present; else try first <tr> with <td> or <th>
    ths = table_tag.find_all("th")
    headers = []
    header_tr = None

    if ths:
        # There may be multiple ths across rows; try to use the top header row where they appear sequentially
        first_tr_with_th = None
        for tr in table_tag.find_all("tr"):
            if tr.find("th"):
                first_tr_with_th = tr
                break
        if first_tr_with_th:
            header_tr = first_tr_with_th
            headers = [h.get_text(" ", strip=True) for h in header_tr.find_all(["th", "td"])]
    else:
        # fallback: use first row that has td as header row
        for tr in table_tag.find_all("tr"):
            if tr.find_all(["th"]):
                header_tr = tr
                break
        if header_tr is None:
            for tr in table_tag.find_all("tr"):
                if tr.find_all("td"):
                    header_tr = tr
                    break
        if header_tr:
            headers = [c.get_text(" ", strip=True) for c in header_tr.find_all(["th", "td"])]

    # build index_map from table headers -> included canonical columns
    index_map = build_inclusion_index_map(headers)

    # If NOT all of the included columns are present in the table, skip the table entirely.
    # This enforces that a table must contain Title, Director, Cast, Genre, and Notes/Music
    if not all(col in index_map for col in INCLUDED_COLUMNS):
        return ""  # nothing to export for this table (missing required columns)

    rows = []
    # Now collect data rows, skipping excluded ones. We must count data-row index as in compute_excluded_row_indices_for_table
    data_row_idx = -1
    for tr in table_tag.find_all("tr"):
        tds = tr.find_all("td")
        if not tds:
            continue
        data_row_idx += 1
        if data_row_idx in excluded:
            continue

        # convert each td to markdown text and also capture first href if any for that td
        display_cells = []
        href_map = {}
        original_text_map = {}  # store raw visible text (no markdown) for each td index
        for idx, td in enumerate(tds):
            md_text, first_href = _cell_to_markdown_text_and_first_href(td, base_url)
            display_cells.append(md_text)
            if first_href:
                href_map[idx] = first_href
            # raw visible text (use td.get_text) - used to construct Title link if needed
            original_text_map[idx] = td.get_text(" ", strip=True)

        # Ensure Title column shows as clickable markdown even if anchor was nested
        title_indices = index_map.get("Title", [])
        for ti in title_indices:
            if ti in href_map and ti < len(display_cells):
                raw = original_text_map.get(ti, "").strip()
                if not raw:
                    # fallback to existing display cell text without markdown (strip any existing [text](url) pattern)
                    raw = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", display_cells[ti]).strip()
                href = href_map.get(ti, "")
                if href:
                    display_cells[ti] = f"[{raw}]({href})"

        # extract only the included columns (and combine when necessary)
        extracted = select_and_extract_row_cells(display_cells, href_map, index_map)
        rows.append(extracted)

    # if no rows remain after exclusion, skip table
    if not rows:
        return ""

    # Build headers for output: use INCLUDED_COLUMNS as Markdown header labels
    out_headers = INCLUDED_COLUMNS.copy()
    header_line = "| " + " | ".join(out_headers) + " |"
    sep_line = "| " + " | ".join("---" for _ in out_headers) + " |"

    body_lines = []
    for r in rows:
        r_padded = r + [""] * (len(out_headers) - len(r))
        body_lines.append("| " + " | ".join(r_padded) + " |")

    return "\n".join([header_line, sep_line] + body_lines)

def html_to_markdown(html: str, base_url: str, page_title: str = None):
    """Convert full HTML page -> Markdown (applies exclusions per table and inclusion rules)"""
    soup = BeautifulSoup(html, "lxml")
    out_lines = []
    title_tag = soup.find("h1")

    if not title_tag and page_title:
        out_lines.append(f"# {page_title}\n")
    elif title_tag:
        out_lines.append(f"# {title_tag.get_text(' ', strip=True)}\n")

    tables = soup.find_all("table")
    if not tables:
        out_lines.append("_No tables found in this HTML file._\n")
        return "\n".join(out_lines)

    for idx, t in enumerate(tables):
        cap = t.find("caption")
        if cap:
            cap_text = cap.get_text(" ", strip=True)
            out_lines.append(f"## Table {idx+1}: {cap_text}\n")
        else:
            out_lines.append(f"## Table {idx+1}\n")
        md_table = table_tag_to_markdown(t, base_url, exclusion_rules=HTML_EXCLUSION_RULES)
        if md_table:
            out_lines.append(md_table + "\n")
        else:
            out_lines.append("_(table empty after applying exclusion/inclusion rules)_\n")

    return "\n".join(out_lines)

# --------------------------
# Local HTML processing
# --------------------------
def process_local_html_to_md(file_path: str, year: int | None = None, language: str = "Hindi",
                             md_outdir: str = DEFAULT_MD_OUTDIR):
    os.makedirs(md_outdir, exist_ok=True)
    abs_path = os.path.abspath(os.path.expanduser(file_path))
    if not os.path.isfile(abs_path):
        raise FileNotFoundError(f"Local file not found: {abs_path}")

    inferred_year = infer_year_from_url(abs_path, default=1950)
    yr = year if year is not None else inferred_year

    with open(abs_path, "r", encoding="utf-8") as f:
        html = f.read()

    base_url = "https://en.wikipedia.org"
    md_text = html_to_markdown(html, base_url, page_title=f"List of {language} films of {yr}")

    md_filename = f"output_{yr}.md"
    md_path = os.path.join(md_outdir, md_filename)
    with open(md_path, "w", encoding="utf-8") as f:
        f.write(md_text)

    print(f"✅ Markdown saved at: {md_path}")

# --------------------------
# Main function
# --------------------------
def main():
    parser = argparse.ArgumentParser(description="Read local HTML file and convert it to Markdown only (with exclusion and inclusion rules).")
    parser.add_argument("target", help="Either a year like 1950 OR a local HTML path")
    parser.add_argument("--year", type=int, default=None, help="Override year (e.g., 1950)")
    parser.add_argument("--outdir", type=str, default=None, help="Output directory for markdown files")
    args = parser.parse_args()

    md_outdir = args.outdir if args.outdir else DEFAULT_MD_OUTDIR

    target = args.target

    # If target looks like a year AND file exists locally, use it
    if re.fullmatch(r"(19|20)\d{2}", target):
        expected_local = rf"G:\scrapy\scrapy-2\data\raw_data\hindi_films\html_files\output_{target}.html"
        if os.path.isfile(expected_local):
            print(f"Found local HTML for year {target}: {expected_local}")
            process_local_html_to_md(expected_local, year=int(target), md_outdir=md_outdir)
            return
        else:
            print(f"🤔 Hmm... I couldn’t find. ⚠️ Local HTML file for output_{target}.html. Please check your folder or file name or Did you forget to download it?")
            return

    # If direct local HTML path
    if is_local_html_path(target):
        process_local_html_to_md(target, year=args.year, md_outdir=md_outdir)
        return

    print("❌ Please provide a valid local HTML file or year with corresponding HTML file.")

if __name__ == "__main__":
    main()
