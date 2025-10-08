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

from bs4 import BeautifulSoup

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
# Markdown conversion helpers (with exclusions)
# --------------------------
def _cell_to_markdown_text(td_tag, base_url: str):
    """Convert HTML cell -> Markdown text"""
    for br in td_tag.find_all("br"):
        br.replace_with(", ")

    parts = []
    for elem in td_tag.children:
        if getattr(elem, "name", None) == "a":
            href = elem.get("href", "")
            abs_href = urljoin(base_url, href)
            text = elem.get_text(" ", strip=True)
            parts.append(f"[{text}]({abs_href})")
        elif getattr(elem, "name", None):
            text = elem.get_text(" ", strip=True)
            if text:
                parts.append(text)
        else:
            txt = str(elem).strip()
            if txt:
                parts.append(txt)

    return " ".join(parts).strip()

def table_tag_to_markdown(table_tag, base_url: str, exclusion_rules=HTML_EXCLUSION_RULES):
    """
    Convert a BeautifulSoup <table> to a Markdown table string,
    applying exclusion_rules to skip unwanted rows.
    """
    # precompute excluded data-row indices
    excluded = compute_excluded_row_indices_for_table(table_tag, exclusion_rules)

    rows = []
    headers = []
    ths = table_tag.find_all("th")

    if ths:
        # use all <th> texts as header (flatten order)
        headers = [h.get_text(" ", strip=True) for h in ths]
        # now collect body rows while skipping excluded data rows
        data_row_idx = -1
        for tr in table_tag.find_all("tr"):
            tds = tr.find_all("td")
            if not tds:
                continue
            data_row_idx += 1
            if data_row_idx in excluded:
                # skip this data row
                continue
            rows.append([_cell_to_markdown_text(td, base_url) for td in tds])
    else:
        # fallback: infer headers from first row (if present), then process remaining rows
        trs = table_tag.find_all("tr")
        if not trs:
            return ""
        # find first row that has cells to use as header
        header_tr = None
        for tr in trs:
            if tr.find_all(["th"]):
                header_tr = tr
                break
        if header_tr is None:
            # use first tr with td as header
            for tr in trs:
                if tr.find_all("td"):
                    header_tr = tr
                    break

        if header_tr is None:
            return ""

        # Build header labels
        first_cells = header_tr.find_all(["th", "td"])
        headers = [c.get_text(" ", strip=True) for c in first_cells]

        # Collect body rows after header_tr
        # Determine starting position in trs
        start_collect = False
        data_row_idx = -1
        for tr in trs:
            if not start_collect:
                if tr is header_tr:
                    start_collect = True
                continue
            # now tr are below header_tr
            tds = tr.find_all("td")
            if not tds:
                continue
            data_row_idx += 1
            if data_row_idx in excluded:
                continue
            rows.append([_cell_to_markdown_text(td, base_url) for td in tds])

    # if no rows remain after exclusion, skip table
    if not rows:
        return ""

    # ensure header length matches columns
    col_count = max(len(headers), max((len(r) for r in rows), default=0))
    if len(headers) < col_count:
        headers += [f"Col{i+1}" for i in range(len(headers), col_count)]

    header_line = "| " + " | ".join(headers) + " |"
    sep_line = "| " + " | ".join("---" for _ in headers) + " |"
    body_lines = []
    for r in rows:
        r_padded = r + [""] * (col_count - len(r))
        body_lines.append("| " + " | ".join(r_padded) + " |")

    return "\n".join([header_line, sep_line] + body_lines)

def html_to_markdown(html: str, base_url: str, page_title: str = None):
    """Convert full HTML page -> Markdown (applies exclusions per table)"""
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
            out_lines.append("_(table empty after applying exclusion rules)_\n")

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
    parser = argparse.ArgumentParser(description="Read local HTML file and convert it to Markdown only (with exclusion rules).")
    parser.add_argument("target", help="Either a year like 1950 OR a local HTML path")
    parser.add_argument("--year", type=int, default=None, help="Override year (e.g., 1950)")
    args = parser.parse_args()

    target = args.target

    # If target looks like a year AND file exists locally, use it
    if re.fullmatch(r"(19|20)\d{2}", target):
        expected_local = rf"G:\scrapy\scrapy-2\data\raw_data\hindi_films\html_files\output_{target}.html"
        if os.path.isfile(expected_local):
            print(f"Found local HTML for year {target}: {expected_local}")
            process_local_html_to_md(expected_local, year=int(target))
            return
        else:
            print(f"🤔 Hmm... I couldn’t find. ⚠️ Local HTML file for output_{target}.html. Please check your folder or file name or Did you forget to download it?")
            return

    # If direct local HTML path
    if is_local_html_path(target):
        process_local_html_to_md(target, year=args.year)
        return

    print("❌ Please provide a valid local HTML file or year with corresponding HTML file.")

if __name__ == "__main__":
    main()
