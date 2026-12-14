"""第1b-e1：在 a（趋势模板+放量突破、8% 止损、收盘跌破 50 日均线离场）上，没有合格个股时剩余仓位改持 SPY，不再拿现金。"""
import os, importlib.util
_CORE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "momentum_core.py")
_spec = importlib.util.spec_from_file_location("_momentum_core", _CORE)
_core = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_core)
generate_signals = _core.generate_signals
STRATEGY_META = {"id": "template_spyfill_v1", "name": "模板突破+空仓改持SPY", "style": "momentum",
                 "universe": "SP500_PIT", "entry_fill": "next_open", "exit_fill": "next_open", "max_hold_days": None}
PARAMS = {"mode": 'breakout', "breakout_n": 55, "vol_mult": 1.5, "rs_min": 0.7, "stop_pct": 0.08, "max_names": 8, "use_earnings": 0, "use_regime": 0, "idle": 'spy'}
