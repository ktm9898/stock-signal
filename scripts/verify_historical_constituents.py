"""
Pre-verification script for Historical KOSPI 200 & KOSDAQ 150 Constituents (2016~2026).
Read-only: does NOT modify any existing dataset files.
Checks:
  1. Whether pykrx + KRX login can fetch semiannual constituent snapshots (2016~2026).
  2. How many unique historical tickers existed vs current data/stocks_350.json.
  3. For historically removed tickers, what percentage still have OHLCV data on Naver fchart.
"""

import os
import sys
import json
import time
import re
from concurrent.futures import ThreadPoolExecutor
import requests

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STOCKS_350_PATH = os.path.join(BASE_DIR, "data", "stocks_350.json")
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
}

# Semiannual snapshot dates right after KRX regular rebalances (mid-June & mid-December)
SNAPSHOT_DATES = [
    "20160620", "20161220",
    "20170620", "20171220",
    "20180620", "20181220",
    "20190620", "20191220",
    "20200622", "20201221",
    "20210621", "20211220",
    "20220620", "20221220",
    "20230620", "20231220",
    "20240620", "20241220",
    "20250620", "20251222",
    "20260622", "20261221",
]


def normalize_ticker(t):
    s = str(t or "").strip().upper()
    if s.isdigit() and len(s) <= 6:
        return s.zfill(6)
    return s


def fetch_index_tickers(stock_mod, index_codes, ymd):
    for code in index_codes:
        try:
            res = stock_mod.get_index_portfolio_deposit_file(code, ymd)
            if res is not None and len(res) > 0:
                return [normalize_ticker(x) for x in res], code, None
        except Exception as e:
            last_err = f"{type(e).__name__}: {e}"
            continue
        else:
            last_err = "empty"
    return [], None, last_err


def check_naver_fchart(ticker):
    url = f"https://fchart.stock.naver.com/sise.nhn?symbol={ticker}&timeframe=day&count=10&requestType=0"
    try:
        res = requests.get(url, headers=HEADERS, timeout=10)
        txt = res.content.decode("euc-kr", errors="ignore")
        items = re.findall(r'data="([^"]+)"', txt)
        if items:
            last_date = items[-1].split("|")[0]
            return ticker, True, last_date
        return ticker, False, None
    except Exception:
        return ticker, False, None


def main():
    print(f"[INFO] KRX_ID present: {bool(os.environ.get('KRX_ID'))}, KRX_PW present: {bool(os.environ.get('KRX_PW'))}")
    try:
        from pykrx import stock
    except Exception as e:
        print(f"[ERROR] Failed to import pykrx: {e}")
        sys.exit(1)

    current_tickers = set()
    if os.path.exists(STOCKS_350_PATH):
        with open(STOCKS_350_PATH, "r", encoding="utf-8") as f:
            for item in json.load(f):
                current_tickers.add(normalize_ticker(item.get("ticker")))
    print(f"[INFO] Loaded {len(current_tickers)} current tickers from data/stocks_350.json")

    rows = []
    hist_k200 = set()
    hist_kq150 = set()

    print("\nFetching semiannual constituent snapshots (2016~2026)...")
    print(f"{'Date':<10} | {'KOSPI200':<12} | {'KOSDAQ150':<14} | {'Note'}")
    print("-" * 65)

    for dt in SNAPSHOT_DATES:
        k200_list, k200_code, k200_err = fetch_index_tickers(stock, ["1028"], dt)
        time.sleep(0.35)
        kq150_list, kq150_code, kq150_err = fetch_index_tickers(stock, ["2203", "2011"], dt)
        time.sleep(0.35)

        hist_k200.update(k200_list)
        hist_kq150.update(kq150_list)

        note_parts = []
        if not k200_list:
            note_parts.append(f"K200:{k200_err}")
        if not kq150_list:
            note_parts.append(f"KQ150:{kq150_err}")
        note = ", ".join(note_parts) if note_parts else f"OK (KQ:{kq150_code})"

        rows.append({
            "date": dt,
            "k200_cnt": len(k200_list),
            "kq150_cnt": len(kq150_list),
            "note": note,
        })
        print(f"{dt:<10} | {len(k200_list):<12} | {len(kq150_list):<14} | {note}")

    hist_all = hist_k200 | hist_kq150
    removed_tickers = sorted(hist_all - current_tickers)

    print("\n" + "=" * 65)
    print(f"Total unique KOSPI 200 tickers (2016~2026): {len(hist_k200)}")
    print(f"Total unique KOSDAQ 150 tickers (2016~2026): {len(hist_kq150)}")
    print(f"Total unique combined tickers (2016~2026): {len(hist_all)}")
    print(f"Current active tickers (stocks_350.json): {len(current_tickers)}")
    print(f"Historically removed tickers (not in current 350): {len(removed_tickers)}")

    naver_ok = []
    naver_missing = []
    if removed_tickers:
        print(f"\nChecking Naver fchart OHLCV availability for {len(removed_tickers)} removed tickers...")
        with ThreadPoolExecutor(max_workers=15) as ex:
            for tk, ok, last_dt in ex.map(check_naver_fchart, removed_tickers):
                if ok:
                    naver_ok.append((tk, last_dt))
                else:
                    naver_missing.append(tk)
        pct = (len(naver_ok) / len(removed_tickers) * 100.0) if removed_tickers else 0.0
        print(f"  - Naver fchart available: {len(naver_ok)} / {len(removed_tickers)} ({pct:.1f}%)")
        print(f"  - Naver fchart missing (likely delisted/merged): {len(naver_missing)}")
        if naver_missing:
            print(f"  - Sample missing tickers: {naver_missing[:15]}")

    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as sf:
            sf.write("## 🔍 과거 지수 구성종목(2016~2026) 사전 검증 결과\n\n")
            sf.write("| 기준일 | KOSPI 200 | KOSDAQ 150 | 상태 |\n")
            sf.write("|---|---:|---:|---|\n")
            for r in rows:
                sf.write(f"| `{r['date']}` | {r['k200_cnt']} | {r['kq150_cnt']} | {r['note']} |\n")
            sf.write("\n### 📊 집계 요약\n\n")
            sf.write(f"- **2016~2026 누적 고유 KOSPI 200 종목:** {len(hist_k200)}개\n")
            sf.write(f"- **2016~2026 누적 고유 KOSDAQ 150 종목:** {len(hist_kq150)}개\n")
            sf.write(f"- **누적 합계 (중복 제거):** {len(hist_all)}개 (현재 활성 {len(current_tickers)}개)\n")
            sf.write(f"- **과거 편출 종목 수:** **{len(removed_tickers)}개**\n")
            if removed_tickers:
                pct = len(naver_ok) / len(removed_tickers) * 100.0
                sf.write(f"- **네이버 일봉(`fchart`) 확보 가능:** **{len(naver_ok)}개 ({pct:.1f}%)**\n")
                sf.write(f"- **네이버 일봉 미확보 (상장폐지/합병 추정):** {len(naver_missing)}개\n")


if __name__ == "__main__":
    main()
