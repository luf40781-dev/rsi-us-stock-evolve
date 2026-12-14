"""统一行情格子。S1–S13 定义唯一来源 tools/regime/grid_v1.json（总纲 §7.6）；向量化实现与族批 SIT 同口径，
并可用 tools/regime/detect_regime.py 的 raw_flags() 逐日交叉核对（crosscheck_detect_regime）。

注意（C36 对账发现）：族批里的 "S_crash" 是「SPY 距 252 日高点 −5%~−10% 且在 200 日线上」的急跌回调格，
和 grid_v1.json 的 "S_CRASH 快速崩盘"（距高点 ≤ −10% 且 20 日波动 ≥ 25%）不是一回事，只是名字像。
引擎两个都给：S_crash（族批口径，复现用）和 S_CRASH / S_RANGE（grid_v1 口径）。"""
from __future__ import annotations
import datetime as dt
import json
import sys
import numpy as np
import pandas as pd
from .data import ROOT, context

GRID = ROOT / "tools/regime/grid_v1.json"
STANDARD = [f"S{i}" for i in range(1, 14)]


def grid_codes() -> list:
    return [c["code"] for c in json.loads(GRID.read_text(encoding="utf-8"))["cells"]]


def first21_below200(above: pd.Series) -> pd.Series:
    out = np.zeros(len(above), dtype=bool); below = (~above.fillna(True)).to_numpy(); run = 0
    for i, b in enumerate(below):
        if b:
            run += 1; out[i] = run <= 21
        else:
            run = 0
    return pd.Series(out, index=above.index)


def masks(include_grid_ext: bool = False) -> dict:
    c = context(); idx = c["idx"]; above200, sma200, vixc, vix50, dg_lag, dd252 = (
        c["above200"], c["sma200"], c["vixc"], c["vix50"], c["dg_lag"], c["dd252"])
    m = {
        "S1": above200.fillna(False) & sma200.notna(),
        "S2": (~above200).fillna(False) & sma200.notna(),
        "S3": (vixc >= 20) & vixc.notna(),
        "S4": (vixc < 20) & vixc.notna(),
        "S5": (vixc > vix50) & vix50.notna(),
        "S6": (vixc <= vix50) & vix50.notna(),
        "S7": ((dg_lag - dg_lag.shift(63)) > 0) & dg_lag.notna(),
        "S8": ((dg_lag - dg_lag.shift(63)) <= 0) & dg_lag.notna(),
        "S9": (dd252 > -0.05) & dd252.notna(),
        "S10": (dd252 <= -0.05) & (dd252 > -0.15) & dd252.notna(),
        "S11": (dd252 <= -0.15) & dd252.notna(),
        "S12": pd.Series(idx.month.isin([11, 12, 1, 2, 3, 4]), idx),
        "S13": pd.Series(idx.month.isin([5, 6, 7, 8, 9, 10]), idx),
        "S_crash": (dd252 <= -0.05) & (dd252 >= -0.10) & above200.fillna(False) & dd252.notna(),
        "S_x1": first21_below200(above200.where(sma200.notna(), True)),
    }
    if include_grid_ext:
        spy = c["spy_close"]; m200_20 = sma200.shift(20)
        vol20 = spy.pct_change().rolling(20).std() * np.sqrt(252)
        up = (spy > sma200) & (sma200 > m200_20); bear = (spy <= sma200) & (sma200 <= m200_20)
        m["S_RANGE"] = (~(up | bear)) & m200_20.notna()
        m["S_CRASH"] = (dd252 <= -0.10) & (vol20 >= 0.25)
    return m


def label_on(date) -> dict:
    """某天收盘后各维度落在哪一格（第二天按此生效，与 cell() 里 shift(1) 一致）。"""
    d = pd.Timestamp(date); m = masks(True)
    return {k: bool(v.get(d, False)) for k, v in m.items()}


def crosscheck_detect_regime(dates) -> dict:
    """用 detect_regime.raw_flags() 逐日核对 S1–S11（趋势 / 回撤 / VIX；S7/S8 因 FRED 滞后规则只报差异）。"""
    sys.path.insert(0, str(ROOT / "tools/regime"))
    import detect_regime as DR  # noqa: E402
    c = context(); cal = DR.load_json(DR.CAL, {}) or {}
    spy_raw = c["spy_raw"]["Close"].astype(float)
    vix = c["vixc"]; m = masks()
    out = {"n": 0, "agree": 0, "diff": []}
    for d in dates:
        d = pd.Timestamp(d)
        sp = [(x.date(), float(v)) for x, v in spy_raw.loc[:d].items()]
        vx = [(x.date(), float(v)) for x, v in vix.loc[:d].dropna().items()]
        inp = {"SPY": {"series": sp, "last": sp[-1][0]}, "VIX": {"series": vx, "last": vx[-1][0]},
               "DGS10": {"series": [], "last": None}}
        for s in ("QQQ", "IWM", "GLD"):
            inp[s] = {"series": [], "last": None}
        rf_ = DR.raw_flags(inp, d.date() + dt.timedelta(days=1), d.date(), cal)
        D = rf_["dims"]
        mine = {"trend": "S1" if m["S1"].get(d) else "S2",
                "dd": "S9" if m["S9"].get(d) else ("S10" if m["S10"].get(d) else "S11"),
                "vix_level": "S3" if m["S3"].get(d) else "S4", "vix_dir": "S5" if m["S5"].get(d) else "S6"}
        for k, v in mine.items():
            out["n"] += 1
            if D.get(k) == v:
                out["agree"] += 1
            else:
                out["diff"].append(dict(date=str(d.date()), dim=k, engine=v, detect_regime=D.get(k)))
    return out
