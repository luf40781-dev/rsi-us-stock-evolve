"""tip_001 Connors RSI(2) + 200-day filter on SPY.
Params from seeds/all_tips.json (author @ofekron89, classic Larry Connors): RSI(2)<5 & close>SMA200 buy, RSI(2)>70 sell.
Fills: at the close (Connors' published convention; assumes MOC execution).
"""
import numpy as np
import pandas as pd

STRATEGY_META = {
    "id": "tip_001", "name": "Connors RSI(2) + 200DMA (SPY)", "style": "mean_reversion",
    "universe": ["SPY"], "entry_fill": "close", "exit_fill": "close", "max_hold_days": None,
    "param_provenance": {"rsi_length": "author/literature", "rsi_buy": "author", "rsi_sell": "author",
                         "sma_len": "author (200-day filter)", "fills": "literature convention (close)"},
}

# EVOLVE-BLOCK-START
PARAMS = {"rsi_length": 2, "rsi_buy": 5.0, "rsi_sell": 70.0, "sma_len": 200}


def _rsi(close: pd.Series, n: int) -> pd.Series:
    d = close.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    rs = up / dn.replace(0, np.nan)
    return (100 - 100 / (1 + rs)).fillna(100.0)


def generate_signals(data, params):
    df = data["SPY"]
    c = df["Close"]
    rsi = _rsi(c, int(params["rsi_length"]))
    sma = c.rolling(int(params["sma_len"])).mean()
    entry = (rsi < params["rsi_buy"]) & (c > sma)
    exit_ = rsi > params["rsi_sell"]
    return {"SPY": pd.DataFrame({"entry": entry, "exit": exit_}, index=df.index)}
# EVOLVE-BLOCK-END
