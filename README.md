# rsi-us-stock-evolve

**A self-improving US-stock research agent: it collects trading ideas every day, turns them into testable rules, backtests them without peeking at the future, evolves strategy code with an LLM, and only lets a rule trade (on paper) after it has passed combination tests and is wired into the order code.**

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)
![Paper trading only](https://img.shields.io/badge/trading-paper%20only-orange)
![Built with Grok Bot](https://img.shields.io/badge/built%20with-Grok%20Bot-black)

> **Paper trading only. No performance claims.** This repository is a sanitized excerpt of a private research system. It contains no credentials, broker account data, order or fill logs, market data, or third-party post text. Nothing here is investment advice.

---

## Why this is interesting

Most "LLM trading bot" demos stop at generating a strategy. This project treats the **research process itself** as the thing being improved:

- **Ideas come in continuously.** Scheduled Grok Bot routines read X and other public sources every day and turn posts into structured candidate rules.
- **Evaluation is adversarial to the strategy.** The evaluator charges costs, forces a 10% stop on every trade, recomputes signals at 12 truncation dates to catch look-ahead, perturbs every numeric parameter by ±20%, and scores on several pre-2021 folds so a rule that only worked in one lucky period scores low. A deliberately cheating "peek into the future" strategy is kept in the repo as a negative control.
- **Search is evolutionary.** Strategy code is mutated by an LLM inside an OpenEvolve-style multi-island / MAP-Elites search. Lessons from finished runs are written back into the next run's prompt, and pre-flight guards health-check, auto-repair and de-duplicate candidates before they spend an evaluation.
- **Governance is code.** A rule may enter the "trading constitution" only if it has passed combination testing **and** is wired into the paper-order code. Automated gates fail the nightly check if anything else slips in.
- **Execution is audited separately from the rules.** On the IBKR paper account, the nightly reconciliation splits P&L into "what the rule signals would have made" and "what the order-execution programs actually did", so an execution bug is never mistaken for a strategy failure.

In short: an agent that is trying to improve not only its strategies but also the pipeline that judges them, with the judging rules enforced by scripts rather than by good intentions.

## The loop

```mermaid
flowchart LR
  subgraph C["1 · Collect (Grok Bot routines)"]
    X["X posts / author timelines"] --> TS["tip_store.py<br/>single write entry"]
    O["YouTube / Reddit / GitHub tools"] --> TS
    TS --> DUP["tip_dup_check / tip_cite_check<br/>dedupe + source check"]
    DUP --> FAM["fam_assign<br/>group by mechanism + schedule"]
  end
  subgraph T["2 · Backtest and evaluate"]
    FAM --> EV["eval_engine + engine/evaluator.py"]
    EV --> LA["lookahead_check<br/>truncation + static scan"]
    EV --> ST["stat_checks / rescore<br/>folds, DSR, controls"]
    ST --> LED[("ledger.py<br/>hash-chained trial ledger")]
  end
  subgraph E["3 · Evolve (OpenEvolve-style)"]
    SEED["evolve/*_seed.py"] --> OE["LLM mutation<br/>multi-island / MAP-Elites"]
    LESS["make_lessons<br/>lessons fed back"] --> OE
    OE --> GUARD["evolve/guards<br/>health check / repair / dedupe"]
    GUARD --> EV
    LED --> LESS
  end
  subgraph G["4 · Governance gates"]
    LED --> GATE["check_constitution_gate"]
    GATE --> CONST[("Constitutions:<br/>only rules live in paper trading")]
    POOL[("Candidate pool:<br/>untested or unwired rules")] -. "may not enter" .-> CONST
  end
  subgraph P["5 · IBKR paper account"]
    CONST --> ORD["pre-open order programs"]
    ORD --> PRE["preopen_deviation_check"]
    ORD --> REC["close reconciliation + stop check"]
    REC --> SPLIT["pnl_table / exec_split<br/>rule P&L vs execution P&L"]
    SPLIT --> FB["paper feedback to research ledger"]
    FB --> LESS
  end
```

More detail: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Quickstart (runs on the included code, synthetic data)

```bash
git clone https://github.com/luf40781-dev/rsi-us-stock-evolve.git
cd rsi-us-stock-evolve
python -m pip install -r requirements.txt
python examples/quickstart_synthetic.py
```

The script needs no downloads, no market data and no accounts. It generates seeded **synthetic** daily prices with switching regimes, runs three included example strategies through the project's own event-driven backtester (`engine/backtester.py`, with costs and the forced 10% stop), runs a deliberate look-ahead "peek" rule next to the same rule with the future removed, and runs the static look-ahead scanner (`tools/lookahead_check.py`) over the included strategies. It writes `examples/out/quickstart_summary.json` and the two charts below.

Because the prices are synthetic, **the numbers show only that the pipeline runs**. They say nothing about any strategy.

| Example strategies through the backtester | Look-ahead: a rule that knows tomorrow |
|---|---|
| ![Synthetic quickstart equity curves](docs/img/quickstart_synthetic_equity.png) | ![Look-ahead demo on synthetic data](docs/img/lookahead_demo_synthetic.png) |

What the scanner prints: it flags the intentional peek strategy `engine/strategies_momentum/peek_future_v1.py` (`shift(-20)`), and also `tip_034_champion.py`, where `years.shift(-1)` only looks at the trading calendar to find each year's last trading day. That second hit is a known false positive of a static pattern scan; the dynamic truncation test in the evaluator is the real arbiter.

Self-tests that run without the private data:

```bash
python tools/lookahead_check.py --self-test
python -m pytest -q evolve/factors/tests
```

The guard tests in `evolve/guards/tests/` (`tools/paper/strategies/` holds the two frozen reference strategies they compare against) need the private constitution file, trial ledger and market data, so most of them cannot pass in this excerpt.

## What's in each folder

| Path | Contents |
|---|---|
| `engine/` | Event-driven daily backtester, the OpenEvolve-compatible evaluator, scoring config, and example strategies (`strategies/tip_*.py` are implementations of well-known public rules such as RSI(2), 200-day timing, IBS, Turtle). |
| `engine/strategies_momentum/` | Cross-sectional momentum and CAN SLIM / Minervini-style templates, plus the intentional look-ahead negative control. |
| `evolve/` | Evolution seeds, config builder that injects lessons into prompts, a 2-island config, Alpha158 factor library, and `guards/` (pre-flight health check, auto-repair, position-based de-duplication, trial counting). |
| `tools/` | Candidate store, de-duplication and citation checks, family assignment, evaluation engine, statistics, look-ahead scan, regime detection, governance gates, adversarial review. |
| `tools/paper/`, `tools/paper_momentum/` | Paper-trading helpers: P&L table, rule-vs-execution split, sell-reason report, parity and pre-open deviation checks. |
| `governance/` | Hash-chained research-trial ledger and the spec-driven development (SDD) process. |
| `examples/` | Synthetic-data quickstart. |
| `docs/` | Architecture notes and generated charts. |

## How Grok / Grok Bot is used

- **Scheduled routines.** Grok Bot routines run the daily rhythm: collect posts, analyse them, run backtest batches, run nightly guard checks, run the pre-open and after-close paper-trading steps, and produce reports that pass a pre-send check.
- **Collection and author deep-dives.** Routines use Grok Bot's X reading to scan posts, then dig into promising authors' timelines, linked GitHub repositories and older posts for more testable rules.
- **Analysis into a fixed format.** Grok (sometimes with Codex) rewrites each idea as *source / hard rules / regime and trigger / failure modes / validation*, after which scripts de-duplicate and assign families.
- **Subagents and a persistent Linux box.** Longer jobs (backtests, evolution runs, report generation, repository sanitising) run on Grok Bot's persistent Linux machine, with subagents doing bounded pieces of work and the main conversation checking results.
- **Evolution backend.** The evaluator is OpenEvolve-compatible. The included config uses a Codex app-server backend; the LLM backend is pluggable.

## Gates and safety design

- **Constitution gate.** `tools/check_constitution_gate.py` checks that every rule in the constitutions is marked as wired into running paper code, that clause text matches the registered rules, and that nothing carrying "untested / not wired" wording appears. Violations fail the nightly check.
- **Single write entry for candidates.** `tools/tip_store.py` rejects unknown schedule labels, duplicates and entries without a source.
- **Look-ahead is a hard veto.** Static scan (`shift(-N)`, centered windows, back-fill), a one-day extra-delay check, and recomputation at 12 truncation dates in the evaluator. The intentional peek strategy is verified to be rejected.
- **Overfitting discipline.** Train / validation / sealed holdout split (selection uses pre-2021 data only), multi-fold scoring, cost stress, parameter perturbation, deflated Sharpe ratio in the ledger, and a hash-chained trial ledger so the number of attempts is counted.
- **Rule P&L vs execution P&L.** `tools/paper/exec_split.py` and `tools/paper_momentum/virtual_vs_live.py` separate strategy results from order-execution drift.
- **Pre-open deviation check.** Read-only comparison of the virtual rule book with actual paper positions and stops before the open; it warns, it does not block orders.
- **Repeated mistakes become checks.** When the same kind of error happens twice, it is turned into an automated check script instead of another written reminder (see `governance/SDD_流程.md`).
- **Report gate.** `tools/report_gate.py` and `tools/reply_lint.py` check outgoing reports for format and consistency.
- **No real money.** The system runs on an IBKR paper account only.

## Honest status

- This is a **sanitized excerpt**: credentials, login scripts, account identifiers, orders and fills, holdings and P&L ledgers, market and fundamental data, collected post text, and private paths were removed on purpose. Many scripts therefore expect local data or helper modules that are not included and cannot run end to end here. They are included to show the method and structure. The quickstart above is the part that runs as-is.
- Some included tests need private modules or data (for example the paper-report tests); the guard and factor tests and the look-ahead self-test run.
- Mapping each strategy to the market regimes where it works (regime detection lives in `tools/regime/`) is in progress; the regime grid is not yet validated.
- Evolution runs use the OpenEvolve-style engine today; results are research, not a track record.
- The system is paper trading only and this repository makes no claim about returns.

## Roadmap

1. **OpenEvolve (current):** LLM-mutated strategy code, multi-island / MAP-Elites diversity, lesson feedback, guarded evaluation.
2. **Regime mapping:** define market regimes mechanically, test each candidate only in the historical periods of its own regime, and wire passing rules behind a regime switch.
3. **ASI-Evolve (next):** move from evolving strategy code toward evolving the research pipeline itself (candidate generation, evaluation design and gate design), while keeping the same anti-look-ahead and governance gates.
4. **Longer term:** only after paper-trading experience is mature would any real-money step be considered, and only by explicit owner decision.

## 中文简介

这是一个**会自我改进的美股研究系统**的公开摘录（**只做模拟盘**）：

1. Grok Bot 定时例程每天从 X 等公开来源收集交易想法，整理成可回测的候选规则；
2. 用带交易成本、强制 10% 止损、防偷看未来数据的评估器回测；
3. 用 OpenEvolve 风格的大模型多岛进化改进策略代码，并把上一轮的教训写回下一轮提示词；
4. 规则必须**通过组合测试并且接进下单代码**，才允许写进「交易宪法」，其余留在候选池，由脚本自动把关；
5. 在 IBKR 模拟盘上运行，每天对账，并把「规则本身的盈亏」和「下单程序偏离造成的盈亏」分开记账。

快速体验（不需要任何数据或账户）：`pip install -r requirements.txt && python examples/quickstart_synthetic.py`。图里用的是随机生成的**合成数据**，只说明流程能跑通，不代表任何收益。本仓库不含密钥、账户信息、成交记录或行情数据，**不声明任何收益表现**，也不构成投资建议。

## License

MIT, see [LICENSE](LICENSE). Third-party strategy ideas belong to their original authors; the code keeps only public rule descriptions and source attributions.
