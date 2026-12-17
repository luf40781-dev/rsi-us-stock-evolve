#!/usr/bin/env python3
"""Quickstart on SYNTHETIC data (no market data, no account data, no downloads).

What it does
------------
1. Generates fake daily OHLCV bars for SPY/QQQ from a seeded random process that
   switches between calm-uptrend, choppy and crash regimes.
2. Runs three example strategies shipped in engine/strategies/ through the
   project's own event-driven backtester (engine/backtester.py), which applies
   transaction costs and a forced 10% per-trade stop.
3. Runs a deliberately cheating "peek" rule that trades on tomorrow's open-to-close
   move, and compares it with the identical rule once the future information is
   removed (it then only knows today's move), to show why look-ahead checks matter.
4. Runs the static look-ahead scanner (tools/lookahead_check.py) on the included
   strategies, including the intentional peek strategy peek_future_v1.py.
5. Writes two charts to docs/img/ and a small JSON summary to examples/out/.

Because the prices are synthetic, every number here is meaningless as evidence
about any strategy. It only shows that the pipeline runs.

Usage:  python examples/quickstart_synthetic.py
"""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine"))
from backtester import BTConfig, run_backtest  # noqa: E402

SEED = 20261214
IMG = ROOT / "docs" / "img"
OUT = ROOT / "examples" / "out"


def load_strategy(rel: str):
    spec = importlib.util.spec_from_file_location(Path(rel).stem, ROOT / rel)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def synthetic_bars(ticker: str, n: int = 3000, seed: int = SEED, beta: float = 1.0,
                   market: np.ndarray | None = None) -> pd.DataFrame:
    """Regime-switching geometric random walk with realistic OHLC relations."""
    rng = np.random.default_rng(seed)
    regimes = [  # (daily drift, daily vol, mean length in days)
        (0.0006, 0.008, 250),   # calm uptrend
        (0.0000, 0.014, 120),   # choppy
        (-0.0030, 0.028, 40),   # crash
        (0.0012, 0.016, 90),    # recovery
    ]
    mu, sig, reg = [], [], []
    while len(mu) < n:
        k = rng.integers(0, len(regimes)) if not reg or rng.random() < 0.7 else (len(reg) and 0)
        d, v, L = regimes[k]
        ln = max(10, int(rng.exponential(L)))
        mu += [d] * ln
        sig += [v] * ln
        reg += [k] * ln
    mu, sig, reg = np.array(mu[:n]), np.array(sig[:n]), np.array(reg[:n])
    shocks = rng.standard_t(5, n) / np.sqrt(5 / 3)
    ret = mu + sig * shocks
    if market is not None:
        ret = beta * market + np.sqrt(max(0.0, 1 - beta ** 2)) * ret
    close = 100 * np.exp(np.cumsum(ret))
    gap = rng.normal(0, 0.0025, n)
    open_ = np.r_[100.0, close[:-1]] * np.exp(gap)
    span = np.abs(rng.normal(0, 1, n)) * sig * close
    high = np.maximum(open_, close) + 0.5 * span
    low = np.minimum(open_, close) - 0.5 * span
    idx = pd.bdate_range("2005-01-03", periods=n)
    df = pd.DataFrame({"Open": open_, "High": high, "Low": low, "Close": close,
                       "Volume": rng.integers(5e7, 2e8, n).astype(float)}, index=idx)
    df.attrs["ret"] = ret
    df.attrs["regime"] = reg
    return df


def max_dd(eq: pd.Series) -> float:
    return float(-(eq / eq.cummax() - 1).min())


def peek_signals(df: pd.DataFrame) -> pd.DataFrame:
    """CHEATING rule: be long at today's close when *tomorrow's* open-to-close move is up."""
    fut_up = (df["Close"].shift(-1) > df["Open"].shift(-1))  # uses the future on purpose
    return pd.DataFrame({"entry": fut_up, "exit": ~fut_up}, index=df.index)


def no_peek_signals(df: pd.DataFrame) -> pd.DataFrame:
    """Same rule with the future removed: uses *today's* open-to-close move instead."""
    up = df["Close"] > df["Open"]
    return pd.DataFrame({"entry": up, "exit": ~up}, index=df.index)


def main() -> int:
    IMG.mkdir(parents=True, exist_ok=True)
    OUT.mkdir(parents=True, exist_ok=True)
    spy = synthetic_bars("SPY")
    qqq = synthetic_bars("QQQ", seed=SEED + 1, beta=0.9, market=spy.attrs["ret"])
    data = {"SPY": spy, "QQQ": qqq}
    cfg = BTConfig()

    runs = {}
    for rel, label in [
        ("engine/strategies/tip_002_sma200.py", "tip_002  200-day trend (SPY)"),
        ("engine/strategies/tip_001_rsi2.py", "tip_001  RSI(2) mean reversion (SPY)"),
        ("engine/strategies/tip_023_ibs.py", "tip_023  IBS mean reversion (QQQ)"),
    ]:
        m = load_strategy(rel)
        sig = m.generate_signals(data, m.PARAMS)
        runs[label] = run_backtest(data, sig, m.STRATEGY_META, cfg)

    ps = peek_signals(spy)
    nxt = {"entry_fill": "next_open", "exit_fill": "next_open"}
    cheat = run_backtest(data, {"SPY": ps}, nxt, cfg)
    fixed = run_backtest(data, {"SPY": no_peek_signals(spy)}, nxt, cfg)

    bh = spy["Close"] / spy["Close"].iloc[0]

    # ---- static look-ahead scan on included strategies ----
    scan = {}
    for d in ["engine/strategies", "engine/strategies_momentum"]:
        p = subprocess.run([sys.executable, str(ROOT / "tools/lookahead_check.py"), "scan", str(ROOT / d)],
                           capture_output=True, text=True)
        scan[d] = [ln for ln in (p.stdout + p.stderr).splitlines() if ln.strip()]

    summary = {
        "note": "SYNTHETIC data, seeded RNG. Numbers are pipeline smoke-test output only.",
        "seed": SEED,
        "bars": int(len(spy)),
        "period": [str(spy.index[0].date()), str(spy.index[-1].date())],
        "strategies": {k: {"trades": int(len(v.trades)),
                           "final_equity_multiple": round(float(v.equity.iloc[-1]), 3),
                           "max_drawdown": round(max_dd(v.equity), 3),
                           "avg_exposure": round(float(v.exposure.mean()), 3)}
                       for k, v in runs.items()},
        "lookahead_demo": {
            "peek_rule_multiple": round(float(cheat.equity.iloc[-1]), 3),
            "same_rule_future_removed_multiple": round(float(fixed.equity.iloc[-1]), 3),
        },
        "static_scan": scan,
    }
    (OUT / "quickstart_summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False))

    # ---- charts ----
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots(figsize=(10, 5.2), dpi=130)
    ax.plot(bh.index, bh.values, color="#888888", lw=1.2, label="synthetic SPY buy & hold")
    for (k, v), col in zip(runs.items(), ["#1f77b4", "#d62728", "#2ca02c"]):
        ax.plot(v.equity.index, v.equity.values / v.equity.iloc[0], lw=1.3, color=col, label=k)
    ax.set_yscale("log")
    ax.set_title("Quickstart on SYNTHETIC prices: example strategies through engine/backtester.py\n"
                 "(seeded random data, costs + 10% stop; not evidence about any strategy)", fontsize=10)
    ax.set_ylabel("growth of 1 (log scale)")
    ax.grid(alpha=0.3)
    ax.legend(fontsize=8, loc="upper left")
    fig.text(0.99, 0.01, "SYNTHETIC EXAMPLE DATA", ha="right", va="bottom", fontsize=9, color="#aa0000")
    fig.tight_layout()
    fig.savefig(IMG / "quickstart_synthetic_equity.png")

    fig, ax = plt.subplots(figsize=(10, 5.2), dpi=130)
    ax.plot(cheat.equity.index, cheat.equity.values, color="#d62728", lw=1.4,
            label="peek rule: knows tomorrow's open-to-close move (look-ahead)")
    ax.plot(fixed.equity.index, fixed.equity.values, color="#1f77b4", lw=1.4,
            label="same rule, future removed (uses today's move only)")
    ax.plot(bh.index, bh.values, color="#888888", lw=1.1, label="synthetic SPY buy & hold")
    ax.set_yscale("log")
    ax.set_title("Why look-ahead checks exist: a rule that knows tomorrow, on SYNTHETIC prices\n"
                 "The evaluator recomputes signals at 12 truncation dates to catch exactly this",
                 fontsize=10)
    ax.set_ylabel("growth of 1 (log scale)")
    ax.grid(alpha=0.3)
    ax.legend(fontsize=8, loc="upper left")
    fig.text(0.99, 0.01, "SYNTHETIC EXAMPLE DATA", ha="right", va="bottom", fontsize=9, color="#aa0000")
    fig.tight_layout()
    fig.savefig(IMG / "lookahead_demo_synthetic.png")

    print(json.dumps(summary, indent=2, ensure_ascii=False))
    print("charts:", IMG / "quickstart_synthetic_equity.png", IMG / "lookahead_demo_synthetic.png")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
