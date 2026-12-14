"""对照：经典 12-1 个月截面动量，每月在当时的标普 500 成分股里取前 10 只，等权，7% 自设止损。不是冠军打法，只是一条广为人知的动量参照线。"""
import os, importlib.util
_CORE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "momentum_core.py")
_spec = importlib.util.spec_from_file_location("_momentum_core", _CORE)
_core = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_core)
generate_signals = _core.generate_signals

STRATEGY_META = {"id": "cs_mom_12_1_v1", "name": "12-1个月截面动量前10", "style": "momentum",
                 "universe": "SP500_PIT", "entry_fill": "next_open", "exit_fill": "next_open", "max_hold_days": None}
PARAMS = {"mode": "cs_mom", "lookback": 252, "skip": 21, "n_names": 10, "stop_pct": 0.07}
