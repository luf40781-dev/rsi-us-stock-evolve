"""Frozen copy of the run-6b official best (eb0ad26f, combined_score 0.5520 under
scoring v3 / constitution v3). Island 0 seed for run 7. Logic is the evolved vol-regime
program: stay in SPY/QQQ while realized vol is calm and the long trend is not failed,
with a recovery path after shallow dips; otherwise cash. Protective 10% stop.
The original L3 write-up follows; the EVOLVE-BLOCK is the evolved program, not the seed.

X / literature: Alpha Architect + Larry Swedroe, "Volatility Targeting Improves Risk-Adjusted Returns";
QuantifiedStrat citing research that volatility targeting improved risk-adjusted returns and drawdowns
even after costs. Those posts do not freeze a lookback or a target, so the numbers below are labelled
OURS/literature defaults (20-day realized vol, 15% annualized target, 25% "too-hot" cap).

Engine constraint: weight is applied only at entry; open positions are not resized. So this seed is a
vol REGIME filter, not a continuous scaler: stay in SPY/QQQ while annualized 20-day vol is at or below
vol_cap; exit to cash when vol exceeds the cap. Entry weight is clip(vol_target / realized_vol, 0, 1)
times that name's budget, sum <= 1. No leverage. A loose long moving average is an optional extra crash
brake (default 200, can be evolved). Protective 10% stop as a dollar distance.

The point is to stay nearly fully invested in calm bull markets (the diagnosed failure mode of on/off
moving-average timers) and only step aside when volatility itself says the regime has broken.
"""
import numpy as np
import pandas as pd

STRATEGY_META = {
    "id": "run6b_best_eb0ad26f",
    "name": "Run-6b official best: vol-regime SPY/QQQ hold, cash when vol spikes",
    "style": "vol_targeting",
    "universe": ["SPY", "QQQ", "IWM", "DIA"],
    "entry_fill": "close",
    "exit_fill": "close",
    "max_hold_days": None,
    "param_provenance": {
        "vol_days": "literature/OURS default 20-day realized volatility",
        "vol_target": "OURS default 15% annualized (posts did not specify a target)",
        "vol_cap": "OURS: exit when realized vol exceeds 35% annualized (25% was too tight and whipsawed in ordinary bulls)",
        "ma_long": "literature 200-day optional crash brake (PTJ / Faber family)",
        "tickers": "OURS: SPY and QQQ, the two most liquid whitelist names",
        "spy_budget": "OURS 0.55 / 0.45 so two names sum to 1",
        "stop_pct": "constitution 10% protective stop, written as dollar distance",
        "use_ma_filter": "OURS: 1 = also require close > long MA; can be evolved off",
    },
}

# EVOLVE-BLOCK-START
# Hold a broad-market core with growth and blue-chip sleeves; diversification and trend-following hysteresis control risk.
PARAMS = {
    "vol_days": 20,
    "vol_cap": 0.35,
    "ma_long": 200,
    "deep_breach": 0.03,
    "spy_budget": 0.50,
    "stop_pct": 0.10,
    "tickers": ("SPY", "QQQ", "DIA"),
}


def generate_signals(data, params):
    tickers = [t for t in (params.get("tickers") or ("SPY", "QQQ", "DIA")) if t in data]
    vol_days = max(2, int(params["vol_days"]))
    vol_cap = max(1e-4, float(params["vol_cap"]))
    ma_n = max(2, int(params["ma_long"]))
    spy_budget = min(1.0, max(0.0, float(params["spy_budget"])))
    budgets = {
        "SPY": spy_budget,
        "QQQ": (1.0 - spy_budget) / 2.0,
        "DIA": (1.0 - spy_budget) / 2.0,
    }
    deep_breach = min(1.0, max(0.0, float(params["deep_breach"])))
    stop_pct = min(0.10, max(0.0, float(params["stop_pct"])))

    out = {}
    for t in tickers:
        df = data[t]
        ret = df["Close"].pct_change()
        # annualized realized vol through today (includes today's close; consistent with close fill)
        ann_vol = ret.rolling(vol_days).std() * np.sqrt(252)
        calm = ann_vol <= vol_cap
        close = df["Close"]
        ma = close.ewm(
            span=ma_n, adjust=False, min_periods=ma_n
        ).mean()
        ready = ma.notna() & ann_vol.notna() & close.notna()
        can_enter = ready & calm & (close > ma)
        must_exit = (
            ~ready | ~calm | (close < ma * (1.0 - deep_breach))
        )
        active = False
        states = []
        for enter_now, exit_now in zip(
            can_enter.fillna(False), must_exit.fillna(True)
        ):
            if exit_now:
                active = False
            elif enter_now:
                active = True
            states.append(active)
        in_regime = pd.Series(states, index=df.index, dtype=bool)
        # Weight is applied only at entry (engine does not resize open lots). Do not vol-scale
        # the entry weight, or a mid-trend entry after a vol blip stays undersized for the whole hold.
        # Volatility is an on/off regime gate; size is the full budget (sum <= 1, no leverage).
        budget = budgets.get(t, 1.0 / max(1, len(tickers)))
        weight = budget
        prev = in_regime.shift(1, fill_value=False)
        entry = in_regime & ~prev
        exit_ = ~in_regime
        out[t] = pd.DataFrame(
            {
                "entry": entry.fillna(False),
                "exit": exit_.fillna(False),
                "weight": weight,
                "stop_dist": stop_pct * df["Close"],
            },
            index=df.index,
        )
    return out
# EVOLVE-BLOCK-END
