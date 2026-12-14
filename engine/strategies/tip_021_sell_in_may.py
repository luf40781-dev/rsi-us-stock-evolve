"""tip_021 Sell in May: hold SPY November-April only (Bouman & Jacobsen 2002 'Halloween effect').
Ours: switch decided at the close of the first trading day of Nov (enter) / May (exit), filled next open.
"""
import pandas as pd

STRATEGY_META = {
    "id": "tip_021", "name": "Sell in May (SPY Nov-Apr)", "style": "seasonal",
    "universe": ["SPY"], "entry_fill": "next_open", "exit_fill": "next_open", "max_hold_days": None,
    "param_provenance": {"months": "author/literature (Nov-Apr)", "switch day": "ours: first trading day of month, next open"},
}

# EVOLVE-BLOCK-START
PARAMS = {}
HOLD_MONTHS = {11, 12, 1, 2, 3, 4}


def generate_signals(data, params):
    df = data["SPY"]
    m = pd.Series(df.index.month, index=df.index)
    entry = m.isin(HOLD_MONTHS)
    exit_ = ~m.isin(HOLD_MONTHS)
    return {"SPY": pd.DataFrame({"entry": entry, "exit": exit_}, index=df.index)}
# EVOLVE-BLOCK-END
