# 进化准备（交易宪法 v3，已就绪，还没运行过）

- `initial_program.py`：0 号岛（均值回归）的种子，是 tip_023 IBS 策略（只交易 QQQ，交易范围白名单为 SPY/QQQ/IWM/DIA）。v3 得分 **0.1742**：仍被否决，因为训练段回撤 56.1%，超过 45% 的上限（v2 下是 0.1355）。分级惩罚分仍然给进化留了改进方向：要过线，主要得在 2000–2002 年控制住回撤。
- `trend_seed.py`：1 号岛（趋势）的种子，海龟系统 1 用在 SPY/QQQ/IWM/DIA 一篮子上，每只最多 25%。v3 得分 **0.7800**（通过，和 v2 相同），验证段 56 笔交易。但它在训练段和保留期都很弱，年化只有 2.1% 和 1.4%。
- `config_2islands_codex.yaml`：codex_app_server 后端；2 个岛；迁移间隔 100，等于 30 轮内不迁移；每个岛的提示词都包含完整的公共说明和本岛自己的“道”。注意：OpenEvolve 的 `island_system_messages` 会**替换**公共的 system_message，而不是追加在后面。级联评估，单并发，30 轮。

已验证：`load_config` 能正常加载这份配置。用 OpenEvolve 自带的 `Evaluator` 给两个种子打分，结果是 0.1742 和 0.7800，和直接调用评估器的结果一致。真正的进化还没跑过，这台机器上没有 Codex 登录。

在 WSL 里怎么运行，请看打包好的 `dist/rsi-evolve-wsl.zip` 里的 `WSL_RUN.md`。

## 教训循环（L2，2026-11-16 起）
- 每轮进化跑完后，`tools/make_lessons.py` 自动生成 `evolve/lessons/lessons_runN.md`，内容是有数据支撑的教训。第 1 轮的教训是人工整理的。
- `python evolve/build_config.py N` 会把所有 `lessons_run1..N-1.md` 追加到公共提示词和两个岛的提示词里，生成 `evolve/config_runN.yaml`。其他设置与 `config_2islands_codex.yaml` 完全相同。
- 第 2 轮用的是 `config_run2.yaml`，评分为 v2（利润稳定最大化，只看 2015–2020）。
- 第 3 轮起默认评分是 v3（同一目标，改成 2021 年前五折段取最低分 + 离散扣分）。`python evolve/build_config.py 3` 会注入第 1、2 轮教训，生成 `config_run3.yaml`；对照实验用不注入教训的 `config_run3_nolessons.yaml`。

## 前置护栏（2026-11-24 起）
- P1 体检 + 自动修代码、P2 训练段持仓去重、P3 实验卡片检索，见 `evolve/guards/README.md`。今后进化用 `tools/run_one_evolve_guarded.sh` 启动；原 `run_one_evolve.sh` 不变。

## Alpha158 因子库（2026-11-24）

- `evolve/factors/alpha158.py`：Qlib Alpha158 的 158 个量价因子，纯 numpy/pandas 改写，只看过去。说明和因子表见 `evolve/factors/README.md`。
- 体检白名单只额外放行 `evolve.factors.alpha158`。种子在 `evolve/seeds_alpha158/`。
