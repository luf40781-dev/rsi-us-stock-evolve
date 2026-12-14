"""评分 v6（绝对盈利优先）。规则见 engine/scoring_v6.yaml。新建模块，不改 evaluator.py 默认行为。
输入是日收益序列（已有回测曲线即可），输出分项、闸门和总分。2021+ 断言拒收。"""
from __future__ import annotations
import os
import numpy as np
import pandas as pd
import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
CFG = yaml.safe_load(open(os.path.join(HERE, "scoring_v6.yaml"), encoding="utf-8"))
CUTOFF = pd.Timestamp("2020-12-31")


def _clip(x, lo=0.0, hi=1.0):
    return float(min(hi, max(lo, x)))


def _load_rf(index) -> pd.Series:
    irx = pd.read_csv(os.path.join(HERE, "data", "rates", "IDX_IRX.csv.gz"), index_col=0, parse_dates=True)["Close"]
    irx = pd.to_numeric(irx, errors="coerce").loc[:CUTOFF]
    return (irx.where(irx > 0).reindex(index).ffill().bfill() / 100.0 / 252.0).fillna(0.0)


def full_years(idx: pd.DatetimeIndex) -> list[int]:
    out = []
    for y in sorted(set(idx.year)):
        d = idx[idx.year == y]
        if len(d) and d.min().month == 1 and d.min().day <= 7 and d.max().month == 12 and d.max().day >= 24:
            out.append(int(y))
    return out


def score_v6(ret: pd.Series, spy_ret: pd.Series, exposure: pd.Series | None = None,
             start: str | None = None, end: str | None = None, constitution_pass: bool = True,
             rf: pd.Series | None = None) -> dict:
    w = CFG["window"]; W = CFG["weights"]
    start = pd.Timestamp(start or w["start"]); end = pd.Timestamp(end or w["end"])
    assert end <= CUTOFF, "scoring_v6 refuses data after 2020-12-31"
    r = ret.astype(float).loc[start:end].fillna(0.0)
    assert r.index.max() <= CUTOFF
    s = spy_ret.astype(float).reindex(r.index).fillna(0.0)
    nav = (1 + r).cumprod()
    n = int(w["rolling_days"])
    roll = (nav / nav.shift(n) - 1).dropna()
    yrs = full_years(r.index)
    own_y = (1 + r).groupby(r.index.year).prod() - 1
    spy_y = (1 + s).groupby(s.index.year).prod() - 1
    down = [y for y in yrs if spy_y[y] < 0]; up = [y for y in yrs if spy_y[y] >= 0]
    L = float(np.mean([max(0.0, -own_y[y]) for y in down])) if down else 0.0
    U = float(np.mean([own_y[y] for y in up])) if up else 0.0
    cagr = float(nav.iloc[-1] ** (252.0 / len(r)) - 1)
    share = float((roll > 0).mean()) if len(roll) else 0.0
    worst = float(roll.min()) if len(roll) else -1.0
    ypos = float(np.mean([own_y[y] > 0 for y in yrs])) if yrs else 0.0
    comps = {
        "pos_windows": _clip((share - 0.5) / 0.5),
        "down_years": _clip(1 - L / 0.05),
        "up_years": _clip(U / 0.25),
        "return_abs": _clip(cagr / 0.20),
        "worst_window": _clip(1 + worst / 0.20),
        "year_positive": _clip((ypos - 0.5) / 0.5),
    }
    quality = float(sum(W[k] * comps[k] for k in W))
    # same-exposure gate
    rf = _load_rf(r.index) if rf is None else rf.reindex(r.index).fillna(0.0)
    if exposure is not None:
        ex = float(exposure.reindex(r.index).fillna(0.0).clip(0, None).mean())
        ctrl_r = ex * s + (1 - ex) * rf
        ctrl_kind = f"same_exposure({ex:.3f})"
    else:
        ex = None; ctrl_r = s; ctrl_kind = "spy_buy_hold"
    ctrl_nav = (1 + ctrl_r).cumprod()
    ctrl_cagr = float(ctrl_nav.iloc[-1] ** (252.0 / len(r)) - 1)
    gate_ctrl = cagr > ctrl_cagr
    passed = bool(gate_ctrl and constitution_pass)
    score = quality if passed else min(0.2999, 0.30 * quality)
    dd = float(-(nav / nav.cummax() - 1).min())
    return {
        "version": CFG["version"], "start": str(r.index.min().date()), "end": str(r.index.max().date()),
        "score": score, "quality": quality, "components": comps, "passed_gates": passed,
        "gate_constitution": bool(constitution_pass), "gate_control": bool(gate_ctrl), "control": ctrl_kind,
        "control_cagr": ctrl_cagr, "avg_exposure": ex,
        "cagr": cagr, "mdd": dd, "neg_window_share": 1 - share if len(roll) else None, "n_windows": int(len(roll)),
        "worst_window": worst, "down_years": {int(y): float(own_y[y]) for y in down},
        "down_year_mean_loss": L, "up_year_mean": U, "worst_year": float(min(own_y[y] for y in yrs)) if yrs else None,
        "n_full_years": len(yrs), "year_positive_share": ypos,
    }
