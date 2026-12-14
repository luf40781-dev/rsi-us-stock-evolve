# 进化前置护栏（P1 体检 + 自动修代码、P2 训练段去重、P3 实验卡片）— 2026-11-24

来源：`research/rd_agent_study_2026-11-24.md` 第 5 节 P1–P3（借鉴微软 RD-Agent 的 Co-STEER 体检、因子去重、假设—反馈卡片，并按我们的红线改写）。

## 怎么接进 OpenEvolve
```
tools/run_one_evolve_guarded.sh <输出目录> <config.yaml> [轮数]
#   = EVALUATOR=evolve/guards/guarded_evaluator.py + GUARD_BASE_EVALUATOR=原评估器 + RSI_GUARD_REPAIR=1 + GUARD_RUN_LABEL=<输出目录名>
#   价值岛：GUARD_BASE_EVALUATOR=engine/evaluator_value.py tools/run_one_evolve_guarded.sh ...
```
- `guarded_evaluator.py` 暴露 `evaluate / evaluate_stage1 / evaluate_stage2`：先 P1 体检，再 P2 去重，都过了才调用原评估器（`engine/evaluator.py` 或 `engine/evaluator_value.py`，只 import 不改）。
- 自动修代码在 OpenEvolve 的 worker 里做（`/workspace/openevolve/openevolve/process_parallel.py` 加了一段只在 `RSI_GUARD_REPAIR=1` 时生效的钩子，diff 见 `openevolve_repair_hook.diff`，原文件备份 `process_parallel.orig_88efea9.py`）：体检不过 → 把错误文本交给同一个 LLM 改，最多 3 轮 → 修好的代码才是 OpenEvolve 存档和打分的代码。
- 每个评估结果都带 artifact `related_cards`（P3 检索出的 3–5 张相关旧实验卡，至少含 1 张失败卡），配置里 `prompt.include_artifacts: true` 时下一轮提示词会看到。也可以用 `python -m evolve.guards.cards inject <in.yaml> <out.yaml> --query "..."` 把卡片块追加进 system_message 和每个岛的 system message。

## P1 体检（`health.py`，不算试错，不算任何收益）
静态：AST/正则扫描——只允许 numpy/pandas/math 等导入；禁止 open/exec/eval/读写文件类调用；禁止 2021 及以后年份的字面量（文档字符串除外）；禁止 LOCKED、holdout、DATA_END、edgar_13f、trial_ledger 等字样。
动态：在 2009–2014 训练切片上运行（数据在交给策略之前已截到 2014-12-31，并有断言复查；运行时文件读写全部被拦截）；检查输出结构、NaN/inf、weight∈[0,1]、stop_dist≥0、至少 2 次开仓；防未来函数：按代码哈希固定的 10 个随机训练日 d，用截到 d 的数据重算信号，所有 ≤d 的行必须和全切片信号一致。
日志：`logs/health_log.jsonl`（`counted_as_trial=false, performance_computed=false`）；修代码日志 `logs/repair_log.jsonl`。

## P2 去重（`dedup.py` + `positions.py`，不算试错，不看收益）
- 候选在训练段 1995–2014 的每日持仓（只用 entry/exit/weight/max_hold_days 推出来，不用价格算收益），和参考库逐一比较：Pearson（持仓矩阵）与 Jaccard（持有格子），取较大值；≥0.8 判重复，不回测，退回 LLM。
- 参考库缓存 `signal_cache/`（`manifest.json` 记录每条的类别、代码哈希、状态）：现役 2 条（run8、run6b 模拟盘冠军，另有 3 个同代码别名）、备用 22 条（进化种子 + 价值线模板）、已否决 29 条（engine/strategies 与 strategies_bookmark 的 tip、各轮 evolve best）。刷新：`python -m evolve.guards.dedup refresh`（代码哈希变了才重算）。
- 候选代码与某参考完全相同（例如本轮种子）→ 视为参考本身，放行。
- 已知限制：止损（stop_dist）需要价格路径，去重时忽略，所以"只改止损"的变体会被判为重复（例如 magic_formula 与 magic_formula_stop7 相似度 1.0）。止损研究请走手工预登记研究。
- 若某轮有意从现役冠军出发进化，可用 `GUARD_DEDUP_EXCLUDE=<ref_id>` 排除该参考，但必须写进该轮 PREREG。
- 没覆盖的（`manifest.json` 的 `not_covered`）：动量线现役 T1–T6（冻结目录、Sharadar 股票池、接口不同）、动量备用 C2/C5a/C5b 与 `engine/strategies_momentum`（SP500_CURRENT 不在进化白名单）、`robust_candidates` 文字想法与 results/*/study.py；另有 tip_034（SP500_CURRENT）加载失败。

## 试错计数（`trial_count.py`）
- 计入 search_units：到达原评估器的不同程序（代码哈希去重），记在 `logs/backtest_log.jsonl`。原评估器 stage1 会算 2010–2014 夏普，所以只要进了 stage1 就算一次。
- 不计：体检失败、修代码轮次、去重拒绝——因为都没有看到任何收益。
- `python -m evolve.guards.trial_count <GUARD_RUN_LABEL>` 给出该轮应写入总账的 search_units；旧做法"所有有代码的程序都算"仍是更保守的上限，二者都可以写进总账备注。

## P3 实验卡片（`cards.py`）
- 一行总账 = 一张卡：`governance/cards/<trial_id>.json` + `.md`，存 `ledger_entry_hash`；字段：假设、规则改动、数据窗、训练/验证指标、结论、失败原因。
- 失败档案：`governance/cards/failure_archive.jsonl` / `.md`（verdict=rejected）。
- 红线：只拷 train_*/val_* 指标；文字字段过 `sanitize_text`，凡提到 2021+/holdout 的句子，除非只是说"未用/未碰"，一律删去；`validate_card` 写盘前复查。
- 回填：`python -m evolve.guards.cards backfill`（已回填 438/438；回填卡没有重建规则改动 rule_diff，假设字段 = study/variant + 备注首句）。
- 检索：TF-IDF（英文词 + 中文二字组），无需向量模型、无网络。

## 测试
```
cd /workspace/rsi-trading && /workspace/openevolve/.venv/bin/python -m unittest evolve.guards.tests.test_guards -v
```
（系统 python3 没装 yaml，读真实数据的用例会失败，请用 OpenEvolve 的 venv。）
