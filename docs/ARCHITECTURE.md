# Architecture

This document describes how the pieces of `rsi-us-stock-evolve` fit together. It describes the **design**; this repository is a sanitized excerpt, so some referenced data folders and helper modules are intentionally absent. Paper trading only; no performance claims.

## 1. Design goals

| Goal | How it is enforced |
|---|---|
| Never let a strategy use information from the future | Static scan, extra-delay check, signal recomputation at 12 truncation dates, intentional peek strategy as a negative control |
| Never reward a lucky period | Multi-fold scoring on pre-2021 data, holdout sealed from selection, parameter perturbation, cost stress |
| Count every attempt | Hash-chained research-trial ledger (`governance/ledger.py`) and trial counting in the guards |
| Keep the rulebook equal to what actually runs | Constitution gate: only combination-tested rules wired into paper-order code may be in a constitution |
| Separate strategy quality from execution quality | Rule-vs-execution P&L split and parity checks on the paper account |
| Turn repeated mistakes into automation | Spec-driven development process (`governance/SDD_流程.md`): a second occurrence of the same error class becomes a check script |

## 2. Stages

### 2.1 Collect
- **Who:** scheduled Grok Bot routines that read X and other public sources.
- **Write path:** every candidate goes through `tools/tip_store.py`, which validates schedule labels, rejects duplicates (`tools/tip_dup_check.py`) and checks citations (`tools/tip_cite_check.py`).
- **Format:** each idea is recorded as *source / hard rules / regime and trigger / failure modes / validation*.
- **Scheduling:** `tools/fam_assign.py` groups ideas by mechanism (mean reversion, momentum, calendar effects, ...) into backtest batches; `tools/check_fam_data_routing.py` flags ideas whose required data is missing.

### 2.2 Backtest and evaluate
- **Engine:** `engine/backtester.py` is an event-driven daily backtester. Fills happen at the close or at the next open, as declared by the strategy. A 10% stop is forced on every position (a tighter strategy stop wins). After a stop-out, the entry signal must reset before re-entry. No leverage.
- **Strategy interface:**
  ```python
  STRATEGY_META = {"id", "name", "style", "universe", "entry_fill", "exit_fill", "max_hold_days"}
  PARAMS = {...}   # numeric entries are perturbed +/-20%
  def generate_signals(data, params) -> {ticker: DataFrame(entry, exit, [weight], [stop_dist], [add])}
  ```
  Row *t* may only use data up to the close of bar *t*.
- **Evaluator:** `engine/evaluator.py` exposes OpenEvolve entry points (`evaluate`, `evaluate_stage1`, `evaluate_stage2`, `full_report`). It applies constitution vetoes (drawdown limits, minimum trades, no averaging down, no leverage), the look-ahead test, and a quality score from `engine/scoring_v6.yaml`.
- **Shared evaluation engine:** `tools/eval_engine/` (costs, data, metrics, gates, regimes, family adapter) gives batch family tests the same accounting.
- **Statistics:** `tools/stat_checks.py`, `tools/rescore.py`, and the deflated Sharpe ratio in `governance/ledger.py`.
- **Regime view:** `tools/regime/` labels market conditions so a rule can be judged inside the regime it was designed for, not only over the full history.

### 2.3 Evolve
- **Search:** OpenEvolve-style LLM mutation with diff-based edits, multiple islands (for example island 0 = mean reversion, island 1 = trend) and MAP-Elites diversity. Only code between `EVOLVE-BLOCK-START` and `EVOLVE-BLOCK-END` may change.
- **Lesson loop:** after each run, `tools/make_lessons.py` writes evidence-backed lessons; `evolve/build_config.py` appends earlier lessons to the next run's prompts.
- **Guards (`evolve/guards/`):** before a candidate spends an evaluation it is health-checked (forbidden tokens, interface, imports), auto-repaired when possible, and compared with existing programs by trading positions so near-duplicates are skipped. `tools/run_one_evolve_guarded.sh` launches a guarded run.
- **Factors:** `evolve/factors/alpha158.py` is a past-only numpy/pandas implementation of Qlib's Alpha158 features.

### 2.4 Governance
- **Constitutions** hold only rules that are combination-tested and wired into paper-order code. `tools/check_constitution_gate.py` and `tools/check_constitution_body_actions.py` verify this; everything else belongs in the candidate pool.
- **Adoption gates:** `tools/check_momentum_adoption_gate.py`, `tools/check_evidence_levels.py`, `tools/check_rule_impl_drift.py`, `tools/check_user_principles.py`.
- **Review:** `tools/adversarial_review.py` and `tools/believability.py` support structured challenge of results before adoption.
- **Ledger:** `governance/ledger.py` appends trial records to a hash chain, so history cannot be silently rewritten, and provides multiple-testing utilities.

### 2.5 Paper trading and feedback
- **Before the open:** order programs translate constitution rules into paper orders; `tools/paper_momentum/preopen_deviation_check.py` compares the virtual rule book with actual paper positions and stops (read-only, warns only).
- **After the close:** reconciliation and stop checks; `tools/paper/pnl_table.py` builds the daily P&L table; `tools/paper/sell_reason.py` explains exits; `tools/paper/exec_split.py` and `tools/paper_momentum/virtual_vs_live.py` split rule P&L from execution drift; `tools/paper_momentum/check_exec_parity.py` checks signal/execution parity.
- **Reports:** `tools/report_gate.py` and `tools/reply_lint.py` check outgoing reports.
- **Feedback:** deviations and paper results flow back to the research ledger and into the lesson loop.

## 3. Data boundaries

- Selection and evolution use **pre-2021** data only; later data is sealed from selection.
- The public excerpt contains **no** market data, fundamental data, account identifiers, orders, fills, holdings, P&L ledgers, credentials, or collected post text.
- `examples/quickstart_synthetic.py` generates seeded synthetic prices so the backtester and the look-ahead scanner can be exercised without any of that data.

## 4. Where Grok Bot sits

Grok Bot provides the scheduled routines, the X reading used for collection, subagents for bounded jobs, and the persistent Linux machine where backtests, evolution runs and checks execute. The code in this repository is what those routines run and check; the LLM used inside evolution is pluggable (the included config targets a Codex app-server backend).

## 5. Roadmap

OpenEvolve-style strategy evolution (current) → regime mapping with regime switches → ASI-Evolve, extending evolution from strategy code to the research pipeline itself, under the same gates.

## Detailed flow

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
