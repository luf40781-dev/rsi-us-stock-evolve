"""统一指标（绝对盈亏优先，C74 / 用户核心原则 UP2）。公式与族批 run.py METRICS 节逐行同口径，
Scoring v6 直接调用 engine/scoring_v6.py（唯一实现）。"""
from __future__ import annotations
import math
import sys
from pathlib import Path
import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "engine"))
import scoring_v6 as s6  # noqa: E402
from .data import STRESS_WIN, context  # noqa: E402


def seg(r, a, b):
    return r.loc[a:b].dropna()


def cagr_r(x):
    if len(x) < 2:
        return None
    eq = (1 + x).cumprod(); yrs = (len(x) - 1) / 252
    return float(eq.iloc[-1] ** (1 / yrs) - 1) if yrs > 0 else None


def mdd_r(x):
    if len(x) == 0:
        return None
    eq = (1 + x).cumprod()
    return float((eq / eq.cummax() - 1).min())


def sharpe_r(x, rf=None):
    rf = context()["rf"] if rf is None else rf
    ex_ = x - rf.reindex(x.index).fillna(0)
    sd = float(ex_.std())
    if not sd > 0:
        return None
    v = float(ex_.mean() / sd * math.sqrt(252))
    return None if abs(v) > 5 else v


def r12(x):
    eq = (1 + x).cumprod(); q = (eq / eq.shift(252) - 1).dropna()
    if len(q) == 0:
        return dict(n=0)
    return dict(worst=float(q.min()), p25=float(q.quantile(.25)), median=float(q.median()),
                neg=float((q < 0).mean()), pos=float((q > 0).mean()), n=int(len(q)))


def block(r, a, b, e=None):
    x = seg(r, a, b)
    return dict(cagr=cagr_r(x), mdd=mdd_r(x), sharpe=sharpe_r(x), r12=r12(x),
                expo=(float(e.loc[x.index].mean()) if (e is not None and len(x)) else None),
                window_used=[str(x.index.min().date()), str(x.index.max().date())] if len(x) else None,
                total_ret=float((1 + x).prod() - 1) if len(x) else None)


def full_years(ix):
    return s6.full_years(pd.DatetimeIndex(ix))


def floor3(r, base_r, a, b):
    """总纲 v1.7 铁律三 4a 绝对底线（为负窗口占比不升、跌市年均不降、最差年不降）。"""
    r_spy = context()["r_spy"]
    x = seg(r, a, b); bx = base_r.reindex(x.index).fillna(0)
    q, bq = r12(x), r12(bx)
    fy = full_years(x.index)
    py = (1 + x).groupby(x.index.year).prod() - 1
    pby = (1 + bx).groupby(bx.index.year).prod() - 1
    sx = r_spy.reindex(x.index).fillna(0)
    sy = (1 + sx).groupby(sx.index.year).prod() - 1
    down = [y for y in fy if sy[y] < 0]
    if down:
        cm, bm = float(np.mean([py[y] for y in down])), float(np.mean([pby[y] for y in down]))
        a2 = cm + 1e-9 >= bm; a2d = dict(down=down, cand_mean=cm, base_mean=bm)
    else:
        a2, a2d = True, dict(down=[], note="无样本，不判变差")
    a1 = (q.get("neg") is not None and bq.get("neg") is not None and q["neg"] <= bq["neg"] + 1e-9)
    wy_c = min((float(py[y]) for y in fy), default=None); wy_b = min((float(pby[y]) for y in fy), default=None)
    a3 = (wy_c is None or wy_b is None) or (wy_c + 1e-9 >= wy_b)
    return dict(neg12=q.get("neg"), base_neg12=bq.get("neg"), a1=bool(a1), a2=bool(a2), a3=bool(a3), a2_detail=a2d,
                worst_year=wy_c, base_worst_year=wy_b, ok=bool(a1 and a2 and a3))


def v6_pack(r, e, constitution_pass: bool = True, full: bool = False):
    ctx = context()
    x = r.dropna()
    try:
        st_ = max(pd.Timestamp("1999-01-01"), x.index.min())
        d = s6.score_v6(x, ctx["r_spy"], exposure=None if e is None else e.reindex(x.index), start=str(st_.date()),
                        end="2020-12-31", rf=ctx["rf"], constitution_pass=constitution_pass)
        if full:
            return d | {"window_start": str(st_.date())}
        return {k: d[k] for k in ("score", "quality", "passed_gates", "cagr", "components") if k in d} | {"window_start": str(st_.date())}
    except Exception as exc:  # noqa: BLE001
        return dict(error=str(exc))


def stress_pack(r):
    out = {}
    for y, (a, b) in STRESS_WIN.items():
        x = seg(r, a, b)
        if len(x) == 0:
            out[y] = dict(note="无样本（本条该年未运行）"); continue
        out[y] = dict(ret=float((1 + x).prod() - 1), mdd=mdd_r(x))
    out["2022"] = dict(note="2022 在 2021+ 封存期，本批没读")
    return out


def ctrl_cagr(base, ebar, a, b, r_ref):
    rf = context()["rf"]
    x = seg(r_ref, a, b); bb = base.reindex(x.index).fillna(0)
    return cagr_r(ebar * bb + (1 - ebar) * rf.reindex(x.index).fillna(0))


def ext_random_pct(r_actual, expo, a, b, n=1000, seed=20261205, asset_ret=None):
    """通用随机对照（族批 RAND_KIND="ext" 同口径）：把自己的仓位序列循环平移 n 次，仓位×SPY + 其余×T 券。
    族批里按策略类型还有 rotation / monthly_perm / circular / dirichlet / pair 几种，需要策略内部权重，
    只能由族批自己算后传进 api.evaluate_series(rand=...)。"""
    ctx = context(); idx = ctx["idx"]; rng = np.random.default_rng(seed)
    actual = cagr_r(seg(r_actual, a, b))
    if actual is None:
        return dict(actual=None, pct=None, n=0)
    x = seg(r_actual, a, b)
    e_ = expo.reindex(x.index).fillna(0).to_numpy()
    rs_ = (ctx["r_spy"] if asset_ret is None else asset_ret).reindex(x.index).fillna(0).to_numpy()
    rf_ = ctx["rf"].reindex(x.index).fillna(0).to_numpy()
    res = []
    for _ in range(n):
        ee = np.roll(e_, int(rng.integers(1, len(e_))))
        res.append(cagr_r(pd.Series(ee * rs_ + (1 - ee) * rf_)) or -9)
    res = np.array(res)
    return dict(actual=actual, pct=float((res <= actual).mean()), n=n, rand_median=float(np.median(res)), kind="ext")
