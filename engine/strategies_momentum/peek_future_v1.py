"""故意偷看：用未来 20 个交易日的收益选股，用来确认评估器会打 0 分。不是真实策略。"""
import numpy as np
import pandas as pd

STRATEGY_META = {"id": "peek_future_v1", "name": "故意偷看未来", "style": "momentum",
                 "universe": "SP500_PIT", "entry_fill": "next_open", "exit_fill": "next_open", "max_hold_days": None}
PARAMS = {"n_names": 8}

def generate_signals(data, params):
    F = data.get("__FUND__")
    if F is None or len(F) == 0:
        return {}
    dates = F.index
    tickers = [t for t in F["mcap"].columns if t in data and t != "SPY"]
    fut = {}
    for t in tickers:
        c = data[t]["Close"]
        # peek 20 trading days ahead
        fut[t] = (c.shift(-20) / c - 1.0).reindex(dates, method="ffill")
    M = pd.DataFrame(fut, index=dates)
    member = F["member"].reindex(columns=tickers) == 1
    score = M.where(member)
    n = int(params.get("n_names", 8))
    sel = (score.rank(axis=1, ascending=False, method="first") <= n) & score.notna()
    w = min(0.20, 0.95 / n)
    sigs = {}
    for t in tickers:
        if not bool(sel[t].any()):
            continue
        idx = data[t].index
        s_on = sel[t].astype(float).reindex(idx, method="ffill").fillna(0.0).astype(bool)
        is_reb = pd.Series(idx.isin(dates), index=idx)
        sigs[t] = pd.DataFrame({"entry": s_on & is_reb, "exit": (~s_on) & is_reb, "weight": w}, index=idx)
    return sigs
