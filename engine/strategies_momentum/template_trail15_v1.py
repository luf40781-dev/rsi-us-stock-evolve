"""第1b-e3：在 a 上，离场改为从本次持仓最高收盘价回撤 15%（保留 8% 初始止损）。闲置资金仍拿现金。"""
import os, importlib.util
_CORE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "momentum_core.py")
_spec = importlib.util.spec_from_file_location("_momentum_core", _CORE)
_core = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_core)
generate_signals = _core.generate_signals
STRATEGY_META = {"id": "template_trail15_v1", "name": "模板突破+15%跟踪止盈", "style": "momentum",
                 "universe": "SP500_PIT", "entry_fill": "next_open", "exit_fill": "next_open", "max_hold_days": None}
PARAMS = {"mode": 'breakout', "breakout_n": 55, "vol_mult": 1.5, "rs_min": 0.7, "stop_pct": 0.08, "max_names": 8, "use_earnings": 0, "use_regime": 0, "exit_mode": 'trail', "trail_pct": 0.15}
