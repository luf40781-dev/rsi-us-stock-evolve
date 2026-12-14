"""OpenEvolve-compatible evaluator for 交易宪法 v4 (constitution v3 still runnable) and scoring v5 (v4/v3 still runnable via SCORING_FILE). NOT evolvable.

Strategy interface (the evolvable program must define):
    STRATEGY_META = {"id": ..., "style": ..., "universe": ["SPY"] | "SP500_CURRENT",
                     "entry_fill": "close"|"next_open", "exit_fill": "close"|"next_open",
                     "max_hold_days": int|None, ...}
    PARAMS = {...}                       # numeric entries are perturbed +/-20% for robustness
    def generate_signals(data, params) -> {ticker: DataFrame(index=dates, columns=
            entry(bool), exit(bool), [weight 0..1], [stop_dist price distance], [add(bool)])}
Row t may only use information available at the close of bar t. A look-ahead test enforces this.

Entry points:
    evaluate(program_path)          -> full scoring (= stage 2)
    evaluate_stage1(program_path)   -> fast sanity check on 2010-2014 (cascade)
    evaluate_stage2(program_path)   -> full scoring
    full_report(program_path)       -> dict with everything (train/validation/holdout/stress), used by run_wave1.py
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import traceback
import uuid
from typing import Dict

import numpy as np
import pandas as pd
import yaml

ENGINE_DIR = os.path.dirname(os.path.abspath(__file__))
if ENGINE_DIR not in sys.path:
    sys.path.insert(0, ENGINE_DIR)

import data as datamod  # noqa: E402
from backtester import BTConfig, run_backtest, segment_metrics, window_stats  # noqa: E402

def _constitution_filename(name=None) -> str:
    """Resolve constitution file. Default v4; set CONSTITUTION_FILE=constitution_v3.yaml to use v3."""
    raw = name or os.environ.get("CONSTITUTION_FILE") or "constitution_v4.yaml"
    if not raw.endswith(".yaml"):
        raw = raw if raw.startswith("constitution_") else f"constitution_{raw}.yaml"
    return raw


def load_constitution(name=None) -> dict:
    path = os.path.join(ENGINE_DIR, _constitution_filename(name))
    with open(path) as _fh:
        return yaml.safe_load(_fh)


CONSTITUTION_FILE = _constitution_filename()   # default = v4 (v1/v2/v3 kept for history; evolution cannot change this)
CONST = load_constitution()

def _scoring_filename(name=None) -> str:
    """Default scoring_v5; set SCORING_FILE=scoring_v4.yaml or scoring_v3.yaml to use an older scoring (still runnable)."""
    raw = name or os.environ.get("SCORING_FILE") or "scoring_v5.yaml"
    if not raw.endswith(".yaml"):
        raw = raw if raw.startswith("scoring_") else f"scoring_{raw}.yaml"
    return raw

def load_scoring(name=None) -> dict:
    path = os.path.join(ENGINE_DIR, _scoring_filename(name))
    with open(path) as _fh:
        return yaml.safe_load(_fh)

SCORING_FILE = _scoring_filename()   # default = v5; v1–v4 kept for history; hard vetoes stay in the constitution
SCORING = load_scoring()
CAPS = SCORING.get("caps") or CONST["scoring"]["caps"]

SPLITS = CONST["splits"]
DATA_END = CONST["data"]["data_end"]
VAL_END = SPLITS["validation"]["end"]
MAX_LOSS = CONST["hard_vetoes"]["single_trade_loss"]["max_loss_per_trade"]
LOSS_TOL = CONST["hard_vetoes"]["single_trade_loss"]["cost_tolerance"]
W = SCORING.get("weights") or CONST["scoring"]["weights"]
SPYF = SCORING.get("spy_factor")


def reload_constitution(name=None) -> dict:
    """Reload CONST and derived globals (also clears the price cache). Used to run v3 after import."""
    global CONST, CONSTITUTION_FILE, SPLITS, DATA_END, VAL_END, MAX_LOSS, LOSS_TOL, CAPS, W
    CONSTITUTION_FILE = _constitution_filename(name)
    CONST = load_constitution(CONSTITUTION_FILE)
    SPLITS = CONST["splits"]
    DATA_END = CONST["data"]["data_end"]
    VAL_END = SPLITS["validation"]["end"]
    MAX_LOSS = CONST["hard_vetoes"]["single_trade_loss"]["max_loss_per_trade"]
    LOSS_TOL = CONST["hard_vetoes"]["single_trade_loss"]["cost_tolerance"]
    CAPS = SCORING.get("caps") or CONST["scoring"]["caps"]
    W = SCORING.get("weights") or CONST["scoring"]["weights"]
    _DATA_CACHE.clear()
    return CONST


def reload_scoring(name=None) -> dict:
    """Reload SCORING / caps / weights. Pass scoring_v4.yaml or scoring_v3.yaml to use an older scoring; default is v5."""
    global SCORING, SCORING_FILE, CAPS, W, SPYF
    SCORING_FILE = _scoring_filename(name)
    SCORING = load_scoring(SCORING_FILE)
    CAPS = SCORING.get("caps") or CONST["scoring"]["caps"]
    W = SCORING.get("weights") or CONST["scoring"]["weights"]
    SPYF = SCORING.get("spy_factor")
    return SCORING
LOOKAHEAD_CUTS = ["1998-05-13", "2000-10-11", "2002-07-17", "2004-06-15", "2006-02-08", "2008-10-15",
                  "2010-05-12", "2012-03-14", "2014-08-13", "2016-06-15", "2018-09-12", "2020-03-18"]

try:
    from openevolve.evaluation_result import EvaluationResult
except Exception:  # running outside OpenEvolve
    EvaluationResult = None


# ------------------------------------------------------------------ helpers
def _load_module(path: str):
    name = f"strategy_{uuid.uuid4().hex[:8]}"
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    for attr in ("STRATEGY_META", "PARAMS", "generate_signals"):
        if not hasattr(mod, attr):
            raise ValueError(f"strategy module missing required attribute {attr}")
    return mod


def _clean(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    hi = df[["Open", "Close", "High"]].max(axis=1)
    lo = df[["Open", "Close", "Low"]].min(axis=1)
    df["High"], df["Low"] = hi, lo  # repair occasional inconsistent vendor bars
    return df


_DATA_CACHE: Dict[str, Dict[str, pd.DataFrame]] = {}


def load_universe(universe) -> Dict[str, pd.DataFrame]:
    key = json.dumps(universe)
    if key not in _DATA_CACHE:
        if universe == "SP500_CURRENT":
            d = datamod.load(datamod.sp500_current_tickers(), cache_name="sp500_current", end=DATA_END)
            d = {k: v for k, v in d.items() if len(v) > 260}
            core = datamod.load(["SPY", "QQQ"], cache_name="etf_core", end=DATA_END)
            d["SPY"] = core["SPY"]
        else:
            tickers = datamod.expand_universe(universe)
            # Always include SPY (benchmark / calendar). v4 pool loader picks the right caches.
            want = list(dict.fromkeys(list(tickers) + ["SPY"]))
            try:
                d = datamod.load_v4_pool(want, end=DATA_END)
            except Exception:
                # fallback for a missing v4 cache: at least the original four
                core = datamod.load(["SPY", "QQQ"], cache_name="etf_core", end=DATA_END)
                extra = datamod.load(["IWM", "DIA"], cache_name="etf_extra", end=DATA_END)
                pool = {**core, **extra}
                d = {t: pool[t] for t in want if t in pool}
            if "SPY" not in d:
                core = datamod.load(["SPY", "QQQ"], cache_name="etf_core", end=DATA_END)
                d["SPY"] = core["SPY"]
            # Never leak extra tickers from a shared cache (e.g. etf_core also has QQQ).
            keep = set(tickers) | {"SPY"}
            d = {t: d[t] for t in keep if t in d}
            missing = [t for t in tickers if t not in d]
            if missing:
                # Late-listed or failed downloads are skipped; strategies must tolerate missing names.
                pass
        _DATA_CACHE[key] = {k: _clean(v) for k, v in d.items()}
    return _DATA_CACHE[key]


def _cut(d: Dict[str, pd.DataFrame], end: str) -> Dict[str, pd.DataFrame]:
    return {k: v.loc[:end].copy() for k, v in d.items() if len(v.loc[:end])}


def _signals(mod, d, params):
    sig = mod.generate_signals({k: v.copy() for k, v in d.items()}, dict(params))
    if not isinstance(sig, dict) or not sig:
        raise ValueError("generate_signals must return a non-empty dict {ticker: DataFrame}")
    for t, s in sig.items():
        if "entry" not in s.columns:
            raise ValueError(f"signals for {t} lack an 'entry' column")
    return sig


def lookahead_check(mod, d, params, full_sig, cuts=LOOKAHEAD_CUTS) -> list:
    problems = []
    for cut in cuts:
        trunc = _cut(d, cut)
        if "SPY" not in trunc or len(trunc["SPY"]) < 300:
            continue  # skip cuts before the benchmark calendar is long enough
        try:
            ts = _signals(mod, trunc, params)
        except ValueError:
            # e.g. every name in the universe listed after this cut (sector ETFs start 1998-12)
            continue
        for t, s in ts.items():
            if t not in full_sig:
                continue
            # Late-listed names (XLRE, XLC, or a stock that starts later) must not disable the whole cut.
            if t not in trunc or len(trunc[t]) < 300:
                continue
            f = full_sig[t].loc[:cut]
            for c in [c for c in ("entry", "exit", "weight", "stop_dist", "add") if c in s.columns]:
                a = s[c].reindex(f.index).astype(float).to_numpy()
                b = f[c].astype(float).to_numpy() if c in f.columns else np.full(len(a), np.nan)
                same = (np.isclose(a, b, equal_nan=True, rtol=1e-9, atol=1e-12)) | (np.isnan(a) & np.isnan(b))
                if not same.all():
                    bad = f.index[~same][0]
                    problems.append(f"{t}.{c} differs at {bad.date()} when data is cut at {cut}")
                    break
            if len(problems) >= 3:
                return problems
    return problems


def _bt(mod, d, params, cost_mult=1.0):
    sig = _signals(mod, d, params)
    cfg = BTConfig(etf_bps=CONST["costs"]["etf_bps_per_side"], stock_bps=CONST["costs"]["stock_bps_per_side"],
                   cost_multiplier=cost_mult, max_loss_per_trade=MAX_LOSS)
    res = run_backtest(d, sig, mod.STRATEGY_META, cfg, calendar=d["SPY"].index)
    return sig, res


def _perturbations(params: dict):
    for k, v in params.items():
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            continue
        for f in (0.8, 1.2):
            nv = v * f
            if isinstance(v, int):
                nv = int(round(nv))
                if nv == v:
                    nv = v + (1 if f > 1 else -1)
                if nv < 1:
                    continue
            p = dict(params)
            p[k] = nv
            yield k, f, p


def _clip(x, lo=0.0, hi=1.0):
    return float(min(hi, max(lo, x)))


def _is_scoring_v4() -> bool:
    """True for v4 and v5 (v5 reuses the v4 fold/quality path, then applies its own blend)."""
    v = str(SCORING.get("version") or "")
    return (
        v in ("scoring_v4", "v4", "scoring_v5", "v5")
        or v.startswith("scoring_v4")
        or v.startswith("scoring_v5")
    )


def _is_scoring_v5() -> bool:
    v = str(SCORING.get("version") or "")
    return v in ("scoring_v5", "v5") or v.startswith("scoring_v5")


_LISTING_2X = None


def _lev2x_listing() -> dict:
    global _LISTING_2X
    if _LISTING_2X is None:
        meta = {}
        try:
            meta = datamod.load_synthetic_meta() or {}
        except Exception:
            meta = {}
        out = {}
        for t, cfg in datamod.LEVERAGED_2X.items():
            listed = (meta.get(t) or {}).get("listed_from") or cfg.get("listed_fallback")
            out[t.upper()] = pd.Timestamp(listed)
        _LISTING_2X = out
    return _LISTING_2X


def _synthetic_2x_weight(res, data) -> pd.Series:
    """Daily portfolio weight that sat in a 2x ETF *before* its live listing date."""
    eq = res.equity
    w = pd.Series(0.0, index=eq.index)
    tr = res.trades
    if tr is None or len(tr) == 0:
        return w
    listing = _lev2x_listing()
    for _, row in tr.iterrows():
        t = str(row["ticker"]).upper()
        if t not in listing:
            continue
        listed = listing[t]
        start, end = pd.Timestamp(row["entry_date"]), pd.Timestamp(row["exit_date"])
        idx = eq.index[(eq.index >= start) & (eq.index <= end) & (eq.index < listed)]
        if len(idx) == 0:
            continue
        if t not in data or "Close" not in data[t].columns:
            continue
        shares = float(row["shares"])
        closes = data[t]["Close"].reindex(idx).ffill()
        contrib = (shares * closes / eq.reindex(idx).replace(0, np.nan)).fillna(0.0).clip(lower=0.0, upper=2.0)
        w.loc[idx] = w.loc[idx] + contrib
    return w.clip(upper=1.5)


def _haircut_equity(equity: pd.Series, syn_w: pd.Series, annual: float) -> pd.Series:
    """Subtract (annual/252)*synthetic-2x-weight from daily returns; first value unchanged."""
    if annual <= 0 or syn_w is None or float(syn_w.fillna(0).abs().sum()) == 0:
        return equity.copy()
    r = equity.pct_change()
    drag = (annual / 252.0) * syn_w.reindex(equity.index).fillna(0.0)
    adj = r.fillna(0.0) - drag
    out = equity.iloc[0] * (1.0 + adj).cumprod()
    out.iloc[0] = equity.iloc[0]
    out.name = getattr(equity, "name", None)
    return out


def _price_sharpe_calmar(px: pd.Series, start, end):
    """Sharpe, Calmar, MDD, CAGR for a price/NAV series on [start, end]."""
    seg = px.loc[start:end]
    if len(seg) < 5:
        return {"sharpe": 0.0, "calmar": 0.0, "max_drawdown": 0.0, "cagr": 0.0}
    prev = px.loc[:seg.index[0]]
    base = prev.iloc[-2] if len(prev) >= 2 else seg.iloc[0]
    path = pd.concat([pd.Series([base], index=[seg.index[0] - pd.Timedelta(days=1)]), seg])
    rets = path.pct_change().dropna()
    years = (seg.index[-1] - path.index[0]).days / 365.25
    total = path.iloc[-1] / path.iloc[0]
    cagr = float(total ** (1 / years) - 1) if years > 0 and total > 0 else -1.0
    mdd = float(-(path / path.cummax() - 1).min())
    sd = float(rets.std())
    sharpe = float(rets.mean() / sd * np.sqrt(252)) if sd > 0 else 0.0
    calmar = float(cagr / mdd) if mdd > 0 else 0.0
    return {"sharpe": sharpe, "calmar": calmar, "max_drawdown": mdd, "cagr": cagr}


def _numeric_params(params: dict) -> dict:
    out = {}
    for k, v in params.items():
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            continue
        out[k] = v
    return out


def _complexity_penalty(params: dict) -> dict:
    cfg = SCORING.get("complexity") or {}
    n = len(_numeric_params(params))
    free = int(cfg.get("free_numeric_params", 6))
    per = float(cfg.get("penalty_per_extra", 0.025))
    cap = float(cfg.get("max_penalty", 0.12))
    pen = _clip((n - free) * per, 0.0, cap) if n > free else 0.0
    return {"n_numeric_params": n, "penalty": pen, "free": free, "cap": cap}


def _turnover_penalty(trades, start="1999-01-01", end="2020-12-31") -> dict:
    cfg = SCORING.get("turnover") or {}
    win = cfg.get("window") or {}
    start = win.get("start", start)
    end = win.get("end", end)
    t0, t1 = pd.Timestamp(start), pd.Timestamp(end)
    years = max(1e-9, (t1 - t0).days / 365.25)
    if trades is None or len(trades) == 0:
        return {"trades": 0, "trades_per_year": 0.0, "median_bars_held": None, "penalty": 0.0}
    t = trades[(trades["entry_date"] >= t0) & (trades["entry_date"] <= t1)]
    n = int(len(t))
    tpy = n / years
    median_hold = float(t["bars_held"].median()) if n and "bars_held" in t.columns else None
    lo = float(cfg.get("trades_per_year_start", 10))
    hi = float(cfg.get("trades_per_year_full", 30))
    cap = float(cfg.get("max_penalty", 0.12))
    if tpy <= lo or hi <= lo:
        pen = 0.0
    else:
        pen = _clip((tpy - lo) / (hi - lo), 0.0, 1.0) * cap
    short_bars = float(cfg.get("short_hold_bars", 8))
    extra = float(cfg.get("short_hold_extra", 0.04))
    if median_hold is not None and median_hold < short_bars:
        pen = min(cap, pen + extra)
    return {"trades": n, "trades_per_year": tpy, "median_bars_held": median_hold,
            "years": years, "penalty": pen}


def _shift_fold_windows(folds_cfg, spy_index, shift_days: int):
    """Move each fold start forward by `shift_days` trading days on the SPY calendar. End unchanged."""
    cal = pd.DatetimeIndex(spy_index)
    out = []
    for f in folds_cfg["windows"]:
        start = pd.Timestamp(f["start"])
        end = pd.Timestamp(f["end"])
        loc = cal.searchsorted(start, side="left")
        new_loc = min(len(cal) - 1, loc + int(shift_days))
        new_start = cal[new_loc]
        if new_start >= end:
            continue
        nf = dict(f)
        nf["start"] = str(new_start.date())
        nf["id"] = f"{f['id']}+{shift_days}d"
        out.append(nf)
    cfg = dict(folds_cfg)
    cfg["windows"] = out
    return cfg


def _fold_period_metrics_v4(equity, trades, spy_close, start, end, exposure, window_days: int,
                            haircut_cagr_drag: float = 0.0) -> dict:
    """v4 period quality: haircut already applied to `equity` (haircut_cagr_drag is informational)."""
    m = segment_metrics(equity, trades, start, end, spy_close, MAX_LOSS + LOSS_TOL, exposure)
    stab = _rolling_stats(equity, spy_close, start, end, window_days)
    spy_r = _price_sharpe_calmar(spy_close, start, end)
    mdd_s = float(m.get("max_drawdown") or 0.0)
    mdd_spy = float(m.get("spy_max_drawdown") if m.get("spy_max_drawdown") is not None else spy_r["max_drawdown"])
    cagr = float(m.get("cagr") or 0.0)
    spy_cagr = float(m.get("spy_cagr") or 0.0)
    excess = cagr - spy_cagr
    scale = float((SCORING.get("mdd_adjusted_excess") or {}).get("scale", 0.50))
    mdd_gap = max(0.0, mdd_s - mdd_spy)
    excess_adj = excess - scale * mdd_gap
    sh_s = float(m.get("sharpe") or 0.0)
    sh_spy = float(spy_r["sharpe"])
    cal_s = float(m.get("calmar") or 0.0)
    cal_spy = float(spy_r["calmar"])
    caps = CAPS
    comps = {
        "return_abs": _clip(cagr / caps["cagr_full"]),
        "excess_return": _clip(0.5 + excess_adj / caps["excess_full"]),
        "mdd_vs_spy": _clip(0.5 + (mdd_spy - mdd_s) / caps.get("mdd_vs_spy_full", 0.20)),
        "sharpe_vs_spy": _clip(0.5 + (sh_s - sh_spy) / caps.get("sharpe_vs_spy_full", 0.80)),
        "calmar_vs_spy": _clip(0.5 + (cal_s - cal_spy) / caps.get("calmar_vs_spy_full", 0.80)),
        "pct_positive": stab["pct_positive"],
        "pct_beat_spy": stab["pct_beat_spy"],
        "worst_window": _clip(1 + stab["worst_window"] / caps["worst_window_full"]),
    }
    w_period = {k: float(W[k]) for k in comps if k in W}
    s = sum(w_period.values()) or 1.0
    w_period = {k: v / s for k, v in w_period.items()}
    raw = sum(w_period[k] * comps[k] for k in w_period)
    # spy_factor uses adjusted excess as if it were the segment excess
    m_for_spy = dict(m)
    m_for_spy["cagr"] = spy_cagr + excess_adj  # so excess_raw = excess_adj
    spyf = _spy_factor(equity, spy_close, start, end, m_for_spy)
    quality = raw * spyf["spy_factor"]
    return {
        "metrics": m, "rolling": stab, "components": comps, "raw": raw,
        "spy_factor": spyf, "quality": quality,
        "excess_cagr": excess, "excess_cagr_adj": excess_adj,
        "spy_sharpe": sh_spy, "spy_calmar": cal_spy, "spy_max_drawdown": mdd_spy,
        "haircut_cagr_drag": haircut_cagr_drag, "mdd_gap": mdd_gap,
    }


def _score_folds_v4(res, spy, folds_cfg, window_days: int, haircut_info=None):
    """Aggregate v4 period quality across pre-2021 folds. Does NOT mix in robustness."""
    rows = []
    min_tr = int(folds_cfg.get("min_trades") or 0)
    for f in folds_cfg["windows"]:
        row = _fold_period_metrics_v4(res.equity, res.trades, spy, f["start"], f["end"],
                                      res.exposure, window_days)
        q = row["quality"]
        trades = int(row["metrics"]["trades"])
        thin = 1.0
        if min_tr and trades < min_tr:
            thin = trades / min_tr
            q = q * thin
        rows.append({
            "id": f["id"], "start": f["start"], "end": f["end"], "regime": f.get("regime"),
            "quality": q, "quality_before_thin": row["quality"], "thin_factor": thin,
            "trades": trades, "cagr": row["metrics"]["cagr"], "max_drawdown": row["metrics"]["max_drawdown"],
            "sharpe": row["metrics"]["sharpe"], "calmar": row["metrics"].get("calmar"),
            "excess_cagr": row["excess_cagr"], "excess_cagr_adj": row["excess_cagr_adj"],
            "spy_cagr": row["metrics"].get("spy_cagr", 0.0),
            "spy_sharpe": row["spy_sharpe"], "spy_calmar": row["spy_calmar"],
            "spy_max_drawdown": row["spy_max_drawdown"],
            "avg_exposure": row["metrics"].get("avg_exposure"),
            "win_rate": row["metrics"].get("win_rate"),
            "rolling": row["rolling"], "components": row["components"],
            "spy_factor": row["spy_factor"]["spy_factor"] if isinstance(row["spy_factor"], dict) else row["spy_factor"],
            "spy_factor_detail": row["spy_factor"],
            "mdd_gap": row["mdd_gap"],
        })
    qs = np.array([r["quality"] for r in rows], dtype=float)
    q_min = float(qs.min()) if len(qs) else 0.0
    q_second = float(np.partition(qs, 1)[1]) if len(qs) >= 2 else q_min
    q_mean = float(qs.mean()) if len(qs) else 0.0
    q_std = float(qs.std(ddof=0)) if len(qs) else 0.0
    wmin = float(folds_cfg.get("min_weight", 0.65))
    w2 = float(folds_cfg.get("second_min_weight", 0.35))
    fold_core = wmin * q_min + w2 * q_second
    disp = folds_cfg.get("dispersion") or {}
    std_full = float(disp.get("std_full", 0.20))
    max_pen = float(disp.get("max_penalty", 0.40))
    penalty = min(1.0, (q_std / std_full) if std_full else 0.0) * max_pen
    fold_aggregate = fold_core * (1.0 - penalty)
    worst = rows[int(qs.argmin())] if len(rows) else {}
    pack = {"windows": rows, "min": q_min, "second_min": q_second, "mean": q_mean, "std": q_std,
            "dispersion_penalty": penalty, "core": fold_core, "aggregate": fold_aggregate,
            "worst_fold": worst.get("id"), "n_folds": len(rows),
            "aggregate_method": folds_cfg.get("aggregate", "robust_min")}
    if haircut_info:
        pack["synthetic_haircut"] = haircut_info
    spyf = {"spy_factor": float(np.mean([r["spy_factor"] for r in rows])) if rows else 1.0,
            "note": "v4: spy_factor is applied per fold on MDD-adjusted excess; this field is the unweighted mean"}
    return pack, fold_aggregate, spyf


def _wrap_res_equity(res, equity):
    """Shallow copy of a BTResult with a different equity series (trades/exposure unchanged)."""
    return type(res)(equity=equity, exposure=res.exposure, trades=res.trades,
                     violations=res.violations, max_requested_stock_weight=res.max_requested_stock_weight,
                     **({"stock_exposure": res.stock_exposure} if hasattr(res, "stock_exposure") else {}))


def _fold_aggregate_only(res, spy, folds_cfg, window_days, data=None, apply_haircut=True):
    annual = float((SCORING.get("synthetic_haircut") or {}).get("annual_drag", 0.0))
    if apply_haircut and annual > 0 and data is not None:
        syn = _synthetic_2x_weight(res, data)
        eq = _haircut_equity(res.equity, syn, annual)
        res_h = _wrap_res_equity(res, eq)
        info = {"annual_drag": annual, "mean_syn_weight": float(syn.loc[folds_cfg.get("robustness_window", {}).get("start", "1999-01-01"):folds_cfg.get("robustness_window", {}).get("end", "2020-12-31")].mean()) if len(syn) else 0.0}
        pack, agg, _ = _score_folds_v4(res_h, spy, folds_cfg, window_days, haircut_info=info)
        return agg, pack
    pack, agg, _ = _score_folds_v4(res, spy, folds_cfg, window_days)
    return agg, pack



_IRX_CLOSE = None
_BENCH_CACHE = {}


def _load_irx_close() -> pd.Series:
    """13-week T-bill yield ^IRX, percent (e.g. 5.12). Local cache only; no download."""
    global _IRX_CLOSE
    if _IRX_CLOSE is None:
        path = os.path.join(ENGINE_DIR, "data", "rates", "IDX_IRX.csv.gz")
        df = pd.read_csv(path, index_col=0, parse_dates=True)
        s = pd.to_numeric(df["Close"], errors="coerce")
        s = s.where(s > 0, np.nan).ffill()
        s.name = "IRX"
        _IRX_CLOSE = s
    return _IRX_CLOSE


def _benchmark_90_10_equity(spy_close: pd.Series, spy_w: float = 0.90):
    """90% SPY + 10% T-bills (^IRX/252), rebalanced on the first trading day of each month.

    NAV starts at 1.0 on the first close (no same-day return), matching backtester equity.
    Returns (equity, spy_exposure) aligned to spy_close.
    """
    spy = spy_close.astype(float).dropna()
    yld = (_load_irx_close().reindex(spy.index).ffill().bfill().clip(lower=0.0) / 100.0)
    cash_r = yld / 252.0
    spy_r = spy.pct_change().fillna(0.0)
    months = spy.index.to_period("M")
    n = len(spy)
    eq = np.empty(n, dtype=float)
    exp = np.empty(n, dtype=float)
    nav = 1.0
    w = float(spy_w)
    eq[0] = nav
    exp[0] = w
    sr = spy_r.to_numpy()
    cr = cash_r.to_numpy()
    for i in range(1, n):
        if months[i] != months[i - 1]:
            w = float(spy_w)
        port = w * sr[i] + (1.0 - w) * cr[i]
        nav *= (1.0 + port)
        eq[i] = nav
        denom = 1.0 + port
        w = 0.0 if denom == 0 else (w * (1.0 + sr[i]) / denom)
        exp[i] = w
    equity = pd.Series(eq, index=spy.index, name="bench_90_10")
    exposure = pd.Series(exp, index=spy.index, name="exposure")
    return equity, exposure


def _score_benchmark_90_10(spy: pd.Series, folds_cfg, window_days: int) -> dict:
    """Fold-aggregate of the 90/10 benchmark on the current scoring folds (pre-2021 only). Cached."""
    cfg_b = SCORING.get("benchmark_90_10") or {}
    spy_w = float(cfg_b.get("spy_weight", 0.90))
    win_key = tuple((w["id"], w["start"], w["end"]) for w in (folds_cfg.get("windows") or []))
    rob_win = folds_cfg.get("robustness_window") or {}
    key = (str(SCORING.get("version")), win_key, spy_w,
           str(spy.index[0].date()), str(spy.index[-1].date()), float(spy.iloc[0]), float(spy.iloc[-1]))
    if key in _BENCH_CACHE:
        return _BENCH_CACHE[key]
    eq, exp = _benchmark_90_10_equity(spy, spy_w=spy_w)
    from types import SimpleNamespace
    res_b = SimpleNamespace(equity=eq, exposure=exp, trades=pd.DataFrame(),
                            violations={}, max_requested_stock_weight=0.0)
    cfg = dict(folds_cfg)
    cfg["min_trades"] = int(cfg_b.get("min_trades_for_benchmark", 0))
    pack, agg, _ = _score_folds_v4(res_b, spy, cfg, window_days)
    start = rob_win.get("start") or (folds_cfg["windows"][0]["start"] if folds_cfg.get("windows") else eq.index[0])
    end = rob_win.get("end") or (folds_cfg["windows"][-1]["end"] if folds_cfg.get("windows") else eq.index[-1])
    spy_m = _price_sharpe_calmar(spy, start, end)
    b_m = _price_sharpe_calmar(eq, start, end)
    out = {
        "name": "90% SPY + 10% T-bills",
        "spy_weight": spy_w,
        "cash_weight": float(cfg_b.get("cash_weight", 1.0 - spy_w)),
        "cash_source": cfg_b.get("cash_source", "IRX"),
        "rebalance": cfg_b.get("rebalance", "monthly"),
        "fold_aggregate": float(agg),
        "folds": {"windows": pack.get("windows"), "min": pack.get("min"), "second_min": pack.get("second_min"),
                  "mean": pack.get("mean"), "std": pack.get("std"), "aggregate": pack.get("aggregate"),
                  "core": pack.get("core"), "dispersion_penalty": pack.get("dispersion_penalty"),
                  "worst_fold": pack.get("worst_fold")},
        "window": {"start": str(start), "end": str(end)},
        "cagr": b_m["cagr"], "max_drawdown": b_m["max_drawdown"], "sharpe": b_m["sharpe"],
        "spy_cagr": spy_m["cagr"], "spy_max_drawdown": spy_m["max_drawdown"],
    }
    _BENCH_CACHE[key] = out
    return out


def _quality_v4(mod, d_val, params, res, spy, robustness: bool = True):
    """v4 quality + worst-case robustness on pre-2021 data only. Constitution vetoes are handled by score()."""
    folds_cfg = SCORING.get("folds") or {}
    window_days = int((SCORING.get("period") or {}).get("window_days", 252))
    annual = float((SCORING.get("synthetic_haircut") or {}).get("annual_drag", 0.015))
    syn = _synthetic_2x_weight(res, d_val)
    eq_hc = _haircut_equity(res.equity, syn, annual)
    res_hc = _wrap_res_equity(res, eq_hc)
    rob_win = folds_cfg.get("robustness_window") or {"start": "1999-01-01", "end": "2020-12-31"}
    mean_syn = float(syn.loc[rob_win["start"]:rob_win["end"]].mean()) if len(syn) else 0.0
    haircut_info = {
        "annual_drag": annual,
        "mean_syn_weight_1999_2020": mean_syn,
        "implied_cagr_drag_1999_2020": annual * mean_syn,
        "note": "scoring equity only; constitution vetoes use raw equity",
    }
    pack, base_agg, spyf = _score_folds_v4(res_hc, spy, folds_cfg, window_days, haircut_info=haircut_info)

    cfg_r = SCORING.get("robustness") or {}
    trials = [{"name": "base", "fold_aggregate": base_agg, "kind": "base"}]
    extra_bts = 0
    budget = int(cfg_r.get("max_extra_backtests", 16))
    notes = []

    if robustness:
        for cm in (cfg_r.get("cost_multipliers") or [2.0]):
            if extra_bts >= budget:
                notes.append(f"skipped remaining cost/param trials at budget {budget}")
                break
            try:
                _, r2 = _bt(mod, d_val, params, cost_mult=float(cm))
                agg, _ = _fold_aggregate_only(r2, spy, folds_cfg, window_days, data=d_val, apply_haircut=True)
                trials.append({"name": f"cost_x{cm}", "fold_aggregate": float(agg), "kind": "cost"})
            except Exception as e:
                trials.append({"name": f"cost_x{cm}", "fold_aggregate": 0.0, "kind": "cost", "error": f"{type(e).__name__}: {e}"})
            extra_bts += 1

        # joint param moves first (cheap, 2 BTs), then individual until the budget is gone
        num = _numeric_params(params)
        for jf in (cfg_r.get("joint_factors") or []):
            if extra_bts >= budget:
                break
            if not num:
                break
            p = dict(params)
            for k, v in num.items():
                nv = v * float(jf)
                if isinstance(v, int):
                    nv = int(round(nv))
                    if nv == v:
                        nv = v + (1 if jf > 1 else -1)
                    if nv < 1:
                        nv = 1
                p[k] = nv
            try:
                _, rp = _bt(mod, d_val, p)
                agg, _ = _fold_aggregate_only(rp, spy, folds_cfg, window_days, data=d_val, apply_haircut=True)
                trials.append({"name": f"joint_x{jf}", "fold_aggregate": float(agg), "kind": "joint"})
            except Exception as e:
                trials.append({"name": f"joint_x{jf}", "fold_aggregate": 0.0, "kind": "joint", "error": f"{type(e).__name__}: {e}"})
            extra_bts += 1

        # Prefer economically meaningful names when we have to drop some individual trials
        prefer = ("lookback", "ma_", "vol", "days", "cap", "target", "stop", "weight", "budget", "hold", "breach", "slope")
        keys = list(num.keys())
        keys.sort(key=lambda k: (0 if any(s in k.lower() for s in prefer) else 1, k))
        for k in keys:
            for f in (cfg_r.get("param_factors") or [0.8, 1.2]):
                if extra_bts >= budget:
                    notes.append(f"param budget reached after {extra_bts} extra backtests")
                    break
                v = num[k]
                nv = v * float(f)
                if isinstance(v, int):
                    nv = int(round(nv))
                    if nv == v:
                        nv = v + (1 if f > 1 else -1)
                    if nv < 1:
                        continue
                p = dict(params)
                p[k] = nv
                try:
                    _, rp = _bt(mod, d_val, p)
                    agg, _ = _fold_aggregate_only(rp, spy, folds_cfg, window_days, data=d_val, apply_haircut=True)
                    trials.append({"name": f"{k}x{f}", "fold_aggregate": float(agg), "kind": "param"})
                except Exception as e:
                    trials.append({"name": f"{k}x{f}", "fold_aggregate": 0.0, "kind": "param", "error": f"{type(e).__name__}: {e}"})
                extra_bts += 1
            if extra_bts >= budget:
                break

        # Start-date shifts: reuse the haircutted base equity (no extra backtest)
        for sh in (cfg_r.get("start_shift_trading_days") or []):
            shifted = _shift_fold_windows(folds_cfg, spy.index, int(sh))
            if not shifted.get("windows"):
                continue
            try:
                agg, _ = _fold_aggregate_only(res_hc, spy, shifted, window_days, data=None, apply_haircut=False)
                trials.append({"name": f"start_shift_{sh}d", "fold_aggregate": float(agg), "kind": "start_shift"})
            except Exception as e:
                trials.append({"name": f"start_shift_{sh}d", "fold_aggregate": 0.0, "kind": "start_shift", "error": f"{type(e).__name__}: {e}"})

    aggs = [float(t["fold_aggregate"]) for t in trials]
    worst = min(aggs) if aggs else 0.0
    worst_name = trials[int(np.argmin(aggs))]["name"] if aggs else None
    if _is_scoring_v5():
        blend = SCORING.get("robustness_blend") or {}
        w_worst = float(blend.get("worst_weight", 0.65))
        w_base = float(blend.get("base_weight", 0.35))
        quality0 = w_worst * worst + w_base * base_agg
        blend_note = f"v5: quality0 = {w_worst}*worst_case + {w_base}*fold_aggregate"
    else:
        w_rob = float(W.get("robustness", 0.22))
        quality0 = (1.0 - w_rob) * base_agg + w_rob * worst
        blend_note = f"v4: quality0 = {1.0 - w_rob}*fold_aggregate + {w_rob}*worst_case"
    cx = _complexity_penalty(params)
    to = _turnover_penalty(res.trades)
    quality = quality0 * (1.0 - cx["penalty"]) * (1.0 - to["penalty"])
    # representative components: worst fold of the base (haircutted) pack
    comps = dict(((pack.get("windows") or [{}])[int(np.argmin([w["quality"] for w in pack["windows"]]))] if pack.get("windows") else {}).get("components") or {})
    comps["robustness"] = _clip(worst / base_agg) if base_agg > 1e-9 else 0.0
    rob = {
        "window": rob_win,
        "use_worst_case": True,
        "base_fold_aggregate": base_agg,
        "worst_case_fold_aggregate": worst,
        "worst_case_name": worst_name,
        "robustness_ratio": (worst / base_agg) if base_agg > 1e-9 else 0.0,
        "n_extra_backtests": extra_bts,
        "budget": budget,
        "trials": trials,
        "notes": notes,
        "synthetic_haircut": haircut_info,
        "complexity": cx,
        "turnover": to,
        "quality0": quality0,
        "quality": quality,
        "blend_note": blend_note,
    }
    if _is_scoring_v5():
        try:
            rob["benchmark_90_10"] = _score_benchmark_90_10(spy, folds_cfg, window_days)
        except Exception as e:
            rob["benchmark_90_10"] = {"error": f"{type(e).__name__}: {e}", "fold_aggregate": None}
    pack["robustness"] = {"worst_case": worst, "worst_case_name": worst_name,
                          "ratio": rob["robustness_ratio"]}
    return pack, comps, base_agg, spyf, quality, rob


# ------------------------------------------------------------------ core scoring
def score(program_path: str, with_holdout: bool = False, robustness: bool = True) -> dict:
    mod = _load_module(program_path)
    params = dict(mod.PARAMS)
    meta = mod.STRATEGY_META
    full = load_universe(meta["universe"])
    d_val = _cut(full, VAL_END)                      # holdout is physically absent from scoring runs
    spy = d_val["SPY"]["Close"]
    sig, res = _bt(mod, d_val, params)
    tr, va = SPLITS["train"], SPLITS["validation"]
    m_train = segment_metrics(res.equity, res.trades, tr["start"], tr["end"], spy, MAX_LOSS + LOSS_TOL, res.exposure)
    m_val = segment_metrics(res.equity, res.trades, va["start"], va["end"], spy, MAX_LOSS + LOSS_TOL, res.exposure)

    # ---------------- hard vetoes ----------------
    # each veto: (message, closeness in [0,1]); closeness=0 for integrity violations (no gradient)
    hv = CONST["hard_vetoes"]
    vlist = []
    has_exit = any(bool(np.nan_to_num(s["exit"].astype(float)).any()) for s in sig.values() if "exit" in s.columns) \
        or bool(meta.get("max_hold_days")) \
        or any("stop_dist" in s.columns and s["stop_dist"].notna().any() for s in sig.values())
    if not has_exit:
        vlist.append(("no_exit_rule: 策略没有自己的出场（信号/止损/时间）", 0.0))
    if res.violations.get("averaging_down_attempts", 0) > 0:
        vlist.append((f"averaging_down: 浮亏加仓 {res.violations['averaging_down_attempts']} 次", 0.0))
    if "train_max_drawdown" in hv and m_train["max_drawdown"] > hv["train_max_drawdown"]["threshold"]:
        lim = hv["train_max_drawdown"]["threshold"]
        vlist.append((f"train_max_drawdown: 训练段回撤 {m_train['max_drawdown']:.1%} > {lim:.0%}", lim / m_train["max_drawdown"]))
    lim = hv["validation_max_drawdown"]["threshold"]
    if m_val["max_drawdown"] > lim:
        vlist.append((f"validation_max_drawdown: 验证段回撤 {m_val['max_drawdown']:.1%} > {lim:.0%}", lim / m_val["max_drawdown"]))
    mt = hv["min_validation_trades"]["threshold"]
    if m_val["trades"] < mt:
        vlist.append((f"min_validation_trades: 验证段只有 {m_val['trades']} 笔 < {mt}", m_val["trades"] / mt))
    cap = hv["single_stock_weight_cap"]["threshold"]
    if res.max_requested_stock_weight > cap + 1e-9:
        vlist.append((f"single_stock_weight_cap: 单只个股目标权重 {res.max_requested_stock_weight:.0%} > {cap:.0%}",
                      cap / res.max_requested_stock_weight))
    if m_val["trades"] > 0 and m_val["trades_loss_gt_max"] / m_val["trades"] > 0.05:
        frac = m_val["trades_loss_gt_max"] / m_val["trades"]
        vlist.append((f"single_trade_loss: 验证段 {m_val['trades_loss_gt_max']}/{m_val['trades']} 笔亏损 > 10%（跳空击穿止损 > 5%）", 0.05 / frac))
    la = lookahead_check(mod, d_val, params, sig)
    if la:
        vlist.append(("look_ahead: " + "; ".join(la), 0.0))
    vetoes = [m for m, _ in vlist]

    # ---------------- robustness / quality ----------------
    folds_cfg = SCORING.get("folds")
    if _is_scoring_v4():
        fold_pack, comps, raw_score, spyf, quality, rob = _quality_v4(
            mod, d_val, params, res, spy, robustness=robustness)
        closeness = float(np.prod([c for _, c in vlist])) if vlist else 1.0
        combined = final_score(quality, bool(vlist), closeness)
        stab = {}
        if SCORING.get("period"):
            stab = _rolling_stats(res.equity, spy, va["start"], va["end"], int(SCORING["period"]["window_days"]))
        out = {"id": meta.get("id"), "name": meta.get("name"), "style": meta.get("style"),
               "constitution_version": CONST["version"], "passed_constitution": not vetoes, "vetoes": vetoes,
               "scoring_version": SCORING["version"], "spy_factor": spyf, "rolling": stab,
               "combined_score": combined, "score_if_no_veto": quality, "raw_quality_before_spy_factor": raw_score,
               "veto_closeness": closeness, "score_components": comps,
               "robustness": rob, "train": m_train, "validation": m_val,
               "max_requested_stock_weight": res.max_requested_stock_weight, "meta": meta, "params": params,
               "folds": fold_pack,
               "complexity": (rob or {}).get("complexity"),
               "turnover": (rob or {}).get("turnover"),
               "synthetic_haircut": (rob or {}).get("synthetic_haircut")}
        if _is_scoring_v5():
            bench = (rob or {}).get("benchmark_90_10") or {}
            b_agg = bench.get("fold_aggregate")
            s_agg = float((fold_pack or {}).get("aggregate") or 0.0)
            beats = (b_agg is None) or (s_agg + 1e-12 >= float(b_agg))
            out["benchmark_90_10"] = bench
            out["beats_90_10"] = bool(beats)
            out["eliminated_vs_90_10"] = (not beats) and (b_agg is not None)
            if out["eliminated_vs_90_10"] and not vetoes:
                # Scoring elimination, not a constitution veto: cap below the 0.30 pass floor,
                # keep a quality gradient so a closer miss still outranks a far miss.
                combined = min(0.2999, 0.30 * quality)
                out["combined_score"] = combined
                out["elimination_reason"] = (
                    f"fold_aggregate {s_agg:.4f} < 90/10 fold_aggregate {float(b_agg):.4f} "
                    f"(pre-2021 walk-forward return-stability metric)"
                )
        if with_holdout:  # REPORT ONLY — computed after the score is fixed, never fed back into it
            sig_f, res_f = _bt(mod, full, params)
            spy_f = full["SPY"]["Close"]
            ho = SPLITS["holdout"]
            out["holdout"] = segment_metrics(res_f.equity, res_f.trades, ho["start"], ho["end"], spy_f, MAX_LOSS + LOSS_TOL, res_f.exposure)
            out["stress"] = {k: window_stats(res_f.equity, spy_f, w["start"], w["end"]) for k, w in CONST["stress_windows"].items()}
            out["_equity"] = res_f.equity
            out["_trades"] = res_f.trades
        return out

    rob_win = (folds_cfg or {}).get("robustness_window") or va
    rob_start, rob_end = rob_win["start"], rob_win["end"]
    m_rob = segment_metrics(res.equity, res.trades, rob_start, rob_end, spy, MAX_LOSS, res.exposure)
    base_sh = m_rob["sharpe"]
    rob = {"cost_2x_sharpe": None, "param_sharpes": {}, "cost_score": 0.0, "param_score": 0.0,
           "window": {"start": rob_start, "end": rob_end}, "base_sharpe": base_sh}
    if robustness:
        _, res2 = _bt(mod, d_val, params, cost_mult=2.0)
        m2 = segment_metrics(res2.equity, res2.trades, rob_start, rob_end, spy, MAX_LOSS)
        rob["cost_2x_sharpe"] = m2["sharpe"]
        rob["cost_2x_cagr"] = m2["cagr"]
        rob["cost_score"] = _clip(m2["sharpe"] / base_sh) if base_sh > 0 else 0.0
        ps = []
        for k, f, p in _perturbations(params):
            _, rp = _bt(mod, d_val, p)
            mp = segment_metrics(rp.equity, rp.trades, rob_start, rob_end, spy, MAX_LOSS)
            rob["param_sharpes"][f"{k}x{f}"] = mp["sharpe"]
            ps.append(mp["sharpe"])
        if ps:
            rob["param_score"] = _clip(np.mean(ps) / base_sh) if base_sh > 0 else 0.0
        else:
            rob["param_score"] = rob["cost_score"]
            rob["param_note"] = "no numeric params; param_score = cost_score"
    robustness_score = 0.5 * rob["cost_score"] + 0.5 * rob["param_score"]

    # Official validation rolling (always reported; v2 uses it for the score, v3 only reports it)
    stab = {}
    if SCORING.get("period"):
        stab = _rolling_stats(res.equity, spy, va["start"], va["end"], int(SCORING["period"]["window_days"]))

    fold_pack = None
    if folds_cfg:  # scoring_v3: multi-fold quality on pre-2021 regimes
        fold_pack, comps, raw_score, spyf, quality = _score_folds(
            res, spy, folds_cfg, robustness_score, int((SCORING.get("period") or {}).get("window_days", 252)))
    elif SCORING.get("period"):
        comps = {
            "return_abs": _clip(m_val["cagr"] / CAPS["cagr_full"]),
            "excess_return": _clip(0.5 + m_val.get("excess_cagr", 0.0) / CAPS["excess_full"]),
            "pct_positive": stab["pct_positive"],
            "pct_beat_spy": stab["pct_beat_spy"],
            "worst_window": _clip(1 + stab["worst_window"] / CAPS["worst_window_full"]),
            "sharpe": _clip(m_val["sharpe"] / CAPS["sharpe_full"]),
            "calmar": _clip(m_val["calmar"] / CAPS["calmar_full"]),
            "robustness": robustness_score,
        }
        raw_score = sum(W[k] * comps[k] for k in W)
        spyf = _spy_factor(res.equity, spy, va["start"], va["end"], m_val)
        quality = raw_score * spyf["spy_factor"]
    else:
        comps = {
            "sharpe": _clip(m_val["sharpe"] / CAPS["sharpe_full"]),
            "calmar": _clip(m_val["calmar"] / CAPS["calmar_full"]),
            "excess_return": _clip(0.5 + m_val.get("excess_cagr", 0.0) / CAPS["excess_full"]),
            "robustness": robustness_score,
            "payoff": _clip((m_val["profit_factor"] - 1.0) / (CAPS["profit_factor_full"] - 1.0)),
            "low_correlation": _clip(1 - abs(m_val.get("corr_spy", 0.0))),
        }
        raw_score = sum(W[k] * comps[k] for k in W)
        spyf = {"spy_factor": 1.0}
        quality = raw_score

    closeness = float(np.prod([c for _, c in vlist])) if vlist else 1.0
    combined = final_score(quality, bool(vlist), closeness)

    out = {"id": meta.get("id"), "name": meta.get("name"), "style": meta.get("style"),
           "constitution_version": CONST["version"], "passed_constitution": not vetoes, "vetoes": vetoes,
           "scoring_version": SCORING["version"], "spy_factor": spyf, "rolling": stab,
           "combined_score": combined, "score_if_no_veto": quality, "raw_quality_before_spy_factor": raw_score,
           "veto_closeness": closeness, "score_components": comps,
           "robustness": rob, "train": m_train, "validation": m_val,
           "max_requested_stock_weight": res.max_requested_stock_weight, "meta": meta, "params": params}
    if fold_pack:
        out["folds"] = fold_pack

    if with_holdout:  # REPORT ONLY — computed after the score is fixed, never fed back into it
        sig_f, res_f = _bt(mod, full, params)
        spy_f = full["SPY"]["Close"]
        ho = SPLITS["holdout"]
        out["holdout"] = segment_metrics(res_f.equity, res_f.trades, ho["start"], ho["end"], spy_f, MAX_LOSS + LOSS_TOL, res_f.exposure)
        out["stress"] = {k: window_stats(res_f.equity, spy_f, w["start"], w["end"]) for k, w in CONST["stress_windows"].items()}
        out["_equity"] = res_f.equity
        out["_trades"] = res_f.trades
    return out



def _fold_period_metrics(equity, trades, spy_close, start, end, exposure, window_days: int) -> dict:
    """v2-style period quality (no robustness) on [start, end], using current W/CAPS/SPYF."""
    m = segment_metrics(equity, trades, start, end, spy_close, MAX_LOSS + LOSS_TOL, exposure)
    stab = _rolling_stats(equity, spy_close, start, end, window_days)
    comps = {
        "return_abs": _clip(m["cagr"] / CAPS["cagr_full"]),
        "excess_return": _clip(0.5 + m.get("excess_cagr", 0.0) / CAPS["excess_full"]),
        "pct_positive": stab["pct_positive"],
        "pct_beat_spy": stab["pct_beat_spy"],
        "worst_window": _clip(1 + stab["worst_window"] / CAPS["worst_window_full"]),
        "sharpe": _clip(m["sharpe"] / CAPS["sharpe_full"]),
        "calmar": _clip(m["calmar"] / CAPS["calmar_full"]),
    }
    w_period = {k: W[k] for k in comps}
    s = sum(w_period.values()) or 1.0
    w_period = {k: v / s for k, v in w_period.items()}
    raw = sum(w_period[k] * comps[k] for k in w_period)
    spyf = _spy_factor(equity, spy_close, start, end, m)
    quality = raw * spyf["spy_factor"]
    return {"metrics": m, "rolling": stab, "components": comps, "raw": raw,
            "spy_factor": spyf, "quality": quality}


def _score_folds(res, spy, folds_cfg, robustness_score, window_days: int):
    """Aggregate v2-style period quality across pre-2021 folds (scoring v3). Constitution vetoes are unchanged."""
    rows = []
    min_tr = int(folds_cfg.get("min_trades") or 0)
    for f in folds_cfg["windows"]:
        row = _fold_period_metrics(res.equity, res.trades, spy, f["start"], f["end"], res.exposure, window_days)
        q = row["quality"]
        trades = int(row["metrics"]["trades"])
        thin = 1.0
        if min_tr and trades < min_tr:
            thin = trades / min_tr
            q = q * thin
        rows.append({
            "id": f["id"], "start": f["start"], "end": f["end"], "regime": f.get("regime"),
            "quality": q, "quality_before_thin": row["quality"], "thin_factor": thin,
            "trades": trades, "cagr": row["metrics"]["cagr"], "max_drawdown": row["metrics"]["max_drawdown"],
            "sharpe": row["metrics"]["sharpe"], "calmar": row["metrics"].get("calmar"),
            "excess_cagr": row["metrics"].get("excess_cagr", 0.0),
            "spy_cagr": row["metrics"].get("spy_cagr", 0.0),
            "avg_exposure": row["metrics"].get("avg_exposure"),
            "win_rate": row["metrics"].get("win_rate"),
            "rolling": row["rolling"], "components": row["components"],
            "spy_factor": row["spy_factor"]["spy_factor"] if isinstance(row["spy_factor"], dict) else row["spy_factor"],
            "spy_factor_detail": row["spy_factor"],
        })
    qs = np.array([r["quality"] for r in rows], dtype=float)
    q_min = float(qs.min()) if len(qs) else 0.0
    q_mean = float(qs.mean()) if len(qs) else 0.0
    q_std = float(qs.std(ddof=0)) if len(qs) else 0.0
    disp = folds_cfg.get("dispersion") or {}
    std_full = float(disp.get("std_full", 0.20))
    max_pen = float(disp.get("max_penalty", 0.40))
    penalty = min(1.0, (q_std / std_full) if std_full else 0.0) * max_pen
    fold_aggregate = q_min * (1.0 - penalty)
    w_rob = float(W.get("robustness", 0.0))
    quality = (1.0 - w_rob) * fold_aggregate + w_rob * robustness_score
    worst = rows[int(qs.argmin())] if len(rows) else {}
    comps = dict(worst.get("components") or {})
    comps["robustness"] = robustness_score
    pack = {"windows": rows, "min": q_min, "mean": q_mean, "std": q_std,
            "dispersion_penalty": penalty, "aggregate": fold_aggregate,
            "worst_fold": worst.get("id"), "n_folds": len(rows)}
    spyf = {"spy_factor": float(np.mean([r["spy_factor"] for r in rows])) if rows else 1.0,
            "note": "v3: spy_factor is applied per fold; this field is the unweighted mean across folds (not used as a second multiplier)"}
    return pack, comps, fold_aggregate, spyf, quality


def _rolling_stats(equity, spy_close, start, end, window: int) -> dict:
    """Rolling-window (default 252d = 12 months) returns inside the validation segment, strategy vs SPY."""
    eq = equity.loc[start:end]
    sp = spy_close.reindex(eq.index).ffill()
    rs = (eq / eq.shift(window) - 1).dropna()
    rb = (sp / sp.shift(window) - 1).reindex(rs.index)
    if len(rs) == 0:
        return {"n_windows": 0, "pct_positive": 0.0, "pct_beat_spy": 0.0, "worst_window": -1.0,
                "median_window": 0.0, "std_window": 0.0, "window_days": window}
    return {"n_windows": int(len(rs)), "window_days": window,
            "pct_positive": float((rs > 0).mean()), "pct_beat_spy": float((rs > rb).mean()),
            "worst_window": float(rs.min()), "median_window": float(rs.median()), "std_window": float(rs.std()),
            "spy_pct_positive": float((rb > 0).mean()), "spy_worst_window": float(rb.min())}


def _spy_factor(equity, spy_close, start, end, m_val) -> dict:
    """scoring_v2: multiplicative penalty for trailing SPY (raw) and trailing vol-matched SPY. See scoring_v2.yaml."""
    if not SPYF:
        return {"spy_factor": 1.0}
    eq = equity.loc[start:end]
    sp = spy_close.reindex(eq.index).ffill()
    rs, rb = eq.pct_change().dropna(), sp.pct_change().dropna()
    rs, rb = rs.align(rb, join="inner")
    sd_b = float(rb.std())
    k = min(1.0, float(rs.std()) / sd_b) if sd_b > 0 else 1.0
    years = max(1e-9, float(m_val.get("years", len(rb) / 252)))
    cagr_vm = float(np.prod(1 + k * rb.values) ** (1 / years) - 1)
    ex_raw = float(m_val["cagr"] - m_val.get("spy_cagr", 0.0))
    ex_vm = float(m_val["cagr"] - cagr_vm)
    pen_raw = min(1.0, max(SPYF["raw_floor"], 1 + ex_raw / SPYF["raw_scale"]))
    pen_vm = min(1.0, max(SPYF["volmatched_floor"], 1 + ex_vm / SPYF["volmatched_scale"]))
    b = SPYF.get("blend", 0.5)
    return {"spy_factor": b * pen_raw + (1 - b) * pen_vm, "pen_raw": pen_raw, "pen_volmatched": pen_vm,
            "k_vol": k, "spy_volmatched_cagr": cagr_vm, "excess_raw": ex_raw, "excess_volmatched": ex_vm}


def final_score(raw: float, vetoed: bool, closeness: float) -> float:
    """v2/v3: passed -> 0.30 + 0.70*raw in [0.30, 1.00]; vetoed -> 0.30*raw*closeness in [0, 0.30).
    Any passing program always outranks any vetoed one, while vetoed programs still get a gradient
    pointing towards compliance. Integrity violations have closeness 0 (score 0)."""
    if CONST["version"] == "v1":
        return 0.0 if vetoed else raw
    if not vetoed:
        return 0.30 + 0.70 * raw
    return min(0.2999, 0.30 * raw * max(0.0, min(1.0, closeness)))


def _to_result(rep: dict):
    metrics = {"combined_score": float(rep["combined_score"]),
               "passed_constitution": 1.0 if rep["passed_constitution"] else 0.0,
               "score_if_no_veto": float(rep["score_if_no_veto"]),
               "veto_closeness": float(rep.get("veto_closeness", 1.0)),
               "spy_factor": float(rep.get("spy_factor", {}).get("spy_factor", 1.0)),
               "val_excess_volmatched": float(rep.get("spy_factor", {}).get("excess_volmatched", 0.0))}
    for k in ("pct_positive", "pct_beat_spy", "worst_window"):
        if k in (rep.get("rolling") or {}):
            metrics[f"roll12_{k}"] = float(rep["rolling"][k])
    for k in ("cagr", "max_drawdown", "sharpe", "calmar", "trades", "profit_factor", "excess_cagr", "corr_spy", "win_rate"):
        metrics[f"val_{k}"] = float(rep["validation"].get(k, 0.0))
    for k in ("cagr", "max_drawdown", "sharpe", "trades"):
        metrics[f"train_{k}"] = float(rep["train"].get(k, 0.0))
    metrics.update({f"comp_{k}": float(v) for k, v in rep["score_components"].items()})
    folds = rep.get("folds") or {}
    if folds:
        metrics["fold_min"] = float(folds.get("min", 0.0))
        metrics["fold_mean"] = float(folds.get("mean", 0.0))
        metrics["fold_std"] = float(folds.get("std", 0.0))
        metrics["fold_aggregate"] = float(folds.get("aggregate", 0.0))
        metrics["fold_dispersion_penalty"] = float(folds.get("dispersion_penalty", 0.0))
        if folds.get("second_min") is not None:
            metrics["fold_second_min"] = float(folds.get("second_min", 0.0))
        if folds.get("core") is not None:
            metrics["fold_core"] = float(folds.get("core", 0.0))
        rob = rep.get("robustness") or {}
        if rob.get("worst_case_fold_aggregate") is not None:
            metrics["robust_worst_case"] = float(rob["worst_case_fold_aggregate"])
            metrics["robust_ratio"] = float(rob.get("robustness_ratio") or 0.0)
        if rep.get("complexity"):
            metrics["complexity_penalty"] = float(rep["complexity"].get("penalty") or 0.0)
        if rep.get("turnover"):
            metrics["turnover_penalty"] = float(rep["turnover"].get("penalty") or 0.0)
        if "beats_90_10" in rep:
            metrics["beats_90_10"] = 1.0 if rep.get("beats_90_10") else 0.0
            metrics["eliminated_vs_90_10"] = 1.0 if rep.get("eliminated_vs_90_10") else 0.0
            b = rep.get("benchmark_90_10") or {}
            if b.get("fold_aggregate") is not None:
                metrics["bench_90_10_fold_aggregate"] = float(b["fold_aggregate"])
            if b.get("cagr") is not None:
                metrics["bench_90_10_cagr"] = float(b["cagr"])
        for r in folds.get("windows") or []:
            fid = r["id"].replace("-", "")
            metrics[f"fold{fid}_quality"] = float(r["quality"])
            metrics[f"fold{fid}_cagr"] = float(r["cagr"])
            metrics[f"fold{fid}_mdd"] = float(r["max_drawdown"])
    artifacts = {"vetoes": "\n".join(rep["vetoes"]) or "none",
                 "feedback": _feedback(rep)}
    if EvaluationResult is not None:
        return EvaluationResult(metrics=metrics, artifacts=artifacts)
    return metrics


def _feedback(rep: dict) -> str:
    v = rep["validation"]
    t = rep["train"]
    lines = [f"Train 1995-2014: CAGR {t['cagr']:.2%}, MDD {t['max_drawdown']:.1%} (limit {CONST['hard_vetoes'].get('train_max_drawdown', {}).get('threshold', float('nan')):.0%}), trades {t['trades']}.",
             f"Validation 2015-2020: CAGR {v['cagr']:.2%}, MDD {v['max_drawdown']:.1%}, Sharpe {v['sharpe']:.2f}, "
             f"trades {v['trades']}, profit factor {v['profit_factor']:.2f}, SPY CAGR {v.get('spy_cagr', 0):.2%}."]
    if rep["vetoes"]:
        lines.append("Constitution VETO (score capped below 0.30, scaled by how close you are to compliance): "
                     + " | ".join(rep["vetoes"]))
    sf = rep.get("spy_factor") or {}
    if "pen_raw" in sf:
        lines.append(f"SPY factor {sf['spy_factor']:.2f} (multiplies quality): vs SPY {sf['excess_raw']:+.2%}/yr, "
                     f"vs volatility-matched SPY ({sf['k_vol']:.0%} of SPY risk, CAGR {sf['spy_volmatched_cagr']:.2%}) "
                     f"{sf['excess_volmatched']:+.2%}/yr. Beating SPY outright gives factor 1.0.")
    ro = rep.get("rolling") or {}
    if ro.get("n_windows"):
        lines.append(f"Rolling {ro['window_days']}-day windows (validation): positive {ro['pct_positive']:.0%}, "
                     f"beat SPY {ro['pct_beat_spy']:.0%}, worst {ro['worst_window']:+.1%}, median {ro['median_window']:+.1%}. "
                     "Objective: MAXIMUM return achieved CONSISTENTLY (low-risk-low-return scores poorly).")
    folds = rep.get("folds") or {}
    if folds.get("windows"):
        bits = [f"{r['id']} q={r['quality']:.3f} CAGR {r['cagr']:.1%} vs SPY {r.get('spy_cagr', 0):.1%} MDD {r['max_drawdown']:.1%} n={r['trades']}"
                for r in folds["windows"]]
        if _is_scoring_v4():
            rob = rep.get("robustness") or {}
            lines.append(
                "Walk-forward folds v4 (pre-2021; aggregate = 0.65*min+0.35*second_min, then dispersion haircut; "
                "synthetic 2x days haircut 1.5pp/yr * weight; excess is MDD-adjusted vs SPY; "
                "robustness = WORST-CASE of cost x2 / param / joint / start-shift): "
                + " | ".join(bits)
                + f".  min={folds['min']:.3f} second={folds.get('second_min', 0):.3f} mean={folds['mean']:.3f} "
                f"std={folds['std']:.3f} penalty={folds['dispersion_penalty']:.2f} aggregate={folds['aggregate']:.3f} "
                f"worst={folds.get('worst_fold')} robust_worst={rob.get('worst_case_fold_aggregate', 0):.3f} "
                f"({rob.get('worst_case_name')}) cx={((rep.get('complexity') or {}).get('penalty') or 0):.3f} "
                f"to={((rep.get('turnover') or {}).get('penalty') or 0):.3f}."
            )
            lines.append("Beating SPY only by taking a deeper drawdown is not rewarded. Prefer simple, low-turnover rules. The 2021+ holdout is never shown.")
        else:
            lines.append("Walk-forward folds (pre-2021 only; score = min fold × dispersion haircut, then 15% robustness): "
                         + " | ".join(bits) + f".  min={folds['min']:.3f} mean={folds['mean']:.3f} std={folds['std']:.3f} "
                         f"penalty={folds['dispersion_penalty']:.2f} aggregate={folds['aggregate']:.3f} worst={folds.get('worst_fold')}.")
            lines.append("A rule that only works in 2016-2020 will score poorly. Improve the worst fold; the 2021+ holdout is never shown.")
    weak = sorted(rep["score_components"].items(), key=lambda kv: kv[1])[:2]
    lines.append("Weakest score components: " + ", ".join(f"{k}={x:.2f}" for k, x in weak))
    return "\n".join(lines)


def _fail(e: Exception, stage: str):
    metrics = {"combined_score": 0.0, "passed_constitution": 0.0, "error": 1.0}
    art = {"failure_stage": stage, "traceback": traceback.format_exc()[-3000:]}
    return EvaluationResult(metrics=metrics, artifacts=art) if EvaluationResult else metrics


# ------------------------------------------------------------------ evolution guards
FORBIDDEN = ["import evaluator", "from evaluator", "backtester", "constitution_v", "CONST[", "data.load", "yfinance", "import os", "from os", "import sys",
             "subprocess", "open(", "__import__", "importlib", "exec(", "eval(", "globals(", "setattr("]


def evolution_guard(program_path: str):
    """Extra vetoes applied only to evolved programs (OpenEvolve entry points)."""
    src = open(program_path, encoding="utf-8").read()
    bad = [tok for tok in FORBIDDEN if tok in src]
    mod = _load_module(program_path)
    allowed = set(CONST["evolution"]["universe_whitelist"])
    uni = mod.STRATEGY_META.get("universe")
    out = []
    if bad:
        out.append(f"forbidden_access: 策略代码里出现禁止的调用 {bad}")
    try:
        tickers = datamod.expand_universe(uni)
    except Exception:
        tickers = None
    forbidden_3x = set(datamod.LEVERAGED_3X_PLUS) | set(CONST["evolution"].get("forbidden_3x_examples") or [])
    if tickers is None or (uni == "SP500_CURRENT"):
        # SP500_CURRENT is loadable for research but not on the evolution whitelist (survivorship).
        out.append(f"universe_not_allowed: {uni} 不在进化白名单")
    else:
        extra = [t for t in tickers if t not in allowed]
        hit_3x = [t for t in tickers if t in forbidden_3x]
        if hit_3x:
            out.append(f"leverage_3x_or_higher: {hit_3x} 不在宪法允许的范围内（只允许 2 倍杠杆 ETF）")
        elif extra:
            out.append(f"universe_not_allowed: {extra} 不在进化白名单（共 {len(allowed)} 个允许标的）")
    return out


# ------------------------------------------------------------------ OpenEvolve entry points
def evaluate_stage1(program_path: str):
    """Fast sanity: imports, runs on data to 2014, makes >=1 trade in 2010-2014, passes one look-ahead cut."""
    try:
        g = evolution_guard(program_path)
        if g:
            m = {"combined_score": 0.0, "passed_constitution": 0.0}
            return EvaluationResult(metrics=m, artifacts={"vetoes": "\n".join(g)}) if EvaluationResult else m
        mod = _load_module(program_path)
        full = load_universe(mod.STRATEGY_META["universe"])
        d = _cut(full, "2014-12-31")
        sig, res = _bt(mod, d, dict(mod.PARAMS))
        m = segment_metrics(res.equity, res.trades, "2010-01-01", "2014-12-31", d["SPY"]["Close"], MAX_LOSS)
        la = lookahead_check(mod, d, dict(mod.PARAMS), sig, cuts=["2012-03-14"])
        ok = m["trades"] >= 1 and not la and np.isfinite(res.equity.iloc[-1])
        metrics = {"combined_score": 1.0 if ok else 0.0, "stage1_trades": float(m["trades"]),
                   "stage1_sharpe": float(m["sharpe"])}
        art = {"stage1": "ok" if ok else f"failed: trades={m['trades']} lookahead={la}"}
        return EvaluationResult(metrics=metrics, artifacts=art) if EvaluationResult else metrics
    except Exception as e:
        return _fail(e, "stage1")


def evaluate_stage2(program_path: str):
    try:
        rep = score(program_path)
        g = evolution_guard(program_path)
        if g:
            rep["vetoes"] = rep["vetoes"] + g
            rep["passed_constitution"] = False
            rep["combined_score"] = 0.0   # integrity violation: no gradient
        return _to_result(rep)
    except Exception as e:
        return _fail(e, "stage2")


def evaluate(program_path: str):
    return evaluate_stage2(program_path)


def full_report(program_path: str) -> dict:
    return score(program_path, with_holdout=True)
