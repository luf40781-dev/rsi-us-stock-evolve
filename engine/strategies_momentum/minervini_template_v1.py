"""Minervini 趋势模板 + N 日新高放量突破，8% 止损，收盘跌破 50 日均线离场。不加财报、不加市场过滤。"""
import os, importlib.util
_CORE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "momentum_core.py")
_spec = importlib.util.spec_from_file_location("_momentum_core", _CORE)
_core = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_core)
generate_signals = _core.generate_signals

STRATEGY_META = {"id": "minervini_template_v1", "name": "Minervini趋势模板+突破", "style": "momentum",
                 "universe": "SP500_PIT", "entry_fill": "next_open", "exit_fill": "next_open", "max_hold_days": None}
PARAMS = {"mode": "breakout", "breakout_n": 55, "vol_mult": 1.5, "rs_min": 0.70,
          "stop_pct": 0.08, "max_names": 8, "use_earnings": 0, "use_regime": 0}
