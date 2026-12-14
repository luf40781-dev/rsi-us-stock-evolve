"""ISLAND 1 SEED (L3): Dual / absolute+relative momentum among the four allowed ETFs.

Literature (Gary Antonacci, *Dual Momentum Investing*; GEM): each month hold the asset
with the strongest 12-month total return, but only if that return is positive; otherwise cash.
GEM's original equity sleeve is a US vs developed-ex-US choice (e.g. SPY/IVV vs EFA) and
its cash sleeve is a bond/T-bill fund. Those tickers are NOT in constitution v3's frozen
whitelist, so this seed applies the SAME rule inside {SPY, QQQ, IWM, DIA} and goes to cash
when no name has a positive 12-month return (OURS universe adaptation, labelled).

Signals are computed on month-start bars using the prior close (the completed month-end),
so there is no look-ahead. Fill at that day's close. Protective 10% stop as a dollar distance.
(道: Antonacci absolute momentum as crash defence; Livermore — sit with the leading trend.)
"""
import numpy as np
import pandas as pd

STRATEGY_META = {
    "id": "dual_momentum_seed",
    "name": "Dual momentum among SPY/QQQ/IWM/DIA, else cash",
    "style": "dual_momentum",
    "universe": ["SPY", "QQQ", "IWM", "DIA"],
    "entry_fill": "close",
    "exit_fill": "close",
    "max_hold_days": None,
    "param_provenance": {
        "lookback_days": "literature 12-month / 252 trading days (Antonacci GEM)",
        "n_hold": "OURS: hold top 2 (GEM holds 1 equity; 2 names add rotation trades and diversify inside the 4-ETF whitelist)",
        "rebalance": "literature monthly, implemented on first session of a new month using prior close",
        "absolute_gate": "literature: hold only if 12-month return is positive, else cash",
        "tickers": "OURS adaptation of GEM to the constitution v3 whitelist (no EFA/TLT/BIL)",
        "ma_long": "literature 200-day / Faber-PTJ overlay (OURS combination): do not hold a name whose close is below its 200-day MA, even if 12-month momentum ranks it first. Intended to exit before crash gaps that pierce the 10% stop.",
        "stop_pct": "constitution 10% protective stop, written as dollar distance",
        "max_weight": "OURS: 1/n_hold so two names sum to 1",
    },
}

# EVOLVE-BLOCK-START
# Dual momentum + 200-day gate: monthly, hold the 1-2 whitelist ETFs with the strongest positive 12-month return AND close > 200-day MA; else cash.
PARAMS = {
    "lookback_days": 252,
    "n_hold": 2,
    "abs_min_return": 0.0,
    "max_weight": 0.50,
    "ma_long": 200,
    "stop_pct": 0.10,
    "tickers": ("SPY", "QQQ", "IWM", "DIA"),
}


def generate_signals(data, params):
    tickers = [t for t in (params.get("tickers") or ("SPY", "QQQ", "IWM", "DIA")) if t in data]
    lookback = max(2, int(params["lookback_days"]))
    n_hold = max(1, int(params["n_hold"]))
    abs_min = float(params["abs_min_return"])
    w = float(params["max_weight"])
    stop_pct = float(params["stop_pct"])

    # Common calendar (SPY)
    cal = data["SPY"].index
    months = cal.to_series().dt.to_period("M")
    # First session of a new month (uses only the current and past timestamps)
    is_rebalance = months != months.shift(1)
    is_rebalance.iloc[0] = False

    # 12-month total return at the *prior* close, so the rebalance-day close is not required
    mom = {}
    for t in tickers:
        close = data[t]["Close"].reindex(cal)
        mom[t] = close.shift(1) / close.shift(lookback + 1) - 1.0

    # On each rebalance day, pick up to n_hold names with momentum > abs_min
    chosen = {t: pd.Series(False, index=cal) for t in tickers}
    ma_n = max(1, int(params.get("ma_long", 200)))
    ma = {}
    above_ma = {}
    for t in tickers:
        close = data[t]["Close"].reindex(cal)
        ma[t] = close.rolling(ma_n).mean()
        # prior close vs prior MA (known at the rebalance open / this close decision)
        above_ma[t] = close.shift(1) > ma[t].shift(1)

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
        # Hold the month-start choice until the next rebalance (forward-fill on calendar)
        target = chosen[t].replace(False, np.nan)
        # Keep False on rebalance days that did not select this ticker (so ffill does not leak a stale True)
        reb = is_rebalance.reindex(df.index).fillna(False)
        target = target.reindex(df.index)
        target.loc[reb & target.isna()] = False
        target = target.ffill().fillna(False).astype(bool)
        # MA gate is applied at monthly rebalance only (see above). A daily MA exit
        # was tested and wracked bull folds with whipsaws; do not add it back lightly.
        prev = target.shift(1, fill_value=False)
        entry = target & ~prev
        exit_ = ~target
        out[t] = pd.DataFrame(
            {
                "entry": entry,
                "exit": exit_,
                "weight": w,
                "stop_dist": stop_pct * df["Close"].reindex(df.index),
            },
            index=df.index,
        )
    return out
# EVOLVE-BLOCK-END
