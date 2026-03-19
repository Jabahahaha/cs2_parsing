import requests
from bs4 import BeautifulSoup
import pandas as pd
import re
import time
import os
import html as htmlmod
from datetime import date

BASE_URL = "https://liquipedia.net"
API_URL = f"{BASE_URL}/counterstrike/api.php"

HEADERS = {
    "User-Agent": "CS2TournamentParser/1.0 (cs2-analytics-project; educational)",
    "Accept-Encoding": "gzip",
}

REQUEST_DELAY = 5.0

# Load first 4 proxies from proxy.txt (format: host:port:user:pass)
PROXY_LIST = []
_proxy_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), "proxy.txt")
if os.path.exists(_proxy_file):
    with open(_proxy_file) as _f:
        for _line in _f:
            _line = _line.strip()
            if not _line:
                continue
            _parts = _line.split(":")
            if len(_parts) == 4:
                _host, _port, _user, _pw = _parts
                _url = f"http://{_user}:{_pw}@{_host}:{_port}"
                PROXY_LIST.append({"http": _url, "https": _url})
            if len(PROXY_LIST) >= 4:
                break

_proxy_index = 0

def next_proxy():
    global _proxy_index
    if not PROXY_LIST:
        return None
    proxy = PROXY_LIST[_proxy_index % len(PROXY_LIST)]
    _proxy_index += 1
    return proxy

PAGES = {
    "S": [
        "S-Tier_Tournaments/Post_2023",
        "S-Tier_Tournaments/2012-2023",
    ],
    "A": [
        "A-Tier_Tournaments/Post_2023",
        "A-Tier_Tournaments/2016-2023",
    ],
    "B": [
        "B-Tier_Tournaments/2026",
        "B-Tier_Tournaments/2025",
        "B-Tier_Tournaments/2024",
        "B-Tier_Tournaments/2023",
    ],
}

# Game icons that indicate CS2 (exclude pure "Global Offensive" and "Counter-Strike" 1.6)
CS2_GAME_LABELS = {"Counter-Strike 2"}

# Regions that indicate online tournaments
ONLINE_REGIONS = {
    "europe", "asia", "asia-pacific", "north america", "south america",
    "cis", "oceania", "nordic countries", "iberia", "brazil", "russia",
    "china", "americas", "middle east", "africa", "southeast asia",
}

MONTHS = {
    "Jan": 1, "Feb": 2, "Mar": 3, "Apr": 4, "May": 5, "Jun": 6,
    "Jul": 7, "Aug": 8, "Sep": 9, "Oct": 10, "Nov": 11, "Dec": 12,
}


def fetch_page_html(page_title: str, max_retries: int = 3) -> str:
    """Fetch parsed HTML of a Liquipedia page via MediaWiki API with retry."""
    params = {
        "action": "parse",
        "page": page_title,
        "format": "json",
    }
    for attempt in range(max_retries):
        resp = requests.get(API_URL, params=params, headers=HEADERS, proxies=next_proxy(), timeout=30)
        if resp.status_code == 429:
            wait = 30 * (attempt + 1)
            print(f"    Rate limited, waiting {wait}s...")
            time.sleep(wait)
            continue
        resp.raise_for_status()
        return htmlmod.unescape(resp.json()["parse"]["text"]["*"])
    resp.raise_for_status()
    return ""


def parse_date_range(date_str: str) -> tuple[str, str]:
    """Parse date range like 'Aug 21 – Dec 16, 2023' into (start, end) YYYY-MM-DD."""
    date_str = re.sub(r"\s+", " ", date_str.strip())

    if not date_str or date_str.lower() in ("tbd", "postponed", "cancelled", ""):
        return ("", "")

    # "Mon DD – Mon DD, YYYY" (cross-month)
    m = re.match(r"(\w{3})\s+(\d{1,2})\s*[–\-]\s*(\w{3})\s+(\d{1,2}),?\s*(\d{4})", date_str)
    if m:
        sm, sd, em, ed, y = m.groups()
        if sm in MONTHS and em in MONTHS:
            return (f"{y}-{MONTHS[sm]:02d}-{int(sd):02d}",
                    f"{y}-{MONTHS[em]:02d}-{int(ed):02d}")

    # "Mon DD – DD, YYYY" (same month)
    m = re.match(r"(\w{3})\s+(\d{1,2})\s*[–\-]\s*(\d{1,2}),?\s*(\d{4})", date_str)
    if m:
        sm, sd, ed, y = m.groups()
        if sm in MONTHS:
            return (f"{y}-{MONTHS[sm]:02d}-{int(sd):02d}",
                    f"{y}-{MONTHS[sm]:02d}-{int(ed):02d}")

    # "Mon DD, YYYY" (single day)
    m = re.match(r"(\w{3})\s+(\d{1,2}),?\s*(\d{4})", date_str)
    if m:
        sm, sd, y = m.groups()
        if sm in MONTHS:
            d = f"{y}-{MONTHS[sm]:02d}-{int(sd):02d}"
            return (d, d)

    # "Mon DD, YYYY – Mon DD, YYYY" (cross-year)
    m = re.match(r"(\w{3})\s+(\d{1,2}),?\s*(\d{4})\s*[–\-]\s*(\w{3})\s+(\d{1,2}),?\s*(\d{4})", date_str)
    if m:
        sm, sd, sy, em, ed, ey = m.groups()
        if sm in MONTHS and em in MONTHS:
            return (f"{sy}-{MONTHS[sm]:02d}-{int(sd):02d}",
                    f"{ey}-{MONTHS[em]:02d}-{int(ed):02d}")

    return ("", "")


def determine_format(location_cell) -> str:
    """Determine Online vs LAN from the location cell."""
    text = location_cell.get_text(strip=True).lower()

    # Check if the flag links to a Category page (indicates region = online)
    flag_link = location_cell.find("a", href=re.compile(r"/Category:"))
    if flag_link:
        return "Online"

    # Check against known online region names
    for region in ONLINE_REGIONS:
        if text == region or text.startswith(region):
            return "Online"

    return "LAN"


def parse_tournaments(html: str, tier: str) -> list[dict]:
    """Parse tournament rows from Liquipedia table2 HTML.

    New structure: <table class="table2__table"> with <tr> rows.
    Cells (td) by index:
      0: Game icon
      1: Tournament icon
      2: Tournament name + link
      3: Date
      4: Prize Pool
      5: Location
      6: Participants
      7: Winner
      8: Runner-up
    """
    soup = BeautifulSoup(html, "lxml")
    tournaments = []

    rows = soup.find_all("tr", class_=lambda c: c and "table2__row--body" in c)

    for row in rows:
        cells = row.find_all("td")
        if len(cells) < 6:
            continue

        # Game label (cell 0)
        game_label = ""
        img = cells[0].find("img")
        if img:
            game_label = img.get("alt", "")

        # Skip non-CS2 tournaments
        if game_label and game_label not in CS2_GAME_LABELS:
            continue

        # Tournament name and URL (cell 2)
        name = ""
        url = ""
        link = cells[2].find("a", href=True)
        if link:
            name = link.get_text(strip=True)
            url = link.get("href", "")
        if not name:
            name = cells[2].get_text(strip=True)
        if not name:
            continue

        name = re.sub(r"\s+", " ", name).strip()

        # Date (cell 3)
        date_str = cells[3].get_text(strip=True)
        start_date, end_date = parse_date_range(date_str)

        # Location / Format (cell 5)
        fmt = determine_format(cells[5]) if len(cells) > 5 else "LAN"

        tournaments.append({
            "Tournament": name,
            "URL": url,
            "Format": fmt,
            "Tier": tier,
            "Start Date": start_date,
            "End Date": end_date,
        })

    return tournaments


def main():
    all_tournaments = []

    for tier, pages in PAGES.items():
        for page in pages:
            print(f"Fetching {tier}-Tier: {page}...")
            try:
                html = fetch_page_html(page)
                tournaments = parse_tournaments(html, tier)
                print(f"  Found {len(tournaments)} tournaments")
                all_tournaments.extend(tournaments)
            except Exception as e:
                print(f"  Error: {e}")

            time.sleep(REQUEST_DELAY)

    if not all_tournaments:
        print("No tournaments found!")
        return

    df = pd.DataFrame(all_tournaments)

    # Filter: must have dates, be 2023+, and already finished
    today = date.today().isoformat()
    df = df[df["Start Date"] != ""]
    df = df[df["End Date"] != ""]
    df = df[df["Start Date"] >= "2023-01-01"]
    df = df[df["End Date"] <= today]

    # Remove duplicates
    df = df.drop_duplicates(subset=["Tournament", "Start Date"])

    # Sort chronologically
    df = df.sort_values("Start Date").reset_index(drop=True)

    print(f"\nTotal CS2 tournaments (2023+): {len(df)}")
    print(f"  S-Tier: {len(df[df['Tier'] == 'S'])}")
    print(f"  A-Tier: {len(df[df['Tier'] == 'A'])}")
    print(f"  B-Tier: {len(df[df['Tier'] == 'B'])}")
    print(f"  Online: {len(df[df['Format'] == 'Online'])}")
    print(f"  LAN:    {len(df[df['Format'] == 'LAN'])}")

    # Save to CSV
    output_path = "tournaments.csv"
    df.to_csv(output_path, index=False)
    print(f"\nSaved to {output_path}")

    # Show sample
    print("\nFirst 15 tournaments:")
    print(df.head(15).to_string(index=False))
    print(f"\n... ({len(df)} total rows)")
    print("\nLast 15 tournaments:")
    print(df.tail(15).to_string(index=False))


if __name__ == "__main__":
    main()
