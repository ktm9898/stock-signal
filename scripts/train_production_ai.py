"""
Production AI Model Trainer & In-Browser JS Runtime Exporter
(Hybrid Alpha Strategy — Full 11-Year 2016~2026 Survivorship-Bias-Free 737 Constituents
 + OpenDART Point-in-Time Fundamentals + 60-Point Logit-Shift Calibration)

Outputs:
  1. data/meta_lgbm_model.pkl        (Buy Signal AI — 46 features, D: quick_win, bias=-0.441833)
  2. data/meta_lgbm_runtime.js       (In-browser JS runtime for admin.html backtester)
  3. data/scale_in_lgbm_model.pkl    (Scale-in -20% AI — 34 features, weighted target, bias=+0.204794)
  4. scale_in_model.js               (In-browser JS runtime for index.html dashboard)
"""

import datetime
import json
import math
import os
import sys
import warnings

import joblib
import lightgbm as lgb
import numpy as np

warnings.filterwarnings("ignore")

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from scripts.ai_feature_engine import (
    DATA_DIR,
    FUND_AND_LIQ_FEATURES,
    TECH_BUY_FEATURES,
    TECH_SCALEIN_FEATURES,
    extract_hybrid_alpha_datasets,
    load_all_ohlcv_series,
    load_constituent_history,
    load_opendart_fundamentals,
)
from scripts.train_and_compare_ai import BUY_PARAMS, SCALEIN_PARAMS, _to_matrix


def _logit(p):
    return math.log(p / (1.0 - p))


BUY_SCORE_BIAS = round(_logit(0.60) - _logit(0.70), 6)       # -0.441833 (raw 70 -> 60)
SCALEIN_SCORE_BIAS = round(_logit(0.60) - _logit(0.55), 6)   # +0.204794 (raw 55 -> 60)


def _compress_tree(node):
    if "leaf_value" in node:
        return round(float(node["leaf_value"]), 6)
    return [
        int(node["split_feature"]),
        round(float(node["threshold"]), 6),
        _compress_tree(node["left_child"]),
        _compress_tree(node["right_child"]),
    ]


def _dump_compressed_trees(model):
    dumped = model.dump_model()
    return [_compress_tree(t["tree_structure"]) for t in dumped["tree_info"]]


JS_PIT_FUND_HELPER = r"""
  let _FUND_INDEX = null;

  function setFundamentalsHistory(rawJson) {
    if (!rawJson || !rawJson.items) return;
    const idx = {};
    const items = rawJson.items;
    const keys = Object.keys(items);
    for (let i = 0; i < keys.length; i++) {
      const tk = keys[i];
      const repsRaw = (items[tk] && items[tk].reports) ? items[tk].reports : [];
      const reps = repsRaw.filter(r => r && r.rd).slice().sort((a, b) => {
        if (a.rd !== b.rd) return a.rd < b.rd ? -1 : 1;
        if (a.y !== b.y) return a.y - b.y;
        return a.q - b.q;
      });
      const byYq = {};
      for (let j = 0; j < reps.length; j++) {
        byYq[reps[j].y + '_' + reps[j].q] = reps[j];
      }
      idx[tk] = { reps, byYq };
    }
    _FUND_INDEX = idx;
  }

  function _clip(val, lo, hi, defVal) {
    if (val === undefined || val === null || isNaN(val) || !isFinite(val)) return defVal;
    return Math.max(lo, Math.min(hi, Number(val)));
  }

  function computePitFundamentalFeatures(ticker, dateStr) {
    const def = {
      fund_has_data: 0.0,
      fund_op_margin: 0.0,
      fund_net_margin: 0.0,
      fund_roe: 0.0,
      fund_roa: 0.0,
      fund_debt_ratio: 100.0,
      fund_is_profitable: 1.0,
      fund_rev_yoy: 0.0,
      fund_op_yoy: 0.0,
      fund_log_equity: 7.0
    };
    if (!_FUND_INDEX || !ticker || !dateStr) return def;
    const tk = String(ticker).trim().toUpperCase().padStart(6, '0');
    const entry = _FUND_INDEX[tk];
    if (!entry || !entry.reps.length) return def;

    const reps = entry.reps;
    // Binary search for strictly earlier rd < dateStr
    let lo = 0, hi = reps.length;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (reps[mid].rd < dateStr) lo = mid + 1;
      else hi = mid;
    }
    if (lo <= 0) return def;

    const latest = reps[lo - 1];
    const y = latest.y, q = latest.q;
    const rev = latest.rev, op = latest.op, ni = latest.ni;
    const ast = latest.ast, lia = latest.lia, eq = latest.eq;
    const annFactor = (q >= 1 && q <= 4) ? (4.0 / q) : 1.0;

    const opMargin = (op !== undefined && rev !== undefined && Math.abs(rev) > 1.0) ? (op / rev * 100.0) : 0.0;
    const netMargin = (ni !== undefined && rev !== undefined && Math.abs(rev) > 1.0) ? (ni / rev * 100.0) : 0.0;
    const roe = (ni !== undefined && eq !== undefined && eq > 1.0) ? ((ni * annFactor) / eq * 100.0) : 0.0;
    const roa = (ni !== undefined && ast !== undefined && ast > 1.0) ? ((ni * annFactor) / ast * 100.0) : 0.0;
    const debtRatio = (lia !== undefined && eq !== undefined && eq > 1.0)
      ? (lia / eq * 100.0)
      : ((eq !== undefined && eq <= 0) ? 500.0 : 100.0);

    let prof = 0.0;
    if (op !== undefined && op > 0) prof += 1.0;
    if (ni !== undefined && ni > 0) prof += 1.0;

    const prevRep = entry.byYq[(y - 1) + '_' + q];
    let revYoy = 0.0, opYoy = 0.0;
    if (prevRep && prevRep.rd && prevRep.rd < dateStr) {
      if (rev !== undefined && prevRep.rev !== undefined && Math.abs(prevRep.rev) > 1.0) {
        revYoy = (rev - prevRep.rev) / Math.abs(prevRep.rev) * 100.0;
      }
      if (op !== undefined && prevRep.op !== undefined && Math.abs(prevRep.op) > 1.0) {
        opYoy = (op - prevRep.op) / Math.abs(prevRep.op) * 100.0;
      }
    }

    const logEq = (eq !== undefined) ? Math.log1p(Math.max(eq, 0.0)) : 7.0;

    return {
      fund_has_data: 1.0,
      fund_op_margin: _clip(opMargin, -100.0, 100.0, 0.0),
      fund_net_margin: _clip(netMargin, -100.0, 100.0, 0.0),
      fund_roe: _clip(roe, -100.0, 100.0, 0.0),
      fund_roa: _clip(roa, -50.0, 50.0, 0.0),
      fund_debt_ratio: _clip(debtRatio, 0.0, 1000.0, 100.0),
      fund_is_profitable: prof,
      fund_rev_yoy: _clip(revYoy, -100.0, 300.0, 0.0),
      fund_op_yoy: _clip(opYoy, -200.0, 500.0, 0.0),
      fund_log_equity: _clip(logEq, 0.0, 18.0, 7.0)
    };
  }
"""


def export_buy_runtime_js(model, feature_cols, score_bias, out_path):
    trees_json = json.dumps(_dump_compressed_trees(model), separators=(",", ":"))
    cols_json = json.dumps(feature_cols, separators=(",", ":"))

    js = f"""/**
 * LightGBM Meta-Labeling Buy AI Runtime (In-Browser Execution)
 * Auto-generated from data/meta_lgbm_model.pkl ({model.num_trees()} Trees, {len(feature_cols)} Features)
 * Includes OpenDART Point-in-Time Fundamentals + 60-Point Logit-Shift Calibration (bias={score_bias}).
 */

(function(global) {{
  'use strict';

  const FEATURE_COLS = {cols_json};
  const TREES = {trees_json};
  const SCORE_BIAS = {score_bias};
{JS_PIT_FUND_HELPER}
  function evalNode(node, x) {{
    if (typeof node === 'number') return node;
    return x[node[0]] <= node[1] ? evalNode(node[2], x) : evalNode(node[3], x);
  }}

  function predictProbFromFeatures(featureVector) {{
    let rawSum = 0.0;
    for (let i = 0; i < TREES.length; i++) {{
      rawSum += evalNode(TREES[i], featureVector);
    }}
    const prob = 1.0 / (1.0 + Math.exp(-(rawSum + SCORE_BIAS)));
    return Math.round(prob * 1000) / 10;
  }}

  function calculateHistoricalStats(rows, currIdx) {{
    const curr = rows[currIdx];
    const close = Number(curr.close || 0);

    const close3 = currIdx >= 3 ? Number(rows[currIdx - 3].close || close) : close;
    const close5 = currIdx >= 5 ? Number(rows[currIdx - 5].close || close) : close;
    const close20 = currIdx >= 20 ? Number(rows[currIdx - 20].close || close) : close;

    const ret3d = close3 > 0 ? ((close - close3) / close3) * 100.0 : 0.0;
    const ret5d = close5 > 0 ? ((close - close5) / close5) * 100.0 : 0.0;
    const ret20d = close20 > 0 ? ((close - close20) / close20) * 100.0 : 0.0;

    let volatility20d = 1.0;
    if (currIdx >= 5) {{
      const returns = [];
      const start = Math.max(1, currIdx - 19);
      for (let j = start; j <= currIdx; j++) {{
        const prevC = Number(rows[j - 1].close || 0);
        const thisC = Number(rows[j].close || 0);
        if (prevC > 0) returns.push((thisC - prevC) / prevC);
      }}
      if (returns.length >= 4) {{
        const mean = returns.reduce((a, b) => a + b, 0) / returns.length;
        const variance = returns.reduce((a, b) => a + Math.pow(b - mean, 2), 0) / (returns.length - 1);
        volatility20d = Math.sqrt(Math.max(0, variance)) * 100.0;
      }}
    }}

    const rsi5 = currIdx >= 5 && rows[currIdx - 5].rsi !== undefined ? Number(rows[currIdx - 5].rsi) : Number(curr.rsi || 50);
    const disp5 = currIdx >= 5 && rows[currIdx - 5].disparity20 !== undefined ? Number(rows[currIdx - 5].disparity20) : Number(curr.disparity20 || 100);
    const rsiSlope5d = Number(curr.rsi || 50) - rsi5;
    const dispSlope5d = Number(curr.disparity20 || 100) - disp5;

    let logAvgValue20d = 0.0;
    let valueRatio5_20 = 1.0;
    if (currIdx >= 19) {{
      let sum20 = 0.0, sum5 = 0.0;
      for (let j = currIdx - 19; j <= currIdx; j++) {{
        const vEok = (Number(rows[j].close || 0) * Number(rows[j].volume || 0)) / 1e8;
        sum20 += vEok;
        if (j >= currIdx - 4) sum5 += vEok;
      }}
      const avg20 = sum20 / 20.0;
      const avg5 = sum5 / 5.0;
      logAvgValue20d = Math.log1p(Math.max(avg20, 0.0));
      if (avg20 > 0.01) valueRatio5_20 = _clip(avg5 / avg20, 0.0, 10.0, 1.0);
    }} else if (currIdx >= 4) {{
      let sum5 = 0.0;
      for (let j = currIdx - 4; j <= currIdx; j++) {{
        sum5 += (Number(rows[j].close || 0) * Number(rows[j].volume || 0)) / 1e8;
      }}
      logAvgValue20d = Math.log1p(Math.max(sum5 / 5.0, 0.0));
    }}

    return {{ ret3d, ret5d, ret20d, volatility20d, rsiSlope5d, dispSlope5d, logAvgValue20d, valueRatio5_20 }};
  }}

  function computeLGBMAiScore(stock, rowIdx, indexRows, concurrentCount) {{
    if (!stock || !stock.rows || rowIdx < 0 || rowIdx >= stock.rows.length) return 50.0;

    const curr = stock.rows[rowIdx];
    const histRows = stock.allRows || stock.rows;
    const histIdx = stock.allRows ? histRows.findIndex(r => r.date === curr.date) : rowIdx;
    const effIdx = histIdx >= 0 ? histIdx : rowIdx;
    const sStats = calculateHistoricalStats(histRows, effIdx);

    let iCurr = null;
    let iStats = {{ ret3d: 0.0, ret5d: 0.0, ret20d: 0.0, volatility20d: 1.0 }};
    if (indexRows && indexRows.length > 0) {{
      const currDate = curr.date;
      const iIdx = indexRows.findIndex(r => r.date === currDate);
      if (iIdx >= 0) {{
        iCurr = indexRows[iIdx];
        iStats = calculateHistoricalStats(indexRows, iIdx);
      }}
    }}

    const stockRsi = Number(curr.rsi !== undefined ? curr.rsi : 50.0);
    const stockBbPct = Number(curr.bb_pct !== undefined ? curr.bb_pct : (curr.b_band_pct !== undefined ? curr.b_band_pct : 0.5));
    const stockBbWidth = Number(curr.bb_width !== undefined ? curr.bb_width : 0.1);
    const stockDisp = Number(curr.disparity20 !== undefined ? curr.disparity20 : 100.0);
    const stockVr = Number(curr.volume_ratio !== undefined ? curr.volume_ratio : 100.0);
    const stockAdx = Number(curr.adx !== undefined ? curr.adx : 20.0);
    const stockMinusDi = Number(curr.minus_di !== undefined ? curr.minus_di : 20.0);
    const stockPlusDi = Number(curr.plus_di !== undefined ? curr.plus_di : 20.0);
    const stockMacdOsc = Number(curr.macd_osc !== undefined ? curr.macd_osc : 0.0);
    const stockStochK = Number(curr.stoch_k !== undefined ? curr.stoch_k : 50.0);
    const stockStochD = Number(curr.stoch_d !== undefined ? curr.stoch_d : stockStochK);

    const idxRsi = iCurr ? Number(iCurr.rsi !== undefined ? iCurr.rsi : 50.0) : 50.0;
    const idxBbPct = iCurr ? Number(iCurr.bb_pct !== undefined ? iCurr.bb_pct : (iCurr.b_band_pct !== undefined ? iCurr.b_band_pct : 0.5)) : 0.5;
    const idxDisp = iCurr ? Number(iCurr.disparity20 !== undefined ? iCurr.disparity20 : 100.0) : 100.0;
    const idxAdx = iCurr ? Number(iCurr.adx !== undefined ? iCurr.adx : 20.0) : 20.0;
    const idxMinusDi = iCurr ? Number(iCurr.minus_di !== undefined ? iCurr.minus_di : 20.0) : 20.0;
    const idxPlusDi = iCurr ? Number(iCurr.plus_di !== undefined ? iCurr.plus_di : 20.0) : 20.0;
    const idxMacdOsc = iCurr ? Number(iCurr.macd_osc !== undefined ? iCurr.macd_osc : 0.0) : 0.0;

    // Trigger group detection (Group 1 oversold vs Group 2 trend reversal)
    const g1 = (stockRsi <= 24.0 && stockBbPct <= 0.05 && stockVr >= 100.0 && stockDisp <= 95.0);
    const triggerGroup = g1 ? 1.0 : 2.0;

    const pitFund = computePitFundamentalFeatures(stock.ticker, curr.date);

    const fDict = Object.assign({{
      'stock_rsi': stockRsi,
      'stock_bb_pct': stockBbPct,
      'stock_bb_width': stockBbWidth,
      'stock_disparity20': stockDisp,
      'stock_volume_ratio': stockVr,
      'stock_adx': stockAdx,
      'stock_minus_di': stockMinusDi,
      'stock_plus_di': stockPlusDi,
      'stock_macd_osc': stockMacdOsc,
      'stock_stoch_k': stockStochK,
      'stock_stoch_d': stockStochD,
      'stock_ret_3d': sStats.ret3d,
      'stock_ret_5d': sStats.ret5d,
      'stock_ret_20d': sStats.ret20d,
      'stock_volatility_20d': sStats.volatility20d,
      'stock_rsi_slope_5d': sStats.rsiSlope5d,
      'stock_disp_slope_5d': sStats.dispSlope5d,
      'idx_rsi': idxRsi,
      'idx_bb_pct': idxBbPct,
      'idx_disparity20': idxDisp,
      'idx_adx': idxAdx,
      'idx_minus_di': idxMinusDi,
      'idx_plus_di': idxPlusDi,
      'idx_macd_osc': idxMacdOsc,
      'idx_ret_3d': iStats.ret3d,
      'idx_ret_5d': iStats.ret5d,
      'idx_ret_20d': iStats.ret20d,
      'idx_volatility_20d': iStats.volatility20d,
      'rel_ret_5d': sStats.ret5d - iStats.ret5d,
      'rel_ret_20d': sStats.ret20d - iStats.ret20d,
      'rel_rsi': stockRsi - idxRsi,
      'rel_disparity': stockDisp - idxDisp,
      'concurrent_signals_count': Number(concurrentCount || 1.0),
      'trigger_group': triggerGroup,
      'log_avg_value_20d': sStats.logAvgValue20d,
      'value_ratio_5_20': sStats.valueRatio5_20
    }}, pitFund);

    const featureVector = new Float64Array(FEATURE_COLS.length);
    for (let f = 0; f < FEATURE_COLS.length; f++) {{
      const val = fDict[FEATURE_COLS[f]];
      featureVector[f] = (val !== undefined && !isNaN(val)) ? val : 0.0;
    }}
    return predictProbFromFeatures(featureVector);
  }}

  const metaObj = {{
    computeScore: computeLGBMAiScore,
    predictFromVector: predictProbFromFeatures,
    setFundamentalsHistory: setFundamentalsHistory,
    computePitFundamentals: computePitFundamentalFeatures,
    featureCols: FEATURE_COLS,
    scoreBias: SCORE_BIAS
  }};

  if (typeof window !== 'undefined') window.LGBMMetaModel = metaObj;
  if (typeof global !== 'undefined') global.LGBMMetaModel = metaObj;
  if (typeof module !== 'undefined' && module.exports) module.exports = metaObj;
}})(typeof window !== 'undefined' ? window : (typeof global !== 'undefined' ? global : this));
"""
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(js)
    print(f"Exported {out_path} ({os.path.getsize(out_path)/1024:.1f} KB)")


def export_scalein_runtime_js(model, feature_cols, score_bias, out_path):
    trees_json = json.dumps(_dump_compressed_trees(model), separators=(",", ":"))
    cols_json = json.dumps(feature_cols, separators=(",", ":"))

    js = f"""// Scale-in (물타기) LightGBM Meta-Labeling Model for Client-Side Evaluation
// Auto-generated from data/scale_in_lgbm_model.pkl ({model.num_trees()} Trees, {len(feature_cols)} Features)
// Includes OpenDART Point-in-Time Fundamentals + 60-Point Logit-Shift Calibration (bias={score_bias}).

(function(global) {{
  'use strict';

  const SCALEIN_FEATURE_COLS = {cols_json};
  const SCALEIN_TREES = {trees_json};
  const SCALEIN_SCORE_BIAS = {score_bias};
{JS_PIT_FUND_HELPER}
  function evalNode(node, x) {{
    if (typeof node === 'number') return node;
    return x[node[0]] <= node[1] ? evalNode(node[2], x) : evalNode(node[3], x);
  }}

  function predictScaleInAiScoreJs(f) {{
    let s = 0.0;
    for (let i = 0; i < SCALEIN_TREES.length; i++) {{
      s += evalNode(SCALEIN_TREES[i], f);
    }}
    const prob = 1.0 / (1.0 + Math.exp(-(s + SCALEIN_SCORE_BIAS)));
    return Math.round(prob * 1000) / 10;
  }}

  function computeScaleInAiScoreFromMetrics(metric, prevMetric, holding, mktMetric) {{
    try {{
      const buyPrice = Number((holding && (holding.BuyPrice || holding.buyPrice)) || 0);
      const currPrice = Number(metric.ClosePrice || metric.close || metric.price || 0);
      const dropPct = (buyPrice > 0 && currPrice > 0) ? ((currPrice - buyPrice) / buyPrice) * 100.0 : -20.0;

      const currRsi = Number(metric.RSI !== undefined ? metric.RSI : (metric.rsi !== undefined ? metric.rsi : 30.0));
      const prevRsi = prevMetric ? Number(prevMetric.RSI !== undefined ? prevMetric.RSI : (prevMetric.rsi !== undefined ? prevMetric.rsi : currRsi)) : currRsi;
      const rsiDiff5d = currRsi - prevRsi;

      const rawBB = metric.b_band_pct !== undefined ? metric.b_band_pct : (metric.BB_Pct !== undefined ? metric.BB_Pct : metric['BB_%b']);
      const bbPct = (rawBB !== undefined && rawBB !== null && rawBB !== '') ? Number(rawBB) : 0.05;

      const disparity = Number(metric.Disparity20 || metric.disparity20 || metric.disparity || 85.0);
      const vr = Number(metric.VolumeRatio || metric.volume_ratio || metric.VR || 100.0);
      const adx = Number(metric.ADX || metric.adx || 25.0);
      const minusDi = Number(metric.Minus_DI || metric.minus_di || metric.minusDi || 25.0);
      const plusDi = Number(metric.Plus_DI || metric.plus_di || metric.plusDi || 15.0);
      const macdOsc = Number(metric.MACD_Osc || metric.macd_osc || 0.0);
      const stochK = Number(metric.Stoch_K || metric.stoch_k || 20.0);

      let mktRet20d = 0.0, mktRsi = 50.0, mktBbPct = 0.5;
      if (mktMetric) {{
        mktRsi = Number(mktMetric.RSI || mktMetric.rsi || 50.0);
        const rawMktBB = mktMetric.b_band_pct !== undefined ? mktMetric.b_band_pct : (mktMetric.BB_Pct !== undefined ? mktMetric.BB_Pct : mktMetric['BB_%b']);
        mktBbPct = (rawMktBB !== undefined && rawMktBB !== null && rawMktBB !== '') ? Number(rawMktBB) : 0.5;
        const mktDisp = Number(mktMetric.Disparity20 || mktMetric.disparity20 || 100.0);
        mktRet20d = (mktDisp - 100.0);
      }}

      const mktRetSinceEntry = mktRet20d;
      const relRetFromEntry = dropPct - mktRetSinceEntry;

      // Compute days_from_entry if BuyDate exists on holding
      let daysFromEntry = 25.0;
      const buyDateStr = holding && (holding.BuyDate || holding.buyDate || holding.Date || holding.date);
      const currDateStr = String(metric.Date || metric.date || new Date().toISOString()).slice(0, 10);
      if (buyDateStr) {{
        const d1 = new Date(String(buyDateStr).slice(0, 10));
        const d2 = new Date(currDateStr);
        if (!isNaN(d1.getTime()) && !isNaN(d2.getTime())) {{
          const calDays = Math.max(1, Math.round((d2 - d1) / 86400000));
          daysFromEntry = Math.max(1, Math.round(calDays * 5.0 / 7.0));
        }}
      }}

      const entryAiScore = Number((holding && (holding.AI_Prob || holding.ai_prob || holding.entry_ai_score)) || 65.0);
      const ticker = (holding && (holding.Ticker || holding.ticker || holding.code)) || metric.Ticker || metric.ticker || '';
      const pitFund = computePitFundamentalFeatures(ticker, currDateStr);

      const volVal = Number(metric.Volume || metric.volume || 0);
      const valEok = (currPrice * volVal) / 1e8;
      const logAvgVal20d = valEok > 0 ? Math.log1p(valEok) : 4.5;

      const fDict = Object.assign({{
        entry_ai_score: entryAiScore,
        days_from_entry: daysFromEntry,
        stock_rsi: currRsi,
        stock_bb_pct: bbPct,
        stock_disparity20: disparity,
        stock_volume_ratio: vr,
        stock_volume_ratio_20d: vr * 1.05,
        stock_adx: adx,
        stock_minus_di: minusDi,
        stock_plus_di: plusDi,
        stock_macd_osc: macdOsc,
        stock_stoch_k: stochK,
        stock_ret_5d: Number(metric.ret_5d !== undefined ? metric.ret_5d : -5.0),
        stock_ret_20d: dropPct,
        stock_volatility_20d: Number(metric.volatility_20d !== undefined ? metric.volatility_20d : 2.5),
        stock_rsi_diff_5d: rsiDiff5d,
        mkt_ret_5d: mktRet20d * 0.25,
        mkt_ret_20d: mktRet20d,
        mkt_rsi: mktRsi,
        mkt_bb_pct: mktBbPct,
        mkt_ret_since_entry: mktRetSinceEntry,
        rel_ret_from_entry: relRetFromEntry,
        log_avg_value_20d: logAvgVal20d,
        value_ratio_5_20: 1.0
      }}, pitFund);

      const vec = new Float64Array(SCALEIN_FEATURE_COLS.length);
      for (let i = 0; i < SCALEIN_FEATURE_COLS.length; i++) {{
        const v = fDict[SCALEIN_FEATURE_COLS[i]];
        vec[i] = (v !== undefined && !isNaN(v)) ? v : 0.0;
      }}
      return predictScaleInAiScoreJs(vec);
    }} catch (e) {{
      console.warn('Error calculating scale-in AI score:', e);
      return null;
    }}
  }}

  const api = {{
    predictFromVector: predictScaleInAiScoreJs,
    computeFromMetrics: computeScaleInAiScoreFromMetrics,
    setFundamentalsHistory: setFundamentalsHistory,
    computePitFundamentals: computePitFundamentalFeatures,
    featureCols: SCALEIN_FEATURE_COLS,
    scoreBias: SCALEIN_SCORE_BIAS
  }};

  global.predictScaleInAiScoreJs = predictScaleInAiScoreJs;
  global.computeScaleInAiScoreFromMetrics = computeScaleInAiScoreFromMetrics;
  global.ScaleInAiModel = api;
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
}})(typeof window !== 'undefined' ? window : (typeof global !== 'undefined' ? global : this));
"""
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(js)
    print(f"Exported {out_path} ({os.path.getsize(out_path)/1024:.1f} KB)")


def main():
    print("Loading full 11-year survivorship-bias-free datasets (2016~2026.12)...")
    intervals_map, _ = load_constituent_history()
    fund_index = load_opendart_fundamentals()
    series, market_map = load_all_ohlcv_series()

    buy_recs, si_recs = extract_hybrid_alpha_datasets(
        series, market_map, intervals_map, fund_index, old_buy_bundle=None
    )

    buy_cols = TECH_BUY_FEATURES + FUND_AND_LIQ_FEATURES
    si_cols = TECH_SCALEIN_FEATURES + FUND_AND_LIQ_FEATURES
    now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    # 1. Train Final Production Buy AI (Full 2016~2026, Uniform Weight, D: quick_win)
    y_buy = [1 if (r["ret_final"] > 0.0 and r["hold_days"] <= 45) else 0 for r in buy_recs]
    X_buy = _to_matrix(buy_recs, buy_cols)
    buy_model = lgb.train(BUY_PARAMS, lgb.Dataset(X_buy, label=y_buy), num_boost_round=120)

    buy_raw = buy_model.predict(X_buy, raw_score=True)
    buy_sc = (1.0 / (1.0 + np.exp(-(buy_raw + BUY_SCORE_BIAS)))) * 100.0
    print(
        f"[Buy AI] Trained on n={len(buy_recs)} (pos={np.mean(y_buy)*100:.1f}%) | "
        f"Calibrated Mean={np.mean(buy_sc):.1f}, Med={np.median(buy_sc):.1f}, bias={BUY_SCORE_BIAS}"
    )

    buy_bundle = {
        "model": buy_model,
        "feature_cols": buy_cols,
        "target": "quick_win_ret_final_gt0_hold_le45",
        "score_bias": BUY_SCORE_BIAS,
        "train_samples": len(buy_recs),
        "train_period": "2016-01-01 ~ 2026-12-26 (737 constituents + OpenDART)",
        "trained_date": now_str,
    }
    buy_pkl_path = os.path.join(DATA_DIR, "meta_lgbm_model.pkl")
    joblib.dump(buy_bundle, buy_pkl_path)
    print(f"Saved {buy_pkl_path}")

    export_buy_runtime_js(
        buy_model, buy_cols, BUY_SCORE_BIAS, os.path.join(DATA_DIR, "meta_lgbm_runtime.js")
    )

    # Recompute entry_ai_score using the newly trained Buy AI for scale-in training consistency
    buy_score_lookup = {}
    for rec, sc in zip(buy_recs, buy_sc):
        buy_score_lookup[(rec["ticker"], rec["date"])] = round(float(sc), 1)

    # 2. Train Final Production Scale-in AI (Full 2016~2026, Weighted Target, Uniform Time Weight)
    y_si = [r["si_win"] for r in si_recs]
    w_si = [r["sample_weight"] for r in si_recs]
    X_si = _to_matrix(si_recs, si_cols)
    si_model = lgb.train(SCALEIN_PARAMS, lgb.Dataset(X_si, label=y_si, weight=w_si), num_boost_round=100)

    si_raw = si_model.predict(X_si, raw_score=True)
    si_sc = (1.0 / (1.0 + np.exp(-(si_raw + SCALEIN_SCORE_BIAS)))) * 100.0
    print(
        f"[Scale-in AI] Trained on n={len(si_recs)} (win={np.mean(y_si)*100:.1f}%) | "
        f"Calibrated Mean={np.mean(si_sc):.1f}, Med={np.median(si_sc):.1f}, bias={SCALEIN_SCORE_BIAS}"
    )

    si_bundle = {
        "model": si_model,
        "feature_cols": si_cols,
        "target": "scale_in_win_weighted",
        "score_bias": SCALEIN_SCORE_BIAS,
        "train_samples": len(si_recs),
        "train_period": "2016-01-01 ~ 2026-12-26 (737 constituents + OpenDART)",
        "trained_at": now_str,
    }
    si_pkl_path = os.path.join(DATA_DIR, "scale_in_lgbm_model.pkl")
    joblib.dump(si_bundle, si_pkl_path)
    print(f"Saved {si_pkl_path}")

    export_scalein_runtime_js(
        si_model, si_cols, SCALEIN_SCORE_BIAS, os.path.join(BASE_DIR, "scale_in_model.js")
    )
    print("[Done] Production AI models and JS runtimes updated successfully.")


if __name__ == "__main__":
    main()
