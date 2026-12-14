"""统一测评引擎 eval_engine v1（C36，2026-12-05 夜，用户 t839u「统一测评引擎…到现在还没有吗？」后提前建）。

一把尺子：回测员（族批 run.py / 总账闸 / check_robust_study_gates.py）和进化引擎（OpenEvolve 评估器
evolve/evaluator_c36.py）都用这里的同一套：
  data.py     同一个数据装载（日历、SPY、T 券利率、VIX、10 年期），2021+ 物理拒收
  costs.py    同一个成本模型（正式档 5bp、严苛档 10bp；个股 10/20bp；空仓按 T 券计息）
  metrics.py  同一套指标（绝对盈亏优先：CAGR、总收益、回撤、滚动 12 月、Scoring v6、总纲 4a 底线）
  regimes.py  同一套行情格子（S1–S13 + 扩展格，定义来自 tools/regime/grid_v1.json 与 detect_regime.py）
  gates.py    同一套闸门（A1–A4、4a、回撤只否决全时段、§7.6 情境格 P1–P5、宪法完整性否决）
  api.py      evaluate_series()（族批收益序列）/ score_program()（进化策略程序）
只读研究：不读写订单、仓位、资金、IB、模拟盘目录。
"""
VERSION = "eval_engine-v1"
BUILT = "2026-12-05"
