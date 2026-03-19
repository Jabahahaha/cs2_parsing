import requests
from bs4 import BeautifulSoup
import pandas as pd
import re
import time
import os
from datetime import datetime, timezone
from urllib.parse import unquote

BASE_URL = "https://liquipedia.net"
API_URL = f"{BASE_URL}/counterstrike/api.php"
HEADERS = {
    "User-Agent": "CS2TournamentParser/1.0 (cs2-analytics-project; educational)",
    "Accept-Encoding": "gzip",
}
REQUEST_DELAY = 5.0
OUTPUT_PATH = "matches.csv"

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

COLUMNS = ["Date", "Tournament", "Tier", "Team 1", "Team 2", "Score", "Winner", "Best Of"]
for _i in range(1, 6):
    COLUMNS.extend([
        f"Map {_i}", f"Map {_i} Score",
        f"Map {_i} T1 CT", f"Map {_i} T1 T",
        f"Map {_i} T2 CT", f"Map {_i} T2 T",
    ])
COLUMNS.extend(["HLTV URL", "HLTV Match ID"])


def fetch_page_html(page_title: str, max_retries: int = 3) -> str:
    """Fetch parsed HTML of a Liquipedia page via MediaWiki API with retry."""
    params = {"action": "parse", "page": page_title, "format": "json"}
    for attempt in range(max_retries):
        resp = requests.get(API_URL, params=params, headers=HEADERS, proxies=next_proxy(), timeout=30)
        if resp.status_code == 429:
            wait = 30 * (attempt + 1)
            print(f"    Rate limited, waiting {wait}s...")
            time.sleep(wait)
            continue
        resp.raise_for_status()
        data = resp.json()
        if "parse" not in data:
            raise ValueError(f"Page not found: {page_title}")
        return data["parse"]["text"]["*"]
    resp.raise_for_status()
    return ""


def parse_map_game(game_div) -> dict:
    """Parse a single map from a brkts-popup-body-game div.

    Structure:
      [T1 win/loss icon] [T1 score table (dir:ltr)] [map name (flex-grow)]
      [T2 score table (dir:rtl)] [T2 win/loss icon]
    """
    result = {"map": "", "score": "", "t1_ct": "", "t1_t": "", "t2_ct": "", "t2_t": ""}

    # Map name — center div with flex-grow, contains <a> with map name
    map_div = game_div.find("div", style=re.compile(r"flex-grow"))
    if map_div:
        link = map_div.find("a")
        if link:
            result["map"] = link.get_text(strip=True)

    # Score tables — identified by direction style
    score_divs = game_div.find_all("div", style=re.compile(r"direction:\s*(ltr|rtl)"))
    t1_total = ""
    t2_total = ""

    for div in score_divs:
        style = div.get("style", "")
        dir_m = re.search(r"direction:\s*(ltr|rtl)", style)
        if not dir_m:
            continue
        direction = dir_m.group(1)

        table = div.find("table")
        if not table:
            continue

        # Total map score: td with font-size:16px (rowspan=2)
        total_td = table.find("td", style=re.compile(r"font-size:\s*16px"))
        total = total_td.get_text(strip=True) if total_td else ""

        # Half scores (CT and T rounds, summed for overtime)
        ct_sum = 0
        t_sum = 0
        has_halves = False
        for cell in table.find_all("td", class_="brkts-popup-body-match-sidewins"):
            classes = cell.get("class", [])
            try:
                val = int(cell.get_text(strip=True))
            except ValueError:
                continue
            if "brkts-cs-score-color-ct" in classes:
                ct_sum += val
                has_halves = True
            elif "brkts-cs-score-color-t" in classes:
                t_sum += val
                has_halves = True

        if direction == "ltr":  # Team 1
            t1_total = total
            if has_halves:
                result["t1_ct"] = str(ct_sum)
                result["t1_t"] = str(t_sum)
        else:  # Team 2
            t2_total = total
            if has_halves:
                result["t2_ct"] = str(ct_sum)
                result["t2_t"] = str(t_sum)

    if t1_total and t2_total:
        result["score"] = f"{t1_total}-{t2_total}"

    return result


def parse_match_popup(popup) -> dict | None:
    """Parse a brkts-match-info-popup div into a match dict.

    Popup structure (shared by matchlist and bracket):
      - span.timer-object[data-timestamp] → date
      - div.match-info-header → teams, series score, best-of, winner
      - div.brkts-popup-body → map games
    """
    # Date from timer-object
    date_str = ""
    timer = popup.find("span", class_="timer-object")
    if timer and timer.get("data-timestamp"):
        try:
            ts = int(timer["data-timestamp"])
            dt = datetime.fromtimestamp(ts, tz=timezone.utc)
            date_str = dt.strftime("%Y-%m-%d %H:%M")
        except (ValueError, OSError):
            pass

    # Header
    header = popup.find("div", class_="match-info-header")
    if not header:
        return None

    # Teams from match-info-header-opponent divs
    opponents = header.find_all("div", class_="match-info-header-opponent")
    if len(opponents) < 2:
        return None

    def get_team_name(opp):
        name_span = opp.find("span", class_="name")
        return name_span.get_text(strip=True) if name_span else opp.get_text(strip=True)

    team1 = get_team_name(opponents[0])
    team2 = get_team_name(opponents[1])

    if not team1 or not team2:
        return None
    if team1.lower() in ("tbd", "bye") or team2.lower() in ("tbd", "bye"):
        return None

    # Series score from match-info-header-scoreholder-score spans
    score_spans = header.find_all("span", class_="match-info-header-scoreholder-score")
    s1 = score_spans[0].get_text(strip=True) if len(score_spans) > 0 else ""
    s2 = score_spans[1].get_text(strip=True) if len(score_spans) > 1 else ""
    score = f"{s1}-{s2}" if s1 and s2 else ""

    # Winner — opponent div with match-info-header-winner class
    winner = ""
    for opp in opponents:
        if "match-info-header-winner" in opp.get("class", []):
            winner = get_team_name(opp)
            break
    # Fallback: check score spans for winner class
    if not winner:
        for i, span in enumerate(score_spans):
            if "match-info-header-winner" in span.get("class", []):
                winner = team1 if i == 0 else team2
                break

    # Best of from (Bo3) etc.
    best_of = ""
    bo_span = header.find("span", class_="match-info-header-scoreholder-lower")
    if bo_span:
        bo_m = re.search(r"Bo(\d+)", bo_span.get_text(strip=True))
        if bo_m:
            best_of = bo_m.group(1)

    # Maps from popup body
    maps = []
    body = popup.find("div", class_="brkts-popup-body")
    if body:
        for game_div in body.find_all("div", class_="brkts-popup-body-game"):
            map_data = parse_map_game(game_div)
            if map_data["map"]:
                maps.append(map_data)

    # HLTV URL from popup footer
    hltv_url = ""
    hltv_match_id = ""
    footer = popup.find("div", class_="brkts-popup-footer")
    if footer:
        hltv_link = footer.find("a", href=re.compile(r"hltv\.org/matches/\d+"))
        if hltv_link:
            hltv_url = hltv_link["href"]
            id_match = re.search(r"/matches/(\d+)/", hltv_url)
            if id_match:
                hltv_match_id = id_match.group(1)

    match = {
        "Date": date_str,
        "Team 1": team1,
        "Team 2": team2,
        "Score": score,
        "Winner": winner,
        "Best Of": best_of,
        "HLTV URL": hltv_url,
        "HLTV Match ID": hltv_match_id,
    }

    for i in range(5):
        idx = i + 1
        if i < len(maps):
            m = maps[i]
            match[f"Map {idx}"] = m["map"]
            match[f"Map {idx} Score"] = m["score"]
            match[f"Map {idx} T1 CT"] = m["t1_ct"]
            match[f"Map {idx} T1 T"] = m["t1_t"]
            match[f"Map {idx} T2 CT"] = m["t2_ct"]
            match[f"Map {idx} T2 T"] = m["t2_t"]
        else:
            match[f"Map {idx}"] = ""
            match[f"Map {idx} Score"] = ""
            match[f"Map {idx} T1 CT"] = ""
            match[f"Map {idx} T1 T"] = ""
            match[f"Map {idx} T2 CT"] = ""
            match[f"Map {idx} T2 T"] = ""

    return match


def parse_tournament_matches(html: str) -> list[dict]:
    """Parse all matches from a tournament page HTML."""
    soup = BeautifulSoup(html, "lxml")
    matches = []
    # Both matchlist and bracket matches share the same popup class
    for popup in soup.find_all("div", class_="brkts-match-info-popup"):
        match = parse_match_popup(popup)
        if match:
            matches.append(match)
    return matches


def main():
    df_t = pd.read_csv("tournaments.csv")

    if "URL" not in df_t.columns:
        print("Error: tournaments.csv missing URL column. Re-run main.py first.")
        return

    # Resume support — load existing matches and skip already-processed tournaments
    all_matches = []
    processed = set()
    if os.path.exists(OUTPUT_PATH):
        df_existing = pd.read_csv(OUTPUT_PATH, dtype=str).fillna("")
        all_matches = df_existing.to_dict("records")
        processed = set(df_existing["Tournament"].unique())
        print(f"Resuming: {len(processed)} tournaments already processed, "
              f"{len(all_matches)} matches loaded")

    total = len(df_t)
    new_count = 0

    for idx, row in df_t.iterrows():
        tournament = row["Tournament"]
        url = row.get("URL", "")
        tier = row["Tier"]

        if tournament in processed:
            continue

        if not url or (isinstance(url, float) and pd.isna(url)):
            print(f"[{idx+1}/{total}] Skipping {tournament} (no URL)")
            processed.add(tournament)
            continue

        # Convert URL path to page title: /counterstrike/Page/Title → Page/Title
        page_title = unquote(str(url))
        if page_title.startswith("/counterstrike/"):
            page_title = page_title[len("/counterstrike/"):]

        print(f"[{idx+1}/{total}] {tournament}...")

        try:
            html = fetch_page_html(page_title)
            matches = parse_tournament_matches(html)

            for m in matches:
                m["Tournament"] = tournament
                m["Tier"] = tier

            print(f"  {len(matches)} matches")
            all_matches.extend(matches)
            new_count += len(matches)
        except Exception as e:
            print(f"  Error: {e}")

        processed.add(tournament)

        # Checkpoint every 10 tournaments
        if new_count > 0 and len(processed) % 10 == 0:
            _save(all_matches)
            print(f"  [checkpoint: {len(all_matches)} matches saved]")

        time.sleep(REQUEST_DELAY)

    if not all_matches:
        print("No matches found!")
        return

    _save(all_matches)

    df = pd.read_csv(OUTPUT_PATH)
    print(f"\nTotal matches: {len(df)}")
    print(f"  S-Tier: {len(df[df['Tier'] == 'S'])}")
    print(f"  A-Tier: {len(df[df['Tier'] == 'A'])}")
    print(f"  B-Tier: {len(df[df['Tier'] == 'B'])}")
    print(f"Saved to {OUTPUT_PATH}")


def _save(all_matches: list[dict]):
    df = pd.DataFrame(all_matches, columns=COLUMNS)
    df = df.sort_values("Date").reset_index(drop=True)
    df.to_csv(OUTPUT_PATH, index=False)


if __name__ == "__main__":
    main()
