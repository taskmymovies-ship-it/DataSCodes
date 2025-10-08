#!/usr/bin/env python3
"""
pipeline_extract_hindi_films.py  (pipeline + exact flattened records & Year_Link object)

Crawls "List of Hindi films of <year>" pages (configurable via --url-template)
Saves per year:
  data/raw_data/hindi_films/html_files/output_<year>.html
  data/raw_data/hindi_films/md_files/output_<year>.md
  data/raw_data/hindi_films/raw_json_files/raw_json_<year>.json

Extracts ALL HTML tables with:
  • row exclusions by HTML constraints (redlinks/missing pages in Title cell)
  • per-cell anchor capture → "<Column>_Links" arrays on the full tables

ALSO writes a flattened `records` list with this EXACT order/shape per row:
  Year,
  Title,
  Director,
  Cast,
  Genre,
  Year_Link       -> {"year": "<YYYY>", "href_relative": "...", "href": "..."},
  Title_Link      -> {text, href_relative, href}            (single)
  Director_Link   -> {text, href_relative, href}            (single)
  Cast_Links      -> [{text, href_relative, href}, ...]     (plural)

Years argument formats:
  "1950"                -> [1950]
  "1950-1960"           -> [1950..1960]
  "1950,1952,1955"      -> [1950,1952,1955]

Examples:
  python pipeline_extract_hindi_films.py 1950
  python pipeline_extract_hindi_films.py 1950-1960
  python pipeline_extract_hindi_films.py 1950,1952,1955
"""

import asyncio
import argparse
import json
import os
import re
from urllib.parse import urlparse, urljoin
from typing import List, Dict, Any, Optional

import pandas as pd
from bs4 import BeautifulSoup

from crawl4ai import AsyncWebCrawler, BrowserConfig, CrawlerRunConfig, CacheMode
from crawl4ai.markdown_generation_strategy import DefaultMarkdownGenerator
from crawl4ai.content_filter_strategy import PruningContentFilter


# --------------------------
# Constraint rules (Title cell only)
# --------------------------
HTML_EXCLUSION_RULES = {
    "css_selectors": [
        'td:first-of-type i > a.new',
        'td:first-of-type i > a[title$="(page does not exist)"]',
        'td:first-of-type > a.new',
        'td:first-of-type > a[title$="(page does not exist)"]',
    ],
    "exact_titles": [],
    "title_endswith": [],
    "row_text_contains": [],
}

# Flattened target text columns (Genre optional)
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


def compute_excluded_row_indices_for_table(table_tag, rules) -> List[int]:
    excluded = []
    data_row_idx = -1
    for tr in table_tag.find_all("tr"):
        if tr.find("td") is None:
            continue
        data_row_idx += 1
        if row_matches_constraints(tr, rules):
            excluded.append(data_row_idx)
    return excluded


def collect_cell_anchor_maps_for_table(table_tag, base_url: str):
    """
    For each DATA row/cell, collect all anchors:
    returns list(rows) of list(cells) of dicts: {text, href_relative, href}
    """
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
                anchors.append({
                    "text": a.get_text(strip=True),
                    "href_relative": rel,
                    "href": absu
                })
            row_cells.append(anchors)
        per_row.append(row_cells)
    return per_row


def _first_or_none(lst: Optional[List[dict]]) -> Optional[dict]:
    return lst[0] if lst else None


def _year_link_object(year: int) -> dict:
    return {
        "year": str(year),
        "href_relative": f"/wiki/List_of_Hindi_films_of_{year}",
        "href": f"https://en.wikipedia.org/wiki/List_of_Hindi_films_of_{year}",
    }


# ---------- extraction for a SINGLE HTML blob ----------
def extract_tables_from_html_with_constraints(
    html: str, rules: dict, base_url: str, year: int, debug: bool=False
):
    """
    Build:
      tables_json: full tables with per-column *_Links (kept complete)
      flattened_records: ordered items with EXACT keys/order required
    """
    tables_json = []
    flattened_records = []

    soup = BeautifulSoup(html, "lxml")
    soup_tables = soup.find_all("table")

    try:
        dfs = pd.read_html(html)
    except ValueError:
        return [], []

    for idx, df in enumerate(dfs):
        table_tag = soup_tables[idx] if idx < len(soup_tables) else None

        # Normalize columns, alias headers
        df.columns = [str(c) for c in df.columns]
        base_cols_before_norm = list(df.columns)
        df = df.rename(columns={orig: _norm_header(orig) for orig in df.columns})

        # Collect cell anchors aligned to DATA rows
        if table_tag is not None:
            cell_anchor_maps = collect_cell_anchor_maps_for_table(table_tag, base_url)
            to_exclude = compute_excluded_row_indices_for_table(table_tag, rules)
        else:
            cell_anchor_maps = [[] for _ in range(len(df))]
            to_exclude = []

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

        # Build full-table *_Links columns (kept for completeness)
        df = df.copy()
        base_cols = [c for c in df.columns]  # snapshot BEFORE adding *_Links
        for col_idx, col_name in enumerate(base_cols):
            col_links = []
            for row_idx in range(len(df)):
                row_cells = cell_anchor_maps[row_idx] if row_idx < len(cell_anchor_maps) else []
                anchors_here = row_cells[col_idx] if (isinstance(row_cells, list) and col_idx < len(row_cells)) else []
                if not isinstance(anchors_here, list):
                    anchors_here = []
                col_links.append(anchors_here)
            df[f"{col_name}_Links"] = col_links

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
        # Map base (non *_Links) column positions → to find anchors
        col_pos = {c: i for i, c in enumerate(base_cols)}
        year_link_obj = _year_link_object(year)

        for r_idx in range(len(df)):
            rec = {
                "Year": year,
                "Title": df.at[r_idx, "Title"] if "Title" in df.columns else None,
                "Director": df.at[r_idx, "Director"] if "Director" in df.columns else None,
                "Cast": df.at[r_idx, "Cast"] if "Cast" in df.columns else None,
                "Genre": df.at[r_idx, "Genre"] if "Genre" in df.columns else None,
                "Year_Link": year_link_obj,
                "Title_Link": None,
                "Director_Link": None,
                "Cast_Links": [],
            }

            # Title_Link: first anchor from Title cell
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


# ---------- years parsing ----------
def parse_years_arg(years_arg: str) -> List[int]:
    years_arg = years_arg.strip()
    if not years_arg:
        raise ValueError("Empty years argument")

    if "-" in years_arg:
        m = re.match(r"^(\d{4})-(\d{4})$", years_arg)
        if not m:
            raise ValueError("Range must be START-END with 4-digit years, e.g. 1950-1960")
        start = int(m.group(1))
        end = int(m.group(2))
        if end < start:
            raise ValueError("End year must be >= start year")
        return list(range(start, end + 1))

    if "," in years_arg:
        parts = [p.strip() for p in years_arg.split(",") if p.strip()]
        years = [int(p) for p in parts]
        return sorted(set(years))

    return [int(years_arg)]


# ---------- single-year fetch using shared crawler ----------
async def fetch_and_extract_single_year(
    crawler: AsyncWebCrawler,
    year: int,
    outdir: str,
    url_template: str,
    run_cfg: CrawlerRunConfig,
    use_fit_markdown: bool,
    debug: bool,
) -> Dict[str, Any]:
    # Ensure folders
    html_dir = os.path.join(outdir, "html_files")
    md_dir = os.path.join(outdir, "md_files")
    json_dir = os.path.join(outdir, "raw_json_files")
    for d in (html_dir, md_dir, json_dir):
        os.makedirs(d, exist_ok=True)

    base_name = f"output_{year}"
    url = url_template.format(year=year)

    result = await crawler.arun(url=url, config=run_cfg)
    if not getattr(result, "success", True):
        raise RuntimeError(f"Failed to crawl: {url}")

    html = getattr(result, "html", None)
    if not html:
        raise RuntimeError("Crawler returned no HTML content.")

    # Save HTML
    html_path = os.path.join(html_dir, f"{base_name}.html")
    with open(html_path, "w", encoding="utf-8") as f:
        f.write(html)

    # Save Markdown
    markdown = getattr(result.markdown, "fit_markdown", None) if use_fit_markdown else None
    if not markdown:
        markdown = getattr(result, "markdown", None)
    md_path: Optional[str] = None
    if markdown:
        md_path = os.path.join(md_dir, f"{base_name}.md")
        with open(md_path, "w", encoding="utf-8") as f:
            f.write(markdown)

    # Extract → JSON
    parsed = urlparse(url)
    base_url = f"{parsed.scheme}://{parsed.netloc}"
    tables, flattened_records = extract_tables_from_html_with_constraints(
        html, HTML_EXCLUSION_RULES, base_url, year=year, debug=debug
    )

    payload = {
        "url": url,
        "year": year,
        "num_tables": len(tables),
        "tables": tables,                 # full tables with *_Links per column
        "records": flattened_records,     # EXACT flattened structure/order
        "exclusion_rules": HTML_EXCLUSION_RULES,
    }

    json_path = os.path.join(json_dir, f"raw_json_{year}.json")
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)

    return {
        "year": year,
        "status": "ok",
        "html_path": html_path,
        "markdown_path": md_path,
        "tables_json_path": json_path,
        "num_tables": len(tables),
        "num_records": len(flattened_records),
    }


# ---------- pipeline runner (concurrent) ----------
async def run_pipeline(
    years: List[int],
    outdir: str,
    url_template: str,
    bypass_cache: bool,
    use_fit_markdown: bool,
    page_timeout_ms: int,
    debug: bool,
    max_concurrency: int,
) -> List[Dict[str, Any]]:
    md_gen = DefaultMarkdownGenerator(
        content_filter=PruningContentFilter(threshold=0.35, threshold_type="fixed")
    )
    run_cfg = CrawlerRunConfig(
        cache_mode=CacheMode.BYPASS if bypass_cache else CacheMode.DEFAULT,
        markdown_generator=md_gen,
        page_timeout=page_timeout_ms,
    )

    sem = asyncio.Semaphore(max_concurrency)
    results: List[Dict[str, Any]] = []

    async with AsyncWebCrawler(config=BrowserConfig(headless=True)) as crawler:

        async def _one(y: int):
            async with sem:
                try:
                    info = await fetch_and_extract_single_year(
                        crawler=crawler,
                        year=y,
                        outdir=outdir,
                        url_template=url_template,
                        run_cfg=run_cfg,
                        use_fit_markdown=use_fit_markdown,
                        debug=debug,
                    )
                    results.append(info)
                except Exception as e:
                    results.append({"year": y, "status": "error", "error": str(e)})

        await asyncio.gather(*[_one(y) for y in years])

    results.sort(key=lambda d: d.get("year", 0))
    return results


# ---------- CLI ----------
def main():
    p = argparse.ArgumentParser(
        description="Pipeline: crawl Hindi film list pages by year and save HTML/MD/JSON with constraints and exact flattened records."
    )
    p.add_argument(
        "years",
        help="Years to extract. Formats: 1950  |  1950-1960  |  1950,1952,1955"
    )
    p.add_argument(
        "-o", "--outdir",
        default="./data/raw_data/hindi_films",
        help="Base output directory (default: ./data/raw_data/hindi_films)"
    )
    p.add_argument(
        "--url-template",
        default="https://en.wikipedia.org/wiki/List_of_Hindi_films_of_{year}",
        help="URL template containing {year}"
    )
    p.add_argument(
        "--no-bypass-cache",
        action="store_true",
        help="Use Crawl4AI cache if present (do NOT bypass)."
    )
    p.add_argument(
        "--no-fit-markdown",
        action="store_true",
        help="Save default markdown instead of fit_markdown"
    )
    p.add_argument(
        "--timeout-ms",
        type=int,
        default=60000,
        help="Page timeout in ms (default: 60000)"
    )
    p.add_argument(
        "--debug",
        action="store_true",
        help="Print per-table alignment diagnostics"
    )
    p.add_argument(
        "--max-concurrency",
        type=int,
        default=3,
        help="Parallel fetches at a time (default: 3)"
    )

    args = p.parse_args()
    years = parse_years_arg(args.years)
    bypass_cache = not args.no_bypass_cache
    use_fit_markdown = not args.no_fit_markdown

    results = asyncio.run(
        run_pipeline(
            years=years,
            outdir=args.outdir,
            url_template=args.url_template,
            bypass_cache=bypass_cache,
            use_fit_markdown=use_fit_markdown,
            page_timeout_ms=args.timeout_ms,
            debug=args.debug,
            max_concurrency=args.max_concurrency,
        )
    )
    print(json.dumps({"summary": results}, indent=2))


if __name__ == "__main__":
    main()
