#!/usr/bin/env python
"""信号一致性检查（signal parity），结果写到 results/paper/parity_check.json / .md。

A. 逐日截断 vs 一次跑完：最近 N 个交易日，每天只用截至当天收盘的数据重算目标持仓（模拟盘每天的做法），
   和回测引擎一次跑完全历史时当天收盘后的持仓比较。
B. 数据源：模拟盘新拉的 yfinance 数据 vs 回测引擎本地缓存，同一天的目标持仓是否一致。
"""
from __future__ import annotations

import json
import os
import sys

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import paper_core as pc  # noqa: E402

N = int(os.environ.get("PARITY_DAYS", "60"))
TOL = 1e-6


def _load_paper_data():
    out = {}
    for t in pc.UNIVERSE:
        df = pd.read_csv(os.path.join(pc.DATA_DIR, f"{t}.csv.gz"), index_col=0, parse_dates=True)
        out[t] = df.astype(float)
    return out


def compare(a, b):
    keys = set(a) | set(b)
    return max((abs(a.get(k, 0.0) - b.get(k, 0.0)) for k in keys), default=0.0), set(a) == set(b)


def main():
    paper = _load_paper_data()
    engine = pc.load_engine_cache()
    last = min(paper["SPY"].index[-1], engine["SPY"].index[-1])
    days = paper["SPY"].index[paper["SPY"].index <= last][-N:]
    report = {"days": N, "first": str(days[0].date()), "last": str(days[-1].date()), "strategies": {}}
    for k in pc.STRATEGIES:
        mod = pc.load_strategy(k)
        full_p = pc.run_full(mod, pc.cut(paper, last))
        full_e = pc.run_full(mod, pc.cut(engine, last))
        a_bad, b_bad, b_maxdiff, a_maxdiff, rows = [], [], 0.0, 0.0, []
        for d in days:
            inc, _ = pc.target_at_close(mod, paper, d)          # 模拟盘做法
            ful = pc.holdings_from_result(full_p, pc.cut(paper, last), d)  # 回测一次跑完
            eng = pc.holdings_from_result(full_e, pc.cut(engine, last), d)  # 引擎缓存数据
            da, sa = compare(inc, ful)
            db, sb = compare(ful, eng)
            a_maxdiff, b_maxdiff = max(a_maxdiff, da), max(b_maxdiff, db)
            if not sa or da > TOL:
                a_bad.append(str(d.date()))
            if not sb:
                b_bad.append(str(d.date()))
            rows.append({"date": str(d.date()), "paper_incremental": {t: round(w, 4) for t, w in inc.items()},
                         "backtest_full": {t: round(w, 4) for t, w in ful.items()},
                         "engine_cache": {t: round(w, 4) for t, w in eng.items()}})
        # v5.1 C：引擎闲置现金利息（影子净值口径，本地 IDX_IRX.csv.gz 利率，从窗口第一天起计）。只影响净值，不影响信号。
        _log = []
        _old = pc.CASH_INTEREST_START
        pc.CASH_INTEREST_START = str(days[0].date())
        _fp = pc.cut(paper, last)
        c_factor = pc.shadow_cash_interest_factor(full_p, _fp, pd.Timestamp(days[0]) - pd.Timedelta(days=1), days[-1],
                                                  lambda p: pc.irx_rate(p, _log, local_only=True)[0])
        pc.CASH_INTEREST_START = _old
        report["strategies"][k] = {
            "C_cash_interest_shadow_factor": c_factor,
            "A_incremental_vs_full_mismatch_days": a_bad, "A_max_weight_diff": a_maxdiff,
            "B_paperdata_vs_enginecache_holding_set_mismatch_days": b_bad, "B_max_weight_diff": b_maxdiff,
            "rows": rows,
        }
        print(k, f"C cash-interest shadow factor over window={c_factor:.6f} (signals unaffected)")
        print(k, "A mismatches:", len(a_bad), f"maxdiff={a_maxdiff:.2e}", "| B set mismatches:", len(b_bad), f"maxdiff={b_maxdiff:.2e}")
    with open(os.path.join(pc.PAPER_DIR, f"parity_check_{N}d.json"), "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
