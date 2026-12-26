"""
Point-in-Time Feature Engineering & Hybrid Alpha Dataset Extractor
(2016 ~ 2026, Survivorship-Bias-Free 737 Constituents + OpenDART Fundamentals)

Shared module used by:
  - scripts/train_and_compare_ai.py (training & 10Y vs 5Y vs Old OOS comparison)
  - future runtime/screener parity checks

Guarantees ZERO look-ahead bias:
  1. Universe membership is strictly checked against data/constituent_history.json intervals on signal date.
  2. OpenDART reports are filtered strictly by filing date (`rd < signal_date`).
  3. Removed/delisted stocks are forced-closed at their final available price if still held.
"""

import bisect
import json
import math
import os
from collections import defaultdict

import numpy as np

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_DIR, "data")

CHUNK_FILES = [
    "history_2016_2020.json",
    "history_2021_2025.json",
    "history_2026_current.json",
    "history_removed_2016_2020.json",
    "history_removed_2021_2026.json",
]

TECH_BUY_FEATURES = [
    "stock_rsi", "stock_bb_pct", "stock_bb_width", "stock_disparity20",
    "stock_volume_ratio", "stock_adx", "stock_minus_di", "stock_plus_di",
    "stock_macd_osc", "stock_stoch_k", "stock_stoch_d",
    "stock_ret_3d", "stock_ret_5d", "stock_ret_20d",
    "stock_volatility_20d", "stock_rsi_slope_5d", "stock_disp_slope_5d",
    "idx_rsi", "idx_bb_pct", "idx_disparity20", "idx_adx",
    "idx_minus_di", "idx_plus_di", "idx_macd_osc",
    "idx_ret_3d", "idx_ret_5d", "idx_ret_20d", "idx_volatility_20d",
    "rel_ret_5d", "rel_ret_20d", "rel_rsi", "rel_disparity",
    "concurrent_signals_count", "trigger_group",
]

TECH_SCALEIN_FEATURES = [
    "entry_ai_score", "days_from_entry", "stock_rsi", "stock_bb_pct",
    "stock_disparity20", "stock_volume_ratio", "stock_volume_ratio_20d",
    "stock_adx", "stock_minus_di", "stock_plus_di", "stock_macd_osc",
    "stock_stoch_k", "stock_ret_5d", "stock_ret_20d", "stock_volatility_20d",
    "stock_rsi_diff_5d", "mkt_ret_5d", "mkt_ret_20d", "mkt_rsi",
    "mkt_bb_pct", "mkt_ret_since_entry", "rel_ret_from_entry",
]

FUND_AND_LIQ_FEATURES = [
    "fund_has_data",
    "fund_op_margin",
    "fund_net_margin",
    "fund_roe",
    "fund_roa",
    "fund_debt_ratio",
    "fund_is_profitable",
    "fund_rev_yoy",
    "fund_op_yoy",
    "fund_log_equity",
    "log_avg_value_20d",
    "value_ratio_5_20",
]


def _clip(val, lo, hi, default=0.0):
    if val is None or (isinstance(val, float) and (math.isnan(val) or math.isinf(val))):
        return default
    return max(lo, min(hi, float(val)))


def load_constituent_history():
    path = os.path.join(DATA_DIR, "constituent_history.json")
    with open(path, "r", encoding="utf-8") as f:
        ch = json.load(f)
    return ch.get("intervals", {}), ch.get("ticker_meta", {})


def is_constituent_on_date(intervals_map, ticker, date_str):
    ivs = intervals_map.get(ticker)
    if not ivs:
        return False
    for iv in ivs:
        start_d, end_d = iv[0], iv[1]
        if start_d <= date_str and (end_d is None or date_str <= end_d):
            return True
    return False


def load_opendart_fundamentals():
    path = os.path.join(DATA_DIR, "fundamentals_history.json")
    with open(path, "r", encoding="utf-8") as f:
        raw = json.load(f)
    # Pre-sort reports by filing date (`rd`) for fast binary search
    indexed = {}
    for ticker, item in raw.get("items", {}).items():
        reps = [r for r in item.get("reports", []) if r.get("rd")]
        reps.sort(key=lambda r: (r["rd"], r["y"], r["q"]))
        rds = [r["rd"] for r in reps]
        by_yq = {(r["y"], r["q"]): r for r in reps}
        indexed[ticker] = (rds, reps, by_yq)
    return indexed


def compute_pit_fundamental_features(fund_index, ticker, date_str):
    """
    Compute Point-in-Time OpenDART fundamental ratios strictly using reports
    with filing date `rd < date_str` (zero look-ahead bias).
    """
    entry = fund_index.get(ticker)
    if not entry:
        return {
            "fund_has_data": 0.0,
            "fund_op_margin": 0.0,
            "fund_net_margin": 0.0,
            "fund_roe": 0.0,
            "fund_roa": 0.0,
            "fund_debt_ratio": 100.0,
            "fund_is_profitable": 1.0,
            "fund_rev_yoy": 0.0,
            "fund_op_yoy": 0.0,
            "fund_log_equity": 7.0,
        }

    rds, reps, by_yq = entry
    # Strictly earlier than signal date
    pos = bisect.bisect_left(rds, date_str)
    if pos <= 0:
        return {
            "fund_has_data": 0.0,
            "fund_op_margin": 0.0,
            "fund_net_margin": 0.0,
            "fund_roe": 0.0,
            "fund_roa": 0.0,
            "fund_debt_ratio": 100.0,
            "fund_is_profitable": 1.0,
            "fund_rev_yoy": 0.0,
            "fund_op_yoy": 0.0,
            "fund_log_equity": 7.0,
        }

    latest = reps[pos - 1]
    y, q = latest["y"], latest["q"]
    rev = latest.get("rev")
    op = latest.get("op")
    ni = latest.get("ni")
    ast = latest.get("ast")
    lia = latest.get("lia")
    eq = latest.get("eq")

    # Annualize YTD income statement figures (1Q*4, 2Q*2, 3Q*4/3, 4Q*1)
    ann_factor = 4.0 / q if q in (1, 2, 3, 4) else 1.0

    op_margin = (op / rev * 100.0) if (op is not None and rev is not None and abs(rev) > 1.0) else 0.0
    net_margin = (ni / rev * 100.0) if (ni is not None and rev is not None and abs(rev) > 1.0) else 0.0
    roe = ((ni * ann_factor) / eq * 100.0) if (ni is not None and eq is not None and eq > 1.0) else 0.0
    roa = ((ni * ann_factor) / ast * 100.0) if (ni is not None and ast is not None and ast > 1.0) else 0.0
    debt_ratio = (lia / eq * 100.0) if (lia is not None and eq is not None and eq > 1.0) else (500.0 if (eq is not None and eq <= 0) else 100.0)

    prof = 0.0
    if op is not None and op > 0:
        prof += 1.0
    if ni is not None and ni > 0:
        prof += 1.0

    # Same-quarter prior year YoY (only if also filed before date_str)
    prev_rep = by_yq.get((y - 1, q))
    rev_yoy = 0.0
    op_yoy = 0.0
    if prev_rep and prev_rep.get("rd", "9999") < date_str:
        p_rev = prev_rep.get("rev")
        p_op = prev_rep.get("op")
        if rev is not None and p_rev is not None and abs(p_rev) > 1.0:
            rev_yoy = (rev - p_rev) / abs(p_rev) * 100.0
        if op is not None and p_op is not None and abs(p_op) > 1.0:
            op_yoy = (op - p_op) / abs(p_op) * 100.0

    log_eq = math.log1p(max(eq, 0.0)) if eq is not None else 7.0

    return {
        "fund_has_data": 1.0,
        "fund_op_margin": _clip(op_margin, -100.0, 100.0),
        "fund_net_margin": _clip(net_margin, -100.0, 100.0),
        "fund_roe": _clip(roe, -100.0, 100.0),
        "fund_roa": _clip(roa, -50.0, 50.0),
        "fund_debt_ratio": _clip(debt_ratio, 0.0, 1000.0, 100.0),
        "fund_is_profitable": prof,
        "fund_rev_yoy": _clip(rev_yoy, -100.0, 300.0),
        "fund_op_yoy": _clip(op_yoy, -200.0, 500.0),
        "fund_log_equity": _clip(log_eq, 0.0, 18.0, 7.0),
    }


def _enrich_series(rows):
    """
    Given sorted deduplicated raw array rows [date, O, H, L, C, V, adx, pdi, mdi, rsi, bb_pct, macd, stoch_k, disp20, vr],
    precompute numpy arrays including bb_width, macd_osc, stoch_d, ret_3d/5d/20d, vol20d, rsi_slope5d, disp_slope5d,
    volume_ratio_20d, log_avg_value_20d, value_ratio_5_20.
    """
    n = len(rows)
    dates = [r[0] for r in rows]
    date_to_idx = {d: i for i, d in enumerate(dates)}

    opens = np.array([float(r[1]) for r in rows], dtype=np.float64)
    highs = np.array([float(r[2]) for r in rows], dtype=np.float64)
    lows = np.array([float(r[3]) for r in rows], dtype=np.float64)
    closes = np.array([float(r[4]) for r in rows], dtype=np.float64)
    vols = np.array([float(r[5]) for r in rows], dtype=np.float64)

    adx = np.array([float(r[6]) for r in rows], dtype=np.float64)
    pdi = np.array([float(r[7]) for r in rows], dtype=np.float64)
    mdi = np.array([float(r[8]) for r in rows], dtype=np.float64)
    rsi = np.array([float(r[9]) for r in rows], dtype=np.float64)
    bb_pct = np.array([float(r[10]) for r in rows], dtype=np.float64)
    macd = np.array([float(r[11]) for r in rows], dtype=np.float64)
    stoch_k = np.array([float(r[12]) for r in rows], dtype=np.float64)
    disp20 = np.array([float(r[13]) for r in rows], dtype=np.float64)
    vr = np.array([float(r[14]) for r in rows], dtype=np.float64)

    # MACD signal (EMA9 of MACD) & MACD osc
    macd_sig = np.zeros(n, dtype=np.float64)
    alpha = 2.0 / (9.0 + 1.0)
    if n > 0:
        macd_sig[0] = macd[0]
        for i in range(1, n):
            macd_sig[i] = alpha * macd[i] + (1.0 - alpha) * macd_sig[i - 1]
    macd_osc = macd - macd_sig

    # Stoch D (3-day SMA of stoch_k)
    stoch_d = np.copy(stoch_k)
    for i in range(2, n):
        stoch_d[i] = (stoch_k[i] + stoch_k[i - 1] + stoch_k[i - 2]) / 3.0

    # BB width, returns, volatility, trading value liquidity
    bb_width = np.full(n, 0.1, dtype=np.float64)
    ret_3d = np.zeros(n, dtype=np.float64)
    ret_5d = np.zeros(n, dtype=np.float64)
    ret_20d = np.zeros(n, dtype=np.float64)
    vol_20d = np.ones(n, dtype=np.float64)
    rsi_slope_5d = np.zeros(n, dtype=np.float64)
    disp_slope_5d = np.zeros(n, dtype=np.float64)
    vr_20d = np.full(n, 100.0, dtype=np.float64)
    log_val_20d = np.zeros(n, dtype=np.float64)
    val_ratio_5_20 = np.ones(n, dtype=np.float64)

    daily_ret = np.zeros(n, dtype=np.float64)
    daily_val_eok = (closes * vols) / 1e8  # Trading value in 억원

    for i in range(1, n):
        if closes[i - 1] > 0:
            daily_ret[i] = (closes[i] - closes[i - 1]) / closes[i - 1]

    for i in range(n):
        if i >= 3 and closes[i - 3] > 0:
            ret_3d[i] = (closes[i] - closes[i - 3]) / closes[i - 3] * 100.0
        if i >= 5 and closes[i - 5] > 0:
            ret_5d[i] = (closes[i] - closes[i - 5]) / closes[i - 5] * 100.0
            rsi_slope_5d[i] = rsi[i] - rsi[i - 5]
            disp_slope_5d[i] = disp20[i] - disp20[i - 5]
        if i >= 20 and closes[i - 20] > 0:
            ret_20d[i] = (closes[i] - closes[i - 20]) / closes[i - 20] * 100.0

        if i >= 5:
            start = max(1, i - 19)
            seg = daily_ret[start : i + 1]
            if len(seg) >= 4:
                vol_20d[i] = float(np.std(seg, ddof=1)) * 100.0

        if i >= 19:
            c_win = closes[i - 19 : i + 1]
            mean_c = float(np.mean(c_win))
            if mean_c > 0:
                bb_width[i] = (4.0 * float(np.std(c_win, ddof=0))) / mean_c
            v_win = vols[i - 19 : i + 1]
            mean_v = float(np.mean(v_win))
            if mean_v > 0:
                vr_20d[i] = (vols[i] / mean_v) * 100.0
            val_20 = float(np.mean(daily_val_eok[i - 19 : i + 1]))
            log_val_20d[i] = math.log1p(max(val_20, 0.0))
            val_5 = float(np.mean(daily_val_eok[i - 4 : i + 1]))
            if val_20 > 0.01:
                val_ratio_5_20[i] = _clip(val_5 / val_20, 0.0, 10.0, 1.0)
        elif i >= 4:
            val_5 = float(np.mean(daily_val_eok[i - 4 : i + 1]))
            log_val_20d[i] = math.log1p(max(val_5, 0.0))

    return {
        "n": n,
        "dates": dates,
        "date_to_idx": date_to_idx,
        "open": opens,
        "high": highs,
        "low": lows,
        "close": closes,
        "vol": vols,
        "adx": adx,
        "pdi": pdi,
        "mdi": mdi,
        "rsi": rsi,
        "bb_pct": bb_pct,
        "bb_width": bb_width,
        "macd_osc": macd_osc,
        "stoch_k": stoch_k,
        "stoch_d": stoch_d,
        "disp20": disp20,
        "vr": vr,
        "vr_20d": vr_20d,
        "ret_3d": ret_3d,
        "ret_5d": ret_5d,
        "ret_20d": ret_20d,
        "vol_20d": vol_20d,
        "rsi_slope_5d": rsi_slope_5d,
        "disp_slope_5d": disp_slope_5d,
        "log_val_20d": log_val_20d,
        "val_ratio_5_20": val_ratio_5_20,
    }


def load_all_ohlcv_series():
    """Merge all 5 OHLCV chunks into continuous deduplicated series per ticker + KOSPI/KOSDAQ."""
    raw_rows = defaultdict(dict)  # ticker -> {date: row}
    market_map = {}

    for fn in CHUNK_FILES:
        p = os.path.join(DATA_DIR, fn)
        if not os.path.exists(p):
            continue
        with open(p, "r", encoding="utf-8") as f:
            d = json.load(f)
        for s in d.get("stocks", []):
            t = str(s.get("ticker", "")).zfill(6)
            if s.get("market"):
                market_map[t] = s["market"]
        for t, rows in d.get("preloaded_data", {}).items():
            for r in rows:
                if r and len(r) >= 15:
                    raw_rows[t][r[0]] = r

    # Fill missing market info from constituent_history
    _, ticker_meta = load_constituent_history()
    for t, meta in ticker_meta.items():
        if t not in market_map and isinstance(meta, dict) and meta.get("market"):
            market_map[t] = meta["market"]

    series = {}
    for t, date_dict in raw_rows.items():
        sorted_rows = [date_dict[d] for d in sorted(date_dict.keys())]
        if len(sorted_rows) >= 25:
            series[t] = _enrich_series(sorted_rows)

    return series, market_map


def extract_hybrid_alpha_datasets(series, market_map, intervals_map, fund_index, old_buy_bundle=None):
    """
    Extract survivorship-bias-free Hybrid Alpha buy signals & scale-in (-20%) events
    across 2016-01-01 ~ 2026-12-31.
    """
    idx_kospi = series.get("KOSPI") or series.get("069500")
    idx_kosdaq = series.get("KOSDAQ") or series.get("229200")

    # Pass 1: Detect all valid constituent buy signals & count concurrent signals per date
    raw_signals = []  # (date_str, ticker, idx, trigger_group)
    date_signal_counts = defaultdict(int)

    stock_tickers = [t for t in series.keys() if len(t) == 6 and t not in ("069500", "229200")]
    for t in stock_tickers:
        s = series[t]
        n = s["n"]
        dates = s["dates"]
        rsi = s["rsi"]
        bb = s["bb_pct"]
        vr = s["vr"]
        disp = s["disp20"]
        adx = s["adx"]
        mdi = s["mdi"]

        for i in range(20, n - 2):
            d_str = dates[i]
            if d_str < "2016-01-01":
                continue
            # Group 1: RSI <= 24, BB%b <= 0.05, VR >= 100, Disp20 <= 95
            g1 = (rsi[i] <= 24.0) and (bb[i] <= 0.05) and (vr[i] >= 100.0) and (disp[i] <= 95.0)
            # Group 2: ADX >= 33, -DI crosses below ADX, VR >= 100, Disp20 <= 93
            g2 = (
                (adx[i] >= 33.0)
                and (mdi[i - 1] >= adx[i - 1] and mdi[i] < adx[i])
                and (vr[i] >= 100.0)
                and (disp[i] <= 93.0)
            )
            if not (g1 or g2):
                continue
            # Survivorship-bias-free check: must be active constituent on signal date!
            if not is_constituent_on_date(intervals_map, t, d_str):
                continue

            trig = 1 if g1 else 2
            raw_signals.append((d_str, t, i, trig))
            date_signal_counts[d_str] += 1

    # Pass 2: Simulate trades (non-overlapping per ticker) & extract buy + scale-in rows
    # Group signals by ticker sorted by idx to prevent overlapping positions on same ticker
    signals_by_ticker = defaultdict(list)
    for d_str, t, i, trig in raw_signals:
        signals_by_ticker[t].append((i, d_str, trig))

    buy_records = []
    scale_in_records = []
    FEE_RT = 0.0025  # 0.25% round-trip fee + tax + slippage

    for t, sig_list in signals_by_ticker.items():
        sig_list.sort(key=lambda x: x[0])
        s = series[t]
        n = s["n"]
        mkt = market_map.get(t, "KOSPI200")
        idx_s = idx_kosdaq if mkt == "KOSDAQ150" else idx_kospi

        next_free_idx = -1
        for i, d_str, trig in sig_list:
            if i <= next_free_idx:
                continue
            entry_idx = i + 1
            if entry_idx >= n - 1:
                continue
            entry_price = s["open"][entry_idx]
            if entry_price <= 0:
                continue

            # Build buy feature vector
            ii = idx_s["date_to_idx"].get(d_str, -1) if idx_s else -1
            if ii >= 0:
                i_rsi = idx_s["rsi"][ii]
                i_bb = idx_s["bb_pct"][ii]
                i_disp = idx_s["disp20"][ii]
                i_adx = idx_s["adx"][ii]
                i_mdi = idx_s["mdi"][ii]
                i_pdi = idx_s["pdi"][ii]
                i_macd = idx_s["macd_osc"][ii]
                i_r3 = idx_s["ret_3d"][ii]
                i_r5 = idx_s["ret_5d"][ii]
                i_r20 = idx_s["ret_20d"][ii]
                i_vol = idx_s["vol_20d"][ii]
            else:
                i_rsi, i_bb, i_disp, i_adx, i_mdi, i_pdi = 50.0, 0.5, 100.0, 20.0, 20.0, 20.0
                i_macd, i_r3, i_r5, i_r20, i_vol = 0.0, 0.0, 0.0, 0.0, 1.0

            buy_feats = {
                "stock_rsi": s["rsi"][i],
                "stock_bb_pct": s["bb_pct"][i],
                "stock_bb_width": s["bb_width"][i],
                "stock_disparity20": s["disp20"][i],
                "stock_volume_ratio": s["vr"][i],
                "stock_adx": s["adx"][i],
                "stock_minus_di": s["mdi"][i],
                "stock_plus_di": s["pdi"][i],
                "stock_macd_osc": s["macd_osc"][i],
                "stock_stoch_k": s["stoch_k"][i],
                "stock_stoch_d": s["stoch_d"][i],
                "stock_ret_3d": s["ret_3d"][i],
                "stock_ret_5d": s["ret_5d"][i],
                "stock_ret_20d": s["ret_20d"][i],
                "stock_volatility_20d": s["vol_20d"][i],
                "stock_rsi_slope_5d": s["rsi_slope_5d"][i],
                "stock_disp_slope_5d": s["disp_slope_5d"][i],
                "idx_rsi": i_rsi,
                "idx_bb_pct": i_bb,
                "idx_disparity20": i_disp,
                "idx_adx": i_adx,
                "idx_minus_di": i_mdi,
                "idx_plus_di": i_pdi,
                "idx_macd_osc": i_macd,
                "idx_ret_3d": i_r3,
                "idx_ret_5d": i_r5,
                "idx_ret_20d": i_r20,
                "idx_volatility_20d": i_vol,
                "rel_ret_5d": s["ret_5d"][i] - i_r5,
                "rel_ret_20d": s["ret_20d"][i] - i_r20,
                "rel_rsi": s["rsi"][i] - i_rsi,
                "rel_disparity": s["disp20"][i] - i_disp,
                "concurrent_signals_count": float(date_signal_counts[d_str]),
                "trigger_group": float(trig),
                "log_avg_value_20d": s["log_val_20d"][i],
                "value_ratio_5_20": s["val_ratio_5_20"][i],
            }
            buy_feats.update(compute_pit_fundamental_features(fund_index, t, d_str))

            # Optional: compute old buy AI score for entry_ai_score feature
            entry_ai_score = 62.0
            if old_buy_bundle is not None:
                x_old = np.array([[buy_feats[c] for c in old_buy_bundle["feature_cols"]]], dtype=np.float64)
                p_old = float(old_buy_bundle["model"].predict(x_old)[0])
                entry_ai_score = round(p_old * 100.0, 1)

            # Simulate holding forward: RSI >= 55 sell, -20% 2x scale-in
            scaled_in = False
            scale_in_sig_idx = -1
            scale_in_exec_idx = -1
            avg_price = entry_price
            min_ret_no_scale = 0.0
            min_ret_after_scale = 0.0
            exit_idx = n - 1
            exit_price = s["close"][n - 1]
            exited_naturally = False

            for j in range(entry_idx, n - 1):
                c_j = s["close"][j]
                if c_j <= 0:
                    continue
                cur_ret_1x = (c_j - entry_price) / entry_price * 100.0
                if cur_ret_1x < min_ret_no_scale:
                    min_ret_no_scale = cur_ret_1x

                if scaled_in:
                    cur_ret_avg = (c_j - avg_price) / avg_price * 100.0
                    if cur_ret_avg < min_ret_after_scale:
                        min_ret_after_scale = cur_ret_avg

                # Check sell signal: RSI >= 55 -> sell at next day open
                if s["rsi"][j] >= 55.0:
                    exit_idx = j + 1
                    exit_price = s["open"][exit_idx] if s["open"][exit_idx] > 0 else s["close"][exit_idx]
                    exited_naturally = True
                    break

                # Check scale-in trigger: -20% from entry price -> buy 2x at next day open
                if (not scaled_in) and cur_ret_1x <= -20.0 and (j + 1 < n - 1):
                    si_open = s["open"][j + 1]
                    if si_open > 0:
                        scaled_in = True
                        scale_in_sig_idx = j
                        scale_in_exec_idx = j + 1
                        # 1x at entry_price + 2x at si_open => weighted avg = (1 + 2) / (1/entry + 2/si_open)
                        # Using exact equal-won 1:2 capital weighting:
                        avg_price = (3.0) / (1.0 / entry_price + 2.0 / si_open)

            # Skip open trades still unresolved near the very end of 2026-12
            if not exited_naturally and s["dates"][n - 1] >= "2026-12-01":
                continue

            next_free_idx = exit_idx
            hold_days = max(1, exit_idx - entry_idx)
            ret_1x = ((exit_price - entry_price) / entry_price - FEE_RT) * 100.0
            ret_final = ((exit_price - avg_price) / avg_price - FEE_RT) * 100.0

            # Benchmark return over same holding period
            idx_ret_hold = 0.0
            if idx_s:
                i_ent = idx_s["date_to_idx"].get(s["dates"][entry_idx], -1)
                i_ext = idx_s["date_to_idx"].get(s["dates"][exit_idx], -1)
                if i_ent >= 0 and i_ext >= 0 and idx_s["close"][i_ent] > 0:
                    idx_ret_hold = (idx_s["close"][i_ext] - idx_s["close"][i_ent]) / idx_s["close"][i_ent] * 100.0

            alpha_1x = ret_1x - idx_ret_hold
            # Alpha Winner Label:
            # Profitable + beat benchmark + didn't suffer deep -10% drawdown (or quick win <= 30d with >3% gain)
            is_alpha_winner = 1 if (
                (ret_1x > 0.0)
                and (alpha_1x > 0.0)
                and (min_ret_no_scale > -12.0 or (hold_days <= 30 and ret_1x >= 3.0))
            ) else 0

            buy_records.append({
                "date": d_str,
                "ticker": t,
                "market": mkt,
                "hold_days": hold_days,
                "ret_1x": ret_1x,
                "ret_final": ret_final,
                "alpha_1x": alpha_1x,
                "min_ret_1x": min_ret_no_scale,
                "scaled_in": int(scaled_in),
                "exited_naturally": int(exited_naturally),
                "is_alpha_winner": is_alpha_winner,
                "old_ai_score": entry_ai_score,
                "features": buy_feats,
            })

            # If scale-in occurred, record scale-in training sample
            if scaled_in and scale_in_sig_idx >= 0:
                sj = scale_in_sig_idx
                si_date = s["dates"][sj]
                si_hold_days = max(1, exit_idx - scale_in_exec_idx)
                days_from_entry = max(1, sj - entry_idx)

                sii = idx_s["date_to_idx"].get(si_date, -1) if idx_s else -1
                i_ent = idx_s["date_to_idx"].get(s["dates"][entry_idx], -1) if idx_s else -1
                if sii >= 0:
                    m_r5 = idx_s["ret_5d"][sii]
                    m_r20 = idx_s["ret_20d"][sii]
                    m_rsi = idx_s["rsi"][sii]
                    m_bb = idx_s["bb_pct"][sii]
                    if i_ent >= 0 and idx_s["close"][i_ent] > 0:
                        m_since = (idx_s["close"][sii] - idx_s["close"][i_ent]) / idx_s["close"][i_ent] * 100.0
                    else:
                        m_since = m_r20
                else:
                    m_r5, m_r20, m_rsi, m_bb, m_since = 0.0, 0.0, 50.0, 0.5, 0.0

                stock_drop = (s["close"][sj] - entry_price) / entry_price * 100.0
                si_feats = {
                    "entry_ai_score": entry_ai_score,
                    "days_from_entry": float(days_from_entry),
                    "stock_rsi": s["rsi"][sj],
                    "stock_bb_pct": s["bb_pct"][sj],
                    "stock_disparity20": s["disp20"][sj],
                    "stock_volume_ratio": s["vr"][sj],
                    "stock_volume_ratio_20d": s["vr_20d"][sj],
                    "stock_adx": s["adx"][sj],
                    "stock_minus_di": s["mdi"][sj],
                    "stock_plus_di": s["pdi"][sj],
                    "stock_macd_osc": s["macd_osc"][sj],
                    "stock_stoch_k": s["stoch_k"][sj],
                    "stock_ret_5d": s["ret_5d"][sj],
                    "stock_ret_20d": s["ret_20d"][sj],
                    "stock_volatility_20d": s["vol_20d"][sj],
                    "stock_rsi_diff_5d": s["rsi_slope_5d"][sj],
                    "mkt_ret_5d": m_r5,
                    "mkt_ret_20d": m_r20,
                    "mkt_rsi": m_rsi,
                    "mkt_bb_pct": m_bb,
                    "mkt_ret_since_entry": m_since,
                    "rel_ret_from_entry": stock_drop - m_since,
                    "log_avg_value_20d": s["log_val_20d"][sj],
                    "value_ratio_5_20": s["val_ratio_5_20"][sj],
                }
                si_feats.update(compute_pit_fundamental_features(fund_index, t, si_date))

                # Original weighted target design:
                # Quick surge exit (<= 35d & ret_final >= +10%): weight 2.0
                # Basement crash (additional <= -15% from avg_price or forced/loss exit): weight 1.8
                # Normal win: weight 1.0
                si_win = 1 if (ret_final > 0.0 and exited_naturally) else 0
                is_quick_win = 1 if (si_win == 1 and si_hold_days <= 35 and ret_final >= 10.0) else 0
                is_basement = 1 if (min_ret_after_scale <= -15.0 or not exited_naturally) else 0

                if is_quick_win:
                    sw = 2.0
                elif si_win == 0 and is_basement:
                    sw = 1.8
                else:
                    sw = 1.0

                scale_in_records.append({
                    "date": si_date,
                    "ticker": t,
                    "market": mkt,
                    "si_hold_days": si_hold_days,
                    "ret_final": ret_final,
                    "min_ret_after_scale": min_ret_after_scale,
                    "exited_naturally": int(exited_naturally),
                    "si_win": si_win,
                    "is_quick_win": is_quick_win,
                    "is_basement": is_basement,
                    "sample_weight": sw,
                    "features": si_feats,
                })

    buy_records.sort(key=lambda r: r["date"])
    scale_in_records.sort(key=lambda r: r["date"])
    return buy_records, scale_in_records
