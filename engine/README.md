# 回测与评分引擎（评估器默认使用交易宪法 v4；v3 仍可运行）


**现行质量分为 `scoring_v5.yaml`（默认）。** v4/v3 仍可用：设置环境变量 `SCORING_FILE=scoring_v4.yaml` 或 `scoring_v3.yaml`。宪法默认仍是 `constitution_v4.yaml`，只有用户能改。v5 在 v4 之上把抗压最差按 65/35 直接算进总分，并要求跑赢「90% SPY + 10% 国债」对照线，否则淘汰。详见 `engine/scoring_v5.yaml` 和 `results/scoring_v5/README.md`。

| 文件 | 作用 | 进化能否修改 |
|---|---|---|
| `constitution_v4.yaml` | **当前生效**：v3 的全部红线数字不变，但股票池扩大为行业 ETF、TLT、GLD、2 倍杠杆 ETF（上市前为合成序列）和个股（单只 ≤20%）；禁止 3 倍及以上，禁止保证金加杠杆 | 不能（只有用户批准后才能升级版本） |
| `constitution_v3.yaml` | 历史版本（v3：训练段回撤 45%、验证段最少 15 笔；股票池仅 SPY/QQQ/IWM/DIA）。可用环境变量 `CONSTITUTION_FILE=constitution_v3.yaml` 运行 | 不能 |
| `scoring_v5.yaml` | **当前生效的质量分**：v4 的全部规矩，加上抗压最差按 65% 进总分，以及必须跑赢 90% SPY + 10% 国债。只影响分数，不影响宪法否决；2021 年后保留期仍不参与选择 | 不能 |
| `scoring_v4.yaml` | 历史评分（v4：回撤对比、合成杠杆折扣、最差扰动按 22% 混入、复杂度/换手扣分） | 不能 |
| `scoring_v3.yaml` | 历史评分（v3：2021 年前五折取稳健最低，再混入稳健性） | 不能 |
| `scoring_v2.yaml` | 历史评分（进化第 2 轮使用）：同样的目标，但质量分只看验证段 2015–2020 | 不能 |
| `scoring_v1.yaml` | 历史评分（进化第 1 轮使用） | 不能 |
| `constitution_v2.yaml` | 历史版本（v2：v1 规则 + 训练段回撤 ≤35%、ETF 每边 1bp、分级惩罚分、放宽的归一化上限） | 不能 |
| `constitution_v1.yaml` | 历史版本（v1，存档） | 不能 |
| `data.py` | yfinance 下载、复权、本地缓存（`data/*.pkl`） | 不能 |
| `backtester.py` | 事件驱动日线回测：收盘或次日开盘成交、10% 强制止损、止损后复位、不加杠杆 | 不能 |
| `evaluator.py` | OpenEvolve 评估器：`evaluate` / `evaluate_stage1` / `evaluate_stage2` / `full_report` | 不能 |
| `strategies/*.py` | 第一波策略，逻辑写在 `EVOLVE-BLOCK` 里 | 只能改 EVOLVE-BLOCK |
| `run_wave1.py` | 跑第一波，结果输出到 `results/wave1_<版本>/`（tip_034 需要约 160MB 的标普 500 数据，首次运行时会下载） | — |
| `sanity_check.py` | 用向量化计算交叉核对引擎（隔夜收益完全一致；200 日线相差 <0.5%） | — |

## 策略接口
```python
STRATEGY_META = {"id", "name", "style", "universe": ["SPY", ...],
                 "entry_fill": "close"|"next_open", "exit_fill": "close"|"next_open", "max_hold_days": int|None}
PARAMS = {...}   # 数值参数会被做 ±20% 扰动
def generate_signals(data, params) -> {ticker: DataFrame(entry, exit, [weight], [stop_dist], [add])}
```
第 t 行只能用截至第 t 天收盘的数据。评估器会在 12 个截断日期重新计算信号来检查有没有偷看未来数据；故意写的偷看策略已经验证会被否决。

## 几个设计决定（宪法 v1 里也有说明）
- **单笔亏损 10%**：不是简单的事后否决，而是引擎对每笔仓位强制挂 10% 止损（策略的止损更紧时用策略的）。跳空时按开盘价成交，所以实际亏损可能超过 10%。验证段里亏损超过 10.25%（含 0.25% 成本容差）的交易占比超过 5% 时否决。
- **止损后复位**：止损出场后，必须等入场信号先变成 False，才能再次入场。
- **数据只用到验证段**：打分用的回测在物理上截断到 2020-12-31；留出段只在 `full_report` 里事后计算。
- **进化护栏**：只对 OpenEvolve 生效。股票池限定在宪法白名单（v4：宽基、行业 ETF、TLT、GLD、2 倍杠杆 ETF、固定大盘个股；v3：仅 SPY、QQQ、IWM、DIA）；策略代码里禁止出现 evaluator、backtester、os、open()、exec 等。这只是静态检查，不是真正的沙箱。

## 运行
```bash
cd /workspace/rsi-trading/engine
/workspace/openevolve/.venv/bin/python run_wave1.py      # 重跑第一波
/workspace/openevolve/.venv/bin/python sanity_check.py   # 引擎交叉核对
/workspace/openevolve/.venv/bin/python sanity_v4.py      # 宪法 v4：买入持有与合成 2 倍跟踪检查
```

## 价值岛（2026-11-17，第一阶段）
个股 + 财报（SEC EDGAR XBRL，按提交日期 point-in-time）。`fundamentals.py` 建月度面板，`evaluator_value.py` 是价值岛评估器（股票池 `SP500_PIT`、`data["__FUND__"]`、三折 2010–13/2014–17/2018–20、幸存者扣 1.5 点/年），`scoring_v5_value.yaml` 是对应评分（v4_value 仍可切换）。说明与基线结果见 `results/value_phase1/README.md`，评分 v5 重打分见 `results/scoring_v5/README.md`。
