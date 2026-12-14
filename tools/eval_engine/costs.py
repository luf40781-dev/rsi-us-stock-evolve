"""统一成本模型。

正式档 / 严苛档：ETF 每单位换手 5bp / 10bp（族批 BPS={"official":5,"stress":10} 同口径），个股 10bp / 20bp；
空仓现金按 13 周 T 券计息（族批同口径）。旧进化评估器口径（交易宪法 v4 costs：ETF 1bp、个股 10bp、现金 0）
只保留为 LEGACY_V4，用来复现旧分数，不再是正式口径。"""
from __future__ import annotations

LEVELS = {"official": 5.0, "stress": 10.0}
STOCK_BPS = {"official": 10.0, "stress": 20.0}
CASH_YIELD = "tbill"
LEGACY_V4 = {"etf_bps": 1.0, "stock_bps": 10.0, "cash_yield": 0.0}


def bt_config(level: str = "official", legacy: bool = False, max_loss: float = 0.10):
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "engine"))
    from backtester import BTConfig
    if legacy:
        return BTConfig(etf_bps=LEGACY_V4["etf_bps"], stock_bps=LEGACY_V4["stock_bps"], max_loss_per_trade=max_loss)
    return BTConfig(etf_bps=LEVELS[level], stock_bps=STOCK_BPS[level], max_loss_per_trade=max_loss)


def turnover_cost(abs_weight_change: float, bps: float) -> float:
    """族批 simulate() 的扣费：Σ|Δw| × bps / 1e4（当天收盘调仓，次日收益里扣）。"""
    return abs_weight_change * bps / 1e4
