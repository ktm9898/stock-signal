"""
Historical Backtest Dataset Incremental Updater
Updates data/history_2026_current.json with 100% indicator continuity.
- Automatically tracks live KOSPI 200 & KOSDAQ 150 constituent rebalances (additions/removals).
- Backfills 2016~2025 historical chunks automatically for newly added constituents.
- Strictly enforces verified regular-market OHLCV (Naver minute 09:00~15:35 -> KRX official)
  for all dates >= 2026-09-14. Never silently falls back to after-market-contaminated daily candles.
"""

import os
import sys
import json
import argparse
import datetime
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
import requests
import pandas as pd
import numpy as np

from data_loader import (
    calculate_full_indicators,
    get_kospi200_tickers,
    get_kosdaq150_tickers,
    fetch_stock_ohlcv,
    is_stock_ticker,
    normalize_stock_ticker
)
from regular_market_data import (
    fetch_naver_minute_regular_ohlcv,
    fetch_krx_daily_snapshot,
    fetch_krx_ticker_regular_ohlcv
)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
CHUNK_2016_2020_PATH = os.path.join(DATA_DIR, "history_2016_2020.json")
CHUNK_2021_2025_PATH = os.path.join(DATA_DIR, "history_2021_2025.json")
CHUNK_2026_CURR_PATH = os.path.join(DATA_DIR, "history_2026_current.json")
STOCKS_350_PATH = os.path.join(DATA_DIR, "stocks_350.json")
CONSTITUENT_HISTORY_PATH = os.path.join(DATA_DIR, "constituent_history.json")
REMOVED_16_20_PATH = os.path.join(DATA_DIR, "history_removed_2016_2020.json")
REMOVED_21_26_PATH = os.path.join(DATA_DIR, "history_removed_2021_2026.json")
FAILURE_REPORT_PATH = os.path.join(BASE_DIR, "regular_market_failures.json")

REGULAR_MARKET_CUTOFF = "2026-09-14"
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}


def _atomic_save_json(path, payload):
    temp_path = path + ".tmp"
    with open(temp_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, separators=(',', ':'))
    if os.path.exists(path):
        os.remove(path)
    os.rename(temp_path, path)


def get_kst_market_guard():
    """
    Determine KST date and whether today's regular market has settled.
    Normal weekdays: settled at/after 15:35 KST.
    CSAT Exam Day (2026-11-19): settled at/after 16:35 KST.
    Returns (today_str, is_weekday, is_intraday_unsettled).
    """
    utc_now = datetime.datetime.now(datetime.timezone.utc)
    kst_now = utc_now.astimezone(datetime.timezone(datetime.timedelta(hours=9)))
    today_str = kst_now.strftime("%Y-%m-%d")
    is_weekday = kst_now.weekday() < 5
    close_hour = 16 if today_str == "2026-11-19" else 15
    close_cutoff = kst_now.replace(hour=close_hour, minute=35, second=0, microsecond=0)
    is_intraday_unsettled = is_weekday and (kst_now < close_cutoff)
    return today_str, is_weekday, is_intraday_unsettled


def fetch_candles_and_indicators(ticker_or_symbol, sym_last_date="2026-01-01", candle_count=300, blocked_from_date=None):
    """
    Fetch daily candles and strictly enforce verified regular-market OHLCV for any new date >= 2026-09-14.
    Returns (df_verified, failures_list).
    If a new date >= 2026-09-14 cannot be verified via Naver minute OR KRX official regular data,
    we stop before that date (never saving raw after-market-contaminated daily candles) and record a failure.
    If blocked_from_date is set (e.g., weekday before 15:35 KST), candles on/after that date are excluded
    so incomplete intraday prices are never written into the historical dataset.
    """
    clean_sym = normalize_stock_ticker(ticker_or_symbol)
    is_tradable = is_stock_ticker(clean_sym)
    url = f"https://fchart.stock.naver.com/sise.nhn?symbol={clean_sym}&timeframe=day&count={candle_count}&requestType=0"
    failures = []
    try:
        res = requests.get(url, headers=HEADERS, timeout=10)
        xml_text = res.content.decode('euc-kr', errors='ignore')
        root = ET.fromstring(xml_text)
        items = root.findall('.//item')
        rows = []
        for item in items:
            data = item.attrib.get('data', '')
            if data:
                parts = data.split('|')
                if len(parts) >= 6:
                    d_str, op, hp, lp, cp, vol = parts[:6]
                    date_formatted = f"{d_str[:4]}-{d_str[4:6]}-{d_str[6:8]}"
                    if blocked_from_date and date_formatted >= blocked_from_date:
                        continue
                    rows.append({
                        "Date": date_formatted,
                        "시가": float(op),
                        "고가": float(hp),
                        "저가": float(lp),
                        "종가": float(cp),
                        "거래량": float(vol)
                    })
        if len(rows) < 1:
            return None, [{"ticker": clean_sym, "date": "N/A", "reason": "네이버 일봉 기본 응답 없음"}]

        # Identify new candidate dates that strictly require regular-market verification
        new_regular_dates = [
            r["Date"] for r in rows
            if is_tradable and r["Date"] > sym_last_date and r["Date"] >= REGULAR_MARKET_CUTOFF
        ]

        verified_regular_map = {}
        if new_regular_dates:
            # 1st Priority: Naver minute regular-market aggregation (09:00~15:35, with retries)
            clean_week_candles = fetch_naver_minute_regular_ohlcv(clean_sym, candle_count=3000)
            if clean_week_candles:
                for d in new_regular_dates:
                    if d in clean_week_candles and clean_week_candles[d].get("종가", 0) > 0:
                        verified_regular_map[d] = clean_week_candles[d]

            # 2nd Priority: Official KRX regular-market OHLCV for dates not covered by minute candles
            # (e.g., 2~3 month backfill for newly added constituents, or temporary Naver minute outage)
            missing_dates = [d for d in new_regular_dates if d not in verified_regular_map]
            if missing_dates:
                if len(missing_dates) > 1:
                    krx_range = fetch_krx_ticker_regular_ohlcv(clean_sym, min(missing_dates), max(missing_dates))
                    for d in missing_dates:
                        if d in krx_range and krx_range[d].get("종가", 0) > 0:
                            verified_regular_map[d] = krx_range[d]

                # Check remaining missing dates via cached KRX daily snapshot (1 call per date for all tickers)
                still_missing = [d for d in missing_dates if d not in verified_regular_map]
                for d in still_missing:
                    snap = fetch_krx_daily_snapshot(d)
                    if snap and clean_sym in snap and snap[clean_sym].get("종가", 0) > 0:
                        verified_regular_map[d] = snap[clean_sym]
                    else:
                        krx_single = fetch_krx_ticker_regular_ohlcv(clean_sym, d, d)
                        if d in krx_single and krx_single[d].get("종가", 0) > 0:
                            verified_regular_map[d] = krx_single[d]

        # Build verified row list; stop at the first unverified new date >= REGULAR_MARKET_CUTOFF
        # so we never save raw daily candles or leave silent date gaps.
        verified_rows = []
        blocked_from_here = False
        for r in rows:
            r_date = r["Date"]
            if r_date > sym_last_date:
                if blocked_from_here:
                    continue
                if is_tradable and r_date >= REGULAR_MARKET_CUTOFF:
                    if r_date in verified_regular_map:
                        c_data = verified_regular_map[r_date]
                        r["시가"] = c_data["시가"]
                        r["고가"] = c_data["고가"]
                        r["저가"] = c_data["저가"]
                        r["종가"] = c_data["종가"]
                        r["거래량"] = c_data["거래량"]
                    else:
                        failures.append({
                            "ticker": clean_sym,
                            "date": r_date,
                            "reason": "정규장 데이터 미확보 (네이버 분봉·KRX 공식 일봉 모두 실패, 일봉 대체 차단)"
                        })
                        blocked_from_here = True
                        continue
            verified_rows.append(r)

        if len(verified_rows) < 1:
            return None, failures

        df = pd.DataFrame(verified_rows)
        df = calculate_full_indicators(df)
        return df, failures
    except Exception as e:
        return None, [{"ticker": clean_sym, "date": "N/A", "reason": f"수집 예외: {e}"}]


def convert_df_to_array_rows(df):
    array_rows = []
    for idx, row in df.iterrows():
        d_val = row.get("Date")
        if pd.isna(d_val):
            d_val = str(idx)
        else:
            d_val = str(d_val)[:10]

        def get_val(*keys, default=0.0):
            for k in keys:
                for candidate in [k, k.lower(), k.upper(), k.capitalize()]:
                    if candidate in row:
                        val = row.get(candidate)
                        if val is not None and not pd.isna(val) and not np.isinf(val):
                            return float(val)
            return default

        r_open = round(get_val("시가", "open"), 2)
        r_high = round(get_val("고가", "high"), 2)
        r_low = round(get_val("저가", "low"), 2)
        r_close = round(get_val("종가", "close"), 2)
        r_vol = round(get_val("거래량", "volume"), 0)

        r_adx = round(get_val("adx", "ADX", default=0.0), 2)
        r_pdi = round(get_val("plus_di", "Plus_DI", "+DI", default=0.0), 2)
        r_mdi = round(get_val("minus_di", "Minus_DI", "-DI", default=0.0), 2)
        r_rsi = round(get_val("rsi", "RSI", default=50.0), 2)
        r_bb = round(get_val("b_band_pct", "bb_pct", "BB_Pct", "BB_%b", default=0.5), 4)
        r_macd = round(get_val("macd", "MACD", default=0.0), 2)
        r_stoch_k = round(get_val("stoch_k", "Slow_K", "slow_k", default=50.0), 2)
        r_disp20 = round(get_val("disparity20", "Disparity20", "disp20", default=100.0), 2)
        r_vr = round(get_val("volume_ratio", "Volume_Ratio", "vol_ratio", default=100.0), 2)

        array_rows.append([
            d_val,
            r_open, r_high, r_low, r_close, r_vol,
            r_adx, r_pdi, r_mdi, r_rsi, r_bb,
            r_macd, r_stoch_k, r_disp20, r_vr
        ])
    return array_rows


def backfill_historical_chunks_for_new_stocks(all_target_stocks):
    """
    When new constituents enter KOSPI 200 / KOSDAQ 150, automatically backfill their
    2016~2020 and 2021~2025 history chunks so 5Y/10Y backtests and 300-candle indicator
    lookback remain 100% continuous. Does nothing on normal days (zero overhead).
    """
    if not os.path.exists(CHUNK_2021_2025_PATH):
        return

    with open(CHUNK_2021_2025_PATH, "r", encoding="utf-8") as f:
        chunk_21_25 = json.load(f)
    data_21_25 = chunk_21_25.get("preloaded_data", {})

    active_tickers = [s["ticker"] for s in all_target_stocks]
    missing_tickers = [t for t in active_tickers if t not in data_21_25 or len(data_21_25.get(t, [])) == 0]
    if not missing_tickers:
        return

    print(f"[REBALANCE] Backfilling 2016~2025 historical chunks for {len(missing_tickers)} newly added stock(s): {', '.join(missing_tickers)}")

    chunk_16_20 = None
    data_16_20 = {}
    if os.path.exists(CHUNK_2016_2020_PATH):
        with open(CHUNK_2016_2020_PATH, "r", encoding="utf-8") as f:
            chunk_16_20 = json.load(f)
        data_16_20 = chunk_16_20.get("preloaded_data", {})

    def fetch_hist(sym):
        df = fetch_stock_ohlcv(sym, candle_count=2700)
        if df is None or len(df) == 0:
            return sym, [], []
        df = calculate_full_indicators(df)
        df['Date'] = df.index.strftime('%Y-%m-%d') if hasattr(df.index, 'strftime') else df.index.astype(str).str[:10]
        rows = convert_df_to_array_rows(df)
        r_16_20 = [r for r in rows if "2016-01-01" <= str(r[0]) <= "2020-12-31"]
        r_21_25 = [r for r in rows if "2021-01-01" <= str(r[0]) <= "2025-12-31"]
        return sym, r_16_20, r_21_25

    with ThreadPoolExecutor(max_workers=10) as executor:
        results = list(executor.map(fetch_hist, missing_tickers))

    added_21_25 = 0
    added_16_20 = 0
    for sym, r_16_20, r_21_25 in results:
        if r_21_25:
            data_21_25[sym] = r_21_25
            added_21_25 += 1
        if chunk_16_20 is not None and r_16_20:
            data_16_20[sym] = r_16_20
            added_16_20 += 1

    if added_21_25 > 0:
        chunk_21_25["preloaded_data"] = data_21_25
        if "stocks" in chunk_21_25:
            chunk_21_25["stocks"] = all_target_stocks
        _atomic_save_json(CHUNK_2021_2025_PATH, chunk_21_25)
        print(f"[REBALANCE] Updated history_2021_2025.json (+{added_21_25} stock(s))")

    if chunk_16_20 is not None and added_16_20 > 0:
        chunk_16_20["preloaded_data"] = data_16_20
        if "stocks" in chunk_16_20:
            chunk_16_20["stocks"] = all_target_stocks
        _atomic_save_json(CHUNK_2016_2020_PATH, chunk_16_20)
        print(f"[REBALANCE] Updated history_2016_2020.json (+{added_16_20} stock(s))")


def archive_constituent_changes(today_str, added_tickers, removed_tickers, all_target_stocks, prev_name_map, preloaded_2026):
    """
    Preserve survivorship-bias-free history whenever index constituents change.
    - Updates data/constituent_history.json intervals for added/removed tickers.
    - Archives verified OHLCV+indicator rows of removed tickers into data/history_removed_*.json
      BEFORE they are cleaned up from history_2026_current.json.
    Zero overhead on normal days (does nothing when added_tickers and removed_tickers are empty).
    """
    if not added_tickers and not removed_tickers:
        return
    if not os.path.exists(CONSTITUENT_HISTORY_PATH):
        return

    try:
        with open(CONSTITUENT_HISTORY_PATH, "r", encoding="utf-8") as f:
            hist = json.load(f)
    except Exception as e:
        print(f"[WARN] Could not read {CONSTITUENT_HISTORY_PATH} for archiving: {e}")
        return

    intervals = hist.setdefault("intervals", {})
    ticker_meta = hist.setdefault("ticker_meta", {})
    target_map = {s["ticker"]: s for s in all_target_stocks}

    for tk in added_tickers:
        iv_list = intervals.setdefault(tk, [])
        if not iv_list or iv_list[-1][1] is not None:
            iv_list.append([today_str, None])
        info = target_map.get(tk, {})
        ticker_meta[tk] = {
            "name": info.get("name", tk),
            "market": info.get("market", "KOSPI200"),
            "active": True
        }

    for tk in removed_tickers:
        iv_list = intervals.get(tk, [])
        if iv_list and iv_list[-1][1] is None:
            iv_list[-1][1] = today_str
        meta = ticker_meta.setdefault(tk, {
            "name": prev_name_map.get(tk, tk),
            "market": "KOSPI200",
            "active": False
        })
        meta["active"] = False

    hist["end_date"] = today_str
    snap_dates = hist.setdefault("snapshot_dates", [])
    if today_str not in snap_dates:
        snap_dates.append(today_str)
    _atomic_save_json(CONSTITUENT_HISTORY_PATH, hist)
    print(f"[ARCHIVE] Updated constituent_history.json (+{len(added_tickers)} added, -{len(removed_tickers)} removed on {today_str})")

    if not removed_tickers:
        return

    # Archive removed tickers' verified 2021~current rows into history_removed_2021_2026.json
    try:
        data_21_25 = {}
        if os.path.exists(CHUNK_2021_2025_PATH):
            with open(CHUNK_2021_2025_PATH, "r", encoding="utf-8") as f:
                data_21_25 = json.load(f).get("preloaded_data", {})

        rem_21_26 = {"stocks": [], "preloaded_data": {}}
        if os.path.exists(REMOVED_21_26_PATH):
            with open(REMOVED_21_26_PATH, "r", encoding="utf-8") as f:
                rem_21_26 = json.load(f)

        rem_pre = rem_21_26.setdefault("preloaded_data", {})
        existing_stock_map = {s["ticker"]: s for s in rem_21_26.get("stocks", [])}
        archived_cnt = 0

        for tk in removed_tickers:
            combined = list(data_21_25.get(tk, [])) + list(preloaded_2026.get(tk, []))
            if combined:
                # Deduplicate by date preserving latest verified row
                by_date = {r[0]: r for r in combined if r}
                rem_pre[tk] = [by_date[d] for d in sorted(by_date.keys())]
                meta = ticker_meta.get(tk, {})
                existing_stock_map[tk] = {
                    "ticker": tk,
                    "name": meta.get("name", prev_name_map.get(tk, tk)),
                    "market": meta.get("market", "KOSPI200")
                }
                archived_cnt += 1

        if archived_cnt > 0:
            rem_21_26["stocks"] = [existing_stock_map[k] for k in sorted(existing_stock_map.keys())]
            _atomic_save_json(REMOVED_21_26_PATH, rem_21_26)
            print(f"[ARCHIVE] Preserved {archived_cnt} removed stock(s) in {REMOVED_21_26_PATH}")
    except Exception as e:
        print(f"[WARN] Failed archiving removed stocks to {REMOVED_21_26_PATH}: {e}")


def write_failure_report(all_failures, ticker_name_map):
    if os.path.exists(FAILURE_REPORT_PATH):
        os.remove(FAILURE_REPORT_PATH)

    if not all_failures:
        print("[VERIFY] Regular-market data integrity check PASSED (0 failures).")
        return

    enriched = []
    for f in all_failures:
        tk = f.get("ticker", "")
        enriched.append({
            "ticker": tk,
            "name": ticker_name_map.get(tk, tk),
            "date": f.get("date", "N/A"),
            "reason": f.get("reason", "")
        })

    with open(FAILURE_REPORT_PATH, "w", encoding="utf-8") as fp:
        json.dump(enriched, fp, ensure_ascii=False, indent=2)

    print(f"[ALERT] Regular-market verification FAILED for {len(enriched)} item(s) (raw daily fallback blocked):")
    for item in enriched:
        print(f"  - {item['name']} ({item['ticker']}) | {item['date']} | {item['reason']}")

    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        try:
            with open(summary_path, "a", encoding="utf-8") as sf:
                sf.write("\n## ⚠️ 정규장 데이터 미확보 경고 (일봉 대체 차단됨)\n\n")
                sf.write(f"총 **{len(enriched)}건**의 정규장(분봉/KRX) 데이터를 확보하지 못해 저장을 건너뛰었습니다.\n\n")
                sf.write("| 종목명 | 종목코드 | 누락 날짜 | 사유 |\n")
                sf.write("|---|---|---|---|\n")
                for item in enriched:
                    sf.write(f"| {item['name']} | `{item['ticker']}` | {item['date']} | {item['reason']} |\n")
                sf.write("\n")
        except Exception as e:
            print(f"[WARN] Could not write GITHUB_STEP_SUMMARY: {e}")


def sync_current_year_chunk(refresh_from_date=None):
    """
    Incrementally sync data/history_2026_current.json with new daily candles.
    Automatically reflects live KOSPI 200 & KOSDAQ 150 constituent additions/removals.
    """
    today_str, is_weekday, is_intraday_unsettled = get_kst_market_guard()
    blocked_from_date = today_str if is_intraday_unsettled else None
    if blocked_from_date:
        print(f"[GUARD] Regular market has not settled yet ({today_str} before close cutoff KST). Skipping intraday candle >= {blocked_from_date}.")
    elif is_weekday and not refresh_from_date:
        # After market close on a weekday, allow refreshing today's row if an earlier run already wrote it
        refresh_from_date = today_str
    # Load previous constituents for rebalance diff logging
    prev_tickers = set()
    prev_name_map = {}
    if os.path.exists(STOCKS_350_PATH):
        try:
            with open(STOCKS_350_PATH, "r", encoding="utf-8") as f:
                for s in json.load(f):
                    prev_tickers.add(s["ticker"])
                    prev_name_map[s["ticker"]] = s.get("name", s["ticker"])
        except Exception:
            pass

    print("[INFO] Checking LIVE index constituents (KOSPI 200 + KOSDAQ 150)...")
    kospi_items = get_kospi200_tickers(force_live=True)
    kosdaq_items = get_kosdaq150_tickers(force_live=True)
    all_target_stocks = kospi_items + kosdaq_items
    all_symbols = [s['ticker'] for s in all_target_stocks] + ["KOSPI", "KOSDAQ", "069500", "229200"]
    active_symbol_set = set(all_symbols)

    ticker_name_map = {s["ticker"]: s.get("name", s["ticker"]) for s in all_target_stocks}
    ticker_name_map.update({"KOSPI": "KOSPI", "KOSDAQ": "KOSDAQ", "069500": "KODEX 200", "229200": "KODEX 코스닥150"})

    curr_tickers = {s["ticker"] for s in all_target_stocks}
    added_tickers = sorted(curr_tickers - prev_tickers) if prev_tickers else []
    removed_tickers = sorted(prev_tickers - curr_tickers) if prev_tickers else []

    if added_tickers or removed_tickers:
        print(f"[REBALANCE] Index constituent change detected! (+{len(added_tickers)} added, -{len(removed_tickers)} removed)")
        if added_tickers:
            added_str = ", ".join([f"{ticker_name_map.get(t, t)}({t})" for t in added_tickers])
            print(f"  + 편입: {added_str}")
        if removed_tickers:
            removed_str = ", ".join([f"{prev_name_map.get(t, t)}({t})" for t in removed_tickers])
            print(f"  - 편출: {removed_str}")

        summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary_path:
            try:
                with open(summary_path, "a", encoding="utf-8") as sf:
                    sf.write("\n## 🔄 지수 구성종목 변경 감지 (자동 반영)\n\n")
                    sf.write(f"- **신규 편입 ({len(added_tickers)}개)**: {', '.join([f'{ticker_name_map.get(t, t)}({t})' for t in added_tickers]) or '없음'}\n")
                    sf.write(f"- **편출 제외 ({len(removed_tickers)}개)**: {', '.join([f'{prev_name_map.get(t, t)}({t})' for t in removed_tickers]) or '없음'}\n\n")
            except Exception:
                pass

    # 1. Update stocks_350.json
    try:
        with open(STOCKS_350_PATH, "w", encoding="utf-8") as f:
            json.dump(all_target_stocks, f, ensure_ascii=False, indent=2)
        print(f"[INFO] Updated {STOCKS_350_PATH} ({len(kospi_items)} KOSPI200 + {len(kosdaq_items)} KOSDAQ150)")
    except Exception as e:
        print(f"[WARN] Could not update {STOCKS_350_PATH}: {e}")

    # 1.5 Backfill 2016~2025 chunks automatically if any new constituent is missing
    backfill_historical_chunks_for_new_stocks(all_target_stocks)

    # 2. Load existing 2026_current file
    preloaded_data = {}
    if os.path.exists(CHUNK_2026_CURR_PATH):
        try:
            with open(CHUNK_2026_CURR_PATH, "r", encoding="utf-8") as f:
                d = json.load(f)
                preloaded_data = d.get("preloaded_data", {})
        except Exception as e:
            print(f"[WARN] Could not read {CHUNK_2026_CURR_PATH}: {e}")

    # Archive constituent changes & removed stocks BEFORE cleaning up 2026_current
    archive_constituent_changes(today_str, added_tickers, removed_tickers, all_target_stocks, prev_name_map, preloaded_data)

    # Clean up removed (excluded) constituents from 2026_current chunk
    stale_keys = [k for k in list(preloaded_data.keys()) if k not in active_symbol_set]
    if stale_keys:
        for k in stale_keys:
            del preloaded_data[k]
        print(f"[REBALANCE] Removed {len(stale_keys)} excluded symbol(s) from history_2026_current.json: {', '.join(stale_keys)}")

    if refresh_from_date:
        trimmed_syms = 0
        for sym in list(preloaded_data.keys()):
            orig_rows = preloaded_data.get(sym, [])
            kept_rows = [r for r in orig_rows if str(r[0]) < refresh_from_date]
            if len(kept_rows) != len(orig_rows):
                preloaded_data[sym] = kept_rows
                trimmed_syms += 1
        if trimmed_syms > 0:
            print(f"[INFO] Refreshing settled regular-market candles from {refresh_from_date} for {trimmed_syms} symbol(s)...")

    print(f"[INFO] Syncing daily candles across {len(all_symbols)} active symbols into 2026~current chunk...")

    def process_symbol(symbol):
        existing_rows = preloaded_data.get(symbol, [])
        sym_last_date = existing_rows[-1][0] if existing_rows else "2025-12-31"

        df, sym_failures = fetch_candles_and_indicators(
            symbol,
            sym_last_date=sym_last_date,
            candle_count=300,
            blocked_from_date=blocked_from_date
        )
        if df is None or len(df) == 0:
            return symbol, sym_last_date, [], sym_failures

        new_array_rows = convert_df_to_array_rows(df)
        append_candidates = [r for r in new_array_rows if r[0] > sym_last_date]
        return symbol, sym_last_date, append_candidates, sym_failures

    with ThreadPoolExecutor(max_workers=20) as executor:
        results = list(executor.map(process_symbol, all_symbols))

    updated_count = 0
    new_dates_added = set()
    all_failures = []

    for symbol, sym_last_date, new_rows, sym_failures in results:
        if sym_failures:
            all_failures.extend(sym_failures)
        if new_rows:
            updated_count += 1
            for r in new_rows:
                new_dates_added.add(r[0])

            existing = preloaded_data.get(symbol, [])
            combined = existing + new_rows
            preloaded_data[symbol] = combined

    if new_dates_added:
        sorted_new_dates = sorted(list(new_dates_added))
        print(f"[SUCCESS] Added {len(sorted_new_dates)} new trading day(s): {', '.join(sorted_new_dates)} (updated {updated_count} symbols)")
    else:
        print("[INFO] No new dates to append (dataset is up-to-date).")

    payload = {
        "stocks": all_target_stocks,
        "preloaded_data": preloaded_data
    }
    _atomic_save_json(CHUNK_2026_CURR_PATH, payload)

    final_size_mb = os.path.getsize(CHUNK_2026_CURR_PATH) / (1024 * 1024)
    print(f"[DONE] Saved 2026~current dataset ({final_size_mb:.2f} MB)")

    write_failure_report(all_failures, ticker_name_map)
    return True


def recalculate_all_2026_indicators_300():
    """
    Recalculate all 2026 technical indicators using exactly latest 300 verified daily candles.
    Guarantees 100% exact parity with screener.py live indicator calculations.
    """
    chunk_2025_path = CHUNK_2021_2025_PATH
    if not os.path.exists(chunk_2025_path) or not os.path.exists(CHUNK_2026_CURR_PATH):
        print("[WARN] Missing chunk files for 300-candle recalculation.")
        return False

    with open(chunk_2025_path, "r", encoding="utf-8") as f:
        d2025 = json.load(f).get("preloaded_data", {})
    with open(CHUNK_2026_CURR_PATH, "r", encoding="utf-8") as f:
        chunk_2026 = json.load(f)
        d2026 = chunk_2026.get("preloaded_data", {})

    all_symbols = list(d2026.keys())
    print(f"[INFO] Recalculating indicators across {len(all_symbols)} symbols with 300 lookback window...")
    cols = ['Date', '시가', '고가', '저가', '종가', '거래량']

    updated_data = {}
    for sym in all_symbols:
        r25 = d2025.get(sym, [])
        r26 = d2026.get(sym, [])
        if not r26:
            continue

        # Take pure OHLCV of 2025 + 2026
        combined_ohlcv = [r[:6] for r in (r25 + r26)][-300:]
        if len(combined_ohlcv) < 30:
            updated_data[sym] = r26
            continue

        df = pd.DataFrame(combined_ohlcv, columns=cols)
        df_calc = calculate_full_indicators(df)
        arr_rows = convert_df_to_array_rows(df_calc)
        arr_2026 = [r for r in arr_rows if str(r[0]) >= "2026-01-01"]
        updated_data[sym] = arr_2026

    chunk_2026["preloaded_data"] = updated_data
    _atomic_save_json(CHUNK_2026_CURR_PATH, chunk_2026)

    print(f"[SUCCESS] Recalculated 300-candle indicators for {len(updated_data)} symbols in 2026 chunk.")
    return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Incremental Backtest Dataset Updater")
    parser.add_argument(
        "--refresh-from",
        dest="refresh_from",
        default=None,
        help="Re-fetch and overwrite candles on/after YYYY-MM-DD (e.g. 2026-12-04)"
    )
    args = parser.parse_args()
    sync_current_year_chunk(refresh_from_date=args.refresh_from)
    recalculate_all_2026_indicators_300()
