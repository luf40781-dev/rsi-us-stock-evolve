"""Alpha158 (Microsoft Qlib) factor library, ported to pure numpy/pandas for our US daily OHLCV frames.

Source: github.com/microsoft/qlib @ 54355232463878d2eebb91fe0ee5fa7fa1f5976c (2026-10-08),
qlib/contrib/data/loader.py Alpha158DL.get_feature_config with the Alpha158 handler config
{"kbar": {}, "price": {"windows": [0], "feature": ["OPEN","HIGH","LOW","VWAP"]}, "rolling": {}}
=> 9 KBAR + 4 PRICE + 29 rolling operators x windows (5,10,20,30,60) = 158 factors.
Operator semantics follow qlib/data/ops.py and qlib/data/_libs/rolling.pyx:
  * every rolling op uses rolling(N, min_periods=1) (partial windows at the start, like Qlib);
  * Std = sample std (ddof=1); Quantile = linear interpolation; Rank = rolling rank(pct=True) of the last value;
  * IdxMax/IdxMin = 1-based position of the first max/min inside the window (Qlib: argmax()+1);
  * Slope/Rsquare/Resi = OLS of the value on its in-window position (NaNs skipped); Resi = residual of the last bar;
  * Rsquare and Corr are set to NaN where the rolling std of an input is ~0 (atol 2e-5), as in Qlib;
  * comparisons with NaN are False (so CNTP etc. count a missing Ref as "not up").
All operations look only backwards (Ref(x, d) with d >= 0 == shift(d)); value at row t uses rows <= t only.

Our data: adjusted Open/High/Low/Close (all four scaled by the same Adj Close / Close factor) and yfinance Volume
(split-adjusted by the vendor). There is NO VWAP field: VWAP0 uses the typical price (High+Low+Close)/3 as a
documented substitute (flag VWAP_SUBSTITUTE). The Alpha158 default LABEL (Ref($close,-2)/Ref($close,-1)-1) is a
FORWARD return and is deliberately NOT implemented here; it must never be used as a feature.

Usage inside a strategy (whitelisted by the guard health check):
    from evolve.factors import alpha158 as A
    f = A.compute(df, ["ROC20", "STD60"])          # one ticker -> DataFrame(dates x names)
    p = A.panel(data, "RSV20", tickers)             # many tickers, one factor -> DataFrame(dates x tickers)
"""
from __future__ import annotations

from typing import Dict, Iterable, List, Optional

import numpy as np
import pandas as pd

QLIB_COMMIT = "54355232463878d2eebb91fe0ee5fa7fa1f5976c"
WINDOWS = (5, 10, 20, 30, 60)
EPS = 1e-12
STD_ATOL = 2e-05
VWAP_SUBSTITUTE = "typical price (High+Low+Close)/3 — our data has no VWAP"

# ------------------------------------------------------------------ factor table (name, qlib expression, family, window)
KBAR = [
    ("KMID", "($close-$open)/$open"),
    ("KLEN", "($high-$low)/$open"),
    ("KMID2", "($close-$open)/($high-$low+1e-12)"),
    ("KUP", "($high-Greater($open, $close))/$open"),
    ("KUP2", "($high-Greater($open, $close))/($high-$low+1e-12)"),
    ("KLOW", "(Less($open, $close)-$low)/$open"),
    ("KLOW2", "(Less($open, $close)-$low)/($high-$low+1e-12)"),
    ("KSFT", "(2*$close-$high-$low)/$open"),
    ("KSFT2", "(2*$close-$high-$low)/($high-$low+1e-12)"),
]
PRICE = [("OPEN0", "$open/$close"), ("HIGH0", "$high/$close"), ("LOW0", "$low/$close"), ("VWAP0", "$vwap/$close")]
ROLLING = [
    ("ROC", "Ref($close, {d})/$close"),
    ("MA", "Mean($close, {d})/$close"),
    ("STD", "Std($close, {d})/$close"),
    ("BETA", "Slope($close, {d})/$close"),
    ("RSQR", "Rsquare($close, {d})"),
    ("RESI", "Resi($close, {d})/$close"),
    ("MAX", "Max($high, {d})/$close"),
    ("MIN", "Min($low, {d})/$close"),
    ("QTLU", "Quantile($close, {d}, 0.8)/$close"),
    ("QTLD", "Quantile($close, {d}, 0.2)/$close"),
    ("RANK", "Rank($close, {d})"),
    ("RSV", "($close-Min($low, {d}))/(Max($high, {d})-Min($low, {d})+1e-12)"),
    ("IMAX", "IdxMax($high, {d})/{d}"),
    ("IMIN", "IdxMin($low, {d})/{d}"),
    ("IMXD", "(IdxMax($high, {d})-IdxMin($low, {d}))/{d}"),
    ("CORR", "Corr($close, Log($volume+1), {d})"),
    ("CORD", "Corr($close/Ref($close,1), Log($volume/Ref($volume, 1)+1), {d})"),
    ("CNTP", "Mean($close>Ref($close, 1), {d})"),
    ("CNTN", "Mean($close<Ref($close, 1), {d})"),
    ("CNTD", "Mean($close>Ref($close, 1), {d})-Mean($close<Ref($close, 1), {d})"),
    ("SUMP", "Sum(Greater($close-Ref($close, 1), 0), {d})/(Sum(Abs($close-Ref($close, 1)), {d})+1e-12)"),
    ("SUMN", "Sum(Greater(Ref($close, 1)-$close, 0), {d})/(Sum(Abs($close-Ref($close, 1)), {d})+1e-12)"),
    ("SUMD", "(Sum(Greater($close-Ref($close, 1), 0), {d})-Sum(Greater(Ref($close, 1)-$close, 0), {d}))/(Sum(Abs($close-Ref($close, 1)), {d})+1e-12)"),
    ("VMA", "Mean($volume, {d})/($volume+1e-12)"),
    ("VSTD", "Std($volume, {d})/($volume+1e-12)"),
    ("WVMA", "Std(Abs($close/Ref($close, 1)-1)*$volume, {d})/(Mean(Abs($close/Ref($close, 1)-1)*$volume, {d})+1e-12)"),
    ("VSUMP", "Sum(Greater($volume-Ref($volume, 1), 0), {d})/(Sum(Abs($volume-Ref($volume, 1)), {d})+1e-12)"),
    ("VSUMN", "Sum(Greater(Ref($volume, 1)-$volume, 0), {d})/(Sum(Abs($volume-Ref($volume, 1)), {d})+1e-12)"),
    ("VSUMD", "(Sum(Greater($volume-Ref($volume, 1), 0), {d})-Sum(Greater(Ref($volume, 1)-$volume, 0), {d}))/(Sum(Abs($volume-Ref($volume, 1)), {d})+1e-12)"),
]


def factor_table() -> List[dict]:
    rows = [{"name": n, "expr": e, "family": "KBAR", "window": None} for n, e in KBAR]
    rows += [{"name": n, "expr": e, "family": "PRICE", "window": 0} for n, e in PRICE]
    for op, tpl in ROLLING:
        fam = "VOLUME-ROLLING" if op in ("CORR", "CORD", "VMA", "VSTD", "WVMA", "VSUMP", "VSUMN", "VSUMD") else "ROLLING"
        for d in WINDOWS:
            rows.append({"name": f"{op}{d}", "expr": tpl.format(d=d), "family": fam, "window": d, "op": op})
    return rows


FACTOR_NAMES = [r["name"] for r in factor_table()]
LABEL_EXPR = "Ref($close, -2)/Ref($close, -1) - 1"   # forward label: documentation only, never computed here

# ------------------------------------------------------------------ causal operators (Qlib semantics)


def _roll(s: pd.Series, d: int):
    return s.rolling(d, min_periods=1)


def ref(s: pd.Series, d: int) -> pd.Series:
    if d < 0:
        raise ValueError("forward references (Ref with negative lag) are not allowed")
    return s.shift(d)


def mean(s, d):
    return _roll(s, d).mean()


def ssum(s, d):
    return _roll(s, d).sum()


def std(s, d):
    return _roll(s, d).std()


def rmax(s, d):
    return _roll(s, d).max()


def rmin(s, d):
    return _roll(s, d).min()


def quantile(s, d, q):
    return _roll(s, d).quantile(q)


def rank(s, d):
    return _roll(s, d).rank(pct=True)


def _near_zero_std(s, d):
    return np.isclose(_roll(s, d).std(), 0, atol=STD_ATOL)


def corr(a: pd.Series, b: pd.Series, d: int) -> pd.Series:
    r = _roll(a, d).corr(b)
    r[_near_zero_std(a, d) | _near_zero_std(b, d)] = np.nan
    return r


def _idx_ext(s: pd.Series, d: int, kind: str) -> pd.Series:
    """1-based position of the first max (kind='max') / min inside the trailing window (partial at start)."""
    x = s.to_numpy(dtype=float)
    n = len(x)
    if n == 0:
        return pd.Series(dtype=float, index=s.index)
    padv = -np.inf if kind == "max" else np.inf
    xp = np.concatenate([np.full(d - 1, padv), x])
    win = np.lib.stride_tricks.sliding_window_view(xp, d)
    pos = (np.argmax(win, axis=1) if kind == "max" else np.argmin(win, axis=1)).astype(float)
    pad = np.maximum(d - 1 - np.arange(n), 0)
    return pd.Series(pos - pad + 1.0, index=s.index)


def idxmax(s, d):
    return _idx_ext(s, d, "max")


def idxmin(s, d):
    return _idx_ext(s, d, "min")


def _ols_parts(s: pd.Series, d: int):
    """Rolling sums for OLS of y on in-window position x (last bar has x=d, as in Qlib), NaNs skipped."""
    y = s.to_numpy(dtype=float)
    v = (~np.isnan(y)).astype(float)
    y0 = np.where(v > 0, y, 0.0)
    t = np.arange(len(y), dtype=float)
    S = lambda a: pd.Series(a).rolling(d, min_periods=1).sum().to_numpy()  # noqa: E731
    n, st, stt = S(v), S(t * v), S(t * t * v)
    sy, sty, syy = S(y0), S(t * y0), S(y0 * y0)
    o = t - d                      # x = t - o  => last bar x = d
    sx = st - o * n
    sxx = stt - 2 * o * st + o * o * n
    sxy = sty - o * sy
    return n, sx, sxx, sy, sxy, syy, y


def slope(s: pd.Series, d: int) -> pd.Series:
    n, sx, sxx, sy, sxy, syy, _ = _ols_parts(s, d)
    with np.errstate(divide="ignore", invalid="ignore"):
        b = (n * sxy - sx * sy) / (n * sxx - sx * sx)
    return pd.Series(b, index=s.index)


def rsquare(s: pd.Series, d: int) -> pd.Series:
    n, sx, sxx, sy, sxy, syy, _ = _ols_parts(s, d)
    with np.errstate(divide="ignore", invalid="ignore"):
        r = (n * sxy - sx * sy) / np.sqrt((n * sxx - sx * sx) * (n * syy - sy * sy))
    out = pd.Series(r * r, index=s.index)
    out[_near_zero_std(s, d)] = np.nan
    return out


def resi(s: pd.Series, d: int) -> pd.Series:
    n, sx, sxx, sy, sxy, syy, y = _ols_parts(s, d)
    with np.errstate(divide="ignore", invalid="ignore"):
        b = (n * sxy - sx * sy) / (n * sxx - sx * sx)
        a = sy / n - b * sx / n
    return pd.Series(y - (b * d + a), index=s.index)


def greater(a, b):
    return np.maximum(a, b)


def less(a, b):
    return np.minimum(a, b)


# ------------------------------------------------------------------ factor computation


def _fields(df: pd.DataFrame) -> Dict[str, pd.Series]:
    o, h, l, c = (df[k].astype(float) for k in ("Open", "High", "Low", "Close"))
    v = df["Volume"].astype(float) if "Volume" in df.columns else pd.Series(np.nan, index=df.index)
    vw = df["VWAP"].astype(float) if "VWAP" in df.columns else (h + l + c) / 3.0
    return {"open": o, "high": h, "low": l, "close": c, "volume": v, "vwap": vw}


def _rolling_factor(op: str, d: int, F: Dict[str, pd.Series], cache: dict) -> pd.Series:
    c, h, l, v = F["close"], F["high"], F["low"], F["volume"]
    if "dc" not in cache:
        cache["c1"] = ref(c, 1)
        cache["dc"] = c - cache["c1"]
        cache["v1"] = ref(v, 1)
        cache["dv"] = v - cache["v1"]
        cache["up"] = (c > cache["c1"]).astype(float)
        cache["dn"] = (c < cache["c1"]).astype(float)
    dc, dv = cache["dc"], cache["dv"]
    if op == "ROC":
        return ref(c, d) / c
    if op == "MA":
        return mean(c, d) / c
    if op == "STD":
        return std(c, d) / c
    if op == "BETA":
        return slope(c, d) / c
    if op == "RSQR":
        return rsquare(c, d)
    if op == "RESI":
        return resi(c, d) / c
    if op == "MAX":
        return rmax(h, d) / c
    if op == "MIN":
        return rmin(l, d) / c
    if op == "QTLU":
        return quantile(c, d, 0.8) / c
    if op == "QTLD":
        return quantile(c, d, 0.2) / c
    if op == "RANK":
        return rank(c, d)
    if op == "RSV":
        mn = rmin(l, d)
        return (c - mn) / (rmax(h, d) - mn + EPS)
    if op == "IMAX":
        return idxmax(h, d) / d
    if op == "IMIN":
        return idxmin(l, d) / d
    if op == "IMXD":
        return (idxmax(h, d) - idxmin(l, d)) / d
    if op == "CORR":
        return corr(c, np.log(v + 1), d)
    if op == "CORD":
        return corr(c / cache["c1"], np.log(v / cache["v1"] + 1), d)
    if op == "CNTP":
        return mean(cache["up"], d)
    if op == "CNTN":
        return mean(cache["dn"], d)
    if op == "CNTD":
        return mean(cache["up"], d) - mean(cache["dn"], d)
    if op in ("SUMP", "SUMN", "SUMD"):
        den = ssum(dc.abs(), d) + EPS
        gp, gn = ssum(greater(dc, 0), d), ssum(greater(-dc, 0), d)
        return {"SUMP": gp / den, "SUMN": gn / den, "SUMD": (gp - gn) / den}[op]
    if op == "VMA":
        return mean(v, d) / (v + EPS)
    if op == "VSTD":
        return std(v, d) / (v + EPS)
    if op == "WVMA":
        x = (c / cache["c1"] - 1).abs() * v
        return std(x, d) / (mean(x, d) + EPS)
    if op in ("VSUMP", "VSUMN", "VSUMD"):
        den = ssum(dv.abs(), d) + EPS
        gp, gn = ssum(greater(dv, 0), d), ssum(greater(-dv, 0), d)
        return {"VSUMP": gp / den, "VSUMN": gn / den, "VSUMD": (gp - gn) / den}[op]
    raise KeyError(op)


_TABLE = {r["name"]: r for r in factor_table()}


def compute(df: pd.DataFrame, names: Optional[Iterable[str]] = None) -> pd.DataFrame:
    """Alpha158 factors for ONE ticker (DataFrame with Open/High/Low/Close[/Volume][/VWAP]). Causal."""
    names = list(names) if names is not None else list(FACTOR_NAMES)
    F = _fields(df)
    o, h, l, c = F["open"], F["high"], F["low"], F["close"]
    rng = h - l + EPS
    cache: dict = {}
    out = {}
    for nm in names:
        if nm not in _TABLE:
            raise KeyError(f"unknown Alpha158 factor {nm!r}")
        fam = _TABLE[nm]["family"]
        if fam == "KBAR":
            val = {
                "KMID": (c - o) / o, "KLEN": (h - l) / o, "KMID2": (c - o) / rng,
                "KUP": (h - greater(o, c)) / o, "KUP2": (h - greater(o, c)) / rng,
                "KLOW": (less(o, c) - l) / o, "KLOW2": (less(o, c) - l) / rng,
                "KSFT": (2 * c - h - l) / o, "KSFT2": (2 * c - h - l) / rng,
            }[nm]
        elif fam == "PRICE":
            val = F[nm[:-1].lower()] / c
        else:
            r = _TABLE[nm]
            val = _rolling_factor(r["op"], r["window"], F, cache)
        out[nm] = val.astype(float)
    return pd.DataFrame(out, index=df.index)


def panel(data: Dict[str, pd.DataFrame], name: str, tickers: Optional[Iterable[str]] = None) -> pd.DataFrame:
    """One factor for many tickers -> DataFrame(dates x tickers). Skips non-OHLCV entries (e.g. __FUND__)."""
    cols = {}
    for t in (tickers if tickers is not None else data.keys()):
        df = data.get(t)
        if not isinstance(df, pd.DataFrame) or "Close" not in df.columns or str(t).startswith("__"):
            continue
        cols[t] = compute(df, [name])[name]
    return pd.DataFrame(cols)


def cs_rank(p: pd.DataFrame, ascending: bool = True) -> pd.DataFrame:
    """Cross-sectional percentile rank per date (uses only that date's row)."""
    return p.rank(axis=1, pct=True, ascending=ascending)
