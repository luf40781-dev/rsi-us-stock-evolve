"""动量线第2步：e2（模板突破+跌破200日线离场）只在 D1 开时运行；D1 关时全部换成 SPY。
D1 = SPY收盘 > SPY 200日线 且 当日PIT标普500成分股中 >50% 收盘在各自200日线之上（至少200只可统计）。
规则在打分前冻结（results/momentum_regime_step2/README.md）。"""
import os, importlib.util
import numpy as np
import pandas as pd
_CORE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "momentum_core.py")
_spec = importlib.util.spec_from_file_location("_momentum_core", _CORE)
_core = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_core)

STRATEGY_META = {"id": "template_exit200_d1_v1", "name": "e2模板突破+D1开关(关时持SPY)", "style": "momentum",
                 "universe": "SP500_PIT", "entry_fill": "next_open", "exit_fill": "next_open", "max_hold_days": None}
PARAMS = {"mode": 'breakout', "breakout_n": 55, "vol_mult": 1.5, "rs_min": 0.7, "stop_pct": 0.08, "max_names": 8,
          "use_earnings": 0, "use_regime": 0, "exit_mode": 'sma200',
          "d1_breadth_min": 0.5, "d1_sma": 200}
SPY_W = 0.95
SPY_STOP = 0.10
REARM_EVERY = 5
MIN_NAMES = 200


def d1_series(data, params):
    F = data["__FUND__"]
    cal = data["SPY"].index
    n = int(round(params.get("d1_sma", 200)))
    spy_c = data["SPY"]["Close"].astype(float)
    spy_ok = spy_c > spy_c.rolling(n, min_periods=n).mean()
    tickers = [t for t in F["mcap"].columns if t in data and t != "SPY"]
    member = (F["member"].reindex(columns=tickers) == 1).reindex(cal, method="ffill").fillna(False)
    above = {}
    elig = {}
    for t in tickers:
        c = data[t]["Close"].astype(float)
        s = c.rolling(n, min_periods=n).mean()   # on the stock's own history (causal)
        above[t] = (c > s).reindex(cal).fillna(False)
        elig[t] = s.notna().reindex(cal).fillna(False)   # note: after delisting, last bar absent -> not eligible
    A = pd.DataFrame(above, index=cal) & member
    E = pd.DataFrame(elig, index=cal) & member
    cnt = E.sum(axis=1)
    breadth = A.sum(axis=1) / cnt.where(cnt > 0)
    on = spy_ok & (breadth > float(params.get("d1_breadth_min", 0.5))) & (cnt >= MIN_NAMES)
    return on.fillna(False).astype(bool), breadth, cnt


def generate_signals(data, params):
    F = data.get("__FUND__")
    if F is None or len(F) == 0 or "SPY" not in data:
        return {}
    cal = data["SPY"].index
    p = dict(params); p["idle"] = "cash"
    sigs = _core._breakout_signals(data, p)
    on, _, _ = d1_series(data, params)
    off = ~on
    for t, s in list(sigs.items()):
        s = s.copy()
        s["entry"] = s["entry"].astype(bool) & on.reindex(s.index).fillna(False)
        s["exit"] = s["exit"].astype(bool) | off.reindex(s.index).fillna(True)
        sigs[t] = s
    # SPY leg: pulsed entry while D1 off (first off day, then every REARM_EVERY days) so the 10% stop can rearm
    o = off.to_numpy()
    ent = np.zeros(len(cal), dtype=bool)
    k = 0
    for i in range(len(cal)):
        if o[i]:
            if k % REARM_EVERY == 0:
                ent[i] = True
            k += 1
        else:
            k = 0
    spy_c = data["SPY"]["Close"].astype(float).reindex(cal)
    sigs["SPY"] = pd.DataFrame({"entry": ent, "exit": on.to_numpy(), "weight": SPY_W,
                                "stop_dist": spy_c * SPY_STOP}, index=cal)
    return sigs
