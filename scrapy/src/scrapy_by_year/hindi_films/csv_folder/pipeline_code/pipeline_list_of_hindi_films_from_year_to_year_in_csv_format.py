#!/usr/bin/env python3
"""
pipeline_extract_hindi_films.py  (single aggregated CSV output, required schema)

Reads per-year JSON files from:
  data/raw_data/hindi_films/raw_json_files/raw_json_{YEAR}.json

Writes ONE aggregated CSV:
  data/output_data/hindi_films/csv_folder/list_of_hindi_films_from_year_to_year_in_csv_format/
    output_list_of_hindi_films_from_{START}_to_{END}.csv

Usage:
  python pipeline_extract_hindi_films.py 1950
  python pipeline_extract_hindi_films.py 1950 1960
  python pipeline_extract_hindi_films.py 1950-1960

Notes:
- Prints only the final absolute path of the created output file.
- Recursively discovers tables, preserves *_Links, merges duplicates, filters noisy rows.
- Final CSV columns:
  Year, Title, Director, Cast, Genre, Year_Link, Title_Link, Director_Link, Cast_Links
"""

import csv
import json
import os
import re
import sys
from collections import OrderedDict
from typing import Any, Dict, Iterable, List, Tuple

RAW_DIR = os.path.join("data", "raw_data", "hindi_films", "raw_json_files")
BASE_OUTPUT_DIR = os.path.join(
    "data", "output_data", "hindi_films", "csv_folder",
    "list_of_hindi_films_from_year_to_year_in_csv_format"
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
        # accept comma or semicolon splits
        return [n.strip() for n in re.split(r'[;,]\s*', s) if n and n.strip()]
    old_list = split_names(old_cast)
    new_list = split_names(new_cast)
    seen = OrderedDict()
    for n in old_list + new_list:
        key = n.lower()
        if key not in seen and n:
            seen[key] = n
    # internal storage comma; we reformat to '; ' for final CSV
    return ", ".join(seen.values())

# --- URL utilities ---
def _resolve_absolute_url(href_rel: str, href: str) -> str:
    """Prefer absolute href; otherwise build absolute from /wiki/..."""
    href = (href or "").strip()
    href_rel = (href_rel or "").strip()
    if href.startswith(("http://", "https://")):
        return href
    if href_rel.startswith(("http://", "https://")):
        return href_rel
    if href_rel.startswith("/wiki/"):
        return "https://en.wikipedia.org" + href_rel
    if href.startswith("/wiki/"):
        return "https://en.wikipedia.org" + href
    return href or href_rel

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

def link_dicts_to_url_list(link_dicts: List[Dict[str, str]]) -> List[str]:
    """Convert list of {text, href_relative, href} to absolute URL list with dedupe."""
    urls: List[str] = []
    seen: set[str] = set()
    for d in link_dicts or []:
        url = _resolve_absolute_url(d.get("href_relative", ""), d.get("href", ""))
        if not url or url in seen:
            continue
        seen.add(url)
        urls.append(url)
    return urls

def merge_link_lists(a: List[Dict[str, str]], b: List[Dict[str, str]]) -> List[Dict[str, str]]:
    return dedupe_link_list((a or []) + (b or []))

# ---------- Recursive table discovery ----------
def iter_tables(node: Any) -> Iterable[Dict[str, Any]]:
    """
    Yield any dict that looks like a table (has 'rows' list) anywhere in the JSON.
    Works for nested structures.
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
    """
    Build a normalized record from a single row.
    Prefer explicit fields; fallback to numeric columns if necessary.
    Also carry *_Links fields if present.
    """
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
        "Year": str(year_str),
        "Title": title,
        "Director": director,
        "Cast": cast,
        "Genre": genre,
        "Title_Links": title_links,
        "Director_Links": director_links,
        "Cast_Links": cast_links
    }

# ---------- Merge + filter ----------
def merge_records(existing: Dict[str, Any], new: Dict[str, Any]) -> Dict[str, Any]:
    if (not existing.get("Director")) and new.get("Director"):
        existing["Director"] = new["Director"]
    if (not existing.get("Genre")) and new.get("Genre"):
        existing["Genre"] = new["Genre"]
    existing["Cast"] = merge_cast(existing.get("Cast", ""), new.get("Cast", ""))
    existing["Title_Links"] = merge_link_lists(existing.get("Title_Links", []), new.get("Title_Links", []))
    existing["Director_Links"] = merge_link_lists(existing.get("Director_Links", []), new.get("Director_Links", []))
    existing["Cast_Links"] = merge_link_lists(existing.get("Cast_Links", []), new.get("Cast_Links", []))
    return existing

def is_trash_record(rec: Dict[str, Any]) -> bool:
    if not rec or not isinstance(rec, dict):
        return True
    title = normalize_text(rec.get("Title", "")).strip().lower()
    if title in ("", "nan", "none", "-", "n/a", "na"):
        return True
    if re.match(r'^(18|19|20)\d{2}s?$', title):  # decade-like header
        return True
    director = normalize_text(rec.get("Director", "")).strip().lower()
    boiler = [
        "this article includes a list of general references",
        "help to improve this article",
        "learn how and when to remove this message",
        "citation needed",
        "this article includes a list",
    ]
    return any(frag in director for frag in boiler)

# ---------- Pipeline helpers ----------
def gather_years_from_args(tokens: List[str]) -> List[int]:
    if len(tokens) == 1:
        token = tokens[0]
        if "-" in token:
            parts = token.split("-", 1)
        elif ":" in token:
            parts = token.split(":", 1)
        else:
            try:
                return [int(token)]
            except ValueError:
                raise ValueError(f"Invalid year token: {token}")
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

def iter_all_rows_for_year(year: int) -> Iterable[Dict[str, Any]]:
    path = find_input_file_for_year(year)
    if not path:
        return []
    data = safe_load_json(path)
    tables = list(iter_tables(data))
    if not tables and isinstance(data, dict):
        ts = data.get("tables", [])
        if isinstance(ts, list):
            tables = [t for t in ts if isinstance(t, dict) and isinstance(t.get("rows"), list)]
    for t in tables:
        rows = t.get("rows", [])
        if isinstance(rows, list):
            for row in rows:
                if isinstance(row, dict):
                    yield row

def process_files_for_years(years: List[int]) -> Dict[str, Dict[str, Any]]:
    results_by_key: Dict[str, Dict[str, Any]] = {}
    for year in years:
        for row in iter_all_rows_for_year(year):
            if looks_like_header_row(row):
                continue
            rec = extract_from_row(row, str(year))
            if not rec or is_trash_record(rec):
                continue
            norm_title = normalize_title(rec["Title"])
            if not norm_title:
                continue
            key = f"{year}|{norm_title}"
            if key in results_by_key:
                results_by_key[key] = merge_records(results_by_key[key], rec)
            else:
                for k in ("Year", "Title", "Director", "Cast", "Genre",
                          "Title_Links", "Director_Links", "Cast_Links"):
                    rec.setdefault(k, "" if "Links" not in k else [])
                results_by_key[key] = rec
    return results_by_key

# ---------- CSV shaping ----------
def _cast_for_csv(cast_text: str) -> str:
    """Dedup names and join with '; ' for CSV."""
    cast_text = normalize_text(cast_text or "")
    if not cast_text:
        return ""
    parts = [p.strip() for p in re.split(r'[;,]\s*', cast_text) if p.strip()]
    return "; ".join(OrderedDict((p.lower(), p) for p in parts).values())

def _first_url(link_dicts: List[Dict[str, str]]) -> str:
    """First absolute URL from a list of link dicts (or empty)."""
    urls = link_dicts_to_url_list(link_dicts or [])
    return urls[0] if urls else ""

def _year_url(year: int) -> str:
    return f"https://en.wikipedia.org/wiki/List_of_Hindi_films_of_{year}"

def links_to_csv_cell(links: Any) -> str:
    """Join multiple absolute URLs with ', ' for a single CSV cell."""
    if not isinstance(links, list) or not links:
        return ""
    urls = link_dicts_to_url_list(links)
    return ", ".join(urls)

# ---------- Output ----------
def write_output_csv(results_list: List[Dict[str, Any]], start_year: int, end_year: int) -> str:
    os.makedirs(BASE_OUTPUT_DIR, exist_ok=True)
    out_name = f"output_list_of_hindi_films_from_{start_year}_to_{end_year}.csv"
    out_path = os.path.join(BASE_OUTPUT_DIR, out_name)

    fieldnames = [
        "Year", "Title", "Director", "Cast", "Genre",
        "Year_Link", "Title_Link", "Director_Link", "Cast_Links"
    ]

    with open(out_path, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for r in results_list:
            year_val = int(str(r.get("Year", "0"))) if str(r.get("Year", "0")).isdigit() else ""
            row = {
                "Year": year_val,
                "Title": normalize_text(r.get("Title", "")),
                "Director": normalize_text(r.get("Director", "")),
                "Cast": _cast_for_csv(r.get("Cast", "")),
                "Genre": normalize_text(r.get("Genre", "")),
                "Year_Link": _year_url(year_val) if year_val else "",
                "Title_Link": _first_url(r.get("Title_Links", [])),
                "Director_Link": _first_url(r.get("Director_Links", [])),
                "Cast_Links": links_to_csv_cell(r.get("Cast_Links", [])),
            }
            writer.writerow(row)

    return out_path

def parse_cli_tokens() -> List[str]:
    raw = sys.argv[1:]
    if not raw:
        raise SystemExit("Usage: pipeline_extract_hindi_films.py <year> OR <start>-<end> OR <start> <end>")
    if len(raw) > 2:
        raw = raw[:2]
    return raw

# ---------- Main ----------
def main():
    try:
        tokens = parse_cli_tokens()
        years = gather_years_from_args(tokens)
    except Exception as e:
        print(str(e), file=sys.stderr)
        sys.exit(2)

    start_year = min(years)
    end_year = max(years)

    results_by_key = process_files_for_years(years)

    # Final clean + sort
    def year_as_int(val: Any) -> int:
        s = str(val)
        return int(s) if s.isdigit() else 0

    cleaned = [r for r in results_by_key.values() if not is_trash_record(r)]
    cleaned.sort(key=lambda x: (year_as_int(x.get("Year", "0")), normalize_title(x.get("Title", ""))))

    out_path = write_output_csv(cleaned, start_year, end_year)
    print(os.path.abspath(out_path))

if __name__ == "__main__":
    main()
