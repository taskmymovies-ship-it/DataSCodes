#!/usr/bin/env python3
"""
pipeline_extract_hindi_films.py

Reads per-year JSON files from:
  data/raw_data/hindi_films/raw_json_files/raw_json_{YEAR}.json

Writes one JSON file per year into:
  data/output_data/hindi_films/json_folder/list_of_hindi_films_per_year_wise_in_json_format/
    output_list_of_hindi_films_in_{YEAR}.json

Usage:
  python pipeline_extract_hindi_films.py 1950
  python pipeline_extract_hindi_films.py 1950 1960
  python pipeline_extract_hindi_films.py 1950-1960
"""

import json
import os
import re
import sys
from collections import OrderedDict
from typing import Any, Dict, Iterable, List, Tuple

RAW_DIR = os.path.join("data", "raw_data", "hindi_films", "raw_json_files")
OUTPUT_DIR = os.path.join(
    "data", "output_data", "hindi_films", "json_folder",
    "list_of_hindi_films_per_year_wise_in_json_format"
)

# ---------- Utilities ----------
def safe_load_json(path: str) -> Any:
    """Load JSON; repair bare NaN/INF by replacing with null so json.loads can parse."""
    with open(path, "r", encoding="utf-8") as f:
        text = f.read()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        repaired = re.sub(r'\bNaN\b', 'null', text, flags=re.IGNORECASE)
        repaired = re.sub(r'\b(?:-?INF)\b', 'null', repaired, flags=re.IGNORECASE)
        return json.loads(repaired)

def normalize_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (int, float)):
        return str(value)
    if not isinstance(value, str):
        return str(value)
    return " ".join(value.split()).strip()

def normalize_title(t: str) -> str:
    if not t:
        return ""
    return re.sub(r'\s+', ' ', t).strip().lower()

def looks_like_header_row(row: Dict[str, Any]) -> bool:
    header_tokens = {"title", "director", "cast", "genre", "rank", "rank.", "vte", "hindi cinema"}
    for v in row.values():
        if isinstance(v, str) and v.strip().lower() in header_tokens:
            return True
    joined = " ".join([str(x) for x in row.values() if x])
    if re.search(r'\b(1920|1930|1940|1950|1960|1970|1980|1990|2000|2010|2020)\b', joined):
        return True
    return False

def merge_cast(old_cast: str, new_cast: str) -> str:
    if not old_cast:
        return new_cast.strip()
    if not new_cast:
        return old_cast.strip()

    def split_names(s: str) -> List[str]:
        # Accept both comma and semicolon as separators
        return [n.strip() for n in re.split(r'[;,]\s*', s) if n and n.strip()]

    old_list = split_names(old_cast)
    new_list = split_names(new_cast)
    seen = OrderedDict()
    for n in old_list + new_list:
        key = n.lower()
        if key not in seen and n:
            seen[key] = n
    # We'll output with '; ' later; keep comma join internally
    return ", ".join(seen.values())

def dedupe_link_list(links: Any) -> List[Dict[str, str]]:
    """
    Clean + dedupe link dicts: keep only {text, href_relative, href}.
    Drop redlinks (…redlink=1) and empty entries.
    """
    if not isinstance(links, list):
        return []
    result: List[Dict[str, str]] = []
    seen: set[Tuple[str, str, str]] = set()
    for it in links:
        if not isinstance(it, dict):
            continue
        text = normalize_text(it.get("text"))
        href_rel = normalize_text(it.get("href_relative"))
        href = normalize_text(it.get("href"))
        if not text and not href_rel and not href:
            continue
        if "redlink=1" in href_rel.lower() or "redlink=1" in href.lower():
            continue
        key = (text, href_rel, href)
        if key in seen:
            continue
        seen.add(key)
        result.append({"text": text, "href_relative": href_rel, "href": href})
    return result

def merge_link_lists(a: List[Dict[str, str]], b: List[Dict[str, str]]) -> List[Dict[str, str]]:
    return dedupe_link_list((a or []) + (b or []))

# ---------- Recursive table discovery ----------
def iter_tables(node: Any) -> Iterable[Dict[str, Any]]:
    """
    Yield any dict that looks like a table (has 'rows' list) anywhere in the JSON.
    Works for:
      - {"tables": [ {..., "rows":[...]}, ... ]}
      - [ {..., "rows":[...]}, ... ]
      - nested dicts/lists containing such objects
    """
    if isinstance(node, dict):
        if "tables" in node and isinstance(node["tables"], list):
            for t in node["tables"]:
                if isinstance(t, dict) and isinstance(t.get("rows"), list):
                    yield t
        if isinstance(node.get("rows"), list):
            yield node
        for v in node.values():
            yield from iter_tables(v)
    elif isinstance(node, list):
        for item in node:
            yield from iter_tables(item)

# ---------- Row extraction ----------
def extract_from_row(row: Dict[str, Any], year_str: str) -> Dict[str, Any] | None:
    keys_lookup = {k.lower(): k for k in row.keys() if isinstance(k, str)}
    getf = lambda name: normalize_text(row.get(keys_lookup[name])) if name in keys_lookup else ""

    title = getf("title")
    director = getf("director")
    cast = getf("cast")
    genre = getf("genre")

    # Fallbacks for messy numeric-column tables
    if not title:
        for k in row:
            if isinstance(k, str) and "title" in k.lower():
                title = normalize_text(row[k]); break

    if not title:
        numeric_keys = [k for k in row.keys() if isinstance(k, str) and re.match(r'^\d+$', k)]
        if numeric_keys:
            try:
                max_index = max(int(k) for k in numeric_keys)
                arr = [normalize_text(row.get(str(i), "")) for i in range(max_index + 1)]
                if len(arr) >= 2 and re.match(r'^\d+\.?$', arr[0]):
                    if len(arr) > 1 and arr[1] and arr[1].lower() not in ("title", "rank"):
                        title = arr[1]
                    if len(arr) > 2 and not cast:
                        cast = arr[2]
                else:
                    if arr and arr[0] and arr[0].lower() not in ("title", "rank"):
                        title = arr[0]
                    if len(arr) > 1 and not director:
                        director = arr[1]
                    if len(arr) > 2 and not cast:
                        cast = arr[2]
                    if len(arr) > 3 and not genre:
                        genre = arr[3]
            except Exception:
                pass

    # Links (if provided by your scraper)
    title_links = dedupe_link_list(row.get("Title_Links"))
    director_links = dedupe_link_list(row.get("Director_Links"))
    cast_links = dedupe_link_list(row.get("Cast_Links"))

    # Skip empty/headers
    if not title or title.lower() in ("title", "rank", "film"):
        return None

    return {
        "Year": str(year_str),            # stored as str internally; converted to int at write
        "Title": title,
        "Director": director,
        "Cast": cast,
        "Genre": genre,
        "Title_Links": title_links,
        "Director_Links": director_links,
        "Cast_Links": cast_links
    }

def merge_records(existing: Dict[str, Any], new: Dict[str, Any]) -> Dict[str, Any]:
    # Prefer to fill blanks
    if (not existing.get("Director")) and new.get("Director"):
        existing["Director"] = new["Director"]
    if (not existing.get("Genre")) and new.get("Genre"):
        existing["Genre"] = new["Genre"]

    # Merge cast (set-like union)
    existing["Cast"] = merge_cast(existing.get("Cast", ""), new.get("Cast", ""))

    # Merge link arrays with dedupe
    existing["Title_Links"] = merge_link_lists(existing.get("Title_Links", []), new.get("Title_Links", []))
    existing["Director_Links"] = merge_link_lists(existing.get("Director_Links", []), new.get("Director_Links", []))
    existing["Cast_Links"] = merge_link_lists(existing.get("Cast_Links", []), new.get("Cast_Links", []))
    return existing

# ---------- Pipeline logic ----------
def gather_years_from_args(args_tokens: List[str]) -> List[int]:
    tokens = args_tokens
    if len(tokens) == 1 and "-" in tokens[0]:
        parts = tokens[0].split("-", 1)
    elif len(tokens) == 1 and ":" in tokens[0]:
        parts = tokens[0].split(":", 1)
    elif len(tokens) == 1:
        try:
            y = int(tokens[0]); return [y]
        except ValueError:
            raise ValueError(f"Invalid year token: {tokens[0]}")
    elif len(tokens) == 2:
        parts = tokens
    else:
        raise ValueError("Provide either a single year, 'start end', or 'start-end'.")

    try:
        start = int(parts[0]); end = int(parts[1])
    except Exception:
        raise ValueError(f"Invalid years: {tokens}")
    if start > end:
        start, end = end, start
    return list(range(start, end + 1))

def find_input_file_for_year(year: int) -> str | None:
    fname = f"raw_json_{year}.json"
    path = os.path.join(RAW_DIR, fname)
    return path if os.path.exists(path) else None

def process_files_for_years(years: List[int]):
    """
    For given years, parse each year's raw JSON and return:
      (results_by_key, missing_years, total_rows_scanned)
    where results_by_key maps "YEAR|norm_title" -> record dict
    """
    results_by_key: Dict[str, Dict[str, Any]] = {}
    missing: List[int] = []
    total_rows = 0

    for year in years:
        path = find_input_file_for_year(year)
        if not path:
            missing.append(year); continue

        data = safe_load_json(path)

        # Collect all tables recursively (robust to various shapes)
        tables = list(iter_tables(data))
        if not tables:
            if isinstance(data, dict):
                ts = data.get("tables", [])
                if isinstance(ts, list):
                    tables = [t for t in ts if isinstance(t, dict) and isinstance(t.get("rows"), list)]

        for t in tables:
            rows = t.get("rows", [])
            if not isinstance(rows, list):
                continue
            for row in rows:
                if not isinstance(row, dict):
                    continue
                total_rows += 1
                if looks_like_header_row(row):
                    continue
                rec = extract_from_row(row, str(year))
                if not rec:
                    continue
                norm_title = normalize_title(rec["Title"])
                if not norm_title:
                    continue
                key = f"{year}|{norm_title}"
                if key in results_by_key:
                    results_by_key[key] = merge_records(results_by_key[key], rec)
                else:
                    # Ensure all keys exist
                    for k in ("Year", "Title", "Director", "Cast", "Genre",
                              "Title_Links", "Director_Links", "Cast_Links"):
                        rec.setdefault(k, "" if "Links" not in k else [])
                    results_by_key[key] = rec

    return results_by_key, missing, total_rows

# ---------- Output mapping ----------
def _first_link(links: List[Dict[str, str]]) -> Dict[str, str]:
    """Pick the first valid link dict, or return an empty object."""
    if isinstance(links, list) and links:
        item = links[0] or {}
        return {
            "text": item.get("text", ""),
            "href_relative": item.get("href_relative", ""),
            "href": item.get("href", ""),
        }
    return {}

def to_final_schema(rec: Dict[str, Any], year: int) -> Dict[str, Any]:
    # Normalize cast to semicolon-separated
    cast_text = normalize_text(rec.get("Cast", ""))
    # Accept both commas and semicolons, then rejoin with '; '
    if cast_text:
        parts = [p.strip() for p in re.split(r'[;,]\s*', cast_text) if p.strip()]
        cast_text = "; ".join(OrderedDict((p.lower(), p) for p in parts).values())

    return {
        "Year": int(year),
        "Title": normalize_text(rec.get("Title", "")),
        "Director": normalize_text(rec.get("Director", "")),
        "Cast": cast_text,
        "Genre": normalize_text(rec.get("Genre", "")),
        "Year_Link": {
            "year": str(year),
            "href_relative": f"/wiki/List_of_Hindi_films_of_{year}",
            "href": f"https://en.wikipedia.org/wiki/List_of_Hindi_films_of_{year}",
        },
        "Title_Link": _first_link(rec.get("Title_Links", [])),
        "Director_Link": _first_link(rec.get("Director_Links", [])),
        "Cast_Links": rec.get("Cast_Links", []),
    }

def write_output_for_year(results_list: List[Dict[str, Any]], year: int) -> str:
    """Write per-year JSON file named output_list_of_hindi_films_in_{year}.json, matching target schema."""
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    out_name = f"output_list_of_hindi_films_in_{year}.json"
    out_path = os.path.join(OUTPUT_DIR, out_name)

    # Sort by normalized Title, then map to final schema
    results_list.sort(key=lambda x: normalize_title(x.get("Title", "")))
    final_records = [to_final_schema(r, year) for r in results_list]

    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(final_records, f, ensure_ascii=False, indent=2)
    return out_path

def parse_cli() -> List[str]:
    raw = sys.argv[1:]
    if not raw:
        print("Usage: python pipeline_extract_hindi_films.py 1950 OR 1950 1960 OR 1950-1960")
        sys.exit(1)
    if len(raw) == 2:
        return raw
    return [raw[0]]

def main():
    tokens = parse_cli()
    try:
        years = gather_years_from_args(tokens)
    except Exception as e:
        print("Error parsing years:", e)
        sys.exit(1)

    print(f"Processing {len(years)} year(s): {years}")

    overall_missing: List[int] = []
    overall_total_rows = 0
    per_year_counts: Dict[int, int] = {}

    for year in years:
        results_by_key, missing, total_rows = process_files_for_years([year])
        overall_total_rows += total_rows
        if missing:
            overall_missing.extend(missing)
            print(f"Missing input file for year {year}; skipping.")
            continue

        records = list(results_by_key.values())
        out_path = write_output_for_year(records, year)
        per_year_counts[year] = len(records)
        print(f"Wrote {len(records)} records for {year} -> {out_path}")

    print(f"\nScanned approximately {overall_total_rows} rows across processed files.")
    if overall_missing:
        print(f"Warning: missing input files for years: {sorted(set(overall_missing))}")
    print("Per-year record counts:")
    for y in sorted(per_year_counts):
        print(f"  {y}: {per_year_counts[y]} records")

if __name__ == "__main__":
    main()
