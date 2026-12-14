"""(b) + 大盘过滤：SPY 在 200 日均线上方，或出现简化版 follow-through 之后、尚未跌破 50 日均线，才允许开新仓。已有仓位仍按 8% 止损和 50 日均线离场。"""
import os, importlib.util
_CORE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "momentum_core.py")
_spec = importlib.util.spec_from_file_location("_momentum_core", _CORE)
_core = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_core)
generate_signals = _core.generate_signals

STRATEGY_META = {"id": "minervini_canslim_regime_v1", "name": "Minervini+盈利+市场过滤", "style": "momentum",
                 "universe": "SP500_PIT", "entry_fill": "next_open", "exit_fill": "next_open", "max_hold_days": None}
PARAMS = {"mode": "breakout", "breakout_n": 55, "vol_mult": 1.5, "rs_min": 0.70,
          "stop_pct": 0.08, "max_names": 8, "use_earnings": 1, "use_regime": 1,
          "min_ni_yoy": 0.25, "min_rev_yoy": 0.10}
