#!/usr/bin/env python3
"""
extract_tables.py (JSON-only version, year-or-URL + exact record schema)

✅ Accepts a YEAR like "1950" OR a full Wikipedia URL.
✅ Fetches Wikipedia page, extracts tables, and saves only the JSON output.

Output (example for 1950):
  G:\scrapy\scrapy-2\data\raw_data\hindi_films\raw_json_files\raw_json_1950.json
"""

import asyncio
import argparse
import json
import os
import re
from urllib.parse import urlparse, urljoin

import pandas as pd
from bs4 import BeautifulSoup
from crawl4ai import AsyncWebCrawler, BrowserConfig, CrawlerRunConfig, CacheMode

# --------------------------
# Constraint rules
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
        "starring": "Cast",
        "lead cast": "Cast",
        "actors": "Cast",
        "genre": "Genre",
        "genres": "Genre",
        "notes/music": "Notes/Music",
        "notes": "Notes/Music",
        "music": "Notes/Music",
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
        # skip header-only rows
        if tr.find("td") is None:
            continue
        data_row_idx += 1
        if row_matches_constraints(tr, rules):
            excluded.append(data_row_idx)
    return excluded

def collect_cell_anchor_maps_for_table(table_tag, base_url: str):
    per_row = []
    for tr in table_tag.find_all("tr"):
        tds = tr.find_all("td")
        if not tds:
            continue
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

def _first_or_none(lst):
    return lst[0] if lst else None

def _year_link_object(year: int, language: str = "Hindi") -> dict:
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
    target = str(target).strip()
    m = re.fullmatch(r"(19|20)\d{2}", target)
    if m:
        y = int(target)
        url = f"https://en.wikipedia.org/wiki/List_of_{language}_films_of_{y}"
        return url, y
    url = target
    y = infer_year_from_url(url, default=1950)
    return url, y

# ---------- core extraction ----------
def extract_tables_from_html_with_constraints(html: str, rules: dict, base_url: str, year: int, language: str = "Hindi"):
    """
    Returns (tables_json, flattened_records)
    tables_json: list of table objects with:
      - table_index
      - caption
      - headers (including generated _Link/_Links columns)
      - rows: list of dicts mapping headers -> values (link columns contain anchor objects or lists)
    flattened_records: unchanged from previous behavior (list of records)
    """
    tables_json = []
    flattened_records = []
    soup = BeautifulSoup(html, "lxml")
    soup_tables = soup.find_all("table")

    try:
        dfs = pd.read_html(html)
    except ValueError:
        # no tables
        return [], []

    for idx, df in enumerate(dfs):
        table_tag = soup_tables[idx] if idx < len(soup_tables) else None
        # ensure column names are strings
        df.columns = [str(c) for c in df.columns]
        # normalize headers
        df = df.rename(columns={orig: _norm_header(orig) for orig in df.columns})

        # collect anchors per cell (list-of-list-of-anchors)
        cell_anchor_maps = collect_cell_anchor_maps_for_table(table_tag, base_url) if table_tag else [[] for _ in range(len(df))]

        # compute excluded rows and apply
        to_exclude = compute_excluded_row_indices_for_table(table_tag, rules) if table_tag else []
        if to_exclude:
            exclude_set = set(to_exclude)
            keep_mask = [i not in exclude_set for i in range(len(df))]
            min_len = min(len(keep_mask), len(cell_anchor_maps), len(df))
            keep_mask = keep_mask[:min_len]
            df = df.iloc[:min_len, :].loc[keep_mask].reset_index(drop=True)
            cell_anchor_maps = [m for i, m in enumerate(cell_anchor_maps[:min_len]) if keep_mask[i]]

        # align lengths
        if len(cell_anchor_maps) < len(df):
            cell_anchor_maps.extend([[] for _ in range(len(df) - len(cell_anchor_maps))])
        elif len(cell_anchor_maps) > len(df):
            cell_anchor_maps = cell_anchor_maps[:len(df)]

        base_cols = list(df.columns)
        col_pos = {c: i for i, c in enumerate(base_cols)}
        year_link_obj = _year_link_object(year, language=language)

        # Build headers list for the table JSON: include original columns and generated link columns
        headers = []
        # We'll determine for each column whether any cell has anchors => create link column
        link_meta = {}  # col -> "single" or "multiple" or None
        for c in base_cols:
            headers.append(c)
            pos = col_pos[c]
            has_any_anchor = False
            multiple_possible = False
            for r_idx in range(len(df)):
                if pos < len(cell_anchor_maps[r_idx]) and cell_anchor_maps[r_idx][pos]:
                    has_any_anchor = True
                    if len(cell_anchor_maps[r_idx][pos]) > 1:
                        multiple_possible = True
                        break
            if has_any_anchor:
                # use plural "Links" when multiple anchors may appear, else singular "_Link"
                if multiple_possible or c.lower() == "cast":
                    link_meta[c] = "multiple"
                    headers.append(f"{c}_Links")
                else:
                    link_meta[c] = "single"
                    headers.append(f"{c}_Link")
            else:
                link_meta[c] = None

        # also include any derived columns you want — but avoid duplicates. (Year_Link is table-level, not per cell)
        # Now build rows for the table_json
        table_rows = []
        for r_idx in range(len(df)):
            row_obj = {}
            for c in base_cols:
                # safe read cell value from df (if column missing, None)
                value = df.at[r_idx, c] if c in df.columns else None
                # convert numpy types to python native
                if pd.isna(value):
                    value = None
                row_obj[c] = value

                # attach link fields according to link_meta
                pos = col_pos.get(c, None)
                anchors = []
                if pos is not None and pos < len(cell_anchor_maps[r_idx]):
                    anchors = cell_anchor_maps[r_idx][pos] or []

                meta = link_meta.get(c)
                if meta == "multiple":
                    # store list (possibly empty) of anchor objects
                    row_obj[f"{c}_Links"] = anchors
                elif meta == "single":
                    row_obj[f"{c}_Link"] = _first_or_none(anchors)
                # else: no link column for this header
            # Optionally include Year_Link at row level too
            row_obj["Year_Link"] = year_link_obj
            table_rows.append(row_obj)

            # Also append to flattened_records (keep previous flattened schema for compatibility)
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

            if "Title" in col_pos:
                anchors = cell_anchor_maps[r_idx][col_pos["Title"]] if col_pos["Title"] < len(cell_anchor_maps[r_idx]) else []
                rec["Title_Link"] = _first_or_none(anchors)

            if "Director" in col_pos:
                anchors = cell_anchor_maps[r_idx][col_pos["Director"]] if col_pos["Director"] < len(cell_anchor_maps[r_idx]) else []
                rec["Director_Link"] = _first_or_none(anchors)

            if "Cast" in col_pos:
                anchors = cell_anchor_maps[r_idx][col_pos["Cast"]] if col_pos["Cast"] < len(cell_anchor_maps[r_idx]) else []
                rec["Cast_Links"] = anchors or []

            flattened_records.append(rec)

        # caption extraction
        caption = None
        if table_tag:
            cap_tag = table_tag.find("caption")
            if cap_tag:
                cap_text = cap_tag.get_text(" ", strip=True)
                caption = cap_text or None

        table_obj = {
            "table_index": idx,
            "caption": caption,
            "headers": headers,
            "rows": table_rows,
        }
        tables_json.append(table_obj)

    return tables_json, flattened_records

# ---------- crawler ----------
async def fetch_and_extract(url: str, year: int | None = None, language: str = "Hindi"):
    outdir = r"G:\scrapy\scrapy-2\data\raw_data\hindi_films\raw_json_files"
    os.makedirs(outdir, exist_ok=True)

    yr = year if year is not None else infer_year_from_url(url, default=1950)
    base_name = f"raw_json_{yr}.json"
    json_path = os.path.join(outdir, base_name)

    run_cfg = CrawlerRunConfig(cache_mode=CacheMode.BYPASS)
    browser_cfg = BrowserConfig(headless=True)

    async with AsyncWebCrawler(config=browser_cfg) as crawler:
        result = await crawler.arun(url=url, config=run_cfg)

    if not getattr(result, "success", True):
        raise RuntimeError(f"Failed to crawl: {url}")

    html = getattr(result, "html", None)
    if not html:
        raise RuntimeError("Crawler returned no HTML content.")

    parsed = urlparse(url)
    base_url = f"{parsed.scheme}://{parsed.netloc}"
    tables, flattened_records = extract_tables_from_html_with_constraints(
        html, HTML_EXCLUSION_RULES, base_url, year=yr, language=language
    )

    payload = {
        "url": url,
        "year": yr,
        "num_tables": len(tables),
        "tables": tables,
        "records": flattened_records,
        "exclusion_rules": HTML_EXCLUSION_RULES,
    }

    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)

    print(f"✅ JSON saved successfully at:\n{json_path}")
    print(f"Extracted {len(flattened_records)} records from {len(tables)} tables.")

# ---------- main ----------
def main():
    parser = argparse.ArgumentParser(description="Fetch Wikipedia Hindi film list and save only JSON.")
    parser.add_argument("target", help="Either a year like 1950 OR a full Wikipedia URL")
    parser.add_argument("--year", type=int, default=None, help="Override inferred year (e.g., 1950)")
    parser.add_argument("--language", default="Hindi", help="Language (default: Hindi)")
    args = parser.parse_args()

    url, inferred_year = normalize_target_to_url_and_year(args.target, language=args.language)
    yr = args.year if args.year is not None else inferred_year

    asyncio.run(fetch_and_extract(url=url, year=yr, language=args.language))

if __name__ == "__main__":
    main()
