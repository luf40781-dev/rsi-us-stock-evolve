"""ISLAND 0 SEED (mean reversion) = wave-1 best: tip_023 IBS mean reversion on QQQ: buy at the close when IBS=(C-L)/(H-L) < 0.10 (@EmpiricaLab).
The source posts give NO exit. FROZEN EXIT (ours, literature-style, labelled): sell at the close when
close > previous day's high, or after 5 trading days (time stop). Entry fill at the close (author's primary
variant, 12.3%/yr claim); a next-open variant is run separately in wave 1.
"""
import pandas as pd

STRATEGY_META = {
    "id": "tip_023", "name": "IBS<0.10 (QQQ), exit close>prev high or 5d", "style": "mean_reversion",
    "universe": ["SPY", "QQQ", "IWM", "DIA"], "entry_fill": "close", "exit_fill": "close", "max_hold_days": 5,
    "param_provenance": {"ibs_buy_max": "author (0.10)", "exit": "OURS (frozen before testing): close > prior high",
                         "max_hold_days": "OURS (5-day time stop)", "fills": "author's close-fill variant"},
}

# EVOLVE-BLOCK-START
PARAMS = {"ibs_buy_max": 0.10}


def generate_signals(data, params):
    df = data["QQQ"]
    rng = (df["High"] - df["Low"]).where(lambda x: x > 0)
    ibs = (df["Close"] - df["Low"]) / rng
    entry = ibs < params["ibs_buy_max"]
    exit_ = df["Close"] > df["High"].shift(1)
    return {"QQQ": pd.DataFrame({"entry": entry.fillna(False), "exit": exit_.fillna(False)}, index=df.index)}
# EVOLVE-BLOCK-END
