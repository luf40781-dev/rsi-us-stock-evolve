"""ISLAND 2 SEED (L3): Stay invested in quiet markets; cut size/exposure when realized volatility spikes.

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
    "id": "vol_target_seed",
    "name": "Vol-regime SPY/QQQ hold, cash when vol spikes",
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
# Stay invested through bull-market dips; absolute momentum filters every new entry when the long-term trend is falling.
PARAMS = {
    "vol_days": 20,
    "vol_target": 0.15,
    "vol_cap": 0.35,
    "ma_long": 200,
    "fast_days": 50,
    "recovery_momentum_days": 126,
    "slope_days": 20,
    "deep_breach": 0.05,
    "use_ma_filter": 1,
    "spy_budget": 0.55,
    "stop_pct": 0.10,
    "tickers": ("SPY", "QQQ"),
}


def generate_signals(data, params):
    tickers = [t for t in (params.get("tickers") or ("SPY", "QQQ")) if t in data]
    vol_days = max(2, int(params["vol_days"]))
    vol_target = max(1e-4, float(params["vol_target"]))
    vol_cap = max(vol_target, float(params["vol_cap"]))
    ma_n = max(1, int(params["ma_long"]))
    use_ma = int(params.get("use_ma_filter", 1)) > 0
    spy_budget = min(1.0, max(0.0, float(params["spy_budget"])))
    budgets = {"SPY": spy_budget, "QQQ": max(0.0, 1.0 - spy_budget)}
    stop_pct = float(params["stop_pct"])

    out = {}
    for t in tickers:
        df = data[t]
        ret = df["Close"].pct_change()
        # annualized realized vol through today (includes today's close; consistent with close fill)
        ann_vol = ret.rolling(vol_days).std() * np.sqrt(252)
        calm = ann_vol <= vol_cap
        if use_ma:
            close = df["Close"]
            fast_days = max(2, int(params["fast_days"]))
            slope_days = max(1, int(params["slope_days"]))
            deep_breach = min(1.0, max(0.0, float(params["deep_breach"])))
            ma = close.rolling(ma_n).mean()
            fast = close.rolling(fast_days).mean()
            falling = ma < ma.shift(slope_days)
            recovering = (close > fast) & (fast > fast.shift(slope_days))
            ready = (
                ma.shift(slope_days).notna()
                & fast.shift(slope_days).notna()
                & ann_vol.notna()
            )
            momentum_days = max(2, int(params["recovery_momentum_days"]))
            entry_confirmed = (
                ~falling | (close > close.shift(momentum_days))
            )
            can_enter = (
                ready & calm & entry_confirmed
                & ((close > ma) | recovering)
            )
            trend_failed = (
                ((close < ma) & falling & (close < fast))
                | (close < ma * (1.0 - deep_breach))
            )
            must_exit = ~ready | ~calm | trend_failed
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
        else:
            in_regime = calm & ann_vol.notna()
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
