"""OPTIONAL SEED (constitution v4): large-cap stock momentum basket.

Universe is the fixed LIQUID_1999 basket in engine/data.py: large US names that traded
continuously from about 1998 through the sample end. THIS IS STILL SURVIVORSHIP-BIASED —
bankrupt, acquired, or fallen-out names are missing; AAPL was not a mega-cap in 1999.
See datamod.LIQUID_STOCKS_CAVEAT. Not a point-in-time S&P 500.

Each month hold up to n_hold names with the strongest positive 12-month return and prior
close above a 200-day MA, each capped at 20% (constitution single-stock cap). Protective
10% stop as a dollar distance.
"""
import numpy as np
import pandas as pd

# Keep the list explicit so evolution_guard sees a concrete whitelist subset.
LIQUID = (
    "MSFT", "AAPL", "INTC", "CSCO", "IBM", "ORCL", "TXN", "QCOM", "ADBE", "AMAT",
    "KO", "PEP", "PG", "JNJ", "MRK", "PFE", "ABT", "LLY", "BMY", "AMGN",
    "WMT", "HD", "COST", "MCD", "NKE", "DIS", "LOW", "SBUX",
    "XOM", "CVX",
    "JPM", "BAC", "WFC", "C", "AXP",
    "BA", "CAT", "MMM", "HON", "UNP", "GE",
    "T", "VZ",
)

STRATEGY_META = {
    "id": "stock_momentum_seed",
    "name": "Liquid-1999 stock 12-month momentum basket (survivorship-biased)",
    "style": "stock_momentum",
    "universe": ["SPY", *LIQUID],
    "entry_fill": "close",
    "exit_fill": "close",
    "max_hold_days": None,
    "param_provenance": {
        "lookback_days": "literature 12-month equity momentum",
        "n_hold": "OURS default 5 names × 20% (constitution cap)",
        "abs_min_return": "literature absolute-momentum gate at 0",
        "ma_long": "OURS combination: 200-day gate at monthly rebalance",
        "max_weight": "constitution 20% single-stock cap",
        "universe": "fixed liquid survivors; survivorship-biased (see data.LIQUID_STOCKS_CAVEAT)",
        "stop_pct": "constitution 10% protective stop, written as dollar distance",
    },
}

# EVOLVE-BLOCK-START
# Monthly, hold up to 5 liquid large-cap names with the strongest positive 12-month return AND prior close > 200-day MA; 20% each. Survivorship-biased basket.
PARAMS = {
    "lookback_days": 252,
    "n_hold": 5,
    "abs_min_return": 0.0,
    "max_weight": 0.20,
    "ma_long": 200,
    "stop_pct": 0.10,
    "tickers": LIQUID,
}


def generate_signals(data, params):
    tickers = [t for t in (params.get("tickers") or LIQUID) if t in data and t != "SPY"]
    if not tickers:
        df = data['SPY'] if 'SPY' in data else next(iter(data.values()))
        return {'SPY': pd.DataFrame({'entry': False, 'exit': True, 'weight': 0.0}, index=df.index)}
    lookback = max(2, int(params["lookback_days"]))
    n_hold = max(1, int(params["n_hold"]))
    abs_min = float(params["abs_min_return"])
    w = min(0.20, float(params["max_weight"]))  # hard cap at the constitution 20%
    ma_n = max(1, int(params.get("ma_long", 200)))
    stop_pct = float(params["stop_pct"])

    cal = data["SPY"].index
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
