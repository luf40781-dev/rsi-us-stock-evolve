"""第1b-e4：在 b 上放宽盈利过滤：滚动 12 个月净利润同比至少 +10%（不再要求加速），营收同比至少 +5%。离场仍是 50 日均线，闲置资金仍拿现金。"""
import os, importlib.util
_CORE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "momentum_core.py")
_spec = importlib.util.spec_from_file_location("_momentum_core", _CORE)
_core = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_core)
generate_signals = _core.generate_signals
STRATEGY_META = {"id": "canslim_relaxed_v1", "name": "模板突破+放宽盈利过滤", "style": "momentum",
                 "universe": "SP500_PIT", "entry_fill": "next_open", "exit_fill": "next_open", "max_hold_days": None}
PARAMS = {"mode": 'breakout', "breakout_n": 55, "vol_mult": 1.5, "rs_min": 0.7, "stop_pct": 0.08, "max_names": 8, "use_earnings": 1, "use_regime": 0, "min_ni_yoy": 0.1, "min_rev_yoy": 0.05, "earn_mode": 'yoy_no_accel'}
