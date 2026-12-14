"""第1b-e6：a+d 组合。每月末在当时标普 500 成分股里先过 Minervini 趋势模板，再用 12-1 个月动量取前 8 只，约等权，8% 止损；月中跌出模板或月末掉出前 8 则离场。空仓改持 SPY。"""
import os, importlib.util
_CORE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "momentum_core.py")
_spec = importlib.util.spec_from_file_location("_momentum_core", _CORE)
_core = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_core)
generate_signals = _core.generate_signals
STRATEGY_META = {"id": "template_csmom_spy_v1", "name": "趋势模板+12-1动量+空仓SPY", "style": "momentum",
                 "universe": "SP500_PIT", "entry_fill": "next_open", "exit_fill": "next_open", "max_hold_days": None}
PARAMS = {"mode": 'template_cs_mom', "lookback": 252, "skip": 21, "max_names": 8, "rs_min": 0.7, "stop_pct": 0.08, "idle": 'spy'}
