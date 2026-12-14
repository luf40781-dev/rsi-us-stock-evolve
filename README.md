# rsi-us-stock-evolve

> **English summary.** A research-grade, *paper-trading-only* sandbox for a **recursively self-improving US-equity trading agent**. The system (1) harvests trading ideas from X and other public sources, (2) normalises each idea into a testable candidate, (3) backtests it with an anti-look-ahead, cost-aware evaluator, (4) evolves strategies with an **OpenEvolve-style LLM + MAP-Elites/island search**, (5) admits a rule into the "constitution" only after combination testing **and** wiring into the order code (enforced by automated gates), and (6) runs the survivors on an **IBKR paper account** with nightly reconciliation and deviation checks. Much of the operation is driven by **Grok / Grok Bot** (scheduled routines, collection, analysis, report-gating). 
> **This repository is a sanitized excerpt. It is paper trading only, contains no credentials, account data, trade logs or market data, and makes **no performance claims**. Nothing here is investment advice.**

---

## 1. 目标

做一个**能自我进化的美股交易研究系统**：

1. 每天从 X（以及其它公开来源）自动收集交易技巧、风控规则、开源工具；
2. 把每条想法拆成**可回测的候选规则**（入场/出场/适用行情/失败模式/验证方式）；
3. 用带成本、防偷看未来数据（look-ahead）、防过拟合（训练/验证/保留段、DSR 等）的评估器回测；
4. 用 **OpenEvolve 风格的 LLM 进化 + 多岛 / MAP-Elites 多样性** 搜索与改进策略代码；
5. 规则必须**先通过组合测试、并接进真实下单代码**，才允许写入「交易宪法」；否则只能留在候选池——由脚本自动把关；
6. 通过的规则在 **Interactive Brokers 模拟盘**上运行，每天对账、检查「规则信号 vs 实际执行」的偏离。

> 声明：**只做模拟盘（paper trading）**。本仓库不含任何账户、密钥、成交记录或行情数据，**不声明任何收益表现**。回测与模拟盘结果都不代表未来，也不构成投资建议。

## 2. 架构

```mermaid
flowchart LR
  subgraph Collect[收集 / Grok Bot 例程]
    X[X 帖子 / 博主时间线] --> TS[tip_store.py 唯一写入口]
    YT[YouTube / Reddit / GitHub 工具] --> TS
    TS --> DUP[tip_dup_check / tip_cite_check 去重与引用核对]
    DUP --> FAM[fam_assign 分族 + 排期]
  end
  subgraph Test[回测 / 评估]
    FAM --> EV[eval_engine + engine/evaluator.py]
    EV --> LA[lookahead_check 防偷看]
    EV --> ST[stat_checks / rescore 统计门槛]
    ST --> LED[(试错总账 ledger.py)]
  end
  subgraph Evolve[进化 OpenEvolve 风格]
    SEED[evolve/*_seed.py 种子策略] --> OE[LLM 变异 + 多岛 / MAP-Elites]
    LESS[make_lessons 教训回灌] --> OE
    OE --> GUARD[evolve/guards 体检 / 修复 / 去重]
    GUARD --> EV
    LED --> LESS
  end
  subgraph Gov[治理闸门]
    LED --> GATE[check_constitution_gate 宪法只留在跑规则]
    GATE --> CONST[(交易宪法 / 动量线宪法)]
    POOL[(候选池: 未测 / 未接线的规则)] -.不得进入.-> CONST
  end
  subgraph Paper[IBKR 模拟盘]
    CONST --> ORD[开盘前下单程序]
    ORD --> PRE[preopen_deviation_check 开盘前预检]
    ORD --> REC[收盘对账 + 止损核对]
    REC --> PNL[pnl_table / exec_split 盈亏表与规则盈亏 vs 执行盈亏]
    PNL --> FB[模拟盘反馈研究总账]
    FB --> LESS
  end
```

## 3. 流水线

| 阶段 | 做什么 | 本仓库里的代码 |
|---|---|---|
| 收集 | 候选想法统一经 `tip_store.py` 写入，校验排期标签、去重、引用 | `tools/tip_store.py`、`tip_dup_check.py`、`tip_cite_check.py`、`schedule_labels.py` |
| 分族与排期 | 按机制把想法分族（均值回归、动量、日历效应……），决定回测批次，数据缺失的想法单独标记 | `tools/fam_assign.py`、`check_fam_data_routing.py` |
| 回测评估 | 日线事件驱动回测、10% 强制止损、成本敏感性、12 个截断日期检测偷看未来 | `engine/`、`tools/eval_engine/`、`tools/lookahead_check.py` |
| 统计纪律 | 训练/验证/保留段分离、多重检验（DSR）、随机入场与同仓位对照 | `tools/stat_checks.py`、`tools/rescore.py`、`engine/scoring_v6.*` |
| 进化 | 多岛进化 + 教训回灌 + 前置体检/自动修代码/持仓去重 | `evolve/`、`tools/make_lessons.py`、`tools/evolve_cycle.py` |
| 情境（行情）标签 | 把规则放进「什么行情下能赚钱」的格子里评估，而不是只看全时段 | `tools/regime/` |
| 治理 | 宪法只放真正在跑的规则；候选池放其余；守护脚本每晚检查 | `tools/check_constitution_gate.py`、`tools/check_*.py`、`governance/` |
| 模拟盘 | 规则信号 → 订单 → 对账 → 盈亏表；检测「规则信号 vs 实际成交」偏离 | `tools/paper/`、`tools/paper_momentum/` |

## 4. 治理闸门（这个项目最不寻常的部分）

- **宪法只收「已测 + 已接线」的规则**：`check_constitution_gate.py` 扫描宪法正文，任何未完成组合测试、未接入下单代码的条款都会让检查失败；这类条款只能放候选池。
- **唯一写入口**：候选库只能通过 `tip_store.py` 写，且拒绝不存在的排期标签、重复条目、没有出处的条目。
- **偷看未来数据 = 0 分**：评估器在多个截断日重算信号，故意写的偷看策略已验证会被否决。
- **规则盈亏 vs 执行盈亏拆分**（`exec_split.py`）：把「规则本身赚亏」和「下单程序偏离造成的赚亏」分开记账，防止把执行 bug 误当策略失败。
- **开盘前偏离预检**（`preopen_deviation_check.py`）：只读，开盘前比较虚拟规则账与实际持仓/止损口径，发现程序漏单或止损口径回退就报警（不拦单）。
- **同类错误第二次出现就写成自动检查**，而不是只写进说明文字（见 `governance/SDD_流程.md`：需求 → 验收清单 → 改动 → 逐条验收 → 按路径提交）。
- **报告出口闸**：`report_gate.py`、`reply_lint.py` 等对对外汇报做格式与口径核对（统一盈亏表、列名、语言）。

## 5. Grok / Grok Bot 的用法

- **收集**：定时例程用 Grok Bot 的 X 读取能力，每天扫描、汇总帖子，对有价值的作者“深挖”其时间线、引用的 GitHub 仓库和历史帖。
- **分析**：Grok / Codex 把帖子拆成固定格式（来源 / 硬规则 / 触发行情 / 失败模式 / 验证），再由脚本做去重与分族。
- **自动化**：Grok Bot 的定时例程负责每日回测批次、夜间守护检查、模拟盘开盘前/收盘后流程、报告生成与发前核对。
- **进化后端**：评估器与 OpenEvolve 兼容；LLM 后端可以换成 Codex 等 CLI 后端（`evolve/config_2islands_codex.yaml`）。

## 6. 目录说明

```
engine/        回测引擎、评估器、评分、示例策略（tip_xxx 都是公开经典规则的实现）
evolve/        进化种子、配置生成器、前置护栏（体检/修复/去重）、因子库
tools/         候选库、分族排期、评估引擎、统计检验、治理闸门、模拟盘盈亏工具
governance/    SDD 开发流程、试错总账代码、SDD 模板
```

## 7. 这个仓库里**没有**什么

为了公开，已经**刻意移除**：全部凭据与登录脚本、券商账户号与订单/成交记录、真实持仓与盈亏账本、行情/基本面数据、第三方帖子原文（候选库只在本地）、对话记录、个人路径与联系方式。因此多数脚本是**代码摘录**，缺少数据与配套目录，不能直接一键运行；它们用来展示方法与结构。

## 8. 许可

MIT，见 `LICENSE`。第三方策略思想归原作者所有，代码里只保留公开的规则描述与出处标注。
