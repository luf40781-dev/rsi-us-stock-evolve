"""第1b-e5：在 c（含大盘过滤）上采用与 e4 相同的放宽盈利过滤。离场仍是 50 日均线，闲置资金仍拿现金。"""
import os, importlib.util
_CORE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "momentum_core.py")
_spec = importlib.util.spec_from_file_location("_momentum_core", _CORE)
_core = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_core)
generate_signals = _core.generate_signals
STRATEGY_META = {"id": "canslim_regime_relaxed_v1", "name": "放宽盈利过滤+大盘过滤", "style": "momentum",
                 "universe": "SP500_PIT", "entry_fill": "next_open", "exit_fill": "next_open", "max_hold_days": None}
PARAMS = {"mode": 'breakout', "breakout_n": 55, "vol_mult": 1.5, "rs_min": 0.7, "stop_pct": 0.08, "max_names": 8, "use_earnings": 1, "use_regime": 1, "min_ni_yoy": 0.1, "min_rev_yoy": 0.05, "earn_mode": 'yoy_no_accel'}
