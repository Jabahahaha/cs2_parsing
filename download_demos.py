import json
import pandas as pd
import os
import re
import sys
import time
import random
from tqdm import tqdm
from curl_cffi import requests as curl_requests
from playwright.sync_api import sync_playwright

# ── Configuration ──────────────────────────────────────────────────────────
MATCHES_HLTV_CSV = "matches_hltv.csv"
DEMO_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "demos")
REQUEST_DELAY = (1, 3)
MAX_RETRIES = 3
CHUNK_SIZE = 8192  # 8KB download chunks
HLTV_BASE = "https://www.hltv.org"
COOKIE_FILE = "hltv_cookies.json"
COOKIE_REFRESH_INTERVAL = 1200  # 20 min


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


def slugify(text: str) -> str:
    """Convert a string to a filesystem-safe slug."""
    text = text.strip()
    text = re.sub(r"[^\w\s\-.]", "", text)
    text = re.sub(r"[\s]+", "_", text)
    return text[:100]


def build_demo_path(row: dict) -> str:
    """Build the output path for a demo file."""
    tier = row.get("Tier", "Unknown")
    tournament = slugify(row.get("Tournament", "unknown"))
    date = row.get("Date", "")[:10]
    team1 = slugify(row.get("Team 1", "team1"))
    team2 = slugify(row.get("Team 2", "team2"))

    filename = f"{date}_{team1}_vs_{team2}.dem.gz"
    return os.path.join(DEMO_DIR, tier, tournament, filename)


def download_demo(url: str, dest_path: str) -> bool:
    """Download a demo file with progress bar."""
    os.makedirs(os.path.dirname(dest_path), exist_ok=True)

    for attempt in range(MAX_RETRIES):
        try:
            headers = get_headers()
            resp = curl_requests.get(
                url, headers=headers, impersonate="chrome", timeout=120
            )

            if resp.status_code == 429:
                wait = 30 * (attempt + 1)
                print(f"  Rate limited, waiting {wait}s...")
                time.sleep(wait)
                continue
            if resp.status_code == 403:
                print(f"  403 Forbidden (attempt {attempt+1}), refreshing cookies...")
                init_session()
                time.sleep(5)
                continue

            resp.raise_for_status()

            total_size = len(resp.content)
            basename = os.path.basename(dest_path)

            with open(dest_path, "wb") as f:
                f.write(resp.content)

            print(f"  Saved {total_size / 1024 / 1024:.1f} MB -> {basename}")
            return True

        except Exception as e:
            print(f"  Download error (attempt {attempt+1}): {e}")
            if os.path.exists(dest_path):
                os.remove(dest_path)
            time.sleep(5 * (attempt + 1))

    return False


def main():
    import argparse
    p = argparse.ArgumentParser(description="Download CS2 demo files from HLTV")
    p.add_argument("--test", action="store_true", help="Download only 3 demos")
    p.add_argument("--tier", choices=["S", "A", "B"], action="append",
                   help="Only download these tiers (can repeat: --tier S --tier A)")
    args = p.parse_args()
    tiers = set(args.tier) if args.tier else None

    if not os.path.exists(MATCHES_HLTV_CSV):
        print(f"Error: {MATCHES_HLTV_CSV} not found. Run fetch_hltv_links.py first.")
        return

    # Initialize Cloudflare session
    init_session()

    df = pd.read_csv(MATCHES_HLTV_CSV, dtype=str).fillna("")

    # Filter to rows with demo URLs
    df_demos = df[df["Demo URL"] != ""].copy()
    if tiers:
        df_demos = df_demos[df_demos["Tier"].isin(tiers)]
        print(f"Found {len(df_demos)} matches with demo URLs (tiers: {tiers})")
    else:
        print(f"Found {len(df_demos)} matches with demo URLs")

    if args.test:
        df_demos = df_demos.head(3)
        print(f"TEST MODE: downloading only {len(df_demos)} demos")

    downloaded = 0
    skipped = 0
    failed = 0
    failures = []

    for idx, row in df_demos.iterrows():
        row_dict = row.to_dict()
        dest_path = build_demo_path(row_dict)
        demo_url = row_dict["Demo URL"]

        if os.path.exists(dest_path) and os.path.getsize(dest_path) > 0:
            skipped += 1
            continue

        team1 = row_dict.get("Team 1", "?")
        team2 = row_dict.get("Team 2", "?")
        date = row_dict.get("Date", "")[:10]
        print(f"[{downloaded+skipped+failed+1}/{len(df_demos)}] {date} {team1} vs {team2}")

        success = download_demo(demo_url, dest_path)
        if success:
            downloaded += 1
        else:
            failed += 1
            failures.append(f"{date} {team1} vs {team2}: {demo_url}")

        time.sleep(random.uniform(*REQUEST_DELAY))

    print(f"\nDone!")
    print(f"  Downloaded: {downloaded}")
    print(f"  Skipped (already exist): {skipped}")
    print(f"  Failed: {failed}")

    if failures:
        print(f"\nFailed downloads:")
        for f in failures:
            print(f"  {f}")


if __name__ == "__main__":
    main()
