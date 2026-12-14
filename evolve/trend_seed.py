"""ISLAND 1 SEED (trend): tip_022 Turtle System 1 applied to a 4-ETF basket (SPY, QQQ, IWM, DIA) so the
validation period can reach the 30-trade minimum; each ETF capped at 25% of equity (ours). Original: Turtle System 1 on SPY (Richard Dennis; source: @grok summaries, checked against the public
'Original Turtle Rules'). Implemented: 20-day breakout entry (close > prior 20-day high, fill next open),
skip if the last breakout trade (hypothetical, taken or not) was a winner; exit on close < prior 10-day low
(fill next open); 2N protective stop (N = 20-day Wilder ATR, literature); size so 1N = 1% of equity, capped
at 100% (no leverage). NOT implemented (documented): pyramiding up to 4 units, System 2 / 55-day failsafe.
"""
import numpy as np
import pandas as pd

STRATEGY_META = {
    "id": "trend_seed", "name": "Turtle System 1 basket (SPY/QQQ/IWM/DIA)", "style": "trend",
    "universe": ["SPY", "QQQ", "IWM", "DIA"], "entry_fill": "next_open", "exit_fill": "next_open", "max_hold_days": None,
    "param_provenance": {"entry_len": "author/literature 20", "exit_len": "author/literature 10",
                         "atr_len": "literature 20", "stop_n": "literature (Original Turtle Rules: 2N)",
                         "risk_per_n": "author (1% per N)", "close-based breakout": "OURS (daily-bar approximation)"},
}

# EVOLVE-BLOCK-START
PARAMS = {"entry_len": 20, "exit_len": 10, "atr_len": 20, "stop_n": 2.0, "risk_per_n": 0.01, "max_weight": 0.25}


def _atr(df, n):
    pc = df["Close"].shift(1)
    tr = pd.concat([df["High"] - df["Low"], (df["High"] - pc).abs(), (df["Low"] - pc).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False).mean()


def _one(df, params):
    c, h, l, o = (df[k].to_numpy(float) for k in ("Close", "High", "Low", "Open"))
    hi_prev = df["High"].rolling(int(params["entry_len"])).max().shift(1).to_numpy()
    lo_prev = df["Low"].rolling(int(params["exit_len"])).min().shift(1).to_numpy()
    N = _atr(df, int(params["atr_len"])).to_numpy()
    n = len(df)
    breakout = c > hi_prev
    exit_sig = c < lo_prev
    entry = np.zeros(n, bool)
    last_winner = False
    hyp_in, hyp_px, hyp_stop, pending_in, pending_out = False, 0.0, 0.0, False, False
    for i in range(n):
        if pending_out and hyp_in:
            last_winner = o[i] > hyp_px
            hyp_in, pending_out = False, False
        if pending_in and not hyp_in:
            hyp_in, hyp_px, hyp_stop, pending_in = True, o[i], o[i] - params["stop_n"] * N[i - 1], False
        if hyp_in and l[i] <= hyp_stop:
            last_winner = min(o[i], hyp_stop) > hyp_px
            hyp_in = False
        if hyp_in and exit_sig[i]:
            pending_out = True
        if not hyp_in and not pending_in and breakout[i] and not np.isnan(N[i]):
            entry[i] = not last_winner
            pending_in = True
    weight = np.minimum(params["max_weight"], params["risk_per_n"] * c / N)
    return pd.DataFrame({"entry": entry, "exit": exit_sig, "weight": weight,
                         "stop_dist": params["stop_n"] * N}, index=df.index)


def generate_signals(data, params):
    return {t: _one(data[t], params) for t in ("SPY", "QQQ", "IWM", "DIA") if t in data}
# EVOLVE-BLOCK-END
