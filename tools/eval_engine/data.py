"""统一数据装载（与族批 fam_2026-12-05-19/run.py 第 45–100 行同口径）。只读 ≤2020-12-31。"""
from __future__ import annotations
import sys
from pathlib import Path
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
CUT = pd.Timestamp("2020-12-31")
START = pd.Timestamp("1995-01-01")
SEG_MOM = {"train": ("1999-01-01", "2014-12-31"), "val": ("2015-01-01", "2020-12-31")}
SEG_ROB = {"train": ("1995-01-01", "2014-12-31"), "val": ("2015-01-01", "2020-12-31")}
STRESS_WIN = {"2008": ("2008-01-01", "2008-12-31"), "2020": ("2020-01-01", "2020-12-31")}


def guard(idx, label=""):
    idx = pd.to_datetime(pd.Index(idx))
    assert len(idx) == 0 or idx.max() <= CUT, f"eval_engine refuses data after 2020-12-31 ({label} max {idx.max()})"
    return idx


def segs_for(line: str) -> dict:
    return SEG_MOM if line == "momentum" else SEG_ROB


_CTX = None


def context(refresh: bool = False) -> dict:
    """日历 + SPY + 无风险利率 + VIX + 10 年期 + 派生量。结果缓存在进程里。"""
    global _CTX
    if _CTX is not None and not refresh:
        return _CTX
    spy_raw = pd.read_csv(ROOT / "engine/data/etf_core/SPY.csv.gz", index_col=0, parse_dates=True).loc[:CUT]
    guard(spy_raw.index, "SPY")
    spyc = spy_raw["Close"].astype(float)
    vix = pd.read_csv(ROOT / "engine/data/vix/IDX_VIX.csv.gz", index_col=0, parse_dates=True).loc[:CUT]
    tb_raw = pd.read_csv(ROOT / "results/crash_referee_portfolio_2026-11-24/data/dtb3_pre2021.csv",
                         parse_dates=["date"]).set_index("date")["DTB3"].loc[:CUT]
    irx = pd.read_csv(ROOT / "engine/data/rates/IDX_IRX.csv.gz", index_col=0, parse_dates=True)["Close"].loc[:CUT]
    dg = pd.read_csv(ROOT / "results/crash_referee_v2_2026-11-24/data/dgs10_pre2021.csv",
                     parse_dates=["observation_date"]).set_index("observation_date")["DGS10"]
    dg = pd.to_numeric(dg, errors="coerce").loc[:CUT]
    for s, lab in ((vix, "VIX"), (tb_raw, "DTB3"), (irx, "IRX"), (dg, "DGS10")):
        guard(s.index, lab)
    idx = spyc.index[(spyc.index >= START) & (spyc.index <= CUT)]
    spy_c = spyc.reindex(idx)
    r_spy = spy_c.pct_change(fill_method=None).fillna(0)
    tb_full = tb_raw.reindex(tb_raw.index.union(idx)).ffill().reindex(idx)
    irx_d = (irx / 100.0).reindex(irx.index.union(idx)).ffill().reindex(idx)
    tb_ann = tb_full.fillna(irx_d).ffill().bfill()  # lookahead-ok: 同族批口径，bfill 实测填 0 个值，只用于 T 券利息
    rf = (tb_ann / 252).fillna(0)
    vixc = pd.to_numeric(vix["Close"], errors="coerce").reindex(idx).ffill()
    dgc = dg.reindex(dg.index.union(idx)).ffill(limit=5).reindex(idx)
    sma200 = spyc.rolling(200, min_periods=200).mean().reindex(idx)
    hi252 = spyc.rolling(252, min_periods=60).max().reindex(idx)
    _CTX = dict(idx=idx, spy_close=spy_c, spy_raw=spy_raw, r_spy=r_spy, rf=rf, vixc=vixc, dg_lag=dgc.shift(1),
                sma200=sma200, hi252=hi252, dd252=spy_c / hi252 - 1.0, above200=spy_c > sma200,
                vix50=vixc.rolling(50, min_periods=20).mean())
    return _CTX


def load_program_universe(tickers):
    """进化策略程序用的行情（engine/data.py 的缓存与合成 2 倍序列），截到 2020-12-31。"""
    sys.path.insert(0, str(ROOT / "engine"))
    import evaluator as ev  # noqa: E402  (只用它的装载函数，不改它)
    full = ev.load_universe(tickers)
    d = {k: v.loc[:CUT].copy() for k, v in full.items()}
    for k, v in d.items():
        guard(v.index, k)
    return d
