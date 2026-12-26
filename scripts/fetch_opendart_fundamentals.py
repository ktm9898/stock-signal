"""
OpenDART Point-in-Time Historical Financial Fundamentals Collector (2015 ~ Present)

Collects annual + quarterly financial statements for ALL active and historically removed
KOSPI 200 & KOSDAQ 150 constituents (from data/constituent_history.json + data/stocks_350.json)
using OpenDART's official multi-company batch API (`fnlttMultiAcnt.json`).

Completely isolated from existing live/UI pipelines:
  - Does NOT touch data/fundamentals_350.json (Naver UI fundamentals)
  - Does NOT touch any OHLCV history chunks
  - Outputs to data/fundamentals_history.json (~3-5 MB)

Key anti-look-ahead design:
  - Stores exact filing date (`rd`: YYYY-MM-DD extracted from OpenDART `rcept_no[:8]`)
    for every report so ML training/backtesting only ever reads disclosures filed
    STRICTLY BEFORE the signal date.
  - Prefers Consolidated Financial Statements (CFS); falls back to Separate (OFS)
    only when CFS is unavailable for that report.
  - All monetary values normalized to 억원 (100M KRW, rounded to 1 decimal place).
  - Optionally attaches quarterly KRX market-cap snapshots (`mcap_snapshots`) via pykrx
    (if KRX_ID/KRX_PW are set) so split-adjusted real-time PER/PBR can be computed.

Usage:
  python scripts/fetch_opendart_fundamentals.py --mode full --start-year 2015
  python scripts/fetch_opendart_fundamentals.py --mode incremental
  python scripts/fetch_opendart_fundamentals.py --dry-run
"""

import argparse
import datetime
import io
import json
import os
import sys
import threading
import time
import xml.etree.ElementTree as ET
import zipfile
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_DIR, "data")
STOCKS_350_PATH = os.path.join(DATA_DIR, "stocks_350.json")
CONSTITUENT_HISTORY_PATH = os.path.join(DATA_DIR, "constituent_history.json")
OUT_PATH = os.path.join(DATA_DIR, "fundamentals_history.json")

OPENDART_CORPCODE_URL = "https://opendart.fss.or.kr/api/corpCode.xml"
OPENDART_MULTI_ACNT_URL = "https://opendart.fss.or.kr/api/fnlttMultiAcnt.json"

# OpenDART report codes mapped to quarter index (1, 2, 3, 4)
REPORT_CODES = [
    ("11013", 1),  # 1분기보고서
    ("11012", 2),  # 반기보고서
    ("11014", 3),  # 3분기보고서
    ("11011", 4),  # 사업보고서 (연간)
]

# Account name aliases for exact/priority matching in OpenDART fnlttMultiAcnt
# Order matters: earlier names take precedence if multiple exist in the same statement.
ACCOUNT_ALIASES = {
    "rev": [
        "매출액",
        "수익(매출액)",
        "영업수익",
        "매출",
        "이자수익",
    ],
    "op": [
        "영업이익",
        "영업이익(손실)",
    ],
    "ni": [
        "당기순이익",
        "당기순이익(손실)",
        "연결당기순이익",
        "반기순이익",
        "반기순이익(손실)",
        "분기순이익",
        "분기순이익(손실)",
        "지배기업의 소유주에게 귀속되는 당기순이익",
    ],
    "ast": [
        "자산총계",
    ],
    "lia": [
        "부채총계",
    ],
    "eq": [
        "자본총계",
    ],
}

IS_FIELDS = {"rev", "op", "ni"}
BS_FIELDS = {"ast", "lia", "eq"}


def _atomic_save_json(path, payload):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp_path = path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp_path, path)


def _normalize_ticker(raw):
    s = str(raw or "").strip().upper()
    if s.isdigit() and len(s) <= 6:
        return s.zfill(6)
    return s


def _parse_amount_eok(raw_val):
    """Parse OpenDART KRW amount string into 억원 (100M KRW, 1 decimal). Returns None if invalid."""
    if raw_val is None:
        return None
    s = str(raw_val).strip().replace(",", "").replace(" ", "")
    if not s or s in ("-", "--", "N/A", "null", "None"):
        return None
    # Handle accounting parentheses e.g. "(12345)" -> "-12345"
    if s.startswith("(") and s.endswith(")"):
        s = "-" + s[1:-1]
    try:
        val_krw = float(s)
        return round(val_krw / 1e8, 1)
    except ValueError:
        return None


def _rcept_no_to_date(rcept_no):
    """Extract YYYY-MM-DD filing date from 14-digit OpenDART rcept_no."""
    s = str(rcept_no or "").strip()
    if len(s) >= 8 and s[:8].isdigit():
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    return ""


def load_universe():
    """
    Load full universe of tickers (current 350 + historically removed constituents).
    Returns dict {ticker: name}.
    """
    universe = {}

    if os.path.exists(CONSTITUENT_HISTORY_PATH):
        with open(CONSTITUENT_HISTORY_PATH, "r", encoding="utf-8") as f:
            ch = json.load(f)
        meta = ch.get("ticker_meta", {})
        for raw_t in ch.get("intervals", {}).keys():
            t = _normalize_ticker(raw_t)
            if len(t) == 6 and t.isalnum():
                name = ""
                if isinstance(meta.get(raw_t), dict):
                    name = str(meta[raw_t].get("name", "")).strip()
                universe[t] = name

    if os.path.exists(STOCKS_350_PATH):
        with open(STOCKS_350_PATH, "r", encoding="utf-8") as f:
            stocks = json.load(f)
        for s in stocks:
            t = _normalize_ticker(s.get("ticker"))
            if len(t) == 6 and t.isalnum():
                name = str(s.get("name", "")).strip()
                if t not in universe or not universe[t]:
                    universe[t] = name

    return universe


def fetch_corp_code_map(api_key):
    """
    Download OpenDART CORPCODE.xml ZIP and return:
      - stock_to_corp: {stock_code_6: corp_code_8}
      - name_to_corp:  {normalized_corp_name: corp_code_8} (fallback for delisted/merged)
    """
    print("[OpenDART] Downloading corpCode.xml master list...")
    res = requests.get(
        OPENDART_CORPCODE_URL,
        params={"crtfc_key": api_key},
        timeout=60,
    )
    res.raise_for_status()

    # Check if OpenDART returned an error XML instead of ZIP
    if not res.content.startswith(b"PK"):
        text_preview = res.content[:500].decode("utf-8", errors="replace")
        raise RuntimeError(f"OpenDART corpCode.xml did not return a ZIP archive: {text_preview}")

    with zipfile.ZipFile(io.BytesIO(res.content)) as zf:
        xml_names = [n for n in zf.namelist() if n.lower().endswith(".xml")]
        if not xml_names:
            raise RuntimeError("No XML file found inside corpCode.xml ZIP")
        xml_bytes = zf.read(xml_names[0])

    root = ET.fromstring(xml_bytes)
    stock_to_corp = {}
    name_to_corp = {}

    for item in root.findall("list"):
        corp_code = (item.findtext("corp_code") or "").strip()
        corp_name = (item.findtext("corp_name") or "").strip()
        stock_code = (item.findtext("stock_code") or "").strip()
        if not corp_code:
            continue
        if stock_code and len(stock_code) == 6:
            stock_to_corp[stock_code] = corp_code
        if corp_name:
            norm_name = corp_name.replace("(주)", "").replace("주식회사", "").replace(" ", "").strip()
            # Keep the latest corp_code if duplicate names exist; prefer ones with stock_code
            if norm_name and (norm_name not in name_to_corp or stock_code):
                name_to_corp[norm_name] = corp_code

    print(
        f"[OpenDART] Master corp list loaded: "
        f"{len(stock_to_corp)} listed stock codes, {len(name_to_corp)} total corp names."
    )
    return stock_to_corp, name_to_corp


def map_universe_to_corp_codes(universe, stock_to_corp, name_to_corp):
    """Map universe tickers to OpenDART 8-digit corp_codes with name fallback."""
    ticker_to_corp = {}
    corp_to_ticker = {}
    unmatched = []

    for ticker, name in sorted(universe.items()):
        cc = stock_to_corp.get(ticker)
        if not cc and name:
            norm_name = name.replace("(주)", "").replace("주식회사", "").replace(" ", "").strip()
            cc = name_to_corp.get(norm_name)
        if cc:
            ticker_to_corp[ticker] = cc
            # Avoid overwriting if two tickers ever map to the same corp_code
            if cc not in corp_to_ticker:
                corp_to_ticker[cc] = ticker
        else:
            unmatched.append((ticker, name))

    print(
        f"[OpenDART] Universe mapping: {len(ticker_to_corp)}/{len(universe)} matched "
        f"({len(unmatched)} unmatched)."
    )
    if unmatched:
        preview = ", ".join(f"{t}({n})" for t, n in unmatched[:15])
        print(f"  Unmatched sample: {preview}")
    return ticker_to_corp, corp_to_ticker


def _match_field_and_priority(account_nm):
    """Return (field_key, priority_rank) or (None, None)."""
    clean = str(account_nm or "").strip()
    if not clean:
        return None, None
    for field_key, aliases in ACCOUNT_ALIASES.items():
        for rank, alias in enumerate(aliases):
            if clean == alias:
                return field_key, rank
    # Secondary substring match for slight variations in IS/BS names
    if "매출액" in clean and "원가" not in clean and "총이익" not in clean:
        return "rev", 50
    if clean.startswith("영업이익"):
        return "op", 50
    if "당기순이익" in clean and "비지배" not in clean and "주당" not in clean:
        return "ni", 50
    return None, None


def fetch_multi_acnt_batch(session, api_key, corp_codes_chunk, bsns_year, reprt_code, max_retries=3):
    """Call OpenDART fnlttMultiAcnt.json for up to 100 corp_codes."""
    params = {
        "crtfc_key": api_key,
        "corp_code": ",".join(corp_codes_chunk),
        "bsns_year": str(bsns_year),
        "reprt_code": reprt_code,
    }
    for attempt in range(1, max_retries + 1):
        try:
            res = session.get(OPENDART_MULTI_ACNT_URL, params=params, timeout=(10, 20))
            res.raise_for_status()
            data = res.json()
            status = str(data.get("status", ""))
            if status == "000":
                return data.get("list") or []
            if status == "013":
                # No data for this batch/period
                return []
            if status == "020":
                raise RuntimeError("OpenDART daily API quota exceeded (status 020).")
            msg = data.get("message", "Unknown error")
            if attempt < max_retries:
                time.sleep(1.0 * attempt)
                continue
            print(f"  [WARN] OpenDART status={status} ({msg}) for {bsns_year}/{reprt_code}")
            return []
        except RuntimeError:
            raise
        except Exception as e:
            if attempt < max_retries:
                time.sleep(1.0 * attempt)
            else:
                print(f"  [WARN] Request failed for {bsns_year}/{reprt_code}: {e}")
                return []
    return []


def extract_reports_from_rows(rows, corp_to_ticker, bsns_year, reprt_code, quarter):
    """
    Group raw OpenDART account rows by (ticker, fs_div) and pick CFS > OFS.
    Returns dict {ticker: report_dict}.
    """
    # bucket[ticker][fs_div] = {"rd": str, "vals": {field: (priority, val)}}
    bucket = defaultdict(lambda: defaultdict(lambda: {"rd": "", "vals": {}}))

    for r in rows:
        cc = str(r.get("corp_code", "")).strip()
        sc = _normalize_ticker(r.get("stock_code", ""))
        ticker = corp_to_ticker.get(cc) or (sc if len(sc) == 6 else None)
        if not ticker:
            continue

        fs_div = str(r.get("fs_div", "")).strip().upper()
        if fs_div not in ("CFS", "OFS"):
            continue

        field_key, prio = _match_field_and_priority(r.get("account_nm"))
        if field_key is None:
            continue

        # For quarterly IS (1Q/2Q/3Q), prefer cumulative YTD (`thstrm_add_amount`) if present;
        # for annual (4Q) or BS, use `thstrm_amount`.
        if field_key in IS_FIELDS and quarter in (1, 2, 3):
            val = _parse_amount_eok(r.get("thstrm_add_amount"))
            if val is None:
                val = _parse_amount_eok(r.get("thstrm_amount"))
        else:
            val = _parse_amount_eok(r.get("thstrm_amount"))

        if val is None:
            continue

        entry = bucket[ticker][fs_div]
        rd = _rcept_no_to_date(r.get("rcept_no"))
        if rd and (not entry["rd"] or rd > entry["rd"]):
            entry["rd"] = rd

        prev = entry["vals"].get(field_key)
        if prev is None or prio < prev[0]:
            entry["vals"][field_key] = (prio, val)

    results = {}
    for ticker, fs_map in bucket.items():
        # Prefer CFS if it has at least 2 core fields; otherwise fallback to OFS
        chosen_fs = None
        if "CFS" in fs_map and len(fs_map["CFS"]["vals"]) >= 2:
            chosen_fs = "CFS"
        elif "OFS" in fs_map and len(fs_map["OFS"]["vals"]) >= 2:
            chosen_fs = "OFS"
        elif "CFS" in fs_map and fs_map["CFS"]["vals"]:
            chosen_fs = "CFS"
        elif "OFS" in fs_map and fs_map["OFS"]["vals"]:
            chosen_fs = "OFS"

        if not chosen_fs:
            continue

        chosen = fs_map[chosen_fs]
        rep = {
            "y": bsns_year,
            "q": quarter,
            "rc": reprt_code,
            "rd": chosen["rd"],
            "fs": chosen_fs,
        }
        for k in ("rev", "op", "ni", "ast", "lia", "eq"):
            if k in chosen["vals"]:
                rep[k] = chosen["vals"][k][1]
        results[ticker] = rep

    return results


def fetch_optional_krx_mcap_snapshots(universe_tickers, start_year, end_year):
    """
    Optional: Fetch quarterly KRX official market-cap snapshots (억원) via pykrx
    if KRX_ID/KRX_PW are configured. Completely isolated — returns {} on any failure.
    """
    krx_id = os.environ.get("KRX_ID")
    krx_pw = os.environ.get("KRX_PW")
    if not krx_id or not krx_pw:
        print("[KRX-Optional] KRX_ID/KRX_PW not set; skipping quarterly market-cap snapshots.")
        return {}

    try:
        from pykrx import stock
    except ImportError:
        print("[KRX-Optional] pykrx not installed; skipping quarterly market-cap snapshots.")
        return {}

    # Load known KRX trading dates from existing KOSPI chunk files for exact trading days
    trading_dates = set()
    for fn in ("history_2016_2020.json", "history_2021_2025.json", "history_2026_current.json"):
        p = os.path.join(DATA_DIR, fn)
        if not os.path.exists(p):
            continue
        try:
            with open(p, "r", encoding="utf-8") as f:
                kospi_rows = json.load(f).get("preloaded_data", {}).get("KOSPI", [])
            for row in kospi_rows:
                if row and len(row) > 0:
                    trading_dates.add(str(row[0])[:10])
        except Exception:
            pass

    if not trading_dates:
        print("[KRX-Optional] No trading dates found; skipping mcap snapshots.")
        return {}

    sorted_dates = sorted(trading_dates)
    # Pick last trading date of each quarter within [start_year, end_year]
    quarter_last = {}
    for d in sorted_dates:
        yr = int(d[:4])
        if yr < start_year or yr > end_year:
            continue
        mo = int(d[5:7])
        q = (mo - 1) // 3 + 1
        quarter_last[(yr, q)] = d

    snap_dates = sorted(quarter_last.values())
    print(f"[KRX-Optional] Fetching {len(snap_dates)} quarterly market-cap snapshots...")

    target_set = set(universe_tickers)
    mcap_map = defaultdict(list)
    ok_count = 0

    for d_str in snap_dates:
        clean_d = d_str.replace("-", "")
        try:
            df = stock.get_market_cap_by_ticker(clean_d, market="ALL")
            if df is None or df.empty or "시가총액" not in df.columns:
                continue
            for raw_t, row in df.iterrows():
                t = _normalize_ticker(raw_t)
                if t in target_set:
                    mc = float(row.get("시가총액", 0) or 0)
                    if mc > 0:
                        mcap_map[t].append([d_str, round(mc / 1e8, 1)])
            ok_count += 1
            time.sleep(0.25)
        except Exception as e:
            print(f"  [KRX-Optional WARN] Snapshot failed for {d_str}: {e}")
            if ok_count == 0:
                print("  [KRX-Optional] Aborting optional KRX snapshots; OpenDART data unaffected.")
                return {}

    print(f"[KRX-Optional] Collected mcap snapshots for {len(mcap_map)} tickers across {ok_count} quarters.")
    return dict(mcap_map)


def main():
    parser = argparse.ArgumentParser(description="Collect OpenDART historical financial statements.")
    parser.add_argument(
        "--mode",
        choices=["full", "incremental"],
        default="full",
        help="'full' collects start_year..current_year; 'incremental' refreshes recent 2 years.",
    )
    parser.add_argument("--start-year", type=int, default=2015, help="Start fiscal year for full mode.")
    parser.add_argument(
        "--end-year",
        type=int,
        default=datetime.datetime.now().year,
        help="End fiscal year (default: current year).",
    )
    parser.add_argument(
        "--with-krx-mcap",
        action="store_true",
        help="Optionally fetch KRX quarterly market-cap snapshots (disabled by default to avoid KRX hang).",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=6,
        help="Number of parallel OpenDART request workers (default: 6).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate universe loading and request plan without calling OpenDART API.",
    )
    args = parser.parse_args()

    universe = load_universe()
    if not universe:
        raise RuntimeError("Universe is empty. Check data/constituent_history.json and data/stocks_350.json.")

    if args.mode == "incremental" and os.path.exists(OUT_PATH):
        years = list(range(max(args.start_year, args.end_year - 1), args.end_year + 1))
    else:
        years = list(range(args.start_year, args.end_year + 1))

    est_chunks = (len(universe) + 99) // 100
    est_calls = est_chunks * len(years) * len(REPORT_CODES)
    print(
        f"[Plan] Mode={args.mode}, Universe={len(universe)} tickers, "
        f"Years={years[0]}..{years[-1]} ({len(years)}y), "
        f"Estimated OpenDART API calls={est_calls + 1}"
    )

    if args.dry_run:
        print("[Dry-Run] Validation passed successfully. Exiting without network calls.")
        return

    api_key = os.environ.get("OPENDART_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError(
            "OPENDART_API_KEY environment variable is not set. "
            "Configure it in GitHub Secrets or local .env before running."
        )

    # Load existing payload if incremental
    existing_items = {}
    if args.mode == "incremental" and os.path.exists(OUT_PATH):
        try:
            with open(OUT_PATH, "r", encoding="utf-8") as f:
                prev_payload = json.load(f)
            existing_items = prev_payload.get("items", {})
            print(f"[OpenDART] Loaded existing dataset ({len(existing_items)} tickers) for incremental refresh.")
        except Exception as e:
            print(f"[WARN] Could not load existing {OUT_PATH}: {e}. Falling back to full build.")
            existing_items = {}
            years = list(range(args.start_year, args.end_year + 1))

    stock_to_corp, name_to_corp = fetch_corp_code_map(api_key)
    ticker_to_corp, corp_to_ticker = map_universe_to_corp_codes(universe, stock_to_corp, name_to_corp)

    # Prepare merged report storage: reports_by_ticker[ticker][(year, quarter)] = report_dict
    reports_by_ticker = defaultdict(dict)
    mcap_by_ticker = defaultdict(dict)

    for t, item in existing_items.items():
        for rep in item.get("reports", []):
            reports_by_ticker[t][(int(rep["y"]), int(rep["q"]))] = rep
        for snap in item.get("mcap_snapshots", []):
            if isinstance(snap, list) and len(snap) == 2:
                mcap_by_ticker[t][snap[0]] = snap[1]

    # Batch query OpenDART (max 100 corp_codes per call) in parallel
    all_corps = sorted(set(ticker_to_corp.values()))
    chunks = [all_corps[i : i + 100] for i in range(0, len(all_corps), 100)]

    tasks = []
    for year in years:
        for reprt_code, quarter in REPORT_CODES:
            for chunk in chunks:
                tasks.append((year, reprt_code, quarter, chunk))

    total_calls = len(tasks)
    done_calls = 0
    total_reports_fetched = 0
    year_report_counts = defaultdict(int)
    t0 = time.time()

    thread_local = threading.local()

    def _get_session():
        sess = getattr(thread_local, "session", None)
        if sess is None:
            sess = requests.Session()
            sess.headers.update({"User-Agent": "stock-signal-opendart-collector/1.0"})
            thread_local.session = sess
        return sess

    def _run_task(task):
        yr, rc, q, ch = task
        rows = fetch_multi_acnt_batch(_get_session(), api_key, ch, yr, rc)
        if not rows:
            return yr, q, {}
        return yr, q, extract_reports_from_rows(rows, corp_to_ticker, yr, rc, q)

    workers = max(1, min(int(args.workers), 20))
    print(f"[OpenDART] Starting {total_calls} batch calls with {workers} parallel workers...", flush=True)

    with ThreadPoolExecutor(max_workers=workers) as executor:
        future_map = {executor.submit(_run_task, task): task for task in tasks}
        for future in as_completed(future_map):
            yr, q, extracted = future.result()
            for ticker, rep in extracted.items():
                reports_by_ticker[ticker][(yr, q)] = rep
                year_report_counts[yr] += 1
                total_reports_fetched += 1
            done_calls += 1
            if done_calls % 10 == 0 or done_calls == total_calls:
                elapsed = time.time() - t0
                print(
                    f"[OpenDART] Progress: {done_calls}/{total_calls} calls "
                    f"({done_calls / total_calls * 100:.1f}%) | "
                    f"reports={total_reports_fetched} | {elapsed:.1f}s elapsed",
                    flush=True,
                )

    for yr in years:
        print(f"  [Year {yr}] {year_report_counts[yr]} reports collected", flush=True)

    # Optional KRX quarterly market-cap snapshots (opt-in only)
    if args.with_krx_mcap:
        new_mcaps = fetch_optional_krx_mcap_snapshots(universe.keys(), years[0], years[-1])
        for t, snaps in new_mcaps.items():
            for d_str, mc_val in snaps:
                mcap_by_ticker[t][d_str] = mc_val

    # Assemble final compact JSON
    final_items = {}
    covered = 0
    for ticker in sorted(universe.keys()):
        reps_dict = reports_by_ticker.get(ticker, {})
        reps_list = [reps_dict[k] for k in sorted(reps_dict.keys())]
        if reps_list:
            covered += 1
        entry = {
            "cc": ticker_to_corp.get(ticker, ""),
            "reports": reps_list,
        }
        snaps_dict = mcap_by_ticker.get(ticker, {})
        if snaps_dict:
            entry["mcap_snapshots"] = [[d, snaps_dict[d]] for d in sorted(snaps_dict.keys())]
        final_items[ticker] = entry

    kst_now = datetime.datetime.utcnow() + datetime.timedelta(hours=9)
    payload = {
        "schema_version": 1,
        "source": "OpenDART fnlttMultiAcnt (+ optional KRX quarterly mcap)",
        "generated_at": kst_now.strftime("%Y-%m-%d %H:%M KST"),
        "year_range": [args.start_year, args.end_year],
        "universe_count": len(universe),
        "covered_tickers": covered,
        "total_reports": sum(len(v["reports"]) for v in final_items.values()),
        "items": final_items,
    }

    _atomic_save_json(OUT_PATH, payload)
    size_mb = os.path.getsize(OUT_PATH) / (1024 * 1024)
    print(
        f"[Done] Saved {OUT_PATH} ({size_mb:.2f} MB) | "
        f"Covered: {covered}/{len(universe)} tickers | "
        f"Total reports: {payload['total_reports']} | "
        f"Elapsed: {time.time() - t0:.1f}s"
    )


if __name__ == "__main__":
    main()
