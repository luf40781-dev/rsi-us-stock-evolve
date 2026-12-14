"""tip_022 Turtle System 1 on SPY (Richard Dennis; source: @grok summaries, checked against the public
'Original Turtle Rules'). Implemented: 20-day breakout entry (close > prior 20-day high, fill next open),
skip if the last breakout trade (hypothetical, taken or not) was a winner; exit on close < prior 10-day low
(fill next open); 2N protective stop (N = 20-day Wilder ATR, literature); size so 1N = 1% of equity, capped
at 100% (no leverage). NOT implemented (documented): pyramiding up to 4 units, System 2 / 55-day failsafe.
"""
import numpy as np
import pandas as pd

STRATEGY_META = {
    "id": "tip_022", "name": "Turtle System 1 (SPY)", "style": "trend",
    "universe": ["SPY"], "entry_fill": "next_open", "exit_fill": "next_open", "max_hold_days": None,
    "param_provenance": {"entry_len": "author/literature 20", "exit_len": "author/literature 10",
                         "atr_len": "literature 20", "stop_n": "literature (Original Turtle Rules: 2N)",
                         "risk_per_n": "author (1% per N)", "close-based breakout": "OURS (daily-bar approximation)"},
}

# EVOLVE-BLOCK-START
PARAMS = {"entry_len": 20, "exit_len": 10, "atr_len": 20, "stop_n": 2.0, "risk_per_n": 0.01}


def _atr(df, n):
    pc = df["Close"].shift(1)
    tr = pd.concat([df["High"] - df["Low"], (df["High"] - pc).abs(), (df["Low"] - pc).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False).mean()


def generate_signals(data, params):
    df = data["SPY"]
    c, h, l, o = (df[k].to_numpy(float) for k in ("Close", "High", "Low", "Open"))
    hi_prev = df["High"].rolling(int(params["entry_len"])).max().shift(1).to_numpy()
    lo_prev = df["Low"].rolling(int(params["exit_len"])).min().shift(1).to_numpy()
    N = _atr(df, int(params["atr_len"])).to_numpy()
    n = len(df)
    breakout = c > hi_prev
    exit_sig = c < lo_prev
    entry = np.zeros(n, bool)
    # hypothetical System-1 trade tracker for the "skip after a winner" rule
    last_winner = False
    hyp_in, hyp_px, hyp_stop, pending_in, pending_out = False, 0.0, 0.0, False, False
    for i in range(n):
        if pending_out and hyp_in:            # hypothetical exit at this open
            last_winner = o[i] > hyp_px
            hyp_in, pending_out = False, False
        if pending_in and not hyp_in:         # hypothetical entry at this open
            hyp_in, hyp_px, hyp_stop, pending_in = True, o[i], o[i] - params["stop_n"] * N[i - 1], False
        if hyp_in and l[i] <= hyp_stop:       # hypothetical 2N stop
            last_winner = min(o[i], hyp_stop) > hyp_px
            hyp_in = False
        if hyp_in and exit_sig[i]:
            pending_out = True
        if not hyp_in and not pending_in and breakout[i] and not np.isnan(N[i]):
            entry[i] = not last_winner
            pending_in = True
    weight = np.minimum(1.0, params["risk_per_n"] * c / N)
    out = pd.DataFrame({"entry": entry, "exit": exit_sig, "weight": weight,
                        "stop_dist": params["stop_n"] * N}, index=df.index)
    return {"SPY": out}
# EVOLVE-BLOCK-END
