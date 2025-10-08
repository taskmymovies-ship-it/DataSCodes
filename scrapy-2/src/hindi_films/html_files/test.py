#!/usr/bin/env python3
"""
extract_html_only.py  (using Crawl4AI)

Fetches Wikipedia page for List of Hindi films of a given YEAR
using Crawl4AI, removes red-links (non-existent wiki pages),
cleans the HTML, and saves it locally.

Example usage:
    python extract_html_only.py 1950

Output:
    G:\scrapy\scrapy-2\data\raw_data\hindi_films\html_files\output_<year>.html
"""

import asyncio
import argparse
import os
import re
from urllib.parse import urlparse

from crawl4ai import AsyncWebCrawler, BrowserConfig, CrawlerRunConfig, CacheMode

# --------------------------
# Helper functions
# --------------------------
def infer_year_from_url(url: str, default: int = 1950) -> int:
    path = urlparse(url).path
    m = re.search(r'(19|20)\d{2}', path)
    return int(m.group(0)) if m else default

def normalize_target_to_url_and_year(target: str, language: str = "Hindi"):
    """
    Accepts either a year like '1950' OR a full Wikipedia URL.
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

# --------------------------
# Core async function
# --------------------------
async def fetch_and_save_html(
    url: str,
    outdir: str = r"G:\scrapy\scrapy-2\data\raw_data\hindi_films\html_files",
    bypass_cache: bool = True,
    page_timeout_ms: int = 60000,
    year: int | None = None,
    language: str = "Hindi",
):
    """
    Fetches the given Wikipedia page using Crawl4AI and saves only the HTML file.
    """
    os.makedirs(outdir, exist_ok=True)

    yr = year if year is not None else infer_year_from_url(url, default=1950)
    base_name = f"output_{yr}.html"
    html_path = os.path.join(outdir, base_name)

    print(f"[INFO] Fetching page for year {yr} ...")

    browser_cfg = BrowserConfig(headless=True)
    run_cfg = CrawlerRunConfig(
        cache_mode=CacheMode.BYPASS if bypass_cache else CacheMode.DEFAULT,
        page_timeout=page_timeout_ms,
    )

    async with AsyncWebCrawler(config=browser_cfg) as crawler:
        result = await crawler.arun(url=url, config=run_cfg)

    if not getattr(result, "success", True):
        raise RuntimeError(f"Failed to crawl: {url}")

    html = getattr(result, "html", None)
    if not html:
        raise RuntimeError("Crawler returned no HTML content.")

    # Save only HTML
    with open(html_path, "w", encoding="utf-8") as f:
        f.write(html)

    print(f"[SUCCESS] Saved HTML: {html_path}")
    return html_path

# --------------------------
# Main CLI entry
# --------------------------
def main():
    parser = argparse.ArgumentParser(
        description="Fetch by YEAR or URL, save only the HTML file (no Markdown, no JSON)."
    )
    parser.add_argument("target", help="Either a year like 1950 OR a full Wikipedia URL")
    parser.add_argument("--language", default="Hindi",
                        help='Language used when building year URL (default: "Hindi")')
    parser.add_argument("--timeout-ms", type=int, default=60000,
                        help="Page timeout in ms (default: 60000)")
    parser.add_argument("--no-bypass-cache", action="store_true",
                        help="Use cached version if available (do not bypass)")
    args = parser.parse_args()

    url, inferred_year = normalize_target_to_url_and_year(args.target, language=args.language)
    yr = inferred_year

    asyncio.run(
        fetch_and_save_html(
            url=url,
            year=yr,
            language=args.language,
            bypass_cache=not args.no_bypass_cache,
            page_timeout_ms=args.timeout_ms,
        )
    )

if __name__ == "__main__":
    main()
