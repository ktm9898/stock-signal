"""
Train & Compare Hybrid Alpha AI Models (Buy Signal & Scale-in)
Strict Out-of-Sample (OOS) Evaluation: 2024-01-01 ~ 2026-12-26

Compares 4 variants side-by-side without overwriting production models:
  1. Old         : Current production model (trained on 2021~2026.08 current-350 only)
  2. New-10Y-Tech: 2016~2023 survivorship-free 737 stocks, technical features only
  3. New-10Y-Full: 2016~2023 survivorship-free 737 stocks, technical + OpenDART + liquidity
  4. New-5Y-Full : 2021~2023 survivorship-free stocks, technical + OpenDART + liquidity
"""

import os
import sys
import warnings

import joblib
import lightgbm as lgb
import numpy as np


def roc_auc_score(y_true, y_score):
    y_t = np.asarray(y_true, dtype=np.float64)
    y_s = np.asarray(y_score, dtype=np.float64)
    pos = y_t == 1
    neg = y_t == 0
    n_pos = int(np.sum(pos))
    n_neg = int(np.sum(neg))
    if n_pos == 0 or n_neg == 0:
        return 0.5
    order = np.argsort(y_s)
    ranks = np.empty_like(order, dtype=np.float64)
    # Average ranks for ties
    sorted_s = y_s[order]
    i = 0
    n = len(sorted_s)
    while i < n:
        j = i
        while j + 1 < n and sorted_s[j + 1] == sorted_s[i]:
            j += 1
        avg_rank = 0.5 * (i + j) + 1.0
        ranks[order[i : j + 1]] = avg_rank
        i = j + 1
    sum_pos_ranks = float(np.sum(ranks[pos]))
    return (sum_pos_ranks - n_pos * (n_pos + 1) / 2.0) / (n_pos * n_neg)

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

OOS_SPLIT_DATE = "2024-01-01"
FIVE_YR_START = "2021-01-01"

BUY_PARAMS = {
    "objective": "binary",
    "metric": "auc",
    "boosting_type": "gbdt",
    "learning_rate": 0.03,
    "num_leaves": 14,
    "max_depth": 4,
    "min_child_samples": 20,
    "subsample": 0.8,
    "subsample_freq": 1,
    "colsample_bytree": 0.8,
    "reg_alpha": 0.5,
    "reg_lambda": 1.0,
    "random_state": 42,
    "verbose": -1,
}

SCALEIN_PARAMS = {
    "objective": "binary",
    "metric": "auc",
    "boosting_type": "gbdt",
    "learning_rate": 0.03,
    "num_leaves": 10,
    "max_depth": 3,
    "min_child_samples": 15,
    "subsample": 0.8,
    "subsample_freq": 1,
    "colsample_bytree": 0.8,
    "reg_alpha": 0.5,
    "reg_lambda": 1.5,
    "random_state": 42,
    "verbose": -1,
}


def _to_matrix(records, cols):
    return np.array([[r["features"][c] for c in cols] for r in records], dtype=np.float64)


def _calc_pf(rets):
    pos = sum(r for r in rets if r > 0)
    neg = abs(sum(r for r in rets if r < 0))
    if neg < 1e-6:
        return 99.9 if pos > 0 else 0.0
    return pos / neg


def _eval_buy_oos(name, oos_recs, scores):
    y_true = np.array([r["is_alpha_winner"] for r in oos_recs])
    auc = roc_auc_score(y_true, scores) if len(set(y_true)) > 1 else 0.5

    rets = np.array([r["ret_final"] for r in oos_recs])
    holds = np.array([r["hold_days"] for r in oos_recs])
    wins = (rets > 0).astype(float)

    med = float(np.median(scores))
    top_m = scores >= med
    bot_m = scores < med
    hi60 = scores >= 60.0
    lo60 = scores < 60.0
    hi70 = scores >= 70.0

    def _stat(mask):
        cnt = int(np.sum(mask))
        if cnt == 0:
            return (0, 0.0, 0.0, 0.0, 0.0)
        return (
            cnt,
            float(np.mean(wins[mask]) * 100.0),
            float(np.mean(rets[mask])),
            _calc_pf(rets[mask]),
            float(np.mean(holds[mask])),
        )

    s_top = _stat(top_m)
    s_bot = _stat(bot_m)
    s_60 = _stat(hi60)
    s_l60 = _stat(lo60)
    s_70 = _stat(hi70)

    spread_ret = s_top[2] - s_bot[2]
    spread_win = s_top[1] - s_bot[1]
    print(
        f"  {name:<15} | AUC={auc:.4f} | Top50%: win={s_top[1]:5.1f}% ret={s_top[2]:+6.2f}% PF={s_top[3]:5.2f} | "
        f"Bot50%: win={s_bot[1]:5.1f}% ret={s_bot[2]:+6.2f}% | Spread: win={spread_win:+5.1f}%p ret={spread_ret:+5.2f}%p"
    )
    print(
        f"                  | >=60 ({s_60[0]:4d}): win={s_60[1]:5.1f}% ret={s_60[2]:+6.2f}% PF={s_60[3]:5.2f} hold={s_60[4]:4.1f}d | "
        f"<60 ({s_l60[0]:4d}): win={s_l60[1]:5.1f}% ret={s_l60[2]:+6.2f}% | "
        f">=70 ({s_70[0]:4d}): win={s_70[1]:5.1f}% ret={s_70[2]:+6.2f}% PF={s_70[3]:5.2f}"
    )
    return auc


def _eval_scalein_oos(name, oos_recs, scores):
    y_true = np.array([r["si_win"] for r in oos_recs])
    auc = roc_auc_score(y_true, scores) if len(set(y_true)) > 1 else 0.5

    rets = np.array([r["ret_final"] for r in oos_recs])
    quicks = np.array([r["is_quick_win"] for r in oos_recs])
    bases = np.array([r["is_basement"] for r in oos_recs])
    holds = np.array([r["si_hold_days"] for r in oos_recs])

    med = float(np.median(scores))
    q75 = float(np.percentile(scores, 75))
    q25 = float(np.percentile(scores, 25))

    def _stat(mask):
        cnt = int(np.sum(mask))
        if cnt == 0:
            return (0, 0.0, 0.0, 0.0, 0.0, 0.0)
        return (
            cnt,
            float(np.mean(y_true[mask]) * 100.0),
            float(np.mean(rets[mask])),
            float(np.mean(quicks[mask]) * 100.0),
            float(np.mean(bases[mask]) * 100.0),
            float(np.mean(holds[mask])),
        )

    s_top = _stat(scores >= med)
    s_bot = _stat(scores < med)
    s_q75 = _stat(scores >= q75)
    s_q25 = _stat(scores < q25)

    print(
        f"  {name:<15} | AUC={auc:.4f} | Top50%: win={s_top[1]:5.1f}% ret={s_top[2]:+6.2f}% base={s_top[4]:4.1f}% | "
        f"Bot50%: win={s_bot[1]:5.1f}% ret={s_bot[2]:+6.2f}% base={s_bot[4]:4.1f}% | Spread={s_top[2]-s_bot[2]:+5.2f}%p"
    )
    print(
        f"                  | Top25% ({s_q75[0]:3d}): win={s_q75[1]:5.1f}% ret={s_q75[2]:+6.2f}% quick={s_q75[3]:4.1f}% base={s_q75[4]:4.1f}% | "
        f"Bot25% ({s_q25[0]:3d}): win={s_q25[1]:5.1f}% ret={s_q25[2]:+6.2f}% base={s_q25[4]:4.1f}%"
    )
    return auc


def _print_top_features(title, model, cols, top_n=12):
    imp = model.feature_importance(importance_type="gain")
    pairs = sorted(zip(cols, imp), key=lambda x: -x[1])[:top_n]
    print(f"\n  [{title} Feature Importance Top {top_n} (Gain)]")
    for rank, (c, g) in enumerate(pairs, 1):
        tag = " [FUND/LIQ]" if c in FUND_AND_LIQ_FEATURES else ""
        print(f"    {rank:2d}. {c:<26} {g:9.1f}{tag}")


def main():
    print("Loading datasets (OHLCV chunks + constituent_history + OpenDART fundamentals)...")
    intervals_map, _ = load_constituent_history()
    fund_index = load_opendart_fundamentals()
    series, market_map = load_all_ohlcv_series()

    old_buy_bundle = joblib.load(os.path.join(DATA_DIR, "meta_lgbm_model.pkl"))
    old_si_bundle = joblib.load(os.path.join(DATA_DIR, "scale_in_lgbm_model.pkl"))

    buy_recs, si_recs = extract_hybrid_alpha_datasets(
        series, market_map, intervals_map, fund_index, old_buy_bundle=old_buy_bundle
    )

    # Dataset stats
    buy_tr10 = [r for r in buy_recs if r["date"] < OOS_SPLIT_DATE]
    buy_tr5 = [r for r in buy_recs if FIVE_YR_START <= r["date"] < OOS_SPLIT_DATE]
    buy_oos = [r for r in buy_recs if r["date"] >= OOS_SPLIT_DATE]

    si_tr10 = [r for r in si_recs if r["date"] < OOS_SPLIT_DATE]
    si_tr5 = [r for r in si_recs if FIVE_YR_START <= r["date"] < OOS_SPLIT_DATE]
    si_oos = [r for r in si_recs if r["date"] >= OOS_SPLIT_DATE]

    print(f"\n=== Dataset Summary (Survivorship-Bias-Free 737 Constituents) ===")
    print(
        f"Buy Signals : Total={len(buy_recs)} | 10Y-Train(16~23)={len(buy_tr10)} | "
        f"5Y-Train(21~23)={len(buy_tr5)} | OOS(24~26)={len(buy_oos)}"
    )
    print(
        f"  OOS Baseline (all {len(buy_oos)} trades): "
        f"win={np.mean([r['ret_final']>0 for r in buy_oos])*100:.1f}%, "
        f"avg_ret={np.mean([r['ret_final'] for r in buy_oos]):+.2f}%, "
        f"alpha_winner_rate={np.mean([r['is_alpha_winner'] for r in buy_oos])*100:.1f}%"
    )
    print(
        f"Scale-in (-20%): Total={len(si_recs)} | 10Y-Train(16~23)={len(si_tr10)} | "
        f"5Y-Train(21~23)={len(si_tr5)} | OOS(24~26)={len(si_oos)}"
    )
    print(
        f"  OOS Baseline (all {len(si_oos)} scale-ins): "
        f"win={np.mean([r['si_win'] for r in si_oos])*100:.1f}%, "
        f"avg_ret={np.mean([r['ret_final'] for r in si_oos]):+.2f}%, "
        f"basement_rate={np.mean([r['is_basement'] for r in si_oos])*100:.1f}%"
    )

    # =========================================================================
    # PART 1: BUY SIGNAL AI COMPARISON (OOS 2024 ~ 2026)
    # =========================================================================
    print("\n" + "=" * 95)
    print("PART 1: BUY SIGNAL AI COMPARISON (Out-of-Sample: 2024-01-01 ~ 2026-12-26)")
    print("  * Note: 'Old' was trained through 2026-08 (partially in-sample on OOS!)")
    print("=" * 95)

    # 1. Old production model
    old_buy_scores = np.array([r["old_ai_score"] for r in buy_oos], dtype=np.float64)
    _eval_buy_oos("Old (prod*)", buy_oos, old_buy_scores)

    full_buy_cols = TECH_BUY_FEATURES + FUND_AND_LIQ_FEATURES

    # 2. New-10Y-Tech
    d_tr = lgb.Dataset(_to_matrix(buy_tr10, TECH_BUY_FEATURES), label=[r["is_alpha_winner"] for r in buy_tr10])
    m_buy_10y_tech = lgb.train(BUY_PARAMS, d_tr, num_boost_round=120)
    sc_10y_tech = m_buy_10y_tech.predict(_to_matrix(buy_oos, TECH_BUY_FEATURES)) * 100.0
    _eval_buy_oos("New-10Y-Tech", buy_oos, sc_10y_tech)

    # 3. New-10Y-Full (Tech + OpenDART + Liquidity)
    d_tr = lgb.Dataset(_to_matrix(buy_tr10, full_buy_cols), label=[r["is_alpha_winner"] for r in buy_tr10])
    m_buy_10y_full = lgb.train(BUY_PARAMS, d_tr, num_boost_round=120)
    sc_10y_full = m_buy_10y_full.predict(_to_matrix(buy_oos, full_buy_cols)) * 100.0
    _eval_buy_oos("New-10Y-Full", buy_oos, sc_10y_full)

    # 4. New-5Y-Full (2021~2023 + Tech + OpenDART + Liquidity)
    d_tr = lgb.Dataset(_to_matrix(buy_tr5, full_buy_cols), label=[r["is_alpha_winner"] for r in buy_tr5])
    m_buy_5y_full = lgb.train(BUY_PARAMS, d_tr, num_boost_round=120)
    sc_5y_full = m_buy_5y_full.predict(_to_matrix(buy_oos, full_buy_cols)) * 100.0
    _eval_buy_oos("New-5Y-Full", buy_oos, sc_5y_full)

    # 5. Also check strictly post-training unseen period (>= 2026-09-04) where Old is ALSO true OOS
    buy_post = [r for r in buy_oos if r["date"] >= "2026-09-04"]
    if len(buy_post) >= 20:
        print(f"\n  --- Strictly Unseen Period for ALL models (>= 2026-09-04, n={len(buy_post)}) ---")
        _eval_buy_oos("Old (true OOS)", buy_post, np.array([r["old_ai_score"] for r in buy_post]))
        _eval_buy_oos("New-10Y-Tech", buy_post, m_buy_10y_tech.predict(_to_matrix(buy_post, TECH_BUY_FEATURES)) * 100.0)
        _eval_buy_oos("New-10Y-Full", buy_post, m_buy_10y_full.predict(_to_matrix(buy_post, full_buy_cols)) * 100.0)
        _eval_buy_oos("New-5Y-Full", buy_post, m_buy_5y_full.predict(_to_matrix(buy_post, full_buy_cols)) * 100.0)

    _print_top_features("Buy New-10Y-Full", m_buy_10y_full, full_buy_cols, top_n=12)

    # =========================================================================
    # PART 2: SCALE-IN (-20%) AI COMPARISON (OOS 2024 ~ 2026)
    # =========================================================================
    print("\n" + "=" * 95)
    print("PART 2: SCALE-IN (-20%) AI COMPARISON (Out-of-Sample: 2024-01-01 ~ 2026-12-26)")
    print("  * Note: 'Old' was trained through 2026-03 (partially in-sample on OOS!)")
    print("=" * 95)

    # 1. Old production scale-in model
    old_si_cols = old_si_bundle["feature_cols"]
    old_si_scores = old_si_bundle["model"].predict(_to_matrix(si_oos, old_si_cols)) * 100.0
    _eval_scalein_oos("Old (prod*)", si_oos, old_si_scores)

    full_si_cols = TECH_SCALEIN_FEATURES + FUND_AND_LIQ_FEATURES

    # 2. New-10Y-Tech
    d_tr = lgb.Dataset(
        _to_matrix(si_tr10, TECH_SCALEIN_FEATURES),
        label=[r["si_win"] for r in si_tr10],
        weight=[r["sample_weight"] for r in si_tr10],
    )
    m_si_10y_tech = lgb.train(SCALEIN_PARAMS, d_tr, num_boost_round=100)
    sc_si_10y_tech = m_si_10y_tech.predict(_to_matrix(si_oos, TECH_SCALEIN_FEATURES)) * 100.0
    _eval_scalein_oos("New-10Y-Tech", si_oos, sc_si_10y_tech)

    # 3. New-10Y-Full
    d_tr = lgb.Dataset(
        _to_matrix(si_tr10, full_si_cols),
        label=[r["si_win"] for r in si_tr10],
        weight=[r["sample_weight"] for r in si_tr10],
    )
    m_si_10y_full = lgb.train(SCALEIN_PARAMS, d_tr, num_boost_round=100)
    sc_si_10y_full = m_si_10y_full.predict(_to_matrix(si_oos, full_si_cols)) * 100.0
    _eval_scalein_oos("New-10Y-Full", si_oos, sc_si_10y_full)

    # 4. New-5Y-Full
    d_tr = lgb.Dataset(
        _to_matrix(si_tr5, full_si_cols),
        label=[r["si_win"] for r in si_tr5],
        weight=[r["sample_weight"] for r in si_tr5],
    )
    m_si_5y_full = lgb.train(SCALEIN_PARAMS, d_tr, num_boost_round=100)
    sc_si_5y_full = m_si_5y_full.predict(_to_matrix(si_oos, full_si_cols)) * 100.0
    _eval_scalein_oos("New-5Y-Full", si_oos, sc_si_5y_full)

    _print_top_features("Scale-in New-10Y-Full", m_si_10y_full, full_si_cols, top_n=12)

    # =========================================================================
    # PART 3: RECENT 5Y (2021~2026) vs FULL 10Y (2016~2026) 5-FOLD TIME-SERIES CV
    # =========================================================================
    print("\n" + "=" * 95)
    print("PART 3: WALK-FORWARD TIME-SERIES CV (2021~2026 5Y Regime vs 2016~2026 10Y Regime)")
    print("=" * 95)

    def _wf_cv(recs, cols, target_key, params, num_rounds, weight_key=None, n_splits=4):
        n = len(recs)
        fold_size = n // (n_splits + 1)
        aucs = []
        for k in range(1, n_splits + 1):
            tr = recs[: k * fold_size]
            va = recs[k * fold_size : (k + 1) * fold_size]
            if len(tr) < 30 or len(va) < 15:
                continue
            y_tr = [r[target_key] for r in tr]
            y_va = [r[target_key] for r in va]
            if len(set(y_va)) < 2:
                continue
            w_tr = [r[weight_key] for r in tr] if weight_key else None
            d = lgb.Dataset(_to_matrix(tr, cols), label=y_tr, weight=w_tr)
            m = lgb.train(params, d, num_boost_round=num_rounds)
            p = m.predict(_to_matrix(va, cols))
            aucs.append(roc_auc_score(y_va, p))
        return float(np.mean(aucs)) if aucs else 0.5, aucs

    buy_5y_all = [r for r in buy_recs if r["date"] >= FIVE_YR_START]
    si_5y_all = [r for r in si_recs if r["date"] >= FIVE_YR_START]

    for label, recs_set, cols, tk, prm, nr, wk in [
        ("Buy 10Y Tech", buy_recs, TECH_BUY_FEATURES, "is_alpha_winner", BUY_PARAMS, 120, None),
        ("Buy 10Y Full", buy_recs, full_buy_cols, "is_alpha_winner", BUY_PARAMS, 120, None),
        ("Buy  5Y Tech", buy_5y_all, TECH_BUY_FEATURES, "is_alpha_winner", BUY_PARAMS, 120, None),
        ("Buy  5Y Full", buy_5y_all, full_buy_cols, "is_alpha_winner", BUY_PARAMS, 120, None),
        ("SI  10Y Tech", si_recs, TECH_SCALEIN_FEATURES, "si_win", SCALEIN_PARAMS, 100, "sample_weight"),
        ("SI  10Y Full", si_recs, full_si_cols, "si_win", SCALEIN_PARAMS, 100, "sample_weight"),
        ("SI   5Y Tech", si_5y_all, TECH_SCALEIN_FEATURES, "si_win", SCALEIN_PARAMS, 100, "sample_weight"),
        ("SI   5Y Full", si_5y_all, full_si_cols, "si_win", SCALEIN_PARAMS, 100, "sample_weight"),
    ]:
        mean_auc, fold_aucs = _wf_cv(recs_set, cols, tk, prm, nr, wk)
        folds_str = ", ".join(f"{a:.3f}" for a in fold_aucs)
        print(f"  {label:<14} (n={len(recs_set):4d}) | Mean WF-AUC = {mean_auc:.4f}  [folds: {folds_str}]")


if __name__ == "__main__":
    main()
