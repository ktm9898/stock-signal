"""
Build Historical KOSPI 200 & KOSDAQ 150 Constituent Membership History
and Survivorship-Bias-Free Removed Stock OHLCV Chunks (2016 ~ present).

Read-only with respect to all existing live/backtest datasets:
  - Does NOT modify data/stocks_350.json
  - Does NOT modify data/history_2016_2020.json, history_2021_2025.json, history_2026_current.json

Outputs (completely isolated add-on files):
  - data/constituent_history.json       (point-in-time membership intervals for all active + removed tickers)
  - data/history_removed_2016_2020.json (pre-calculated indicator rows for removed tickers, 2016~2020)
  - data/history_removed_2021_2026.json (pre-calculated indicator rows for removed tickers, 2021~present)

Regular-market integrity:
  - For any kept date >= 2026-09-14, strictly replaces raw daily candles with verified
    KRX official regular-market OHLCV (or Naver minute 09:00~15:35 fallback) BEFORE
    calculating technical indicators, matching update_backtest_data.py 100%.
"""

import os
import sys
import json
import time
import datetime
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
import requests
import pandas as pd

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from data_loader import calculate_full_indicators, normalize_stock_ticker
from regular_market_data import (
    fetch_krx_ticker_regular_ohlcv,
    fetch_naver_minute_regular_ohlcv,
)
from update_backtest_data import (
    REGULAR_MARKET_CUTOFF,
    convert_df_to_array_rows,
    get_kst_market_guard,
    _atomic_save_json,
)

DATA_DIR = os.path.join(BASE_DIR, "data")
STOCKS_350_PATH = os.path.join(DATA_DIR, "stocks_350.json")
CHUNK_2016_2020_PATH = os.path.join(DATA_DIR, "history_2016_2020.json")
CHUNK_2021_2025_PATH = os.path.join(DATA_DIR, "history_2021_2025.json")
CHUNK_2026_CURR_PATH = os.path.join(DATA_DIR, "history_2026_current.json")

OUT_HISTORY_PATH = os.path.join(DATA_DIR, "constituent_history.json")
OUT_REMOVED_16_20_PATH = os.path.join(DATA_DIR, "history_removed_2016_2020.json")
OUT_REMOVED_21_26_PATH = os.path.join(DATA_DIR, "history_removed_2021_2026.json")

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
}

PRE_ENTRY_BUFFER_TD = 30    # trading days before entry for short-term lookback safety
POST_EXIT_BUFFER_TD = 120   # trading days after exit to allow natural sell signal while held


def load_kospi_trading_dates():
    """Extract sorted KRX trading dates (YYYY-MM-DD) from existing KOSPI index history."""
    dates = set()
    for p in [CHUNK_2016_2020_PATH, CHUNK_2021_2025_PATH, CHUNK_2026_CURR_PATH]:
        if not os.path.exists(p):
            continue
        with open(p, "r", encoding="utf-8") as f:
            d = json.load(f).get("preloaded_data", {})
        for row in d.get("KOSPI", []):
            if row and len(row) > 0:
                dates.add(str(row[0])[:10])
    return sorted(dates)


def build_snapshot_schedule(trading_dates):
    """
    Build snapshot dates from KRX trading calendar:
      - First trading day of every month (2016-01 ~ latest)
      - Plus first trading day >= 16th in June & December (immediately after KRX semiannual rebalance)
      - Plus the latest available trading day
    """
    by_ym = {}
    for d in trading_dates:
        if d < "2016-01-01":
            continue
        ym = d[:7]
        by_ym.setdefault(ym, []).append(d)

    selected = set()
    for ym, dlist in sorted(by_ym.items()):
        selected.add(dlist[0])
        month = int(ym[5:7])
        if month in (6, 12):
            after_rebal = [d for d in dlist if int(d[8:10]) >= 16]
            if after_rebal:
                selected.add(after_rebal[0])
    if trading_dates:
        selected.add(trading_dates[-1])
    return sorted(selected)


def fetch_index_with_retry(stock_mod, codes, ymd, min_count, retries=3):
    for attempt in range(retries):
        for code in codes:
            try:
                res = stock_mod.get_index_portfolio_deposit_file(code, ymd)
                if res is not None and len(res) >= min_count:
                    return [normalize_stock_ticker(x) for x in res]
            except Exception:
                pass
        time.sleep(0.5 * (attempt + 1))
    return []


def collect_constituent_snapshots(stock_mod, snapshot_dates):
    """Fetch KOSPI 200 and KOSDAQ 150 constituents for each snapshot date."""
    snapshots = []
    failed_dates = []
    print(f"[INFO] Collecting {len(snapshot_dates)} constituent snapshots from KRX...")
    for idx, d in enumerate(snapshot_dates, 1):
        ymd = d.replace("-", "")
        k200 = fetch_index_with_retry(stock_mod, ["1028"], ymd, min_count=190)
        time.sleep(0.2)
        kq150 = fetch_index_with_retry(stock_mod, ["2203", "2011"], ymd, min_count=140)
        time.sleep(0.2)

        if not k200 or not kq150:
            failed_dates.append((d, len(k200), len(kq150)))
            print(f"  [WARN] Snapshot {d} incomplete (K200={len(k200)}, KQ150={len(kq150)}) - skipped")
            continue

        snapshots.append({
            "date": d,
            "KOSPI200": k200,
            "KOSDAQ150": kq150,
        })
        if idx % 20 == 0 or idx == len(snapshot_dates):
            print(f"  [PROGRESS] {idx}/{len(snapshot_dates)} snapshots processed (latest={d}, K200={len(k200)}, KQ150={len(kq150)})")
    return snapshots, failed_dates


def build_membership_intervals(snapshots, current_stocks):
    """
    Convert ordered snapshots into per-ticker membership intervals:
      intervals[ticker] = [[start_date, end_date_exclusive_or_null], ...]
    Semantics:
      ticker is an active index constituent on trading date `t` iff
      there exists [s, e] in intervals[ticker] with (s <= t) and (e is None or t < e).
    """
    if not snapshots:
        return {}, {}

    first_snap_date = snapshots[0]["date"]
    ticker_market_last = {}
    all_tickers = set()

    snap_sets = []
    for s in snapshots:
        k200_set = set(s["KOSPI200"])
        kq150_set = set(s["KOSDAQ150"])
        for t in k200_set:
            ticker_market_last[t] = "KOSPI200"
        for t in kq150_set:
            ticker_market_last[t] = "KOSDAQ150"
        union_set = k200_set | kq150_set
        all_tickers.update(union_set)
        snap_sets.append((s["date"], union_set))

    current_map = {}
    for item in current_stocks:
        tk = normalize_stock_ticker(item.get("ticker"))
        current_map[tk] = {
            "name": item.get("name", tk),
            "market": item.get("market", ticker_market_last.get(tk, "KOSPI200")),
        }
        all_tickers.add(tk)

    intervals = {}
    for tk in sorted(all_tickers):
        tk_intervals = []
        open_start = None
        for idx, (s_date, s_set) in enumerate(snap_sets):
            present = tk in s_set
            if present and open_start is None:
                open_start = "2016-01-01" if idx == 0 else s_date
            elif not present and open_start is not None:
                tk_intervals.append([open_start, s_date])
                open_start = None
        if open_start is not None:
            # Still present at the last snapshot
            tk_intervals.append([open_start, None])
        elif tk in current_map and not tk_intervals:
            # Active in stocks_350.json (e.g. brand-new addition after last snapshot)
            tk_intervals.append([snap_sets[-1][0], None])
        if tk_intervals:
            intervals[tk] = tk_intervals

    return intervals, ticker_market_last


def resolve_ticker_names(stock_mod, tickers, current_stocks, ticker_market_last):
    current_map = {
        normalize_stock_ticker(s["ticker"]): s for s in current_stocks
    }
    ticker_meta = {}
    for tk in sorted(tickers):
        if tk in current_map:
            ticker_meta[tk] = {
                "name": current_map[tk].get("name", tk),
                "market": current_map[tk].get("market", ticker_market_last.get(tk, "KOSPI200")),
                "active": True,
            }
            continue
        name = ""
        try:
            name = stock_mod.get_market_ticker_name(tk) or ""
        except Exception:
            name = ""
        if not name or not isinstance(name, str):
            name = tk
        ticker_meta[tk] = {
            "name": name.strip() or tk,
            "market": ticker_market_last.get(tk, "KOSPI200"),
            "active": False,
        }
    return ticker_meta


def fetch_removed_ticker_rows(ticker, tk_intervals, blocked_from_date):
    """
    Fetch full OHLCV from Naver fchart (up to 3000 candles for 300+ day warmup),
    strictly enforce verified regular-market OHLCV for any kept date >= 2026-09-14,
    calculate full technical indicators, and slice to:
      union of [entry_idx - 30td, exit_idx + 120td] clipped to >= 2016-01-01.
    """
    url = f"https://fchart.stock.naver.com/sise.nhn?symbol={ticker}&timeframe=day&count=3000&requestType=0"
    try:
        res = requests.get(url, headers=HEADERS, timeout=15)
        xml_text = res.content.decode("euc-kr", errors="ignore")
        root = ET.fromstring(xml_text)
        items = root.findall(".//item")
        rows = []
        for item in items:
            data = item.attrib.get("data", "")
            if not data:
                continue
            parts = data.split("|")
            if len(parts) < 6:
                continue
            d_str, op, hp, lp, cp, vol = parts[:6]
            date_fmt = f"{d_str[:4]}-{d_str[4:6]}-{d_str[6:8]}"
            if blocked_from_date and date_fmt >= blocked_from_date:
                continue
            rows.append({
                "Date": date_fmt,
                "시가": float(op),
                "고가": float(hp),
                "저가": float(lp),
                "종가": float(cp),
                "거래량": float(vol),
            })
        if not rows:
            return ticker, [], [], "no_fchart_rows", 0

        dates = [r["Date"] for r in rows]
        n = len(dates)

        # Determine which row indices we need to keep
        keep_mask = [False] * n
        for start_d, end_d in tk_intervals:
            # First index with date >= start_d
            start_idx = next((i for i, d in enumerate(dates) if d >= start_d), None)
            if start_idx is None:
                continue
            if end_d is None:
                end_idx = n - 1
            else:
                # First index with date >= end_d (or last available date if delisted earlier)
                end_idx = next((i for i, d in enumerate(dates) if d >= end_d), n - 1)

            lo = max(0, start_idx - PRE_ENTRY_BUFFER_TD)
            hi = min(n - 1, end_idx + POST_EXIT_BUFFER_TD)
            for i in range(lo, hi + 1):
                if dates[i] >= "2016-01-01":
                    keep_mask[i] = True

        kept_dates = [dates[i] for i in range(n) if keep_mask[i]]
        if not kept_dates:
            return ticker, [], [], "no_overlap_dates", 0

        # Regular-market enforcement for any kept date >= REGULAR_MARKET_CUTOFF
        regular_dates = [d for d in kept_dates if d >= REGULAR_MARKET_CUTOFF]
        regular_verified_count = 0
        if regular_dates:
            verified_map = fetch_krx_ticker_regular_ohlcv(ticker, min(regular_dates), max(regular_dates))
            missing = [d for d in regular_dates if d not in verified_map]
            if missing:
                minute_map = fetch_naver_minute_regular_ohlcv(ticker, candle_count=3000)
                if minute_map:
                    for d in missing:
                        if d in minute_map and minute_map[d].get("종가", 0) > 0:
                            verified_map[d] = minute_map[d]

            # Replace rows >= REGULAR_MARKET_CUTOFF; truncate at first unverified date
            clean_rows = []
            stop_regular = False
            for r in rows:
                rd = r["Date"]
                if rd >= REGULAR_MARKET_CUTOFF:
                    if stop_regular:
                        continue
                    if rd in verified_map and verified_map[rd].get("종가", 0) > 0:
                        c = verified_map[rd]
                        r["시가"] = c["시가"]
                        r["고가"] = c["고가"]
                        r["저가"] = c["저가"]
                        r["종가"] = c["종가"]
                        r["거래량"] = c["거래량"]
                        regular_verified_count += 1
                    elif rd in regular_dates:
                        # Unverified kept date >= cutoff: stop here so raw after-market candles are never saved
                        stop_regular = True
                        continue
                clean_rows.append(r)
            rows = clean_rows

        kept_date_set = set(kept_dates)
        df = pd.DataFrame(rows)
        df = calculate_full_indicators(df)
        arr_rows = convert_df_to_array_rows(df)

        r_16_20 = [r for r in arr_rows if r[0] in kept_date_set and "2016-01-01" <= r[0] <= "2020-12-31"]
        r_21_26 = [r for r in arr_rows if r[0] in kept_date_set and r[0] >= "2021-01-01"]
        return ticker, r_16_20, r_21_26, "ok", regular_verified_count
    except Exception as e:
        return ticker, [], [], f"err:{e}", 0


def main():
    today_str, is_weekday, is_intraday_unsettled = get_kst_market_guard()
    blocked_from_date = today_str if is_intraday_unsettled else None
    if blocked_from_date:
        print(f"[GUARD] Intraday unsettled ({today_str}). Excluding candles >= {blocked_from_date}.")

    try:
        from pykrx import stock
    except Exception as e:
        print(f"[ERROR] Failed to import pykrx: {e}")
        sys.exit(1)

    with open(STOCKS_350_PATH, "r", encoding="utf-8") as f:
        current_stocks = json.load(f)
    current_ticker_set = {normalize_stock_ticker(s["ticker"]) for s in current_stocks}

    trading_dates = load_kospi_trading_dates()
    if not trading_dates:
        print("[ERROR] Could not load KOSPI trading dates from existing history chunks.")
        sys.exit(1)

    snapshot_dates = build_snapshot_schedule(trading_dates)
    snapshots, failed_snaps = collect_constituent_snapshots(stock, snapshot_dates)
    if len(snapshots) < 100:
        print(f"[ERROR] Too few valid snapshots collected ({len(snapshots)}). Aborting.")
        sys.exit(1)

    intervals, ticker_market_last = build_membership_intervals(snapshots, current_stocks)
    ticker_meta = resolve_ticker_names(stock, intervals.keys(), current_stocks, ticker_market_last)

    history_payload = {
        "generated_at": today_str,
        "start_date": snapshots[0]["date"],
        "end_date": snapshots[-1]["date"],
        "snapshot_count": len(snapshots),
        "snapshot_dates": [s["date"] for s in snapshots],
        "ticker_meta": ticker_meta,
        "intervals": intervals,
    }
    _atomic_save_json(OUT_HISTORY_PATH, history_payload)
    hist_kb = os.path.getsize(OUT_HISTORY_PATH) / 1024.0
    print(f"[DONE] Saved {OUT_HISTORY_PATH} ({hist_kb:.1f} KB, {len(intervals)} total tickers)")

    removed_tickers = sorted(t for t in intervals.keys() if t not in current_ticker_set)
    print(f"[INFO] Fetching & calculating indicators for {len(removed_tickers)} historically removed tickers...")

    data_16_20 = {}
    data_21_26 = {}
    failed_tickers = []
    total_regular_verified = 0
    regular_checked_tickers = 0

    def worker(tk):
        return fetch_removed_ticker_rows(tk, intervals[tk], blocked_from_date)

    with ThreadPoolExecutor(max_workers=12) as ex:
        for tk, r16, r21, status, reg_cnt in ex.map(worker, removed_tickers):
            if status != "ok":
                failed_tickers.append((tk, status))
                continue
            if r16:
                data_16_20[tk] = r16
            if r21:
                data_21_26[tk] = r21
            if reg_cnt > 0:
                regular_checked_tickers += 1
                total_regular_verified += reg_cnt

    removed_stocks_16_20 = [
        {"ticker": tk, "name": ticker_meta[tk]["name"], "market": ticker_meta[tk]["market"]}
        for tk in sorted(data_16_20.keys())
    ]
    removed_stocks_21_26 = [
        {"ticker": tk, "name": ticker_meta[tk]["name"], "market": ticker_meta[tk]["market"]}
        for tk in sorted(data_21_26.keys())
    ]

    _atomic_save_json(OUT_REMOVED_16_20_PATH, {
        "stocks": removed_stocks_16_20,
        "preloaded_data": data_16_20,
    })
    _atomic_save_json(OUT_REMOVED_21_26_PATH, {
        "stocks": removed_stocks_21_26,
        "preloaded_data": data_21_26,
    })

    size_16_20_mb = os.path.getsize(OUT_REMOVED_16_20_PATH) / (1024 * 1024)
    size_21_26_mb = os.path.getsize(OUT_REMOVED_21_26_PATH) / (1024 * 1024)

    print(f"[DONE] Saved {OUT_REMOVED_16_20_PATH} ({size_16_20_mb:.2f} MB, {len(data_16_20)} stocks)")
    print(f"[DONE] Saved {OUT_REMOVED_21_26_PATH} ({size_21_26_mb:.2f} MB, {len(data_21_26)} stocks)")
    print(f"[INFO] Regular-market (>= {REGULAR_MARKET_CUTOFF}) verified: {regular_checked_tickers} stocks ({total_regular_verified} daily candles)")
    if failed_tickers:
        print(f"[WARN] Failed removed tickers ({len(failed_tickers)}): {failed_tickers[:20]}")

    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as sf:
            sf.write("## ✅ 과거 지수 편입·편출 이력 & 편출 종목 데이터셋 구축 완료\n\n")
            sf.write(f"- **스냅샷 기간:** `{snapshots[0]['date']}` ~ `{snapshots[-1]['date']}` ({len(snapshots)}개 시점, 실패 {len(failed_snaps)}건)\n")
            sf.write(f"- **누적 고유 종목 수:** **{len(intervals)}개** (현재 활성 {len(current_ticker_set)}개 + 과거 편출 **{len(removed_tickers)}개**)\n")
            sf.write(f"- **`data/constituent_history.json`:** {hist_kb:.1f} KB\n")
            sf.write(f"- **`data/history_removed_2016_2020.json`:** {size_16_20_mb:.2f} MB ({len(data_16_20)}개 종목)\n")
            sf.write(f"- **`data/history_removed_2021_2026.json`:** {size_21_26_mb:.2f} MB ({len(data_21_26)}개 종목)\n")
            sf.write(f"- **정규장(`>= {REGULAR_MARKET_CUTOFF}`) 검증 교체:** {regular_checked_tickers}개 종목 ({total_regular_verified}개 일봉)\n")
            sf.write(f"- **수집 실패 편출 종목:** {len(failed_tickers)}개\n")
            if failed_tickers:
                sf.write("\n### ⚠️ 수집 실패 종목\n")
                for tk, st in failed_tickers[:20]:
                    sf.write(f"- `{tk}` ({ticker_meta.get(tk, {}).get('name', tk)}): {st}\n")


if __name__ == "__main__":
    main()
