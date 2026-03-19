# CS2 Match Data Harvester & Demo Downloader

A pipeline for scraping Counter-Strike 2 tournament data, match statistics, and GOTV demo files from Liquipedia and HLTV.

## Overview

This project implements a 4-stage ETL pipeline that:

1. **Discovers tournaments** from Liquipedia (S-Tier, A-Tier, B-Tier) starting from 2023
2. **Extracts match data** including teams, scores, maps, and round breakdowns
3. **Resolves demo links** from HLTV match pages (with Cloudflare bypass)
4. **Downloads demo files** organized by tier and tournament

## Pipeline

```
main.py              parse_matches.py         fetch_hltv_links.py       download_demos.py
Liquipedia API  -->  Tournament pages   -->   HLTV match pages    -->   .dem.gz files
tournaments.csv      matches.csv              matches_hltv.csv          demos/
(~350 tournaments)   (~9,600 matches)         (demo URLs)               (GOTV replays)
```

## Data Collected

### tournaments.csv

| Column | Description |
|--------|-------------|
| Tournament | Tournament name |
| URL | Liquipedia page URL |
| Format | Online / LAN |
| Tier | S, A, or B |
| Start Date | YYYY-MM-DD |
| End Date | YYYY-MM-DD |

### matches.csv / matches_hltv.csv

| Column Group | Description |
|--------------|-------------|
| Date, Tournament, Tier | Match metadata |
| Team 1, Team 2, Score, Winner, Best Of | Series result |
| Map 1–5 Name, Score, CT/T rounds per team | Per-map breakdown (up to Bo5) |
| HLTV URL, HLTV Match ID | HLTV reference |
| Demo URL (hltv only) | Direct download link for the GOTV demo |

### Demo Files

Downloaded as `.dem.gz` (gzip-compressed GOTV replays), organized as:

```
demos/
  S/
    Intel_Extreme_Masters_Sydney_2023/
      2023-10-16_NAVI_vs_Apeks.dem.gz
      ...
  A/
    ...
  B/
    ...
```

## Requirements

### Python Packages

- `requests` — HTTP requests to Liquipedia API
- `beautifulsoup4` + `lxml` — HTML parsing
- `pandas` — CSV/DataFrame operations
- `curl_cffi` — Browser-impersonating requests for HLTV
- `playwright` — Cloudflare cookie harvesting via headless browser
- `tqdm` — Progress bars for downloads

### System

- Python 3.9+
- Chromium (installed via `playwright install chromium`)

### Install

```bash
pip install requests beautifulsoup4 lxml pandas curl_cffi playwright tqdm
playwright install chromium
```

## Usage

Run each stage in order. Each script is resumable — it skips already-processed entries and saves checkpoints.

```bash
# 1. Scrape tournament list from Liquipedia
python3 main.py

# 2. Extract match data from each tournament page
python3 parse_matches.py

# 3. Extract demo download URLs from HLTV
python3 fetch_hltv_links.py [--test] [--tier S A B]

# 4. Download demo files
python3 download_demos.py [--test] [--tier S A B]
```

### CLI Options

| Flag | Available In | Description |
|------|-------------|-------------|
| `--test` | `fetch_hltv_links.py` | Process only 10 matches |
| `--test` | `download_demos.py` | Download only 3 demos |
| `--tier S A B` | `fetch_hltv_links.py`, `download_demos.py` | Filter by tournament tier (repeatable) |

### Proxy Configuration

Place proxy URLs in `proxy.txt` (one per line, up to 4). Used for Liquipedia requests to rotate IPs and avoid rate limits.

## Technical Details

### Rate Limiting & Retries

- Liquipedia: 5-second delay between requests, 30-second backoff on rate limit (429)
- HLTV: 2–4 second random delay between pages
- Demo downloads: 1–3 second random delay, exponential backoff on 429/403
- All requests retry up to 3 times

### Cloudflare Bypass (HLTV)

HLTV uses Cloudflare protection. The pipeline handles this by:

1. Launching a Playwright Chromium browser to solve the Cloudflare challenge
2. Caching cookies in `hltv_cookies.json` (refreshed every 20 minutes)
3. Using `curl_cffi` with Chrome impersonation for subsequent requests

### Resume Support

- `parse_matches.py` — checkpoints every 10 tournaments; skips already-processed ones
- `fetch_hltv_links.py` — checkpoints every 50 matches; skips matches with existing demo URLs
- `download_demos.py` — skips files that already exist on disk

### Data Filtering

- Only CS2 tournaments (excludes CS:GO)
- Only completed tournaments (start date in the past)
- Skips TBD/BYE placeholder teams
- Deduplicates tournaments across tier pages

## Project Structure

```
cs2_parsing/
├── main.py               # Stage 1: Tournament scraper
├── parse_matches.py      # Stage 2: Match data extractor
├── fetch_hltv_links.py   # Stage 3: HLTV demo link resolver
├── download_demos.py     # Stage 4: Demo downloader
├── proxy.txt             # Proxy list (one URL per line)
├── hltv_cookies.json     # Cached Cloudflare cookies (auto-generated)
├── tournaments.csv       # Output: tournament list
├── matches.csv           # Output: match data
├── matches_hltv.csv      # Output: matches with demo URLs
└── demos/                # Output: downloaded demo files
    ├── S/
    ├── A/
    └── B/
```
