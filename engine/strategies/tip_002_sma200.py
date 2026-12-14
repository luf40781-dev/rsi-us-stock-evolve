"""tip_002 200-day moving-average timing on SPY (Faber / Paul Tudor Jones).
Entry: close > SMA200; exit: close < SMA200 (author: @QuantifiedStrat). Signal at close, fill next open.
"""
import pandas as pd

STRATEGY_META = {
    "id": "tip_002", "name": "200DMA timing (SPY)", "style": "trend",
    "universe": ["SPY"], "entry_fill": "next_open", "exit_fill": "next_open", "max_hold_days": None,
    "param_provenance": {"sma_len": "author (200)", "fills": "ours: signal at close, fill next open"},
}

# EVOLVE-BLOCK-START
PARAMS = {"sma_len": 200}


def generate_signals(data, params):
    df = data["SPY"]
    c = df["Close"]
    sma = c.rolling(int(params["sma_len"])).mean()
    entry = c > sma
    exit_ = c < sma
    return {"SPY": pd.DataFrame({"entry": entry, "exit": exit_}, index=df.index)}
# EVOLVE-BLOCK-END
