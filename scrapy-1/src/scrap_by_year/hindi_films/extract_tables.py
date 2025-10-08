#!/usr/bin/env python3
"""
extract_tables.py  (final, year-or-URL + exact record schema)

- Accepts a YEAR like "1950" OR a full Wikipedia URL.
- Saves HTML, Markdown.
- Extracts tables to JSON (full tables + flattened 'records').

Flattened record EXACT order & structure:
  Year,
  Title,
  Director,
  Cast,
  Genre,
  Year_Link: { "year": "<YYYY>", "href_relative": "/wiki/List_of_Hindi_films_of_<YYYY>", "href": "https://en.wikipedia.org/wiki/List_of_Hindi_films_of_<YYYY>" },
  Title_Link:    { "text", "href_relative", "href", "href_id" }     (single)
  Director_Link: { "text", "href_relative", "href", "href_id" }     (single)
  Cast_Links:    [ { "text", "href_relative", "href", "href_id" }, ... ]  (plural)

Outputs (example):
  G:\\scrapy\\scrapy-1\\data\\scrapy_by_year\\hindi_films\\raw_data\\html_films\\output_1950.html
  G:\\scrapy\\scrapy-1\\data\\scrapy_by_year\\hindi_films\\raw_data\\md_files\\output_1950.md
  G:\\scrapy\\scrapy-1\\data\\scrapy_by_year\\hindi_films\\raw_data\\raw_json_files\\raw_json_1950.json
"""
import asyncio
import argparse
import json
import os
import re
from urllib.parse import urlparse, urljoin
import uuid

import pandas as pd
from bs4 import BeautifulSoup

from crawl4ai import AsyncWebCrawler, BrowserConfig, CrawlerRunConfig, CacheMode
from crawl4ai.markdown_generation_strategy import DefaultMarkdownGenerator
from crawl4ai.content_filter_strategy import PruningContentFilter

# --------------------------
# Constraint rules (edit me)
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

# Columns we want in the flattened records (Genre optional)
TARGET_COLS = ["Title", "Director", "Cast", "Genre"]

# ---------- helpers ----------
def _norm_header(h: str) -> str:
    h = (h or "").strip()
    h = re.sub(r"\s+", " ", h)
    aliases = {
        "film": "Title",
        "movie": "Title",
        "title": "Title",
        "director": "Director",
        "directors": "Director",
        "cast": "Cast",
        "star cast": "Cast",
        "starring": "Cast",
        "lead cast": "Cast",
        "actors": "Cast",
        "genre": "Genre",
        "genres": "Genre",
        "category": "Genre",
    }
    key = h.lower()
    return aliases.get(key, h)


def row_matches_constraints(tr, rules) -> bool:
    for sel in rules.get("css_selectors", []):
        if tr.select_one(sel) is not None:
            return True
    for a in tr.find_all("a", title=True):
        title = a.get("title", "")
        if title in rules.get("exact_titles", []):
            return True
        if any(title.endswith(sfx) for sfx in rules.get("title_endswith", [])):
            return True
    text = tr.get_text(" ", strip=True)
    if any(substr in text for substr in rules.get("row_text_contains", [])):
        return True
    return False


def compute_excluded_row_indices_for_table(table_tag, rules):
    excluded = []
    data_row_idx = -1
    for tr in table_tag.find_all("tr"):
        if tr.find("td") is None:
            continue
        data_row_idx += 1
        if row_matches_constraints(tr, rules):
            excluded.append(data_row_idx)
    return excluded


def _first_or_none(lst):
    return lst[0] if lst else None


def _year_link_object(year: int, language: str = "Hindi") -> dict:
    # EXACT keys & year as STRING
    return {
        "year": str(year),
        "href_relative": f"/wiki/List_of_{language}_films_of_{year}",
        "href": f"https://en.wikipedia.org/wiki/List_of_{language}_films_of_{year}",
    }


def infer_year_from_url(url: str, default: int = 1950) -> int:
    path = urlparse(url).path
    m = re.search(r'(19|20)\d{2}', path)
    if m:
        return int(m.group(0))
    return default


def normalize_target_to_url_and_year(target: str, language: str = "Hindi"):
    """
    Accepts either a year like '1950' or a full URL.
    Returns (url, year:int).
    """
    target = str(target).strip()
    m = re.fullmatch(r"(19|20)\d{2}", target)
    if m:
        y = int(target)
        url = f"https://en.wikipedia.org/wiki/List_of_{language}_films_of_{y}"
        return url, y
    # assume it's a URL
    url = target
    y = infer_year_from_url(url, default=1950)
    return url, y

# ---------- href_id generator ----------
def generate_unique_href_id(existing_set: set) -> str:
    """
    Generate a UUID4 string that's not in existing_set.
    existing_set should contain UUID strings.
    Returns the UUID string and adds it to existing_set.
    """
    while True:
        val = str(uuid.uuid4())
        if val not in existing_set:
            existing_set.add(val)
            return val


def collect_cell_anchor_maps_for_table(table_tag, base_url: str, href_id_set: set = None):
    """
    For each DATA row and each <td>, collect all anchors in that cell:
    Returns (per_row, href_id_set)
    per_row: list(rows) of list(cells) of dicts:
      { "text": "...", "href_relative": "REL", "href": "ABS", "href_id": "<uuid4-string>" }
    """
    if href_id_set is None:
        href_id_set = set()

    per_row = []
    for tr in table_tag.find_all("tr"):
        tds = tr.find_all("td")
        if not tds:
            continue  # skip header rows
        row_cells = []
        for td in tds:
            anchors = []
            for a in td.find_all("a"):
                if not a.has_attr("href"):
                    continue
                rel = a.get("href", "")
                absu = urljoin(base_url, rel)
                href_id = generate_unique_href_id(href_id_set)
                anchors.append({
                    "text": a.get_text(strip=True),
                    "href_relative": rel,
                    "href": absu,
                    "href_id": href_id
                })
            row_cells.append(anchors)
        per_row.append(row_cells)
    return per_row, href_id_set

# ---------- core extraction ----------
def extract_tables_from_html_with_constraints(
    html: str,
    rules: dict,
    base_url: str,
    year: int,
    language: str = "Hindi",
    debug: bool = False
):
    """
    Build:
      tables_json: full tables with per-column *_Links
      flattened_records: ordered items per your format
    """
    tables_json = []
    flattened_records = []

    soup = BeautifulSoup(html, "lxml")
    soup_tables = soup.find_all("table")

    try:
        dfs = pd.read_html(html)
    except ValueError:
        return [], []

    # shared set to ensure href_id uniqueness across the whole page
    global_href_id_set = set()

    for idx, df in enumerate(dfs):
        table_tag = soup_tables[idx] if idx < len(soup_tables) else None

        # Normalize columns, alias headers
        df.columns = [str(c) for c in df.columns]
        df = df.rename(columns={orig: _norm_header(orig) for orig in df.columns})

        # Collect cell anchors aligned to DATA rows (now also returns href_id set)
        if table_tag:
            cell_anchor_maps, global_href_id_set = collect_cell_anchor_maps_for_table(table_tag, base_url, href_id_set=global_href_id_set)
        else:
            cell_anchor_maps = [[] for _ in range(len(df))]

        # Compute exclusions on DATA rows
        to_exclude = compute_excluded_row_indices_for_table(table_tag, rules) if table_tag else []

        # Apply exclusions to df and anchors
        if to_exclude:
            exclude_set = set(to_exclude)
            keep_mask = [i not in exclude_set for i in range(len(df))]
            min_len = min(len(keep_mask), len(cell_anchor_maps), len(df))
            keep_mask = keep_mask[:min_len]
            df = df.iloc[:min_len, :].loc[keep_mask].reset_index(drop=True)
            cell_anchor_maps = [m for i, m in enumerate(cell_anchor_maps[:min_len]) if keep_mask[i]]

        # Sync lengths
        if len(cell_anchor_maps) < len(df):
            cell_anchor_maps.extend([[] for _ in range(len(df) - len(cell_anchor_maps))])
        elif len(cell_anchor_maps) > len(df):
            cell_anchor_maps = cell_anchor_maps[:len(df)]

        # Build full-table *_Links / *_Link columns (kept for completeness)
        df = df.copy()
        base_cols = list(df.columns)
        for col_idx, col_name in enumerate(base_cols):
            col_links = []
            for row_idx in range(len(df)):
                row_cells = cell_anchor_maps[row_idx] if row_idx < len(cell_anchor_maps) else []
                anchors_here = row_cells[col_idx] if (isinstance(row_cells, list) and col_idx < len(row_cells)) else []
                if not isinstance(anchors_here, list):
                    anchors_here = []
                col_links.append(anchors_here)

            # Naming rule:
            # - Title, Director, Genre → singular (_Link)
            # - Cast, Notes/Music, and all others → plural (_Links)
            normalized = col_name.strip().lower()
            if normalized in ["title", "director", "genre"]:
                link_col_name = f"{col_name}_Link"
            else:
                link_col_name = f"{col_name}_Links"

            # Add column with link structures
            df[link_col_name] = col_links

        # Caption (if any)
        caption = None
        if table_tag is not None:
            cap = table_tag.find("caption")
            if cap:
                caption = cap.get_text(strip=True)

        if debug:
            try:
                bs4_data_rows = sum(1 for tr in (table_tag.find_all('tr') if table_tag else []) if tr.find('td') is not None)
            except Exception:
                bs4_data_rows = None
            print(f"[Table {idx}] df.shape={df.shape}, bs4_data_rows={bs4_data_rows}, anchor_rows={len(cell_anchor_maps)}")

        tables_json.append({
            "table_index": idx,
            "caption": caption,
            "headers": list(df.columns),
            "rows": df.to_dict(orient="records"),
        })

        # ---- Flattened records in EXACT order ----
        present_targets = [c for c in TARGET_COLS if c in base_cols]
        if not present_targets:
            continue

        # map original (non *_Link/Links) column position → to find anchors
        col_pos = {c: i for i, c in enumerate(base_cols)}

        year_link_obj = _year_link_object(year, language=language)

        for r_idx in range(len(df)):
            # insertion order matters in Python 3.7+ dict
            rec = {
                "Year": year,
                "Title": df.at[r_idx, "Title"] if "Title" in df.columns else None,
                "Director": df.at[r_idx, "Director"] if "Director" in df.columns else None,
                "Cast": df.at[r_idx, "Cast"] if "Cast" in df.columns else None,
                "Genre": df.at[r_idx, "Genre"] if "Genre" in df.columns else None,
                "Year_Link": year_link_obj,  # object with year, href_relative, href (year is string)
                "Title_Link": None,          # single object
                "Director_Link": None,       # single object
                "Cast_Links": [],            # list
            }

            # Title_Link: first anchor from Title cell (already contains href_id)
            if "Title" in col_pos and r_idx < len(cell_anchor_maps):
                anchors = cell_anchor_maps[r_idx][col_pos["Title"]] if col_pos["Title"] < len(cell_anchor_maps[r_idx]) else []
                rec["Title_Link"] = _first_or_none(anchors)

            # Director_Link: first anchor from Director cell
            if "Director" in col_pos and r_idx < len(cell_anchor_maps):
                anchors = cell_anchor_maps[r_idx][col_pos["Director"]] if col_pos["Director"] < len(cell_anchor_maps[r_idx]) else []
                rec["Director_Link"] = _first_or_none(anchors)

            # Cast_Links: all anchors from Cast cell
            if "Cast" in col_pos and r_idx < len(cell_anchor_maps):
                anchors = cell_anchor_maps[r_idx][col_pos["Cast"]] if col_pos["Cast"] < len(cell_anchor_maps[r_idx]) else []
                rec["Cast_Links"] = anchors or []

            flattened_records.append(rec)

    return tables_json, flattened_records

async def fetch_and_extract(
    url: str,
    outdir: str = r"G:\\scrapy\\scrapy-1\\data\\scrapy_by_year\\hindi_films\\raw_data",
    bypass_cache: bool = True,
    use_fit_markdown: bool = True,
    page_timeout_ms: int = 60000,
    debug: bool = False,
    year: int | None = None,
    language: str = "Hindi",
):
    """
    Crawl URL, save HTML/MD, extract tables to JSON with constraints and anchors.
    Saves exactly to:
      <outdir>\\html_films\\output_<year>.html
      <outdir>\\md_files\\output_<year>.md
      <outdir>\\raw_json_files\\raw_json_<year>.json
    """
    # Ensure target folders exist (uses the exact names requested)
    html_dir = os.path.join(outdir, "html_films")
    md_dir = os.path.join(outdir, "md_files")
    json_dir = os.path.join(outdir, "raw_json_files")
    for d in (html_dir, md_dir, json_dir):
        os.makedirs(d, exist_ok=True)

    # Decide year and base_name
    yr = year if year is not None else infer_year_from_url(url, default=1950)
    base_name = f"output_{yr}"

    md_gen = DefaultMarkdownGenerator(
        content_filter=PruningContentFilter(threshold=0.35, threshold_type="fixed")
    )

    run_cfg = CrawlerRunConfig(
        cache_mode=CacheMode.BYPASS if bypass_cache else CacheMode.DEFAULT,
        markdown_generator=md_gen,
        page_timeout=page_timeout_ms,
    )
    browser_cfg = BrowserConfig(headless=True)

    async with AsyncWebCrawler(config=browser_cfg) as crawler:
        result = await crawler.arun(url=url, config=run_cfg)

    if not getattr(result, "success", True):
        raise RuntimeError(f"Failed to crawl: {url}")

    markdown = getattr(result.markdown, "fit_markdown", None) if use_fit_markdown else None
    if not markdown:
        markdown = getattr(result, "markdown", None)

    html = getattr(result, "html", None)
    if not html:
        raise RuntimeError("Crawler returned no HTML content.")

    # Save HTML/MD in the exact locations
    html_path = os.path.join(html_dir, f"{base_name}.html")
    with open(html_path, "w", encoding="utf-8") as f:
        f.write(html)

    md_path = None
    if markdown:
        md_path = os.path.join(md_dir, f"{base_name}.md")
        with open(md_path, "w", encoding="utf-8") as f:
            f.write(markdown)

    # Extract tables → JSON
    parsed = urlparse(url)
    base_url = f"{parsed.scheme}://{parsed.netloc}"
    tables, flattened_records = extract_tables_from_html_with_constraints(
        html, HTML_EXCLUSION_RULES, base_url, year=yr, language=language, debug=debug
    )

    payload = {
        "url": url,
        "year": yr,
        "num_tables": len(tables),
        "tables": tables,                 # full tables with *_Link(s) per column (anchors include href_id)
        "records": flattened_records,     # flattened list in the requested order/structure
        "exclusion_rules": HTML_EXCLUSION_RULES,
    }

    # Save JSON with the name raw_json_<year>.json
    json_filename = f"raw_json_{yr}.json"
    json_path = os.path.join(json_dir, json_filename)
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)

    return {
        "html_path": html_path,
        "markdown_path": md_path,
        "tables_json_path": json_path,
        "num_tables": len(tables),
        "num_records": len(flattened_records),
        "year": yr,
    }


def main():
    parser = argparse.ArgumentParser(
        description="Fetch by YEAR or URL, save HTML/Markdown, extract all tables to JSON. Writes flattened 'records' with exact schema/order and Year_Link object."
    )
    # YEAR or URL
    parser.add_argument("target", help="Either a year like 1950 OR a full Wikipedia URL")
    parser.add_argument(
        "-o", "--outdir",
        default=r"G:\\scrapy\\scrapy-1\\data\\scrapy_by_year\\hindi_films\\raw_data",
        help=r"Base output directory (default: G:\\\\scrapy\\\\scrapy-1\\\\data\\\\scrapy_by_year\\\\hindi_films\\\\raw_data)",
    )
    parser.add_argument("--year", type=int, default=None,
                        help="Override inferred year for filenames (e.g., 1950)")
    parser.add_argument("--language", default="Hindi",
                        help='Language used when building year URL (default: "Hindi")')
    parser.add_argument("--no-bypass-cache", action="store_true",
                        help="Do not bypass Crawl4AI cache (use cache if present)")
    parser.add_argument("--no-fit-markdown", action="store_true",
                        help="Save default markdown instead of fit_markdown")
    parser.add_argument("--timeout-ms", type=int, default=60000,
                        help="Page timeout in ms (default: 60000)")
    parser.add_argument("--debug", action="store_true",
                        help="Print per-table alignment diagnostics")
    args = parser.parse_args()

    # Normalize input (year or URL)
    url, inferred_year = normalize_target_to_url_and_year(args.target, language=args.language)
    yr = args.year if args.year is not None else inferred_year

    res = asyncio.run(
        fetch_and_extract(
            url=url,
            outdir=args.outdir,
            bypass_cache=not args.no_bypass_cache,
            use_fit_markdown=not args.no_fit_markdown,
            page_timeout_ms=args.timeout_ms,
            debug=args.debug,
            year=yr,
            language=args.language,
        )
    )
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
