"""tip_034 NEGATIVE TEST: buy last calendar year's best-performing S&P 500 stock on the first trading day,
hold one year, rotate. 100% in one stock (as the viral rule states).
UNIVERSE CAVEAT: uses CURRENT S&P 500 members (Wikipedia, 2026) because free point-in-time membership and
delisted prices are unavailable -> heavy survivorship bias (the losers that were dropped/delisted are missing,
so results are biased UPWARD). This run only checks that the constitution rejects the rule.
"""
import numpy as np
import pandas as pd

STRATEGY_META = {
    "id": "tip_034", "name": "Last year's S&P 500 champion, 100% (negative test)", "style": "momentum",
    "universe": "SP500_CURRENT", "entry_fill": "next_open", "exit_fill": "next_open", "max_hold_days": None,
    "param_provenance": {"rule": "post (via @grok / @YeZhoux1if)", "universe": "OURS: current members (survivorship-biased)",
                         "weight": "rule as stated: 100% in one stock"},
}

# EVOLVE-BLOCK-START
PARAMS = {}


def generate_signals(data, params):
    cal = data["SPY"].index
    years = pd.Series(cal.year, index=cal)
    # last trading day of each calendar year (trading calendar is known in advance)
    is_last = years != years.shift(-1)
    is_last.iloc[-1] = False
    last_days = list(cal[is_last.to_numpy()])
    closes = pd.DataFrame({t: df["Close"] for t, df in data.items() if t != "SPY"}).reindex(cal)
    champion_at = {}
    for k in range(1, len(last_days)):
        d0, d1 = last_days[k - 1], last_days[k]
        r = (closes.loc[d1] / closes.loc[d0] - 1).dropna()
        if len(r):
            champion_at[d1] = r.idxmax()
    out = {}
    for t in closes.columns:
        out[t] = pd.DataFrame({"entry": False, "exit": False, "weight": 1.0}, index=cal)
    for d, t in champion_at.items():
        out[t].loc[d, "entry"] = True
    for t in closes.columns:   # exit every holding at each year-end close -> filled next open
        out[t].loc[is_last, "exit"] = True
    return {t: s for t, s in out.items() if s["entry"].any()}
# EVOLVE-BLOCK-END
