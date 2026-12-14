"""tip_033 Unconditional overnight hold on SPY: buy every close, sell next open (@QuantifiedStrat).
Run WITH costs (constitution default 2 bp per side for ETFs).
"""
import pandas as pd

STRATEGY_META = {
    "id": "tip_033", "name": "Overnight SPY (close->open)", "style": "anomaly",
    "universe": ["SPY"], "entry_fill": "close", "exit_fill": "next_open", "max_hold_days": None,
    "param_provenance": {"rule": "author (unconditional)"},
}

# EVOLVE-BLOCK-START
PARAMS = {}


def generate_signals(data, params):
    df = data["SPY"]
    ones = pd.Series(True, index=df.index)
    return {"SPY": pd.DataFrame({"entry": ones, "exit": ones}, index=df.index)}
# EVOLVE-BLOCK-END
