#!/usr/bin/env python3
"""
md_to_json.py -- Read year OR local Markdown file (converted from HTML)
and convert tables into JSON.

Usage:
  python md_to_json.py 1950
  python md_to_json.py "G:\\scrapy\\scrapy-2\\data\\raw_data\\hindi_films\\md_files\\output_1950.md"

Output:
  JSON saved in:
  G:\\scrapy\\scrapy-2\\data\\raw_data\\hindi_films\\raw_json_files\\raw_json_1950.json
"""

import os
import re
import json
import argparse

# ---------------------------------------------------------
# Fixed folder paths
# ---------------------------------------------------------
MD_INPUT_DIR = r"G:\scrapy\scrapy-2\data\raw_data\hindi_films\md_files"
JSON_OUTPUT_DIR = r"G:\scrapy\scrapy-2\data\raw_data\hindi_films\raw_json_files"

# ---------------------------------------------------------
# Helper: parse Markdown tables
# ---------------------------------------------------------
def parse_markdown_tables(md_text: str):
    """
    Parse Markdown tables into structured JSON objects.
    Each table -> { "caption": str, "headers": [...], "rows": [ {...}, ... ] }
    This parser is tolerant and expects simple pipe-style markdown tables:
      - optional caption line like "## Table 1: Caption" before a table
      - header row: | H1 | H2 |
      - separator row: | --- | --- |
      - rows: | v1 | v2 |
    """
    lines = md_text.splitlines()
    tables = []
    i = 0

    def split_row(line):
        """Split a markdown row like | A | B | C | into trimmed cells."""
        # strip leading/trailing '|' and split; this is simple and assumes no nested pipes inside cells
        return [p.strip() for p in line.strip().strip("|").split("|")]

    while i < len(lines):
        line = lines[i].rstrip("\n")
        caption = ""

        # Capture caption lines like: "## Table 1: Some caption"
        if line.strip().lower().startswith("## table"):
            m = re.match(r"##\s*Table\s*\d+(?::\s*(.*))?", line, re.I)
            if m:
                caption = (m.group(1) or "").strip()
                i += 1
                # skip any blank lines after caption
                while i < len(lines) and not lines[i].strip():
                    i += 1
                # proceed to try to read the table (don't 'continue' here so caption is used)
                if i >= len(lines):
                    break
                line = lines[i].rstrip("\n")

        # Now look for a markdown table header row
        if line.strip().startswith("|") and i + 1 < len(lines) and re.match(r'^\s*\|\s*[-:]+', lines[i + 1]):
            header_line = lines[i].strip()
            sep_line = lines[i + 1].strip()
            headers = split_row(header_line)
            i += 2
            rows = []
            # collect subsequent table rows
            while i < len(lines) and lines[i].strip().startswith("|"):
                row_line = lines[i].strip()
                cells = split_row(row_line)
                # pad/truncate to match headers length
                if len(cells) < len(headers):
                    cells += [""] * (len(headers) - len(cells))
                cells = cells[:len(headers)]
                row_obj = {headers[j]: cells[j] for j in range(len(headers))}
                rows.append(row_obj)
                i += 1

            tables.append({"caption": caption, "headers": headers, "rows": rows})
            # continue main loop
            continue
        else:
            i += 1

    return tables

# ---------------------------------------------------------
# Convert Markdown file → JSON
# ---------------------------------------------------------
def md_to_json(year_or_path):
    """
    year_or_path: either a year string like '1950' or a full path to a markdown file.
    Script ONLY reads markdown files located in MD_INPUT_DIR when a year is provided.
    """
    # Determine input file path
    if re.fullmatch(r"(19|20)\d{2}", str(year_or_path)):
        year = int(year_or_path)
        md_file = os.path.join(MD_INPUT_DIR, f"output_{year}.md")
    else:
        md_file = os.path.abspath(str(year_or_path))
        m = re.search(r'(19|20)\d{2}', md_file)
        year = int(m.group(0)) if m else None

    if not os.path.isfile(md_file):
        print(f"❌ Markdown file not found: {md_file}")
        return None

    # Read Markdown content
    with open(md_file, "r", encoding="utf-8") as f:
        md_text = f.read()

    # Parse markdown tables
    tables = parse_markdown_tables(md_text)

    # Prepare JSON data
    data = {
        "source_markdown": os.path.basename(md_file),
        "year": year,
        "tables": tables,
    }

    os.makedirs(JSON_OUTPUT_DIR, exist_ok=True)
    json_filename = f"raw_json_{year}.json" if year else "raw_json_unknown.json"
    json_path = os.path.join(JSON_OUTPUT_DIR, json_filename)

    # Write JSON file (preserve unicode)
    with open(json_path, "w", encoding="utf-8") as jf:
        json.dump(data, jf, ensure_ascii=False, indent=2)

    # Provide simple summary
    total_rows = sum(len(t.get("rows", [])) for t in tables)
    print(f"✅ JSON saved successfully: {json_path} ({len(tables)} tables, {total_rows} rows total)")
    return json_path

# ---------------------------------------------------------
# Main function
# ---------------------------------------------------------
def main():
    parser = argparse.ArgumentParser(description="Convert Markdown file(s) to JSON format (reads only from configured md folder when year is provided).")
    parser.add_argument("target", help="Year (e.g., 1950) OR full path to the .md file")
    args = parser.parse_args()

    md_to_json(args.target)

if __name__ == "__main__":
    main()
