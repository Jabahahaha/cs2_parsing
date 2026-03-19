"""Extract demo download URLs from HLTV match pages.

Reads matches.csv (which now contains HLTV URLs from Liquipedia),
visits each HLTV match page to find the demo download link,
and outputs matches_hltv.csv with the Demo URL column added.

Requires valid Cloudflare cookies in hltv_cookies.json
(harvested via Playwright or MCP browser).
"""
import json
from bs4 import BeautifulSoup
import pandas as pd
import re
import time
import os
import random
from curl_cffi import requests as curl_requests
from playwright.sync_api import sync_playwright

# ── Configuration ──────────────────────────────────────────────────────────
MATCHES_CSV = "matches.csv"
OUTPUT_PATH = "matches_hltv.csv"
HLTV_BASE = "https://www.hltv.org"
REQUEST_DELAY = (2, 4)
MAX_RETRIES = 3
COOKIE_FILE = "hltv_cookies.json"
COOKIE_REFRESH_INTERVAL = 1200  # 20 min
CHECKPOINT_EVERY = 50


# ── Cloudflare cookie harvesting via Playwright ──────────────────────────
def harvest_cookies():
    """Launch Playwright browser, solve Cloudflare challenge, return cookies + UA."""
    print("  Harvesting Cloudflare cookies via Playwright...")
    print("  A browser window will open. If you see a Cloudflare checkbox, click it.")
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        page = browser.new_page()
        page.goto(
            f"{HLTV_BASE}/results?startDate=2024-01-01&endDate=2024-01-01",
            wait_until="domcontentloaded",
            timeout=30000,
        )
        for i in range(60):
            time.sleep(2)
            title = page.title()
            if "moment" not in title.lower() and "момент" not in title.lower():
                break
        else:
            print("  WARNING: Cloudflare challenge did not resolve in 120s")
            browser.close()
            return None, None

        cookies = page.context.cookies()
        ua = page.evaluate("() => navigator.userAgent")
        browser.close()

    data = {"cookies": cookies, "userAgent": ua, "timestamp": time.time()}
    with open(COOKIE_FILE, "w") as f:
        json.dump(data, f)

    print(f"  Got {len(cookies)} cookies")
    return cookies, ua


def _verify_cookies(cookies, ua):
    """Quick check that cookies actually work against HLTV."""
    cookie_str = "; ".join(
        f'{c["name"]}={c["value"]}'
        for c in cookies
        if c.get("domain", "").endswith("hltv.org")
    )
    headers = {"User-Agent": ua, "Cookie": cookie_str}
    try:
        resp = curl_requests.get(
            f"{HLTV_BASE}/results?startDate=2024-06-01&endDate=2024-06-01",
            headers=headers, impersonate="chrome", timeout=15,
        )
        return resp.status_code == 200 and "result-con" in resp.text
    except Exception:
        return False


def load_or_harvest_cookies():
    """Load cached cookies or harvest fresh ones."""
    if os.path.exists(COOKIE_FILE):
        with open(COOKIE_FILE) as f:
            data = json.load(f)
        cookies = data.get("cookies", [])
        ua = data.get("userAgent", "")
        if cookies and ua:
            if _verify_cookies(cookies, ua):
                print(f"  Using cached cookies (verified)")
                return cookies, ua
            print(f"  Cached cookies invalid, refreshing...")

    return harvest_cookies()


_cookies = None
_user_agent = None
_cookie_time = 0


def init_session():
    global _cookies, _user_agent, _cookie_time
    _cookies, _user_agent = load_or_harvest_cookies()
    _cookie_time = time.time()


def get_headers():
    global _cookies, _user_agent, _cookie_time
    if time.time() - _cookie_time > COOKIE_REFRESH_INTERVAL:
        print("  Refreshing Cloudflare cookies...")
        init_session()

    cookie_str = "; ".join(
        f'{c["name"]}={c["value"]}'
        for c in _cookies
        if c.get("domain", "").endswith("hltv.org")
    )
    return {
        "User-Agent": _user_agent,
        "Cookie": cookie_str,
    }


def fetch_url(url: str, max_retries: int = MAX_RETRIES) -> str | None:
    """Fetch a URL using curl_cffi with Cloudflare cookies."""
    for attempt in range(max_retries):
        try:
            headers = get_headers()
            resp = curl_requests.get(
                url, headers=headers, impersonate="chrome", timeout=30
            )
            if resp.status_code == 429:
                wait = 30 * (attempt + 1)
                print(f"    Rate limited, waiting {wait}s...")
                time.sleep(wait)
                continue
            if resp.status_code == 403:
                print(f"    403 Forbidden (attempt {attempt+1}), refreshing cookies...")
                init_session()
                time.sleep(5)
                continue
            resp.raise_for_status()
            return resp.text
        except Exception as e:
            print(f"    Fetch error (attempt {attempt+1}): {e}")
            time.sleep(5 * (attempt + 1))
    return None


# ── Demo link extraction ─────────────────────────────────────────────────
def extract_demo_url(hltv_url: str) -> str:
    """Visit an HLTV match page and extract the demo download URL."""
    html = fetch_url(hltv_url)
    if not html:
        return ""

    soup = BeautifulSoup(html, "lxml")

    # 1. Direct download link
    demo_link = soup.select_one("a[href*='/download/demo/']")
    if demo_link:
        href = demo_link["href"]
        if href.startswith("/"):
            return f"{HLTV_BASE}{href}"
        return href

    # 2. Link with "GOTV Demo" text
    for a in soup.find_all("a"):
        text = a.get_text(strip=True).lower()
        if "gotv" in text and "demo" in text:
            href = a.get("href", "")
            if href:
                if href.startswith("/"):
                    return f"{HLTV_BASE}{href}"
                return href

    # 3. Button/link in demo section
    demo_section = soup.select_one("div.demo-area, div.stream-box")
    if demo_section:
        a = demo_section.find("a", href=True)
        if a:
            href = a["href"]
            if href.startswith("/"):
                return f"{HLTV_BASE}{href}"
            return href

    return ""


# ── Main ──────────────────────────────────────────────────────────────────
def main():
    import argparse
    p = argparse.ArgumentParser(description="Extract demo URLs from HLTV match pages")
    p.add_argument("--test", action="store_true", help="Process only 10 matches")
    p.add_argument("--tier", choices=["S", "A", "B"], action="append",
                   help="Only process these tiers (can repeat: --tier S --tier A)")
    args = p.parse_args()
    tiers = set(args.tier) if args.tier else None

    if not os.path.exists(MATCHES_CSV):
        print(f"Error: {MATCHES_CSV} not found. Run parse_matches.py first.")
        return

    # Initialize Cloudflare session
    init_session()

    df = pd.read_csv(MATCHES_CSV, dtype=str).fillna("")

    # Filter to rows with HLTV URLs
    df_with_hltv = df[df["HLTV URL"] != ""].copy()
    if tiers:
        df_with_hltv = df_with_hltv[df_with_hltv["Tier"].isin(tiers)]
    print(f"Found {len(df_with_hltv)} matches with HLTV URLs" +
          (f" (tiers: {tiers})" if tiers else ""))

    # Resume: load existing output to skip already-processed matches
    existing_demos = {}
    if os.path.exists(OUTPUT_PATH):
        df_existing = pd.read_csv(OUTPUT_PATH, dtype=str).fillna("")
        for _, row in df_existing.iterrows():
            if row.get("Demo URL", ""):
                key = (row["Date"], row["Team 1"], row["Team 2"])
                existing_demos[key] = row["Demo URL"]
        print(f"Resuming: {len(existing_demos)} matches already have demo URLs")

    if args.test:
        df_with_hltv = df_with_hltv.head(10)
        print(f"TEST MODE: processing only {len(df_with_hltv)} matches")

    # Process matches
    processed = 0
    found = 0
    skipped = 0

    # Build output: start with all rows from matches.csv, add Demo URL column
    all_rows = df.to_dict("records")
    for row in all_rows:
        if "Demo URL" not in row:
            row["Demo URL"] = ""

    # Map from key -> row index for updating
    key_to_idx = {}
    for i, row in enumerate(all_rows):
        key = (row["Date"], row["Team 1"], row["Team 2"])
        key_to_idx[key] = i

    for _, row in df_with_hltv.iterrows():
        key = (row["Date"], row["Team 1"], row["Team 2"])

        # Skip if already have demo URL
        if key in existing_demos:
            all_rows[key_to_idx[key]]["Demo URL"] = existing_demos[key]
            skipped += 1
            continue

        hltv_url = row["HLTV URL"]
        team1, team2 = row["Team 1"], row["Team 2"]
        date = row["Date"][:10]

        print(f"[{processed+skipped+1}/{len(df_with_hltv)}] {date} {team1} vs {team2}...")
        demo_url = extract_demo_url(hltv_url)

        if demo_url:
            print(f"  Demo: {demo_url}")
            found += 1
            if key in key_to_idx:
                all_rows[key_to_idx[key]]["Demo URL"] = demo_url
        else:
            print(f"  No demo found")

        processed += 1

        if processed % CHECKPOINT_EVERY == 0:
            _save(all_rows)
            print(f"  [checkpoint: {found} demos found so far]")

        time.sleep(random.uniform(*REQUEST_DELAY))

    _save(all_rows)

    print(f"\nDone!")
    print(f"  Processed: {processed}")
    print(f"  Skipped (already had demo): {skipped}")
    print(f"  Demos found: {found}")
    print(f"Saved to {OUTPUT_PATH}")


def _save(all_rows: list[dict]):
    """Save output to CSV."""
    base_cols = [
        "Date", "Tournament", "Tier", "Team 1", "Team 2", "Score", "Winner", "Best Of",
    ]
    for i in range(1, 6):
        base_cols.extend([
            f"Map {i}", f"Map {i} Score",
            f"Map {i} T1 CT", f"Map {i} T1 T",
            f"Map {i} T2 CT", f"Map {i} T2 T",
        ])
    base_cols.extend(["HLTV URL", "HLTV Match ID", "Demo URL"])

    df = pd.DataFrame(all_rows)
    for col in base_cols:
        if col not in df.columns:
            df[col] = ""
    df = df[base_cols]
    df = df.sort_values("Date").reset_index(drop=True)
    df.to_csv(OUTPUT_PATH, index=False)


if __name__ == "__main__":
    main()
