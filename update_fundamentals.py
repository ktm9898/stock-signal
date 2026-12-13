"""
Annual Financial Fundamentals Updater (Naver Pay Securities Mobile API)
Collects annual financial statements (recent 3 actual years + current year consensus)
for all constituents in data/stocks_350.json and saves them to data/fundamentals_350.json.

Completely decoupled from daily OHLCV / backtest / live signal pipelines.
"""

import os
import json
import time
import datetime
from concurrent.futures import ThreadPoolExecutor, as_completed
import requests

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
STOCKS_350_PATH = os.path.join(DATA_DIR, "stocks_350.json")
FUNDAMENTALS_PATH = os.path.join(DATA_DIR, "fundamentals_350.json")

NAVER_ANNUAL_FINANCE_URL = "https://m.stock.naver.com/api/stock/{ticker}/finance/annual"
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
        "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
    ),
    "Referer": "https://m.stock.naver.com/",
}


def _atomic_save_json(path, payload):
    temp_path = path + ".tmp"
    with open(temp_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(temp_path, path)


def _clean_period_label(raw_title):
    if not raw_title:
        return ""
    return raw_title.strip().rstrip(".")


def _clean_value(raw_val):
    if raw_val is None:
        return "-"
    s = str(raw_val).strip()
    if not s or s.lower() in ("null", "none", "nan", "n/a"):
        return "-"
    return s


def fetch_annual_fundamentals(ticker, max_retries=3):
    """
    Fetch annual financial table for a single 6-char KRX ticker (numeric or alphanumeric) from Naver mobile API.
    Returns dict {periods: [...], rows: [...]} or None on failure.
    """
    url = NAVER_ANNUAL_FINANCE_URL.format(ticker=ticker)
    for attempt in range(1, max_retries + 1):
        try:
            res = requests.get(url, headers=HEADERS, timeout=10)
            if res.status_code == 404:
                return None
            res.raise_for_status()
            payload = res.json()
            finance_info = payload.get("financeInfo")
            if not isinstance(finance_info, dict):
                return None

            title_list = finance_info.get("trTitleList") or []
            row_list = finance_info.get("rowList") or []
            if not title_list or not row_list:
                return None

            periods = []
            period_keys = []
            for t in title_list:
                key = str(t.get("key", "")).strip()
                if not key:
                    continue
                period_keys.append(key)
                periods.append({
                    "label": _clean_period_label(t.get("title", key)),
                    "e": str(t.get("isConsensus", "N")).upper() == "Y",
                })

            if not periods:
                return None

            rows = []
            for r in row_list:
                name = str(r.get("title", "")).strip()
                if not name:
                    continue
                cols = r.get("columns") or {}
                values = []
                for k in period_keys:
                    cell = cols.get(k) or {}
                    values.append(_clean_value(cell.get("value")))
                rows.append({"name": name, "v": values})

            if not rows:
                return None

            return {"periods": periods, "rows": rows}
        except Exception:
            if attempt < max_retries:
                time.sleep(0.4 * attempt)
            else:
                return None


def main():
    if not os.path.exists(STOCKS_350_PATH):
        raise FileNotFoundError(f"Universe file not found: {STOCKS_350_PATH}")

    with open(STOCKS_350_PATH, "r", encoding="utf-8") as f:
        stocks = json.load(f)

    tickers = []
    seen = set()
    for s in stocks:
        raw = str(s.get("ticker", "")).strip().upper()
        t = raw.zfill(6) if raw.isdigit() and len(raw) <= 6 else raw
        if len(t) == 6 and t.isalnum() and t not in seen:
            seen.add(t)
            tickers.append(t)

    prev_items = {}
    if os.path.exists(FUNDAMENTALS_PATH):
        try:
            with open(FUNDAMENTALS_PATH, "r", encoding="utf-8") as f:
                prev_data = json.load(f)
                prev_items = prev_data.get("items", {})
        except Exception:
            prev_items = {}

    print(f"[Fundamentals] Fetching annual financials for {len(tickers)} stocks...")
    items = {}
    fetched = 0
    preserved = 0
    missing = []

    with ThreadPoolExecutor(max_workers=10) as executor:
        future_map = {executor.submit(fetch_annual_fundamentals, t): t for t in tickers}
        for future in as_completed(future_map):
            ticker = future_map[future]
            result = future.result()
            if result is not None:
                items[ticker] = result
                fetched += 1
            elif ticker in prev_items:
                items[ticker] = prev_items[ticker]
                preserved += 1
            else:
                missing.append(ticker)

    # Sort items by ticker for deterministic diffs
    sorted_items = {k: items[k] for k in sorted(items.keys())}

    kst_now = datetime.datetime.now(datetime.timezone.utc).astimezone(
        datetime.timezone(datetime.timedelta(hours=9))
    )
    output = {
        "updated_at": kst_now.strftime("%Y-%m-%d %H:%M KST"),
        "source": "naver_mobile_annual",
        "count": len(sorted_items),
        "items": sorted_items,
    }

    _atomic_save_json(FUNDAMENTALS_PATH, output)
    size_kb = os.path.getsize(FUNDAMENTALS_PATH) / 1024.0
    print(
        f"[Fundamentals] Saved {FUNDAMENTALS_PATH} ({size_kb:.1f} KB) | "
        f"fetched={fetched}, preserved={preserved}, missing={len(missing)}"
    )
    if missing:
        print(f"[Fundamentals] Missing tickers ({len(missing)}): {', '.join(missing[:15])}")


if __name__ == "__main__":
    main()
