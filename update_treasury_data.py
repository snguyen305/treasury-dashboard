#!/usr/bin/env python3
"""
Refresh the Treasury yield data embedded in treasury_dashboard.html.

Why this exists: home.treasury.gov doesn't let web pages from other sites (or local files) read its
yield-curve feed, so the dashboard can't fetch it from inside the browser. This script downloads the
official par yield curve XML directly (no browser restrictions apply) and rewrites the data block
inside treasury_dashboard.html.

Usage (put this file in the same folder as treasury_dashboard.html):
    python3 update_treasury_data.py            # refresh the data
    python3 update_treasury_data.py --dry-run  # download and check, but don't change the HTML

Needs only Python 3.8+ (standard library). Run it after each day's close (published by evening ET).
The HTML file is left untouched if anything looks wrong.
"""
import argparse
import re
import sys
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date
from pathlib import Path

BASE = "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
# Tried in order; the first that returns data wins. The first two serve the same file today.
URL_PATTERNS = [
    BASE + "daily-treasury-rate-archives/legacy-feeds/daily_treasury_yield_curve/xml/year/{y}.xml",
    BASE + "daily-treasury-rate-archives/par-yield-curve-rates-{y}.xml",
    BASE + "pages/xml?data=daily_treasury_yield_curve&field_tdr_date_value={y}",
]
TAGS = ["BC_2YEAR", "BC_5YEAR", "BC_10YEAR", "BC_30YEAR"]
YEARS_BACK = 6          # current year + 6 prior covers the 5-year lookback with room to spare
MIN_ROWS = 1000         # sanity floor for ~6 years of business days
START_MARK = "// TREASURY_DATA_START"
END_MARK = "// TREASURY_DATA_END"


def local(tag):
    """Strip the XML namespace: '{ns}NEW_DATE' -> 'NEW_DATE'."""
    return tag.rsplit("}", 1)[-1]


def parse_xml(xml_bytes):
    """Return [[date_str, 2Y, 5Y, 10Y, 30Y], ...] from one Treasury par-yield-curve XML file."""
    root = ET.fromstring(xml_bytes)
    rows = []
    for props in root.iter():
        if local(props.tag) != "properties":
            continue
        cells = {local(c.tag): (c.text or "").strip() for c in props}
        if not cells.get("NEW_DATE"):
            continue
        row = [cells["NEW_DATE"][:10]]
        for tag in TAGS:
            try:
                row.append(float(cells[tag]))
            except (KeyError, ValueError):
                row.append(None)
        rows.append(row)
    return rows


def fetch_year(year):
    last_err = None
    for pattern in URL_PATTERNS:
        url = pattern.format(y=year)
        try:
            req = urllib.request.Request(
                url, headers={"User-Agent": "Mozilla/5.0 (compatible; treasury-dashboard-updater/1.0)"}
            )
            with urllib.request.urlopen(req, timeout=60) as resp:
                rows = parse_xml(resp.read())
            if rows:
                return rows, url
            last_err = f"no rows parsed from {url}"
        except Exception as exc:  # try the next URL
            last_err = f"{url}: {exc}"
    raise RuntimeError(f"Could not download {year} data. Last error: {last_err}")


def validate(rows, previous_last_date):
    if len(rows) < MIN_ROWS:
        raise RuntimeError(f"Only {len(rows)} rows (expected {MIN_ROWS}+); refusing to overwrite.")
    bad = [r for r in rows if any(v is not None and not (0 < v < 20) for v in r[1:])]
    if bad:
        raise RuntimeError(f"Implausible yield values, e.g. {bad[0]}; refusing to overwrite.")
    missing_2y = [r for r in rows if r[1] is None]
    if len(missing_2y) > len(rows) * 0.02:
        raise RuntimeError("Too many rows missing the 2yr yield; refusing to overwrite.")
    if previous_last_date and rows[-1][0] < previous_last_date:
        raise RuntimeError(
            f"New data ends {rows[-1][0]}, older than the data already in the file "
            f"({previous_last_date}); refusing to overwrite."
        )


def render_block(rows):
    lines = []
    for d, *vals in rows:
        cells = ",".join("null" if v is None else repr(v) for v in vals)
        lines.append(f'  ["{d}",{cells}],')
    return (
        f"{START_MARK}\n"
        f"// [date, 2Y, 5Y, 10Y, 30Y] par yield curve closing rates, one row per business day\n"
        f"const TREASURY_ROWS = [\n" + "\n".join(lines) + "\n];\n"
        f"{END_MARK}"
    )


def existing_last_date(html):
    m = re.search(re.escape(START_MARK) + r".*?" + re.escape(END_MARK), html, re.S)
    if not m:
        raise RuntimeError(f"Couldn't find the {START_MARK} / {END_MARK} markers in the HTML file.")
    dates = re.findall(r'\["(\d{4}-\d{2}-\d{2})"', m.group(0))
    return max(dates) if dates else None


def replace_block(html, rows):
    pattern = re.compile(re.escape(START_MARK) + r".*?" + re.escape(END_MARK), re.S)
    new_html, n = pattern.subn(lambda _m: render_block(rows), html, count=1)
    if n != 1:
        raise RuntimeError("Data markers not found; HTML left unchanged.")
    return new_html


def collect_rows():
    this_year = date.today().year
    by_date = {}
    for year in range(this_year - YEARS_BACK, this_year + 1):
        rows, url = fetch_year(year)
        print(f"  {year}: {len(rows)} days  <- {url}")
        for r in rows:
            by_date[r[0]] = r
    return [by_date[d] for d in sorted(by_date)]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--html", default=str(Path(__file__).with_name("treasury_dashboard.html")),
                    help="path to treasury_dashboard.html (default: next to this script)")
    ap.add_argument("--dry-run", action="store_true", help="download and validate only")
    args = ap.parse_args()

    html_path = Path(args.html)
    html = html_path.read_text(encoding="utf-8")
    prev_last = existing_last_date(html)

    print("Downloading Treasury par yield curve data...")
    rows = collect_rows()
    validate(rows, prev_last)

    last = rows[-1]
    print(f"\n{len(rows)} business days, {rows[0][0]} to {last[0]}")
    print(f"Latest close ({last[0]}): 2Y {last[1]}  5Y {last[2]}  10Y {last[3]}  30Y {last[4]}")
    print(f"Previously in file: through {prev_last}")

    if args.dry_run:
        print("\nDry run: HTML not modified.")
        return

    new_html = replace_block(html, rows)
    tmp = html_path.with_suffix(".html.tmp")
    tmp.write_text(new_html, encoding="utf-8")
    tmp.replace(html_path)
    print(f"\nUpdated {html_path.name}. Reload it in your browser.")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        sys.exit(1)
