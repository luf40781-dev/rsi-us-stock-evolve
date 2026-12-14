"""(a) + CAN SLIM C/A 代理：滚动 12 个月净利润同比至少 25% 且在加速，营收同比至少 10%。用点对点财报，不偷看。"""
import os, importlib.util
_CORE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "momentum_core.py")
_spec = importlib.util.spec_from_file_location("_momentum_core", _CORE)
_core = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_core)
generate_signals = _core.generate_signals

STRATEGY_META = {"id": "minervini_canslim_v1", "name": "Minervini+盈利加速", "style": "momentum",
                 "universe": "SP500_PIT", "entry_fill": "next_open", "exit_fill": "next_open", "max_hold_days": None}
PARAMS = {"mode": "breakout", "breakout_n": 55, "vol_mult": 1.5, "rs_min": 0.70,
          "stop_pct": 0.08, "max_names": 8, "use_earnings": 1, "use_regime": 0,
          "min_ni_yoy": 0.25, "min_rev_yoy": 0.10}
