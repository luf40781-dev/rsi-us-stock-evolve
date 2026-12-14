"""ISLAND 1 SEED (L3, constitution v4): Sector ETF momentum rotation.

Literature: sector / industry momentum is widely discussed (e.g. Quantified Strategies
summaries of Zarattini & Antonacci industry-trend work; Faber-style relative strength).
Those posts do not freeze every parameter, so the numbers below are labelled.

Each month hold the n_hold sector ETFs with the strongest positive 12-month total return
whose prior close is also above a 200-day moving average; otherwise cash in that sleeve.
Equal weight, sum <= 1. No leverage. Protective 10% stop as a dollar distance.

Universe is the nine original Select Sector SPDRs (listed 1998-12). XLRE (2015) and XLC
(2018) are omitted from the default list because they are missing in early walk-forward
folds; they may be added later if a program also guards on history length.

The 200-day gate is an OURS combination (crash-gap defence for the constitution 10% stop),
applied at the monthly rebalance only.
"""
import numpy as np
import pandas as pd

STRATEGY_META = {
    "id": "sector_momentum_seed",
    "name": "Sector ETF 12-month momentum rotation, else cash",
    "style": "sector_momentum",
    "universe": ["SPY", "XLK", "XLF", "XLE", "XLV", "XLI", "XLY", "XLP", "XLU", "XLB"],
    "entry_fill": "close",
    "exit_fill": "close",
    "max_hold_days": None,
    "param_provenance": {
        "lookback_days": "literature 12-month / 252 trading days (momentum / GEM family)",
        "n_hold": "OURS default 3 equal-weight sector sleeves (sum 1.00)",
        "abs_min_return": "literature absolute-momentum gate at 0",
        "ma_long": "OURS combination: 200-day gate at monthly rebalance only (Faber / PTJ family)",
        "tickers": "nine original Select Sector SPDRs, listed 1998-12; XLRE/XLC omitted (late start)",
        "stop_pct": "constitution 10% protective stop, written as dollar distance",
        "max_weight": "OURS: 1/n_hold",
    },
}

# EVOLVE-BLOCK-START
# Monthly, hold the 3 sector ETFs with the strongest positive 12-month return AND prior close > 200-day MA; else cash. Equal weight, no leverage.
PARAMS = {
    "lookback_days": 252,
    "n_hold": 3,
    "abs_min_return": 0.0,
    "max_weight": 0.34,
    "ma_long": 200,
    "stop_pct": 0.10,
    "tickers": ("XLK", "XLF", "XLE", "XLV", "XLI", "XLY", "XLP", "XLU", "XLB"),
}


def generate_signals(data, params):
    tickers = [t for t in (params.get("tickers") or ()) if t in data]
    if not tickers:
        df = data['SPY'] if 'SPY' in data else next(iter(data.values()))
        return {'SPY': pd.DataFrame({'entry': False, 'exit': True, 'weight': 0.0}, index=df.index)}
    lookback = max(2, int(params["lookback_days"]))
    n_hold = max(1, int(params["n_hold"]))
    abs_min = float(params["abs_min_return"])
    w = min(1.0, float(params["max_weight"]))
    ma_n = max(1, int(params.get("ma_long", 200)))
    stop_pct = float(params["stop_pct"])

    cal = data["SPY"].index if "SPY" in data else sorted(set().union(*[data[t].index for t in tickers]))
    cal = pd.DatetimeIndex(cal)
    months = cal.to_series().dt.to_period("M")
    is_rebalance = months != months.shift(1)
    is_rebalance.iloc[0] = False

    mom, above_ma = {}, {}
    for t in tickers:
        close = data[t]["Close"].reindex(cal)
        mom[t] = close.shift(1) / close.shift(lookback + 1) - 1.0
        ma = close.rolling(ma_n).mean()
        above_ma[t] = close.shift(1) > ma.shift(1)

    chosen = {t: pd.Series(False, index=cal) for t in tickers}
    for dt in cal[is_rebalance.fillna(False)]:
        scores = []
        for t in tickers:
            v = mom[t].get(dt, np.nan)
            ok_ma = bool(above_ma[t].get(dt, False))
            if v == v and v > abs_min and ok_ma:
                scores.append((v, t))
        scores.sort(reverse=True)
        for _, t in scores[:n_hold]:
            chosen[t].loc[dt] = True

    out = {}
    for t in tickers:
        df = data[t]
        target = chosen[t].replace(False, np.nan).reindex(df.index)
        reb = is_rebalance.reindex(df.index).fillna(False)
        target.loc[reb & target.isna()] = False
        target = target.ffill().fillna(False).astype(bool)
        prev = target.shift(1, fill_value=False)
        out[t] = pd.DataFrame(
            {
                "entry": (target & ~prev),
                "exit": (~target),
                "weight": w,
                "stop_dist": stop_pct * df["Close"].reindex(df.index),
            },
            index=df.index,
        )
    return out
# EVOLVE-BLOCK-END
