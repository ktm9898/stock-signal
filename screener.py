"""
KOSPI 200 Stock Screener & Technical Indicator Engine
Calculates ADX, +DI, -DI, RSI, and Moving Averages for KOSPI 200 components.
"""

import sys
import datetime
import os
import re
import json
import html
import pandas as pd
import numpy as np
import requests

# Helper to safely import pykrx without failing on invalid KRX credentials
def import_pykrx_safely():
    try:
        from pykrx import stock
        # Test basic call to ensure session is valid
        return stock
    except Exception as e:
        print(f"[WARN] PyKRX initial import/login failed: {e}. Retrying in non-authenticated mode...")
        # Unset KRX_ID and KRX_PW from environment to prevent pykrx from trying invalid KRX login
        os.environ.pop("KRX_ID", None)
        os.environ.pop("KRX_PW", None)
        # Clear pykrx module cache if already partially imported
        for mod in list(sys.modules.keys()):
            if mod.startswith("pykrx"):
                del sys.modules[mod]
        try:
            from pykrx import stock
            return stock
        except Exception as ex:
            print(f"[WARN] PyKRX fallback import failed: {ex}")
            return None

stock = import_pykrx_safely()

try:
    import ta
except ImportError:
    pass

try:
    from bs4 import BeautifulSoup
except ImportError:
    BeautifulSoup = None

def normalize_stock_ticker(raw_code):
    s = str(raw_code or '').strip().upper()
    if s in {"KOSPI", "KOSDAQ"}:
        return s
    if len(s) == 7 and s.startswith('A') and s[1:].isalnum():
        s = s[1:]
    if s.isdigit() and len(s) <= 6:
        return s.zfill(6)
    if len(s) == 6 and s.isalnum():
        return s
    return s

def is_stock_ticker(sym):
    s = str(sym or '').strip().upper()
    return s not in {"KOSPI", "KOSDAQ"} and len(s) == 6 and s.isalnum()

def fetch_official_etf_constituents(etf_code, market_name):
    """Fetch official KOSPI 200 / KOSDAQ 150 constituents from WiseReport/Naver ETF portfolio API."""
    url = f"https://navercomp.wisereport.co.kr/v2/ETF/index.aspx?cmp_cd={etf_code}"
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    try:
        res = requests.get(url, headers=headers, timeout=10)
        m = re.search(r'var\s+CU_data\s*=\s*(\{.*?\});\s*var', res.text, re.DOTALL)
        if not m:
            return []
        grid = json.loads(m.group(1)).get('grid_data', [])
        
        # Load stocks_350 master for fast ticker lookup
        stocks_350_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "stocks_350.json")
        master_map = {}
        if os.path.exists(stocks_350_path):
            with open(stocks_350_path, "r", encoding="utf-8") as f:
                for s in json.load(f):
                    master_map[s["name"]] = s["ticker"]

        items = []
        seen = set()
        for g in grid:
            nm = g.get('STK_NM_KOR', '').strip()
            if nm and not any(k in nm for k in ['원화예치금', '설정원금', '현금', '선물']):
                raw_code = str(g.get('STK_CD') or g.get('CMP_CD') or g.get('ISU_CD') or g.get('ITEM_CD') or '').strip()
                cand = normalize_stock_ticker(raw_code)
                ticker = cand if is_stock_ticker(cand) else master_map.get(nm, '')
                if ticker and ticker not in seen:
                    seen.add(ticker)
                    items.append({"ticker": ticker, "name": nm, "market": market_name})
        return items
    except Exception as e:
        print(f"[WARN] Failed fetching official ETF {etf_code} constituents: {e}")
        return []
import threading

# Cache preloaded verified historical clean regular market data (2021~2026, ~300 candles)
_PRELOADED_HISTORY_CACHE = None
_PRELOADED_LATEST_DATE = None
_PRELOADED_CACHE_LOCK = threading.Lock()
_MISSING_REGULAR_TICKERS = set()
_MISSING_REGULAR_LOCK = threading.Lock()

def get_preloaded_base_candles(ticker):
    """
    Load verified clean regular market historical daily candles from local dataset chunks.
    Combines tail of 2021_2025 and 2026_current (approx. 300 clean daily candles).
    Returns list of dicts: [{'Date': 'YYYY-MM-DD', '시가': float, '고가': float, '저가': float, '종가': float, '거래량': float}, ...]
    """
    global _PRELOADED_HISTORY_CACHE, _PRELOADED_LATEST_DATE
    if _PRELOADED_HISTORY_CACHE is None:
        with _PRELOADED_CACHE_LOCK:
            if _PRELOADED_HISTORY_CACHE is None:
                temp_cache = {}
                latest_dataset_date = ""
                data_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
                p2026 = os.path.join(data_dir, "history_2026_current.json")
                p2025 = os.path.join(data_dir, "history_2021_2025.json")

                c2026_data = {}
                c2025_data = {}
                if os.path.exists(p2026):
                    try:
                        with open(p2026, "r", encoding="utf-8") as f:
                            c2026_data = json.load(f).get("preloaded_data", {})
                    except Exception as e:
                        print(f"[WARN] Failed loading 2026 dataset: {e}")
                if os.path.exists(p2025):
                    try:
                        with open(p2025, "r", encoding="utf-8") as f:
                            c2025_data = json.load(f).get("preloaded_data", {})
                    except Exception as e:
                        print(f"[WARN] Failed loading 2021-2025 dataset: {e}")

                all_syms = set(list(c2026_data.keys()) + list(c2025_data.keys()))
                for sym in all_syms:
                    rows_2025 = c2025_data.get(sym, [])
                    rows_2026 = c2026_data.get(sym, [])
                    combined = (rows_2025 + rows_2026)[-300:]
                    temp_cache[sym] = [
                        {
                            "Date": str(r[0])[:10],
                            "시가": float(r[1]),
                            "고가": float(r[2]),
                            "저가": float(r[3]),
                            "종가": float(r[4]),
                            "거래량": float(r[5])
                        }
                        for r in combined if len(r) >= 6
                    ]
                    if temp_cache[sym]:
                        sym_last_date = temp_cache[sym][-1]["Date"]
                        if sym_last_date > latest_dataset_date:
                            latest_dataset_date = sym_last_date
                _PRELOADED_LATEST_DATE = latest_dataset_date
                _PRELOADED_HISTORY_CACHE = temp_cache

    clean_sym = str(ticker).zfill(6)
    return [dict(r) for r in _PRELOADED_HISTORY_CACHE.get(clean_sym, [])]

def get_kospi200_tickers():
    """Retrieve official KOSPI 200 list of tickers and names (Verified Master JSON -> Official ETF Portfolio -> PyKRX)."""
    # 1. Priority: Read from verified data/stocks_350.json
    stocks_350_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "stocks_350.json")
    if os.path.exists(stocks_350_path):
        try:
            with open(stocks_350_path, "r", encoding="utf-8") as f:
                stocks = json.load(f)
                k200 = [s for s in stocks if s.get("market") == "KOSPI200"]
                if len(k200) >= 195:
                    return k200
        except Exception:
            pass

    # 2. Priority: Fetch from KODEX 200 ETF (069500) Official Portfolio API
    etf_items = fetch_official_etf_constituents("069500", "KOSPI200")
    if len(etf_items) >= 195:
        return etf_items

    # 3. Fallback: PyKRX Index 1028 (KOSPI 200)
    items = []
    seen = set()
    try:
        if stock:
            tickers = stock.get_index_portfolio_deposit_file("1028")
            if tickers and len(tickers) > 0:
                for ticker in tickers:
                    clean_t = normalize_stock_ticker(ticker)
                    name = stock.get_market_ticker_name(clean_t)
                    if clean_t and clean_t not in seen:
                        seen.add(clean_t)
                        items.append({"ticker": clean_t, "name": name, "market": "KOSPI200"})
                if len(items) >= 195:
                    return items
    except Exception as e:
        print(f"[WARN] PyKRX KOSPI 200 index failed: {e}")

    return items

def get_kosdaq150_tickers():
    """Retrieve official KOSDAQ 150 list of tickers and names (Verified Master JSON -> Official ETF Portfolio -> PyKRX)."""
    # 1. Priority: Read from verified data/stocks_350.json (Contains SOOP and all official 150 constituents)
    stocks_350_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "stocks_350.json")
    if os.path.exists(stocks_350_path):
        try:
            with open(stocks_350_path, "r", encoding="utf-8") as f:
                stocks = json.load(f)
                kd150 = [s for s in stocks if s.get("market") == "KOSDAQ150"]
                if len(kd150) >= 145:
                    return kd150
        except Exception:
            pass

    # 2. Priority: Fetch from KODEX 코스닥150 ETF (229200) Official Portfolio API
    etf_items = fetch_official_etf_constituents("229200", "KOSDAQ150")
    if len(etf_items) >= 145:
        return etf_items

    # 3. Fallback: PyKRX Index 2203 / 2011 (KOSDAQ 150)
    items = []
    seen = set()
    try:
        if stock:
            for idx_code in ["2203", "2011"]:
                tickers = stock.get_index_portfolio_deposit_file(idx_code)
                if tickers and len(tickers) > 0:
                    for ticker in tickers:
                        clean_t = normalize_stock_ticker(ticker)
                        name = stock.get_market_ticker_name(clean_t)
                        if clean_t and clean_t not in seen:
                            seen.add(clean_t)
                            items.append({"ticker": clean_t, "name": name, "market": "KOSDAQ150"})
                    if len(items) >= 145:
                        return items
    except Exception as e:
        print(f"[WARN] PyKRX KOSDAQ 150 index failed: {e}")

    return items

def get_ohlcv_data(ticker, start_date, end_date):
    """
    Retrieve OHLCV DataFrame for a ticker.
    1st Priority (Ultra-Fast & 100% Backtest Match):
      Load verified clean regular market historical base from GitHub dataset (~330 daily candles),
      and append only today's clean regular market candle if market has traded.
    2nd Priority Fallback:
      Naver FChart XML (300 candles).
    """
    clean_t = str(ticker).zfill(6)

    # 1. Primary: Load verified clean regular market base (~330 candles from 2021-2026)
    try:
        base_rows = get_preloaded_base_candles(clean_t)
        if base_rows and len(base_rows) >= 30:
            last_date = base_rows[-1]["Date"]

            utc_now = datetime.datetime.now(datetime.timezone.utc)
            kst_now = utc_now.astimezone(datetime.timezone(datetime.timedelta(hours=9)))
            today_str = kst_now.strftime("%Y-%m-%d")

            # Guard against stale preloaded cache:
            # 1) Immediate (0-day lag): ticker lags behind the dataset's latest trading date (e.g., excluded stock)
            # 2) Global fallback: entire preloaded dataset is older than 10 calendar days
            is_stale_base = False
            if _PRELOADED_LATEST_DATE and last_date < _PRELOADED_LATEST_DATE:
                is_stale_base = True
                print(f"[INFO] Preloaded base for {clean_t} lags dataset latest date ({last_date} < {_PRELOADED_LATEST_DATE}). Falling back to live FChart fetch.")
            else:
                try:
                    last_dt = datetime.datetime.strptime(last_date[:10], "%Y-%m-%d").date()
                    if (kst_now.date() - last_dt).days > 10:
                        is_stale_base = True
                        print(f"[INFO] Preloaded base for {clean_t} is stale (last_date={last_date}). Falling back to live FChart fetch.")
                except Exception:
                    is_stale_base = True

            if not is_stale_base:
                # Check if today is a weekday and market has started (>= 09:00 KST, or >= 10:00 on CSAT Day)
                start_hour = 10 if today_str == "2026-11-19" else 9
                if kst_now.weekday() < 5 and kst_now >= kst_now.replace(hour=start_hour, minute=0, second=0, microsecond=0):
                    try:
                        from regular_market_data import get_clean_regular_ohlcv
                        clean_today = get_clean_regular_ohlcv(clean_t, today_str)
                        if clean_today and clean_today.get("종가", 0) > 0:
                            if today_str > last_date:
                                base_rows.append({
                                    "Date": today_str,
                                    "시가": float(clean_today["시가"]),
                                    "고가": float(clean_today["고가"]),
                                    "저가": float(clean_today["저가"]),
                                    "종가": float(clean_today["종가"]),
                                    "거래량": float(clean_today["거래량"])
                                })
                                base_rows = base_rows[-300:]
                            elif today_str == last_date:
                                # Overwrite today's candle with pure 15:30 regular market OHLCV
                                base_rows[-1]["시가"] = float(clean_today["시가"])
                                base_rows[-1]["고가"] = float(clean_today["고가"])
                                base_rows[-1]["저가"] = float(clean_today["저가"])
                                base_rows[-1]["종가"] = float(clean_today["종가"])
                                base_rows[-1]["거래량"] = float(clean_today["거래량"])
                                base_rows = base_rows[-300:]
                        else:
                            with _MISSING_REGULAR_LOCK:
                                _MISSING_REGULAR_TICKERS.add(clean_t)
                    except Exception:
                        with _MISSING_REGULAR_LOCK:
                            _MISSING_REGULAR_TICKERS.add(clean_t)

                return pd.DataFrame(base_rows)
    except Exception as e:
        print(f"[WARN] Base dataset retrieval failed for {clean_t}: {e}")

    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}

    # 2. Fallback A: Naver FChart XML (Adjusted Prices - 300 daily candles) with 15:30 minute candle overwrite
    try:
        import xml.etree.ElementTree as ET
        url = f"https://fchart.stock.naver.com/sise.nhn?symbol={ticker}&timeframe=day&count=300&requestType=0"
        res = requests.get(url, headers=headers, timeout=8)
        xml_text = res.content.decode('euc-kr', errors='ignore')
        root = ET.fromstring(xml_text)
        items = root.findall('.//item')
        rows = []
        for item in items:
            parts = item.attrib.get('data', '').split('|')
            if len(parts) >= 6:
                d_raw = parts[0]
                d_fmt = f"{d_raw[:4]}-{d_raw[4:6]}-{d_raw[6:8]}" if len(d_raw) == 8 else d_raw
                rows.append({
                    'Date': d_fmt,
                    '시가': float(parts[1]),
                    '고가': float(parts[2]),
                    '저가': float(parts[3]),
                    '종가': float(parts[4]),
                    '거래량': float(parts[5])
                })
        if len(rows) >= 30:
            # Match update_backtest_data.py: Overwrite recent candles with 15:30 minute candles to eliminate after-market distortion
            if is_stock_ticker(clean_t):
                try:
                    from regular_market_data import fetch_naver_minute_regular_ohlcv
                    clean_week_candles = fetch_naver_minute_regular_ohlcv(clean_t, candle_count=3000)
                    if clean_week_candles:
                        for r in rows:
                            r_date = r["Date"]
                            if r_date in clean_week_candles:
                                c_data = clean_week_candles[r_date]
                                r["시가"] = float(c_data["시가"])
                                r["고가"] = float(c_data["고가"])
                                r["저가"] = float(c_data["저가"])
                                r["종가"] = float(c_data["종가"])
                                r["거래량"] = float(c_data["거래량"])
                except Exception:
                    pass
            return pd.DataFrame(rows)
    except Exception:
        pass

    # 2. Fallback A: Naver siseJson API
    try:
        url = f"https://api.finance.naver.com/siseJson.naver?symbol={ticker}&requestType=1&startTime={start_date}&endTime={end_date}&timeframe=day"
        res = requests.get(url, headers=headers, timeout=5)
        clean_text = res.text.strip().replace("'", '"')
        data = json.loads(clean_text)
        if len(data) > 1:
            headers_row = [c.strip() for c in data[0]]
            df = pd.DataFrame(data[1:], columns=headers_row)
            df.rename(columns={'날짜': 'Date'}, inplace=True)
            for col in ['시가', '고가', '저가', '종가', '거래량']:
                if col in df.columns:
                    df[col] = pd.to_numeric(df[col], errors='coerce')
            if len(df) >= 30:
                return df
    except Exception:
        pass

    # 3. Fallback B: PyKRX (Official KRX)
    try:
        if stock:
            df = stock.get_market_ohlcv_by_date(start_date, end_date, ticker)
            if df is not None and len(df) >= 30 and '고가' in df.columns:
                return df
    except Exception:
        pass

    return pd.DataFrame()

def calculate_indicators(df, period=14):
    """
    Calculate 한국투자증권 (KIS MTS Standard) ADX(14), +DI, -DI, RSI(14), 5MA, 20MA.
    Columns expected: ['고가', '저가', '종가', '거래량']
    """
    if len(df) < 30 or not {'고가', '저가', '종가', '거래량'}.issubset(df.columns):
        return df

    highs = df['고가'].values
    lows = df['저가'].values
    closes = df['종가'].values
    n = len(closes)
    
    tr, dm_p, dm_m = [], [], []
    for i in range(1, n):
        h, l, c = highs[i], lows[i], closes[i]
        ph, pl, pc = highs[i-1], lows[i-1], closes[i-1]
        
        tr_val = max(h - l, abs(h - pc), abs(l - pc))
        up = h - ph
        down = pl - l
        
        dp = up if (up > down and up > 0) else 0.0
        dm = down if (down > up and down > 0) else 0.0
        
        tr.append(tr_val)
        dm_p.append(dp)
        dm_m.append(dm)
        
    # 1. DMI & ADX (14) - Standard Exponential Moving Average (EMA, alpha = 2 / (period + 1))
    alpha = 2.0 / (period + 1)
    
    def calc_ema(arr):
        if not arr:
            return []
        res = [arr[0]]
        for val in arr[1:]:
            res.append(val * alpha + res[-1] * (1 - alpha))
        return res

    tr_e = calc_ema(tr)
    dp_e = calc_ema(dm_p)
    dm_e = calc_ema(dm_m)
    
    pdi = [100.0 * p / t if t > 0 else 0.0 for p, t in zip(dp_e, tr_e)]
    mdi = [100.0 * m / t if t > 0 else 0.0 for m, t in zip(dm_e, tr_e)]
    
    dx = [100.0 * abs(p - m) / (p + m) if (p + m) > 0 else 0.0 for p, m in zip(pdi, mdi)]
    adx = calc_ema(dx)
    
    df['plus_di'] = [np.nan] + pdi
    df['minus_di'] = [np.nan] + mdi
    df['adx'] = [np.nan] + adx

    # RSI
    rsi_ind = ta.momentum.RSIIndicator(close=df['종가'], window=14)
    df['rsi'] = rsi_ind.rsi()

    # Moving Averages
    df['ma5'] = df['종가'].rolling(window=5).mean()
    df['ma20'] = df['종가'].rolling(window=20).mean()

    # Bollinger Bands (20, 2) & %b
    std20 = df['종가'].rolling(window=20).std(ddof=0)
    upper_b = df['ma20'] + (2 * std20)
    lower_b = df['ma20'] - (2 * std20)
    band_width = upper_b - lower_b
    df['b_band_pct'] = np.where(band_width != 0, (df['종가'] - lower_b) / band_width, 0.5)

    # MACD (12, 26, 9)
    macd_ind = ta.trend.MACD(close=df['종가'], window_slow=26, window_fast=12, window_sign=9)
    df['macd'] = macd_ind.macd()
    df['macd_signal'] = macd_ind.macd_signal()
    df['macd_osc'] = macd_ind.macd_diff()

    # Stochastic Slow (14, 3, 3)
    stoch_ind = ta.momentum.StochasticOscillator(high=df['고가'], low=df['저가'], close=df['종가'], window=14, smooth_window=3)
    df['stoch_k'] = stoch_ind.stoch()
    df['stoch_d'] = stoch_ind.stoch_signal()

    # Disparity (20-day 이격도: 종가 / 20MA * 100)
    df['disparity20'] = np.where(df['ma20'] > 0, (df['종가'] / df['ma20']) * 100, 100.0)

    # Volume Ratio (VR5: 5일 평균 거래량 대비 당일 거래량 비율 %)
    avg_vol5 = df['거래량'].rolling(window=5).mean()
    df['volume_ratio'] = np.where(avg_vol5 > 0, (df['거래량'] / avg_vol5) * 100, 100.0)

    return df

def check_single_rule(rule, df, buy_price=None):
    """Evaluate a single rule on the given DataFrame."""
    if not rule or not isinstance(rule, dict):
        return False

    ind = str(rule.get('indicator', '')).lower()
    cond = str(rule.get('condition_type', '')).lower()
    target_ind = str(rule.get('target_indicator', '')).lower() if rule.get('target_indicator') else None
    try:
        rule_val = float(rule.get('value', 0))
    except (ValueError, TypeError):
        rule_val = 0.0

    if ind in ('return_rate', 'returnrate', 'return_pct', 'profit_pct'):
        if buy_price is None or buy_price <= 0:
            return True
        curr_close = float(df['종가'].iloc[-1]) if '종가' in df.columns else float(df['Close'].iloc[-1])
        ret = ((curr_close - buy_price) / buy_price) * 100.0
        if cond == 'gte_value':
            return ret >= rule_val
        elif cond == 'lte_value':
            return ret <= rule_val
        elif cond == 'gt_value':
            return ret > rule_val
        elif cond == 'lt_value':
            return ret < rule_val
        return False

    def get_indicator_series(key):
        mapping = {
            'adx': 'adx',
            'minus_di': 'minus_di',
            'plus_di': 'plus_di',
            'rsi': 'rsi',
            'bb_pct': 'b_band_pct',
            'macd': 'macd',
            'macd_osc': 'macd_osc',
            'stoch_k': 'stoch_k',
            'stoch_d': 'stoch_d',
            'disparity20': 'disparity20',
            'volume_ratio': 'volume_ratio'
        }
        col = mapping.get(key)
        if col and col in df.columns:
            return df[col]
        return None

    s = get_indicator_series(ind)
    if s is None or len(s) < 2:
        return False

    curr_val = s.iloc[-1]
    prev_val = s.iloc[-2]

    if np.isnan(curr_val):
        return False

    target_s = get_indicator_series(target_ind) if target_ind else None
    target_val = target_s.iloc[-1] if target_s is not None and not np.isnan(target_s.iloc[-1]) else rule_val
    prev_target_val = target_s.iloc[-2] if target_s is not None and not np.isnan(target_s.iloc[-2]) else rule_val

    if cond == 'gte_value':
        return curr_val >= rule_val
    elif cond == 'lte_value':
        return curr_val <= rule_val
    elif cond == 'gt_value':
        return curr_val > rule_val
    elif cond == 'lt_value':
        return curr_val < rule_val
    elif cond == 'cross_above_value':
        return not np.isnan(prev_val) and prev_val < rule_val and curr_val >= rule_val
    elif cond == 'cross_below_value':
        return not np.isnan(prev_val) and prev_val > rule_val and curr_val <= rule_val
    elif cond == 'turn_up':
        return not np.isnan(prev_val) and prev_val <= 0 and curr_val > 0
    elif cond == 'turn_down':
        return not np.isnan(prev_val) and prev_val >= 0 and curr_val < 0
    elif cond == 'gt_indicator':
        return curr_val > target_val
    elif cond == 'lt_indicator':
        return curr_val < target_val
    elif cond == 'gte_indicator':
        return curr_val >= target_val
    elif cond == 'lte_indicator':
        return curr_val <= target_val
    elif cond == 'cross_above_indicator':
        return not np.isnan(prev_val) and not np.isnan(prev_target_val) and prev_val < prev_target_val and curr_val >= target_val
    elif cond == 'cross_below_indicator':
        return not np.isnan(prev_val) and not np.isnan(prev_target_val) and prev_val > prev_target_val and curr_val <= target_val
    return False

def check_group_match(group, df, buy_price=None):
    """Evaluate a buy/sell group (AND logic among rules inside the group)."""
    if not group or not isinstance(group, dict):
        return False
    rules = group.get('rules', [])
    if not rules or not isinstance(rules, list):
        return False
    return all(check_single_rule(r, df, buy_price=buy_price) for r in rules)

def check_single_rule_near(rule, df, buy_price=None):
    """Evaluate if a rule is strictly met or within proximity margin."""
    if not rule or not isinstance(rule, dict):
        return False
    if check_single_rule(rule, df, buy_price=buy_price):
        return True

    ind = str(rule.get('indicator', '')).lower()
    cond = str(rule.get('condition_type', '')).lower()
    target_ind = str(rule.get('target_indicator', '')).lower() if rule.get('target_indicator') else None
    try:
        rule_val = float(rule.get('value', 0))
    except (ValueError, TypeError):
        rule_val = 0.0

    def get_indicator_series(key):
        mapping = {
            'adx': 'adx',
            'minus_di': 'minus_di',
            'plus_di': 'plus_di',
            'rsi': 'rsi',
            'bb_pct': 'b_band_pct',
            'macd': 'macd',
            'macd_osc': 'macd_osc',
            'stoch_k': 'stoch_k',
            'stoch_d': 'stoch_d',
            'disparity20': 'disparity20',
            'volume_ratio': 'volume_ratio'
        }
        col = mapping.get(key)
        if col and col in df.columns:
            return df[col]
        return None

    s = get_indicator_series(ind)
    if s is None or len(s) < 2:
        return False

    curr_val = s.iloc[-1]
    if np.isnan(curr_val):
        return False

    target_s = get_indicator_series(target_ind) if target_ind else None
    target_val = target_s.iloc[-1] if target_s is not None and not np.isnan(target_s.iloc[-1]) else rule_val

    margin = 1.0
    if ind == 'rsi':
        margin = 5.0
    elif ind == 'bb_pct':
        margin = 0.08
    elif ind == 'disparity20':
        margin = 2.0
    elif ind == 'volume_ratio':
        margin = max(20.0, abs(rule_val) * 0.20)
    elif ind in ('adx', 'minus_di', 'plus_di'):
        margin = 4.0
    elif ind in ('stoch_k', 'stoch_d'):
        margin = 5.0
    elif ind in ('macd', 'macd_osc'):
        margin = 0.5
    else:
        margin = abs(rule_val) * 0.08 or 1.0

    if cond in ('gte_value', 'gt_value'):
        return curr_val >= (rule_val - margin)
    elif cond in ('lte_value', 'lt_value'):
        return curr_val <= (rule_val + margin)
    elif cond == 'cross_above_value':
        return (rule_val - margin) <= curr_val <= rule_val
    elif cond == 'cross_below_value':
        return rule_val <= curr_val <= (rule_val + margin)
    elif cond == 'cross_above_indicator':
        if not np.isnan(target_val):
            diff = target_val - curr_val
            return (0 <= diff <= margin)
        return False
    elif cond == 'cross_below_indicator':
        if not np.isnan(target_val):
            diff = curr_val - target_val
            return (0 <= diff <= margin)
        return False
    elif cond == 'turn_up':
        return curr_val >= -0.5
    elif cond == 'turn_down':
        return curr_val <= 0.5
    elif cond in ('gte_indicator', 'gt_indicator'):
        return not np.isnan(target_val) and curr_val >= (target_val - margin)
    elif cond in ('lte_indicator', 'lt_indicator'):
        return not np.isnan(target_val) and curr_val <= (target_val + margin)
    return False

def check_group_near_match(group, df, buy_price=None):
    """Evaluate if all rules in group are met or within proximity margin."""
    if not group or not isinstance(group, dict):
        return False
    rules = group.get('rules', [])
    if not rules or not isinstance(rules, list):
        return False
    return all(check_single_rule_near(r, df, buy_price=buy_price) for r in rules)

def evaluate_watch_signal(df, active_slot=None):
    """Evaluate if any buy group is within proximity (watchlist)."""
    if active_slot and active_slot.get('buyRules') and len(active_slot['buyRules']) > 0:
        return any(check_group_near_match(g, df) for g in active_slot['buyRules'])
    return False

def evaluate_buy_signal(df, active_slot=None):
    """
    Evaluate Buy Signal based on active strategy slot.
    """
    if len(df) < 2 or 'adx' not in df.columns:
        return None

    curr_adx = df['adx'].iloc[-1]
    curr_mdi = df['minus_di'].iloc[-1]
    curr_pdi = df['plus_di'].iloc[-1]
    curr_rsi = df['rsi'].iloc[-1]
    curr_bb_pct = df['b_band_pct'].iloc[-1] if 'b_band_pct' in df.columns else 0.5
    curr_vr = df['volume_ratio'].iloc[-1] if 'volume_ratio' in df.columns else 100.0
    curr_disparity = df['disparity20'].iloc[-1] if 'disparity20' in df.columns else 100.0
    curr_close = int(df['종가'].iloc[-1])

    is_buy = False
    priority = "전략매수"

    if active_slot and active_slot.get('buyRules') and len(active_slot['buyRules']) > 0:
        # Check active slot buy groups (OR logic across groups)
        is_buy = any(check_group_match(g, df) for g in active_slot['buyRules'])
        if is_buy:
            priority = "전략매수"
    else:
        # No fallback buy signal if active strategy rules are missing/empty
        return None

    if not is_buy:
        return None

    return {
        "is_buy": True,
        "priority": priority,
        "score": 1,
        "adx": round(curr_adx, 2),
        "minus_di": round(curr_mdi, 2),
        "plus_di": round(curr_pdi, 2),
        "rsi": round(curr_rsi, 2) if not np.isnan(curr_rsi) else None,
        "b_band_pct": round(curr_bb_pct, 2) if not np.isnan(curr_bb_pct) else None,
        "volume_ratio": round(curr_vr, 1) if not np.isnan(curr_vr) else 100.0,
        "disparity20": round(curr_disparity, 2) if not np.isnan(curr_disparity) else 100.0,
        "close": curr_close
    }

def evaluate_sell_signal(df, buy_price, active_slot=None):
    """
    Evaluate Sell & Scale-In Signals for a held stock based on active strategy slot.
    """
    if len(df) < 2 or 'adx' not in df.columns or 'plus_di' not in df.columns:
        return None

    curr_close = int(df['종가'].iloc[-1])
    curr_adx = df['adx'].iloc[-1]
    prev_adx = df['adx'].iloc[-2]
    curr_pdi = df['plus_di'].iloc[-1]
    prev_pdi = df['plus_di'].iloc[-2]
    curr_mdi = df['minus_di'].iloc[-1]
    prev_mdi = df['minus_di'].iloc[-2]
    curr_rsi = df['rsi'].iloc[-1] if 'rsi' in df.columns else 0.0
    curr_bb_pct = df['b_band_pct'].iloc[-1] if 'b_band_pct' in df.columns else 0.5
    curr_disparity = df['disparity20'].iloc[-1] if 'disparity20' in df.columns else 100.0
    curr_vr = df['volume_ratio'].iloc[-1] if 'volume_ratio' in df.columns else 100.0

    return_rate = 0.0
    if buy_price and buy_price > 0:
        return_rate = round(((curr_close - buy_price) / buy_price) * 100, 2)

    details = []
    level = "관망"

    stop_loss_pct = None
    take_profit_pct = None
    scale_in_drop_pct = None
    scale_in_mult = 1.0

    if active_slot:
        if active_slot.get('stopLoss') is not None and active_slot['stopLoss'] != '':
            try:
                stop_loss_pct = abs(float(active_slot['stopLoss']))
            except:
                pass
        if active_slot.get('takeProfit') is not None and active_slot['takeProfit'] != '':
            try:
                take_profit_pct = abs(float(active_slot['takeProfit']))
            except:
                pass
        if active_slot.get('scaleInDrop') is not None and active_slot['scaleInDrop'] != '':
            try:
                scale_in_drop_pct = abs(float(active_slot['scaleInDrop']))
            except:
                pass
        if active_slot.get('scaleInMultiplier') is not None and active_slot['scaleInMultiplier'] != '':
            try:
                scale_in_mult = float(active_slot['scaleInMultiplier'])
            except:
                pass

    # Evaluation conditions
    is_stop_loss = (buy_price and buy_price > 0 and stop_loss_pct is not None and return_rate <= -stop_loss_pct)
    is_take_profit = (buy_price and buy_price > 0 and take_profit_pct is not None and return_rate >= take_profit_pct)
    is_scale_in = (buy_price and buy_price > 0 and scale_in_drop_pct is not None and return_rate <= -scale_in_drop_pct)
    
    is_strategy_sell = False
    if active_slot and active_slot.get('sellRules') and len(active_slot['sellRules']) > 0:
        is_strategy_sell = any(check_group_match(g, df, buy_price=buy_price) for g in active_slot['sellRules'])

    if is_stop_loss:
        level = "손절매도"
        details.append(f"손절선(-{stop_loss_pct}%) 도달 이탈 (현재 수익률: {return_rate:.2f}%)")
    elif is_take_profit:
        level = "익절매도"
        details.append(f"익절선(+{take_profit_pct}%) 도달 (현재 수익률: +{return_rate:.2f}%)")
    elif is_strategy_sell:
        level = "전략매도"
        details.append(f"전략 매도 청산 조건 충족 (RSI: {curr_rsi:.1f})")
    elif is_scale_in:
        level = "물타기매수"
        details.append(f"물타기 기준(-{scale_in_drop_pct}%) 도달 (현재 수익률: {return_rate:.2f}% | 익일 시가 {scale_in_mult}배 추가매수)")
    else:
        level = "관망"
        details.append(f"정상 관망 (추세 유지 중 | ADX: {curr_adx:.1f})")

    return {
        "buyPrice": buy_price,
        "currPrice": curr_close,
        "returnRate": return_rate,
        "adx": round(curr_adx, 2),
        "prev_adx": round(prev_adx, 2),
        "plus_di": round(curr_pdi, 2),
        "prev_plus_di": round(prev_pdi, 2),
        "minus_di": round(curr_mdi, 2),
        "prev_minus_di": round(prev_mdi, 2),
        "rsi": round(curr_rsi, 2),
        "b_band_pct": round(curr_bb_pct, 2) if not np.isnan(curr_bb_pct) else 0.5,
        "disparity20": round(curr_disparity, 2) if not np.isnan(curr_disparity) else 100.0,
        "volume_ratio": round(curr_vr, 1) if not np.isnan(curr_vr) else 100.0,
        "signalLevel": level,
        "details": " / ".join(details),
        "isAlert": (level != "관망")
    }

def _compute_liquidity_features_from_df(df):
    """Compute log_avg_value_20d (억원) and value_ratio_5_20 matching ai_feature_engine.py."""
    try:
        s_close = df['종가'] if '종가' in df.columns else df['close']
        s_vol = df['거래량'] if '거래량' in df.columns else df['volume']
        val_eok = (s_close.astype(float) * s_vol.astype(float)) / 1e8
        if len(val_eok) >= 20:
            avg20 = float(val_eok.tail(20).mean())
            avg5 = float(val_eok.tail(5).mean())
            log_v20 = float(np.log1p(max(avg20, 0.0)))
            vr5_20 = max(0.0, min(10.0, avg5 / avg20)) if avg20 > 0.01 else 1.0
            return log_v20, vr5_20
        elif len(val_eok) >= 5:
            avg5 = float(val_eok.tail(5).mean())
            return float(np.log1p(max(avg5, 0.0))), 1.0
    except Exception:
        pass
    return 0.0, 1.0


def _load_opendart_fund_index_safe():
    try:
        from scripts.ai_feature_engine import load_opendart_fundamentals
        return load_opendart_fundamentals()
    except Exception as e:
        print(f" [WARN] OpenDART fundamentals_history.json not loaded: {e}")
        return {}


def _get_pit_fund_feats_safe(fund_index, ticker, date_str):
    try:
        from scripts.ai_feature_engine import compute_pit_fundamental_features
        return compute_pit_fundamental_features(fund_index, str(ticker).zfill(6), date_str)
    except Exception:
        return {}


def predict_scale_in_ai_score(h_df, h_price, stock_df_map, loaded_scale_in_bundle, h_market="KOSPI200", h_ticker="", today_str="", fund_index=None):
    """Predict scale-in AI win probability score (0~100) using trained Scale-in LightGBM model."""
    if not loaded_scale_in_bundle or h_df is None or len(h_df) < 25:
        return None
    try:
        model = loaded_scale_in_bundle['model']
        feature_cols = loaded_scale_in_bundle['feature_cols']
        score_bias = float(loaded_scale_in_bundle.get('score_bias', 0.0))

        idx_key = '229200' if h_market == 'KOSDAQ150' else '069500'
        idx_tuple = stock_df_map.get(idx_key) or stock_df_map.get('KOSPI') or stock_df_map.get('KOSDAQ')
        idx_df = idx_tuple[0] if idx_tuple else None

        curr = h_df.iloc[-1]
        curr_close = curr['종가'] if '종가' in curr else (curr['close'] if 'close' in curr else 0)
        s_close = h_df['종가'] if '종가' in h_df.columns else h_df['close']
        s_vol = h_df['거래량'] if '거래량' in h_df.columns else (h_df['volume'] if 'volume' in h_df.columns else pd.Series(dtype=float))
        s_ret1 = s_close.pct_change(1).fillna(0)

        stock_ret_5d = float(s_close.pct_change(5).iloc[-1] * 100.0) if len(s_close) >= 6 else 0.0
        stock_ret_20d = float(s_close.pct_change(20).iloc[-1] * 100.0) if len(s_close) >= 21 else 0.0
        vol_20d = float(s_ret1.rolling(20, min_periods=5).std().iloc[-1] * 100.0) if len(s_ret1) >= 5 else 1.0
        vr_20d = float(s_vol.iloc[-1] / (s_vol.tail(20).mean() + 1e-6) * 100.0) if len(s_vol) >= 20 else 100.0
        rsi_diff_5d = float(h_df['rsi'].diff(5).iloc[-1]) if 'rsi' in h_df.columns and len(h_df) >= 6 else 0.0

        drop_pct = ((curr_close - h_price) / h_price) * 100.0 if h_price and h_price > 0 else -20.0

        if idx_df is not None and len(idx_df) >= 20:
            i_curr = idx_df.iloc[-1]
            i_close = idx_df['종가'] if '종가' in idx_df.columns else idx_df['close']
            mkt_ret_5d = float(i_close.pct_change(5).iloc[-1] * 100.0) if len(i_close) >= 6 else 0.0
            mkt_ret_20d = float(i_close.pct_change(20).iloc[-1] * 100.0) if len(i_close) >= 21 else 0.0
            mkt_rsi = float(i_curr.get('rsi', 50.0))
            mkt_bb_pct = float(i_curr.get('b_band_pct', 0.5))
            mkt_ret_since_entry = mkt_ret_20d
        else:
            mkt_ret_5d, mkt_ret_20d, mkt_rsi, mkt_bb_pct, mkt_ret_since_entry = 0.0, 0.0, 50.0, 0.5, 0.0

        rel_ret_from_entry = drop_pct - mkt_ret_since_entry

        log_v20, vr5_20 = _compute_liquidity_features_from_df(h_df)
        f_dict = {
            'entry_ai_score': 65.0,
            'days_from_entry': 25.0,
            'stock_rsi': float(curr.get('rsi', 30.0)),
            'stock_bb_pct': float(curr.get('b_band_pct', 0.05)),
            'stock_disparity20': float(curr.get('disparity20', 85.0)),
            'stock_volume_ratio': float(curr.get('volume_ratio', 100.0)),
            'stock_volume_ratio_20d': vr_20d,
            'stock_adx': float(curr.get('adx', 25.0)),
            'stock_minus_di': float(curr.get('minus_di', 25.0)),
            'stock_plus_di': float(curr.get('plus_di', 15.0)),
            'stock_macd_osc': float(curr.get('macd_osc', 0.0)),
            'stock_stoch_k': float(curr.get('stoch_k', 20.0)),
            'stock_ret_5d': stock_ret_5d,
            'stock_ret_20d': stock_ret_20d,
            'stock_volatility_20d': vol_20d,
            'stock_rsi_diff_5d': rsi_diff_5d,
            'mkt_ret_5d': mkt_ret_5d,
            'mkt_ret_20d': mkt_ret_20d,
            'mkt_rsi': mkt_rsi,
            'mkt_bb_pct': mkt_bb_pct,
            'mkt_ret_since_entry': mkt_ret_since_entry,
            'rel_ret_from_entry': rel_ret_from_entry,
            'log_avg_value_20d': log_v20,
            'value_ratio_5_20': vr5_20,
        }
        if fund_index and h_ticker:
            d_ref = today_str or datetime.now().strftime("%Y-%m-%d")
            f_dict.update(_get_pit_fund_feats_safe(fund_index, h_ticker, d_ref))

        feat_vals = [f_dict.get(col, 0.0) for col in feature_cols]
        X_pred = np.array([feat_vals])
        if score_bias != 0.0:
            raw_s = float(model.predict(X_pred, raw_score=True)[0])
            raw_prob = 1.0 / (1.0 + np.exp(-(raw_s + score_bias)))
        else:
            raw_prob = float(model.predict(X_pred)[0])
        return round(float(raw_prob) * 100.0, 1)
    except Exception as e:
        print(f" [WARN] Failed predicting scale-in AI score: {e}")
        return None

def check_and_trim_incomplete_candle(df):
    """
    Check if current time is KST weekday market open hours (09:00 ~ 15:30 KST).
    If so, and the last candle in df represents today's date, remove the incomplete candle to prevent indicator distortion.
    """
    if df is None or len(df) <= 30:
        return df

    utc_now = datetime.datetime.now(datetime.timezone.utc)
    kst_now = utc_now.astimezone(datetime.timezone(datetime.timedelta(hours=9)))

    is_weekday = (kst_now.weekday() < 5)
    is_csat = (kst_now.strftime("%Y-%m-%d") == "2026-11-19")
    market_start = kst_now.replace(hour=10 if is_csat else 9, minute=0, second=0, microsecond=0)
    market_end = kst_now.replace(hour=16 if is_csat else 15, minute=30, second=0, microsecond=0)
    is_market_hours = (market_start <= kst_now <= market_end)

    if is_weekday and is_market_hours:
        today_compact = kst_now.strftime("%Y%m%d")
        last_date_str = ""
        if 'Date' in df.columns:
            last_date_str = str(df['Date'].iloc[-1])
        elif isinstance(df.index, pd.DatetimeIndex):
            last_date_str = df.index[-1].strftime("%Y%m%d")
        else:
            last_date_str = str(df.index[-1])

        last_date_compact = re.sub(r'[^0-9]', '', last_date_str)[:8]
        if last_date_compact == today_compact and len(df) > 30:
            return df.iloc[:-1]

    return df

def _extract_ymd(val, default_year=""):
    """Extract YYYYMMDD string from date/timestamp values (mirrors GAS extractYMD)."""
    if val is None or val == "":
        return ""
    s = str(val).strip()
    if not s:
        return ""
    m = re.search(r'(\d{4})[^\d]+(\d{1,2})[^\d]+(\d{1,2})', s)
    if m:
        return f"{m.group(1)}{m.group(2).zfill(2)}{m.group(3).zfill(2)}"
    m_compact = re.match(r'^(\d{8})', re.sub(r'[^0-9]', '', s))
    if m_compact and len(re.sub(r'[^0-9]', '', s)) >= 8:
        return m_compact.group(1)
    m_short = re.match(r'^(\d{1,2})[^\d]+(\d{1,2})', s)
    if m_short and default_year:
        return f"{default_year}{m_short.group(1).zfill(2)}{m_short.group(2).zfill(2)}"
    return ""


def _clean_float(val):
    """Parse numeric string/value into float, returning None if invalid."""
    if val is None or val == "":
        return None
    if isinstance(val, (int, float, np.integer, np.floating)):
        f = float(val)
        return None if (np.isnan(f) or np.isinf(f)) else f
    cleaned = re.sub(r'[^0-9.-]', '', str(val))
    if not cleaned:
        return None
    try:
        f = float(cleaned)
        return None if (np.isnan(f) or np.isinf(f)) else f
    except ValueError:
        return None


def _norm_sheet_ticker(raw_val):
    if isinstance(raw_val, float) and raw_val.is_integer():
        raw_val = int(raw_val)
    return normalize_stock_ticker(raw_val)


def filter_duplicate_telegram_signals(gas_url, auth_pin, today_ymd, holdings_list, real_buys, scale_in_buys, sell_signals):
    """
    Filter out buy / scale-in / sell signals already recorded in Google Sheets
    using the exact same deduplication rules as GAS (Buy_Candidates & Sell_Signals),
    so Telegram reports match the deduplicated sheet/UI state (including weekends/holidays).
    Must be called BEFORE post_to_google_sheets appends today's new rows.
    """
    if not gas_url or (not real_buys and not scale_in_buys and not sell_signals):
        return real_buys, scale_in_buys, sell_signals

    default_year = today_ymd[:4] if len(today_ymd) >= 4 else ""

    # Map currently active holdings' DateAdded by normalized ticker
    holding_date_added_map = {}
    for h in (holdings_list or []):
        h_tk = _norm_sheet_ticker(h.get("Ticker") or h.get("ticker") or h.get("code") or "")
        h_date = _extract_ymd(
            h.get("DateAdded") or h.get("dateAdded") or h.get("Date") or h.get("date") or "",
            default_year=default_year,
        )
        if h_tk:
            holding_date_added_map[h_tk] = h_date

    filtered_real_buys = list(real_buys)
    filtered_scale_in_buys = list(scale_in_buys)
    filtered_sell_signals = list(sell_signals)

    # 1. Deduplicate Buy & Scale-In signals against existing Buy_Candidates sheet rows
    if real_buys or scale_in_buys:
        try:
            buy_url = f"{gas_url}?action=buy"
            if auth_pin:
                buy_url += f"&pin={auth_pin}"
            resp = requests.get(buy_url, timeout=15)
            if resp.status_code == 200 and resp.json().get("success"):
                existing_buy_rows = resp.json().get("buyCandidates", []) or []

                def is_dup_buy(cand, is_scale_in):
                    cand_tk = _norm_sheet_ticker(cand.get("ticker") or "")
                    cand_close = _clean_float(cand.get("currPrice") if is_scale_in else cand.get("close"))
                    raw_vr = cand.get("volume_ratio") if cand.get("volume_ratio") is not None else cand.get("VolumeRatio")
                    cand_vr = _clean_float(raw_vr)

                    for row in reversed(existing_buy_rows):
                        row_tk = _norm_sheet_ticker(row.get("Ticker") or row.get("ticker") or "")
                        if row_tk != cand_tk:
                            continue
                        row_stage = str(row.get("Stage") or row.get("stage") or row.get("priority") or "")
                        row_ymd = _extract_ymd(row.get("Date") or row.get("date") or "", default_year=default_year)

                        # Scale-in: deduplicate if already recorded during current holding cycle
                        if is_scale_in and "물타기" in row_stage:
                            cur_holding_date = holding_date_added_map.get(cand_tk, "")
                            if not cur_holding_date or not row_ymd or row_ymd >= cur_holding_date:
                                return True

                        # 1) Same-day duplication check
                        if row_ymd and today_ymd and row_ymd == today_ymd:
                            return True

                        # 2) Cross-day identical candle check (weekend/holiday unupdated candle)
                        row_close = _clean_float(row.get("ClosePrice") if row.get("ClosePrice") is not None else row.get("close"))
                        row_vr = _clean_float(row.get("VolumeRatio") if row.get("VolumeRatio") is not None else row.get("volume_ratio"))
                        is_same_close = (row_close is not None and cand_close is not None and row_close > 0 and abs(row_close - cand_close) < 1e-6)
                        is_same_vr = (row_vr is not None and cand_vr is not None and abs(row_vr - cand_vr) < 0.1)
                        if is_same_close and is_same_vr:
                            return True
                    return False

                filtered_real_buys = [c for c in real_buys if not is_dup_buy(c, is_scale_in=False)]
                filtered_scale_in_buys = [sc for sc in scale_in_buys if not is_dup_buy(sc, is_scale_in=True)]

                skipped_buys = len(real_buys) - len(filtered_real_buys)
                skipped_scale = len(scale_in_buys) - len(filtered_scale_in_buys)
                if skipped_buys or skipped_scale:
                    print(f" -> Telegram dedup (Buy_Candidates): skipped {skipped_buys} buy, {skipped_scale} scale-in duplicate(s).")
            else:
                print(f"[WARN] Could not fetch existing Buy_Candidates for Telegram dedup (HTTP {resp.status_code}).")
        except Exception as e:
            print(f"[WARN] Failed Telegram buy/scale-in dedup check: {e}")

    # 2. Deduplicate Sell signals against existing Sell_Signals sheet rows
    if sell_signals:
        try:
            sell_url = f"{gas_url}?action=sell"
            if auth_pin:
                sell_url += f"&pin={auth_pin}"
            resp = requests.get(sell_url, timeout=15)
            if resp.status_code == 200 and resp.json().get("success"):
                existing_sell_rows = resp.json().get("sellSignals", []) or []

                def is_dup_sell(sig):
                    sig_tk = _norm_sheet_ticker(sig.get("ticker") or "")
                    sig_price = _clean_float(sig.get("currPrice"))

                    for row in reversed(existing_sell_rows):
                        row_tk = _norm_sheet_ticker(row.get("Ticker") or row.get("ticker") or "")
                        if row_tk != sig_tk:
                            continue
                        row_ymd = _extract_ymd(row.get("Date") or row.get("date") or "", default_year=default_year)

                        # 1) Same-day duplication check
                        if row_ymd and today_ymd and row_ymd == today_ymd:
                            return True

                        # 2) Cross-day identical price check (weekend/holiday unupdated candle)
                        row_price = _clean_float(row.get("CurrPrice") if row.get("CurrPrice") is not None else row.get("currPrice"))
                        if row_price is not None and sig_price is not None and row_price > 0 and abs(row_price - sig_price) < 1e-6:
                            return True
                    return False

                filtered_sell_signals = [s for s in sell_signals if not is_dup_sell(s)]
                skipped_sells = len(sell_signals) - len(filtered_sell_signals)
                if skipped_sells:
                    print(f" -> Telegram dedup (Sell_Signals): skipped {skipped_sells} sell duplicate(s).")
            else:
                print(f"[WARN] Could not fetch existing Sell_Signals for Telegram dedup (HTTP {resp.status_code}).")
        except Exception as e:
            print(f"[WARN] Failed Telegram sell dedup check: {e}")

    return filtered_real_buys, filtered_scale_in_buys, filtered_sell_signals


def send_telegram_report(today_str, active_slot, real_buys, scale_in_buys, sell_signals, holdings_status, regular_warn_suffix=""):
    """Send daily buy/sell signals and holdings average return summary via Telegram Bot API."""
    bot_token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()

    if not bot_token or not chat_id:
        print("[INFO] TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID not set. Skipping Telegram notification.")
        return False

    def esc(text):
        return html.escape(str(text or ""))

    def fmt_price(val):
        try:
            return f"{int(round(float(val))):,}원"
        except (TypeError, ValueError):
            return "-"

    def fmt_pct(val):
        try:
            return f"{float(val):+.2f}%"
        except (TypeError, ValueError):
            return "0.00%"

    lines = [f"<b>StockSignal Daily</b> · {esc(today_str)}"]
    if active_slot and active_slot.get("name"):
        lines.append(f"<code>{esc(active_slot.get('name'))}</code>")
    lines.append("")

    # 1. Signals Block (Telegram blockquote)
    signal_lines = [f"<b>매수 {len(real_buys)} · 물타기 {len(scale_in_buys)} · 매도 {len(sell_signals)}</b>"]
    has_any_signal = bool(real_buys or scale_in_buys or sell_signals)
    if not has_any_signal:
        signal_lines.append("발생한 신규 신호 없음")
    else:
        for cand in real_buys:
            rank = f"{cand['priority_rank']}위 " if cand.get("priority_rank") else ""
            name = esc(cand.get("name", ""))
            ticker = esc(cand.get("ticker", ""))
            price = fmt_price(cand.get("close"))
            ai_prob = cand.get("ai_prob")
            ai_part = f" · AI {ai_prob}점" if ai_prob is not None else ""
            signal_lines.append("")
            signal_lines.append(f"<b>[매수] {rank}{name}</b> {ticker}")
            signal_lines.append(f"{price}{ai_part}")

        for sc in scale_in_buys:
            name = esc(sc.get("name", ""))
            ticker = esc(sc.get("ticker", ""))
            price = fmt_price(sc.get("currPrice"))
            ret = fmt_pct(sc.get("returnRate"))
            ai_prob = sc.get("ai_prob")
            ai_part = f" · AI {ai_prob}점" if ai_prob is not None else ""
            signal_lines.append("")
            signal_lines.append(f"<b>[물타기] {name}</b> {ticker}")
            signal_lines.append(f"{price} ({ret}){ai_part}")

        for s in sell_signals:
            name = esc(s.get("name", ""))
            ticker = esc(s.get("ticker", ""))
            price = fmt_price(s.get("currPrice"))
            ret = fmt_pct(s.get("returnRate"))
            level = esc(s.get("signalLevel", "매도"))
            signal_lines.append("")
            signal_lines.append(f"<b>[매도] {name}</b> {ticker}")
            signal_lines.append(f"{price} ({ret}) · {level}")

    lines.append("<blockquote>" + "\n".join(signal_lines) + "</blockquote>")
    lines.append("")

    # 2. Holdings Status Block (Telegram blockquote)
    holdings_lines = [f"<b>보유종목 {len(holdings_status)}</b>"]
    if holdings_status:
        valid_returns = []
        for h in holdings_status:
            try:
                valid_returns.append(float(h.get("returnRate", 0.0)))
            except (TypeError, ValueError):
                pass
        avg_ret = sum(valid_returns) / len(valid_returns) if valid_returns else 0.0
        gain_cnt = sum(1 for r in valid_returns if r > 0)
        loss_cnt = sum(1 for r in valid_returns if r < 0)
        flat_cnt = len(valid_returns) - gain_cnt - loss_cnt
        count_summary = f"수익 {gain_cnt} · 손실 {loss_cnt}"
        if flat_cnt > 0:
            count_summary += f" · 보합 {flat_cnt}"
        holdings_lines.append(f"평균 수익률 <b>{avg_ret:+.2f}%</b> ({count_summary})")
    else:
        holdings_lines.append("보유종목 없음")

    lines.append("<blockquote>" + "\n".join(holdings_lines) + "</blockquote>")

    if regular_warn_suffix:
        lines.append("")
        lines.append(f"<i>[주의] {esc(regular_warn_suffix.lstrip(' |⚠️'))}</i>")

    full_text = "\n".join(lines)

    # Split safely if message exceeds Telegram's 4096-character limit
    chunks = []
    current_chunk = []
    current_len = 0
    for line in full_text.split("\n"):
        if current_len + len(line) + 1 > 3900 and current_chunk:
            chunks.append("\n".join(current_chunk))
            current_chunk = [line]
            current_len = len(line)
        else:
            current_chunk.append(line)
            current_len += len(line) + 1
    if current_chunk:
        chunks.append("\n".join(current_chunk))

    api_url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    all_ok = True
    for idx, chunk in enumerate(chunks):
        try:
            res = requests.post(
                api_url,
                json={
                    "chat_id": chat_id,
                    "text": chunk,
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                },
                timeout=15,
            )
            if res.status_code == 200 and res.json().get("ok"):
                print(f" -> Telegram report sent successfully (part {idx + 1}/{len(chunks)}).")
            else:
                all_ok = False
                print(f"[WARN] Telegram API returned status {res.status_code}: {res.text[:200]}")
        except Exception as e:
            all_ok = False
            print(f"[ERROR] Failed to send Telegram report: {e}")

    return all_ok


def post_to_google_sheets(url, action, data):
    """Post screening results to Google Apps Script Web App."""
    pin = os.environ.get("AUTH_PIN", "")
    payload = {"action": action, "pin": pin, **data}

    def clean_obj(obj):
        if isinstance(obj, (float, np.floating)):
            if np.isnan(obj) or np.isinf(obj):
                return None
            return round(float(obj), 2)
        elif isinstance(obj, (int, np.integer)):
            return int(obj)
        elif isinstance(obj, dict):
            return {k: clean_obj(v) for k, v in obj.items()}
        elif isinstance(obj, list):
            return [clean_obj(v) for v in obj]
        return obj

    sanitized_payload = clean_obj(payload)
    try:
        res = requests.post(url, json=sanitized_payload, timeout=45)
        print(f" -> GAS Response [{action}]: Status {res.status_code} | {res.text[:200]}")
    except Exception as e:
        print(f"[ERROR] Failed to post to Google Sheets ({action}): {e}")

if __name__ == "__main__":
    print("[INFO] KOSPI 200 & KOSDAQ 150 Stock Signal Screener Engine Starting...")
    
    utc_now = datetime.datetime.now(datetime.timezone.utc)
    kst_now = utc_now.astimezone(datetime.timezone(datetime.timedelta(hours=9)))
    today_str = kst_now.strftime("%Y-%m-%d")

    # CSAT Exam Day (2026-11-19) Guard: Market closes at 16:30 KST.
    # If triggered before 16:35 KST (e.g. by routine 16:00 triggers), skip early run.
    if today_str == "2026-11-19" and kst_now < kst_now.replace(hour=16, minute=35, second=0, microsecond=0):
        print(f"[INFO] Today ({today_str}) is CSAT Exam Day. Regular market closes at 16:30 KST.")
        print(f"[INFO] Current time is {kst_now.strftime('%H:%M:%S')} KST (before market close at 16:35 KST).")
        print("[INFO] Skipping pre-close run. The official screener run is scheduled for 17:00 KST.")
        sys.exit(0)

    gas_url = os.environ.get("GAS_WEBAPP_URL", "")
    auth_pin = os.environ.get("AUTH_PIN", "").strip()

    # Fetch Active Strategy Slot from GAS
    active_slot = None
    if not gas_url:
        print("[ERROR] GAS_WEBAPP_URL environment variable is not set. Exiting.")
        sys.exit(1)

    try:
        print("[INFO] Fetching active strategy slot from Google Apps Script...")
        strategy_url = f"{gas_url}?action=get_strategy_slots"
        if auth_pin:
            strategy_url += f"&pin={auth_pin}"
        resp = requests.get(strategy_url, timeout=10)
        if resp.status_code == 200:
            slot_data = resp.json()
            if slot_data.get('success'):
                slots = slot_data.get('slots', [])
                active_id = slot_data.get('activeSlotId')
                # Strictly find active slot from Google Sheet
                active_slot = next((s for s in slots if s.get('isActive')), None)
                if not active_slot and active_id is not None:
                    active_slot = next((s for s in slots if s.get('id') == active_id), None)

                if active_slot:
                    print(f" -> Active Strategy Loaded: [Slot {active_slot.get('id')}] {active_slot.get('name')}")
                    if active_slot.get('buyRules'):
                        print(f"    Buy Rules: {len(active_slot['buyRules'])} groups")
                    if active_slot.get('sellRules'):
                        print(f"    Sell Rules: {len(active_slot['sellRules'])} groups")
                else:
                    print("[ERROR] No active strategy designated in Google Sheet (Strategy_Slots). Please activate a strategy in Admin page. Exiting.")
                    sys.exit(1)
            else:
                print(f"[ERROR] GAS failed to retrieve strategy slots: {slot_data.get('message')}. Exiting.")
                sys.exit(1)
        else:
            print(f"[ERROR] GAS returned HTTP {resp.status_code} for strategy slots. Exiting.")
            sys.exit(1)
    except Exception as e:
        print(f"[ERROR] Exception occurred while fetching active strategy slot: {e}. Exiting.")
        sys.exit(1)

    # Pre-fetch User Holdings early to filter out existing holdings from duplicate buy candidates
    holdings_list = []
    held_tickers = set()
    held_names = set()
    if gas_url:
        try:
            req_url = f"{gas_url}?action=holdings"
            if auth_pin:
                req_url += f"&pin={auth_pin}"
            h_res = requests.get(req_url, timeout=15)
            if h_res.status_code == 200:
                res_json = h_res.json()
                if res_json.get("success"):
                    holdings_list = res_json.get("userHoldings", [])
                    for h in holdings_list:
                        t = str(h.get("Ticker") or h.get("ticker") or h.get("code") or "").strip()
                        if t.isdigit():
                            t = t.zfill(6)
                        n = str(h.get("Name") or h.get("name") or "").strip().replace(" ", "")
                        if t and t != "-":
                            held_tickers.add(t)
                        if n:
                            held_names.add(n)
                    print(f" -> Found {len(holdings_list)} user holdings in Google Sheets ({len(held_tickers)} tickers).")
        except Exception as e:
            print(f"[WARN] Failed to pre-fetch holdings: {e}")

    # 1. Fetch KOSPI 200 & KOSDAQ 150 Tickers
    print("[1/4] Fetching KOSPI 200 and KOSDAQ 150 component tickers...")
    kospi_items = get_kospi200_tickers()
    kosdaq_items = get_kosdaq150_tickers()
    print(f" -> Found KOSPI 200: {len(kospi_items)} tickers | KOSDAQ 150: {len(kosdaq_items)} tickers.")

    all_target_items = kospi_items + kosdaq_items

    buy_candidates = []
    kospi_stocks = []
    kosdaq_stocks = []
    end_date = datetime.datetime.now().strftime("%Y%m%d")
    start_date = (datetime.datetime.now() - datetime.timedelta(days=365)).strftime("%Y%m%d")

    stock_df_map = {}

    # 2. Screen Buy Signals across all KOSPI 200 & KOSDAQ 150 (Parallel Execution)
    print("[2/4] Calculating indicators and screening buy signals (Parallel Execution)...")
    
    # Pre-warm historical base candles cache on main thread before spawning worker threads
    get_preloaded_base_candles("069500")
    
    from concurrent.futures import ThreadPoolExecutor, as_completed

    def process_single_stock(item):
        ticker = item['ticker']
        name = item['name']
        market = item.get('market', 'KOSPI200')
        try:
            df = get_ohlcv_data(ticker, start_date, end_date)
            df = check_and_trim_incomplete_candle(df)
            if df is None or len(df) < 30:
                return None
            df = calculate_indicators(df)
            
            clean_ticker = str(ticker).zfill(6)
            
            def sanitize_num(val, default=None, decimals=2):
                if val is None:
                    return default
                try:
                    f = float(val)
                    if np.isnan(f) or np.isinf(f):
                        return default
                    return round(f, decimals) if decimals is not None else f
                except (ValueError, TypeError):
                    return default

            curr_adx = sanitize_num(df['adx'].iloc[-1] if 'adx' in df.columns else None, default=0.0)
            prev_adx = sanitize_num(df['adx'].iloc[-2] if len(df) >= 2 and 'adx' in df.columns else None, default=0.0)
            curr_mdi = sanitize_num(df['minus_di'].iloc[-1] if 'minus_di' in df.columns else None, default=0.0)
            prev_mdi = sanitize_num(df['minus_di'].iloc[-2] if len(df) >= 2 and 'minus_di' in df.columns else None, default=0.0)
            curr_pdi = sanitize_num(df['plus_di'].iloc[-1] if 'plus_di' in df.columns else None, default=0.0)
            prev_pdi = sanitize_num(df['plus_di'].iloc[-2] if len(df) >= 2 and 'plus_di' in df.columns else None, default=0.0)
            curr_rsi = sanitize_num(df['rsi'].iloc[-1] if 'rsi' in df.columns else None, default=0.0)
            prev_rsi = sanitize_num(df['rsi'].iloc[-2] if len(df) >= 2 and 'rsi' in df.columns else None, default=0.0)
            curr_bb_pct = sanitize_num(df['b_band_pct'].iloc[-1] if 'b_band_pct' in df.columns else None, default=0.5)
            prev_bb_pct = sanitize_num(df['b_band_pct'].iloc[-2] if len(df) >= 2 and 'b_band_pct' in df.columns else None, default=0.5)
            curr_macd = sanitize_num(df['macd'].iloc[-1] if 'macd' in df.columns else None, default=0.0)
            prev_macd = sanitize_num(df['macd'].iloc[-2] if len(df) >= 2 and 'macd' in df.columns else None, default=0.0)
            curr_macd_sig = sanitize_num(df['macd_signal'].iloc[-1] if 'macd_signal' in df.columns else None, default=0.0)
            prev_macd_sig = sanitize_num(df['macd_signal'].iloc[-2] if len(df) >= 2 and 'macd_signal' in df.columns else None, default=0.0)
            curr_macd_osc = sanitize_num(df['macd_osc'].iloc[-1] if 'macd_osc' in df.columns else None, default=0.0)
            prev_macd_osc = sanitize_num(df['macd_osc'].iloc[-2] if len(df) >= 2 and 'macd_osc' in df.columns else None, default=0.0)
            curr_stoch_k = sanitize_num(df['stoch_k'].iloc[-1] if 'stoch_k' in df.columns else None, default=50.0)
            prev_stoch_k = sanitize_num(df['stoch_k'].iloc[-2] if len(df) >= 2 and 'stoch_k' in df.columns else None, default=50.0)
            curr_stoch_d = sanitize_num(df['stoch_d'].iloc[-1] if 'stoch_d' in df.columns else None, default=50.0)
            prev_stoch_d = sanitize_num(df['stoch_d'].iloc[-2] if len(df) >= 2 and 'stoch_d' in df.columns else None, default=50.0)
            curr_disparity = sanitize_num(df['disparity20'].iloc[-1] if 'disparity20' in df.columns else None, default=100.0)
            prev_disparity = sanitize_num(df['disparity20'].iloc[-2] if len(df) >= 2 and 'disparity20' in df.columns else None, default=100.0)
            curr_vr = sanitize_num(df['volume_ratio'].iloc[-1] if 'volume_ratio' in df.columns else None, default=100.0)
            prev_vr = sanitize_num(df['volume_ratio'].iloc[-2] if len(df) >= 2 and 'volume_ratio' in df.columns else None, default=100.0)
            curr_close = int(df['종가'].iloc[-1]) if '종가' in df.columns and not np.isnan(df['종가'].iloc[-1]) else 0
            prev_close = int(df['종가'].iloc[-2]) if len(df) >= 2 and '종가' in df.columns and not np.isnan(df['종가'].iloc[-2]) else 0

            is_held = (clean_ticker in held_tickers) or (name.replace(' ', '') in held_names)
            buy_res = evaluate_buy_signal(df, active_slot=active_slot)
            status_text = "관망"
            buy_item = None
            if is_held:
                status_text = "보유중"
                if buy_res:
                    print(f"  ⏭️ [HOLDING EXCLUDED] {name} ({clean_ticker}) is already held in portfolio. Skipping duplicate 1st buy signal.")
            elif buy_res:
                buy_res['ticker'] = clean_ticker
                buy_res['name'] = name
                buy_res['market'] = market
                buy_res['prev_adx'] = prev_adx
                buy_res['prev_minus_di'] = prev_mdi
                buy_item = buy_res
                status_text = buy_res['priority']
            elif evaluate_watch_signal(df, active_slot=active_slot):
                status_text = "관심종목"

            stock_item = {
                "ticker": clean_ticker,
                "name": name,
                "market": market,
                "adx": curr_adx,
                "minus_di": curr_mdi,
                "plus_di": curr_pdi,
                "rsi": curr_rsi,
                "b_band_pct": curr_bb_pct,
                "macd": curr_macd,
                "macd_signal": curr_macd_sig,
                "macd_osc": curr_macd_osc,
                "stoch_k": curr_stoch_k,
                "stoch_d": curr_stoch_d,
                "disparity20": curr_disparity,
                "volume_ratio": curr_vr,
                "close": curr_close,
                "status": status_text,
                "prev_adx": prev_adx,
                "prev_minus_di": prev_mdi,
                "prev_plus_di": prev_pdi,
                "prev_rsi": prev_rsi,
                "prev_b_band_pct": prev_bb_pct,
                "prev_macd": prev_macd,
                "prev_macd_signal": prev_macd_sig,
                "prev_macd_osc": prev_macd_osc,
                "prev_stoch_k": prev_stoch_k,
                "prev_stoch_d": prev_stoch_d,
                "prev_disparity20": prev_disparity,
                "prev_volume_ratio": prev_vr,
                "prev_close": prev_close
            }
            return (clean_ticker, name, market, df, buy_item, stock_item)
        except Exception as e:
            return None

    with ThreadPoolExecutor(max_workers=10) as executor:
        results = list(executor.map(process_single_stock, all_target_items))
        for res in results:
            if res:
                clean_ticker, name, market, df, buy_item, stock_item = res
                stock_df_map[clean_ticker] = (df, name)
                stock_df_map[name.replace(' ', '')] = (df, name)
                if market == "KOSDAQ150":
                    kosdaq_stocks.append(stock_item)
                else:
                    kospi_stocks.append(stock_item)
                if buy_item:
                    buy_candidates.append(buy_item)

    # Ensure Benchmark Indices (069500: KODEX 200, 229200: KODEX 코스닥150) are loaded in stock_df_map for AI relative features
    for idx_ticker, idx_name in [('069500', 'KODEX 200'), ('229200', 'KODEX 코스닥150')]:
        if idx_ticker not in stock_df_map:
            try:
                df_idx = get_ohlcv_data(idx_ticker, start_date, end_date)
                df_idx = check_and_trim_incomplete_candle(df_idx)
                if df_idx is not None and len(df_idx) >= 25:
                    df_idx = calculate_indicators(df_idx)
                    stock_df_map[idx_ticker] = (df_idx, idx_name)
                    print(f" [INFO] Loaded Benchmark Index {idx_name} ({idx_ticker}) for AI Relative Metrics.")
            except Exception as e:
                print(f" [WARN] Failed loading Benchmark Index {idx_ticker}: {e}")

    # Calculate AI Win Probability for all Buy Candidates using pre-trained LightGBM model
    model_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "meta_lgbm_model.pkl")
    if not os.path.exists(model_path):
        model_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "scratch", "meta_lgbm_model.pkl")

    loaded_ai_bundle = None
    if os.path.exists(model_path):
        try:
            import joblib
            loaded_ai_bundle = joblib.load(model_path)
            print(f" [INFO] Loaded AI Meta-Labeling Model from {os.path.basename(model_path)}")
        except Exception as e:
            print(f" [WARN] Failed loading AI model: {e}")

    scale_in_model_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "scale_in_lgbm_model.pkl")
    loaded_scale_in_bundle = None
    if os.path.exists(scale_in_model_path):
        try:
            import joblib
            loaded_scale_in_bundle = joblib.load(scale_in_model_path)
            print(f" [INFO] Loaded Scale-in AI Model from {os.path.basename(scale_in_model_path)}")
        except Exception as e:
            print(f" [WARN] Failed loading Scale-in AI model: {e}")

    opendart_fund_index = _load_opendart_fund_index_safe()
    if opendart_fund_index:
        print(f" [INFO] Loaded OpenDART Point-in-Time Fundamentals ({len(opendart_fund_index)} tickers) for AI scoring.")

    for cand in buy_candidates:
        cand_ticker = cand.get('ticker', '')
        cand_market = cand.get('market', 'KOSPI200')
        cand_df = stock_df_map.get(cand_ticker, (None, ''))[0]
        
        ai_prob = None
        if loaded_ai_bundle and cand_df is not None and len(cand_df) >= 25:
            try:
                model = loaded_ai_bundle['model']
                feature_cols = loaded_ai_bundle['feature_cols']
                
                idx_key = '229200' if cand_market == 'KOSDAQ150' else '069500'
                idx_tuple = stock_df_map.get(idx_key) or stock_df_map.get('KOSPI') or stock_df_map.get('KOSDAQ')
                idx_df = idx_tuple[0] if idx_tuple else None
                
                curr = cand_df.iloc[-1]
                s_close = cand_df['종가'] if '종가' in cand_df.columns else cand_df['close']
                s_ret1 = s_close.pct_change(1).fillna(0)
                
                stock_ret_3d = float(s_close.pct_change(3).iloc[-1] * 100.0) if len(s_close) >= 4 else 0.0
                stock_ret_5d = float(s_close.pct_change(5).iloc[-1] * 100.0) if len(s_close) >= 6 else 0.0
                stock_ret_20d = float(s_close.pct_change(20).iloc[-1] * 100.0) if len(s_close) >= 21 else 0.0
                stock_volatility = float(s_ret1.rolling(20, min_periods=5).std().iloc[-1] * 100.0) if len(s_ret1) >= 5 else 1.0
                stock_rsi_slope_5d = float(cand_df['rsi'].diff(5).iloc[-1]) if 'rsi' in cand_df.columns and len(cand_df) >= 6 else 0.0
                stock_disp_slope_5d = float(cand_df['disparity20'].diff(5).iloc[-1]) if 'disparity20' in cand_df.columns and len(cand_df) >= 6 else 0.0
                
                if idx_df is not None and len(idx_df) > 0:
                    i_curr = idx_df.iloc[-1]
                    i_close = idx_df['종가'] if '종가' in idx_df.columns else idx_df['close']
                    i_ret1 = i_close.pct_change(1).fillna(0)
                    idx_rsi = float(i_curr.get('rsi', 50.0))
                    idx_bb_pct = float(i_curr.get('b_band_pct', 0.5))
                    idx_disparity20 = float(i_curr.get('disparity20', 100.0))
                    idx_adx = float(i_curr.get('adx', 20.0))
                    idx_minus_di = float(i_curr.get('minus_di', 20.0))
                    idx_plus_di = float(i_curr.get('plus_di', 20.0))
                    idx_macd_osc = float(i_curr.get('macd_osc', 0.0))
                    idx_ret_3d = float(i_close.pct_change(3).iloc[-1] * 100.0) if len(i_close) >= 4 else 0.0
                    idx_ret_5d = float(i_close.pct_change(5).iloc[-1] * 100.0) if len(i_close) >= 6 else 0.0
                    idx_ret_20d = float(i_close.pct_change(20).iloc[-1] * 100.0) if len(i_close) >= 21 else 0.0
                    idx_volatility = float(i_ret1.rolling(20, min_periods=5).std().iloc[-1] * 100.0) if len(i_ret1) >= 5 else 1.0
                else:
                    idx_rsi, idx_bb_pct, idx_disparity20, idx_adx = 50.0, 0.5, 100.0, 20.0
                    idx_minus_di, idx_plus_di, idx_macd_osc = 20.0, 20.0, 0.0
                    idx_ret_3d, idx_ret_5d, idx_ret_20d, idx_volatility = 0.0, 0.0, 0.0, 1.0
                
                log_v20, vr5_20 = _compute_liquidity_features_from_df(cand_df)
                s_rsi = float(curr.get('rsi', 50.0))
                s_bb = float(curr.get('b_band_pct', 0.5))
                s_vr = float(curr.get('volume_ratio', 100.0))
                s_disp = float(curr.get('disparity20', 100.0))
                g1_flag = (s_rsi <= 24.0 and s_bb <= 0.05 and s_vr >= 100.0 and s_disp <= 95.0)

                f_dict = {
                    'stock_rsi': s_rsi,
                    'stock_bb_pct': s_bb,
                    'stock_bb_width': float(curr.get('bb_width', 0.1)),
                    'stock_disparity20': s_disp,
                    'stock_volume_ratio': s_vr,
                    'stock_adx': float(curr.get('adx', 20.0)),
                    'stock_minus_di': float(curr.get('minus_di', 20.0)),
                    'stock_plus_di': float(curr.get('plus_di', 20.0)),
                    'stock_macd_osc': float(curr.get('macd_osc', 0.0)),
                    'stock_stoch_k': float(curr.get('stoch_k', 50.0)),
                    'stock_stoch_d': float(curr.get('stoch_d', 50.0)),
                    'stock_ret_3d': stock_ret_3d,
                    'stock_ret_5d': stock_ret_5d,
                    'stock_ret_20d': stock_ret_20d,
                    'stock_volatility_20d': stock_volatility,
                    'stock_rsi_slope_5d': stock_rsi_slope_5d,
                    'stock_disp_slope_5d': stock_disp_slope_5d,
                    'idx_rsi': idx_rsi,
                    'idx_bb_pct': idx_bb_pct,
                    'idx_disparity20': idx_disparity20,
                    'idx_adx': idx_adx,
                    'idx_minus_di': idx_minus_di,
                    'idx_plus_di': idx_plus_di,
                    'idx_macd_osc': idx_macd_osc,
                    'idx_ret_3d': idx_ret_3d,
                    'idx_ret_5d': idx_ret_5d,
                    'idx_ret_20d': idx_ret_20d,
                    'idx_volatility_20d': idx_volatility,
                    'rel_ret_5d': stock_ret_5d - idx_ret_5d,
                    'rel_ret_20d': stock_ret_20d - idx_ret_20d,
                    'rel_rsi': s_rsi - idx_rsi,
                    'rel_disparity': s_disp - idx_disparity20,
                    'concurrent_signals_count': float(len(buy_candidates)),
                    'trigger_group': 1.0 if g1_flag else 2.0,
                    'log_avg_value_20d': log_v20,
                    'value_ratio_5_20': vr5_20,
                }
                if opendart_fund_index:
                    f_dict.update(_get_pit_fund_feats_safe(opendart_fund_index, cand_ticker, today_str))

                feat_vals = [f_dict.get(col, 0.0) for col in feature_cols]
                X_pred = np.array([feat_vals])
                score_bias = float(loaded_ai_bundle.get('score_bias', 0.0))
                if score_bias != 0.0:
                    raw_s = float(model.predict(X_pred, raw_score=True)[0])
                    raw_prob = 1.0 / (1.0 + np.exp(-(raw_s + score_bias)))
                else:
                    raw_prob = float(model.predict(X_pred)[0])
                ai_prob = round(float(raw_prob) * 100.0, 1)
            except Exception as e:
                ai_prob = None
        
        cand['ai_prob'] = ai_prob
        prob_str = f" | AI 점수: {ai_prob}점" if ai_prob is not None else ""
        print(f"  🔥 [BUY SIGNAL] [{cand_market}] {cand['name']} ({cand['ticker']}) - {cand['priority']}{prob_str} | ADX: {cand['adx']} | RSI: {cand['rsi']}")

    # Sort buy candidates based on active strategy priority indicator
    priority_ind = active_slot.get('priorityIndicator', '') if active_slot else ''
    priority_ord = active_slot.get('priorityOrder', 'DESC') if active_slot else 'DESC'

    # Separate real buy signals from watchlist items (관심종목)
    real_buys = [c for c in buy_candidates if '관심종목' not in str(c.get('priority', '')) and '관심종목' not in str(c.get('stage', '')) and '진입대기' not in str(c.get('stage', ''))]
    watch_items = [c for c in buy_candidates if c not in real_buys]

    if priority_ind:
        def get_sort_value(cand):
            val = cand.get(priority_ind)
            if val is None:
                if priority_ind.lower() in ['ai_prob', 'ai_win_prob', 'aiprob', 'ai_score']:
                    val = cand.get('ai_prob')
                elif priority_ind.lower() in ['bb_pct', 'b_band_pct', 'bb']:
                    val = cand.get('bb_pct') or cand.get('b_band_pct')
                elif priority_ind.lower() in ['disparity20', 'disparity']:
                    val = cand.get('disparity20')
            if val is None:
                return -999999 if priority_ord == 'DESC' else 999999
            try:
                return float(val)
            except (ValueError, TypeError):
                return -999999 if priority_ord == 'DESC' else 999999

        reverse_sort = (priority_ord == 'DESC')
        real_buys.sort(key=get_sort_value, reverse=reverse_sort)

        # Assign priority rank (1-indexed) only to real buy signals
        for idx, cand in enumerate(real_buys):
            cand['priority_rank'] = idx + 1
            cand['score'] = idx + 1  # Map to score for compatibility
    else:
        # If no priority indicator is selected, do not assign rankings
        for cand in real_buys:
            cand['priority_rank'] = None
            cand['score'] = 9999

    for cand in watch_items:
        cand['priority_rank'] = None
        cand['score'] = 9999

    buy_candidates = real_buys + watch_items

    print(f" -> Found {len(buy_candidates)} buy candidate stocks across KOSPI 200 & KOSDAQ 150.")
    print(f" -> Calculated indicators for KOSPI 200 ({len(kospi_stocks)}) and KOSDAQ 150 ({len(kosdaq_stocks)}).")

    # 3. Check Sell Signals, Scale-in Buys & Monitor Indicators for User Holdings
    holdings_status = []
    sell_signals = []
    scale_in_buys = []

    if gas_url:
        print("[3/4] Evaluating Indicators & Sell Signals for User Holdings...")
        try:
            req_url = f"{gas_url}?action=holdings"
            if auth_pin:
                req_url += f"&pin={auth_pin}"
            h_res = requests.get(req_url, timeout=15)
            print(f" -> Fetch Holdings Response: Status {h_res.status_code} | {h_res.text[:150]}")

            if h_res.status_code == 200:
                res_json = h_res.json()
                if res_json.get("success"):
                    holdings_list = res_json.get("userHoldings", [])
                    print(f" -> Found {len(holdings_list)} user holdings to evaluate.")
                    for h in holdings_list:
                        h_ticker = str(h.get("Ticker") or h.get("ticker") or h.get("code") or "").strip()
                        h_name = str(h.get("Name") or h.get("name") or "").strip()
                        h_price = float(h.get("BuyPrice") or h.get("buyPrice", 0))
                        
                        # Pad numeric ticker to 6 digits (e.g. "16360" -> "016360")
                        if h_ticker.isdigit():
                            h_ticker = h_ticker.zfill(6)

                        # Lookup cached DataFrame by ticker or name
                        h_df = None
                        matched_name = h_name
                        matched_ticker = h_ticker

                        if h_ticker in stock_df_map:
                            h_df, matched_name = stock_df_map[h_ticker]
                        elif h_name.replace(' ', '') in stock_df_map:
                            h_df, matched_name = stock_df_map[h_name.replace(' ', '')]
                        else:
                            # Search through items
                            for item in all_target_items:
                                i_name = str(item.get('name', '')).strip()
                                i_ticker = str(item.get('ticker', '')).strip().zfill(6)
                                if i_name == h_ticker or i_name == h_name or i_ticker == h_ticker or i_name.replace(' ', '') == h_name.replace(' ', ''):
                                    matched_ticker = i_ticker
                                    matched_name = i_name
                                    if matched_ticker in stock_df_map:
                                        h_df, matched_name = stock_df_map[matched_ticker]
                                    break
                        
                        if h_df is None:
                            # Fallback fetch only if stock is non-KOSPI200 holding
                            norm_tk = normalize_stock_ticker(matched_ticker)
                            if is_stock_ticker(norm_tk):
                                matched_ticker = norm_tk
                                h_df = get_ohlcv_data(matched_ticker, start_date, end_date)
                                h_df = check_and_trim_incomplete_candle(h_df)
                                if h_df is not None and len(h_df) >= 30:
                                    h_df = calculate_indicators(h_df)
                        
                        if h_df is None or len(h_df) < 30:
                            print(f"  [WARN] Insufficient candle data for holding: {h_name} ({h_ticker})")
                            continue

                        sell_res = evaluate_sell_signal(h_df, h_price, active_slot=active_slot)
                        if sell_res:
                            sell_res["ticker"] = matched_ticker if is_stock_ticker(matched_ticker) else h_ticker
                            sell_res["name"] = matched_name if matched_name else h_name
                            holdings_status.append(sell_res)
                            if sell_res.get("isAlert"):
                                if sell_res["signalLevel"] == "물타기매수":
                                    scale_score = predict_scale_in_ai_score(
                                        h_df, h_price, stock_df_map, loaded_scale_in_bundle,
                                        h_ticker=sell_res["ticker"], today_str=today_str, fund_index=opendart_fund_index
                                    )
                                    sell_res["ai_prob"] = scale_score
                                    prob_str = f" | 물타기 AI 점수: {scale_score}점" if scale_score is not None else ""
                                    print(f"  [SCALE-IN BUY] {sell_res['name']} ({sell_res['ticker']}) - {sell_res['signalLevel']}{prob_str} | {sell_res['details']}")
                                    scale_in_buys.append(sell_res)
                                else:
                                    sell_signals.append(sell_res)
                                    print(f"  [SELL ALERT] {sell_res['name']} ({sell_res['ticker']}) - {sell_res['signalLevel']} | {sell_res['details']}")
                            else:
                                print(f"  [HOLDING MONITOR] {sell_res['name']} ({sell_res['ticker']}) - 관망 (ADX: {sell_res['adx']}, 수익률: {sell_res['returnRate']}%)")
                else:
                    print(f"[WARN] GAS returned error when fetching holdings: {res_json.get('message')}")
            else:
                print(f"[WARN] GAS returned HTTP {h_res.status_code} for holdings fetch.")
        except Exception as e:
            print(f"[ERROR] Failed evaluating sell signals: {e}")

    # Append any scale-in buy signals to buy_candidates so they are recorded in Buy_Candidates sheet
    for sc in scale_in_buys:
        buy_candidates.append({
            "ticker": sc["ticker"],
            "name": sc["name"],
            "priority": "물타기",
            "adx": sc["adx"],
            "prev_adx": sc["prev_adx"],
            "minus_di": sc["minus_di"],
            "prev_minus_di": sc["prev_minus_di"],
            "plus_di": sc["plus_di"],
            "rsi": sc["rsi"],
            "b_band_pct": sc["b_band_pct"],
            "disparity20": sc.get("disparity20", 100.0),
            "volume_ratio": sc["volume_ratio"],
            "close": sc["currPrice"],
            "ai_prob": sc.get("ai_prob"),
            "stage": "물타기매수",
            "details": sc["details"]
        })

    # Deduplicate signals for Telegram against existing Google Sheets rows BEFORE appending today's rows
    today_ymd = kst_now.strftime("%Y%m%d")
    tg_real_buys, tg_scale_in_buys, tg_sell_signals = filter_duplicate_telegram_signals(
        gas_url=gas_url,
        auth_pin=auth_pin,
        today_ymd=today_ymd,
        holdings_list=holdings_list,
        real_buys=real_buys,
        scale_in_buys=scale_in_buys,
        sell_signals=sell_signals,
    )

    # 4. Post to Google Sheets API
    missing_reg_list = sorted(_MISSING_REGULAR_TICKERS)
    regular_warn_suffix = ""
    if 0 < len(missing_reg_list) < 300:
        sample_str = ", ".join(missing_reg_list[:10]) + ("..." if len(missing_reg_list) > 10 else "")
        print(f"[WARN] 정규장(분봉/KRX) 미확보 {len(missing_reg_list)}종목 (일반 일봉 대체 안 함): {sample_str}")
        regular_warn_suffix = f" | ⚠️정규장 미확보 {len(missing_reg_list)}건({sample_str})"

    if gas_url:
        print("[4/4] Posting screening results to Google Sheets...")
        strategy_desc = f" [{active_slot.get('name')}]" if active_slot else ""
        log_payload = {
            "status": "WARN" if regular_warn_suffix else "SUCCESS",
            "scanned": len(all_target_items),
            "count": len(buy_candidates),
            "message": f"KOSPI 200 ({len(kospi_items)}개), KOSDAQ 150 ({len(kosdaq_items)}개) 종목 검사 완료{strategy_desc} (매수 신호: {len(buy_candidates)}개, 물타기: {len(scale_in_buys)}개){regular_warn_suffix}"
        }
        post_to_google_sheets(gas_url, "update_buy_candidates", {
            "candidates": buy_candidates,
            "kospi_stocks": kospi_stocks,
            "kosdaq_stocks": kosdaq_stocks,
            "all_stocks": kospi_stocks,
            "log": log_payload
        })

        if holdings_status:
            print(f" -> Posting {len(holdings_status)} holdings status metrics to Google Sheets...")
            post_to_google_sheets(gas_url, "update_holdings_status", {"holdings_status": holdings_status})
        else:
            print(" -> No active holdings status metrics to update.")

        if sell_signals:
            post_to_google_sheets(gas_url, "update_sell_signals", {"signals": sell_signals})
        else:
            print(" -> No sell alert signals detected for current holdings.")
    else:
        print("[WARN] GAS_WEBAPP_URL environment variable is not set.")

    # 5. Send Daily Telegram Report
    print("[5/5] Sending Daily Telegram Summary Report...")
    send_telegram_report(
        today_str=today_str,
        active_slot=active_slot,
        real_buys=tg_real_buys,
        scale_in_buys=tg_scale_in_buys,
        sell_signals=tg_sell_signals,
        holdings_status=holdings_status,
        regular_warn_suffix=regular_warn_suffix,
    )

    print("[INFO] Screener Execution Completed.")
