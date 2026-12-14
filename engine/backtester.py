"""Honest daily event-driven backtester. NOT evolvable (outside any EVOLVE-BLOCK).

No look-ahead by construction:
  * strategies output per-bar decisions computed from data up to and including that bar's close;
  * entry_fill/exit_fill = "close"     -> filled at that same bar's close (assumes MOC execution);
  * entry_fill/exit_fill = "next_open" -> filled at the NEXT bar's open;
  * overnight = entry_fill "close" + exit_fill "next_open" with exit=True.
Constitution enforcement inside the engine:
  * every position carries a protective stop at entry*(1 - max_loss_per_trade) (or the strategy's
    tighter stop); gaps through the stop fill at the open (so realized loss can exceed 10%);
  * after a protective-stop exit the ticker is "disarmed": it can only be re-entered after its entry
    signal has been False on at least one close (prevents state-based rules from re-buying every day
    into a falling market right after the constitution stop fired);
  * one lot per ticker; 'add' only allowed on winning positions, adds on losers are counted as
    averaging-down violations (and ignored);
  * total exposure <= 100% (no leverage); requested single-stock weights are recorded for the 20% cap.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional

import numpy as np
import pandas as pd

from data import instrument_type


@dataclass
class BTConfig:
    etf_bps: float = 2.0
    stock_bps: float = 10.0
    cost_multiplier: float = 1.0
    max_loss_per_trade: float = 0.10
    initial_equity: float = 1.0


@dataclass
class BTResult:
    equity: pd.Series
    exposure: pd.Series
    trades: pd.DataFrame
    violations: Dict[str, float] = field(default_factory=dict)
    max_requested_stock_weight: float = 0.0
    stock_exposure: Optional[pd.Series] = None  # excludes ETFs (e.g. SPY residual fills)


def _col(df: pd.DataFrame, name: str, n: int, default) -> np.ndarray:
    if df is not None and name in df.columns:
        a = df[name].to_numpy()
        if default is False:
            return np.nan_to_num(a.astype(float), nan=0.0).astype(bool)
        return a.astype(float)
    return np.full(n, default, dtype=float if default is not False else bool)


def run_backtest(data: Dict[str, pd.DataFrame], signals: Dict[str, pd.DataFrame], meta: dict,
                 cfg: BTConfig = BTConfig(), calendar: Optional[pd.DatetimeIndex] = None) -> BTResult:
    entry_fill = meta.get("entry_fill", "next_open")
    exit_fill = meta.get("exit_fill", "next_open")
    max_hold = meta.get("max_hold_days")
    assert entry_fill in ("close", "next_open") and exit_fill in ("close", "next_open")

    if calendar is None:
        calendar = data["SPY"].index if "SPY" in data else sorted(set().union(*[d.index for d in data.values()]))
    cal = pd.DatetimeIndex(calendar)
    n = len(cal)
    tickers = [t for t in signals if t in data]
    O, H, L, C = {}, {}, {}, {}
    ENT, EXI, W, SD, ADD, ADW = {}, {}, {}, {}, {}, {}
    cost = {}
    for t in tickers:
        d = data[t].reindex(cal)
        O[t], H[t], L[t], C[t] = (d[c].to_numpy(float) for c in ("Open", "High", "Low", "Close"))
        s = signals[t].reindex(cal)
        ENT[t] = _col(s, "entry", n, False)
        EXI[t] = _col(s, "exit", n, False)
        W[t] = np.nan_to_num(_col(s, "weight", n, 1.0), nan=1.0)
        SD[t] = _col(s, "stop_dist", n, np.nan)
        ADD[t] = _col(s, "add", n, False)
        ADW[t] = np.nan_to_num(_col(s, "add_weight", n, 0.0), nan=0.0)
        bps = cfg.etf_bps if instrument_type(t) == "etf" else cfg.stock_bps
        cost[t] = bps * cfg.cost_multiplier / 1e4

    cash = cfg.initial_equity
    pos: Dict[str, dict] = {}
    pend_entry: Dict[str, tuple] = {}
    pend_exit: Dict[str, str] = {}
    trades: List[dict] = []
    equity = np.zeros(n)
    exposure = np.zeros(n)
    stock_exposure = np.zeros(n)
    viol = {"averaging_down_attempts": 0}
    rearm = set()  # tickers stopped out: need the entry signal to go False once before re-entry
    max_stock_w = 0.0

    def mark(i, price_arr_name="C"):
        tot = cash
        for t, p in pos.items():
            px = (C if price_arr_name == "C" else O)[t][i]
            if np.isnan(px):
                px = p["last_px"]
            tot += p["shares"] * px
        return tot

    def sell(t, i, price, reason):
        nonlocal cash
        p = pos.pop(t)
        proceeds = p["shares"] * price * (1 - cost[t])
        cash += proceeds
        trades.append({
            "ticker": t, "entry_date": cal[p["entry_i"]], "exit_date": cal[i],
            "entry_price": p["entry_px"], "exit_price": price, "shares": p["shares"],
            "cost_basis": p["basis"], "proceeds": proceeds, "pnl": proceeds - p["basis"],
            "ret": proceeds / p["basis"] - 1, "bars_held": i - p["entry_i"], "exit_reason": reason,
        })
        if reason.startswith("stop"):
            rearm.add(t)

    def buy(t, i, price, weight, stop_dist, eq_now):
        nonlocal cash, max_stock_w
        if np.isnan(price) or price <= 0 or weight <= 0:
            return
        if instrument_type(t) == "stock":
            max_stock_w = max(max_stock_w, float(weight))
        weight = min(weight, 1.0)
        budget = min(weight * eq_now, cash)
        if budget <= 1e-12:
            return
        shares = budget / (price * (1 + cost[t]))
        basis = shares * price * (1 + cost[t])
        cash -= basis
        stop = price * (1 - cfg.max_loss_per_trade)
        if not np.isnan(stop_dist) and stop_dist > 0:
            stop = max(stop, price - stop_dist)
        pos[t] = {"shares": shares, "entry_px": price, "entry_i": i, "basis": basis, "stop": stop, "last_px": price}

    for i in range(n):
        # ---------------- OPEN ----------------
        for t, reason in list(pend_exit.items()):
            if t in pos and not np.isnan(O[t][i]):
                sell(t, i, O[t][i], reason)
                pend_exit.pop(t)
        for t in list(pos):
            p = pos[t]
            if p["entry_i"] < i and not np.isnan(O[t][i]) and O[t][i] <= p["stop"]:
                sell(t, i, O[t][i], "stop_gap")
                pend_exit.pop(t, None)
        if pend_entry:
            eq_open = mark(i, "O") if i > 0 else cash
            for t, (w, sd) in list(pend_entry.items()):
                if t not in pos and not np.isnan(O[t][i]):
                    buy(t, i, O[t][i], w, sd, eq_open)
                pend_entry.pop(t)
        # ---------------- INTRADAY STOP ----------------
        for t in list(pos):
            p = pos[t]
            if t in pend_exit or np.isnan(L[t][i]):
                continue
            if p["entry_i"] < i or (p["entry_i"] == i and entry_fill == "next_open"):
                if L[t][i] <= p["stop"]:
                    sell(t, i, min(p["stop"], O[t][i]) if p["entry_i"] < i else p["stop"], "stop")
        # ---------------- CLOSE ----------------
        exited_today = set()  # only signal/time exits filled at THIS close block same-bar re-entry
        for t in list(pos):
            p = pos[t]
            if np.isnan(C[t][i]):
                continue
            p["last_px"] = C[t][i]
            if p["entry_i"] == i and entry_fill == "close":
                continue  # just entered at this close; exit check below after entries
            time_exit = max_hold is not None and (i - p["entry_i"]) >= max_hold
            if EXI[t][i] or time_exit:
                reason = "signal" if EXI[t][i] else "time"
                if exit_fill == "close":
                    sell(t, i, C[t][i], reason)
                    exited_today.add(t)
                else:
                    pend_exit[t] = reason
            elif ADD[t][i]:
                unreal = p["shares"] * C[t][i] - p["basis"]
                if unreal < 0:
                    viol["averaging_down_attempts"] += 1
                # pyramiding on winners is not implemented in v1 (no wave-1 tip uses it)
        eq_close = mark(i)
        for t in list(rearm):
            if not ENT[t][i]:
                rearm.discard(t)
        for t in tickers:
            if t in rearm:
                continue
            if (t in pos and t not in pend_exit) or t in exited_today or t in pend_entry or not ENT[t][i] or np.isnan(C[t][i]):
                continue
            if entry_fill == "close":
                if t in pos:
                    continue
                buy(t, i, C[t][i], W[t][i], SD[t][i], eq_close)
                if t in pos and exit_fill == "next_open" and EXI[t][i]:
                    pend_exit[t] = "signal"
            else:
                pend_entry[t] = (W[t][i], SD[t][i])
        equity[i] = mark(i)
        if equity[i] <= 0:
            exposure[i] = 0.0
            stock_exposure[i] = 0.0
        else:
            exposure[i] = (equity[i] - cash) / equity[i]
            smv = 0.0
            for t, p in pos.items():
                if instrument_type(t) != "stock":
                    continue
                px = C[t][i]
                if np.isnan(px):
                    px = p["last_px"]
                smv += p["shares"] * px
            stock_exposure[i] = smv / equity[i]

    # close anything still open at the last bar's close (marked as 'end_of_data')
    for t in list(pos):
        px = C[t][n - 1] if not np.isnan(C[t][n - 1]) else pos[t]["last_px"]
        sell(t, n - 1, px, "end_of_data")
    equity[n - 1] = cash

    tr = pd.DataFrame(trades)
    return BTResult(pd.Series(equity, index=cal), pd.Series(exposure, index=cal), tr, viol, max_stock_w,
                    stock_exposure=pd.Series(stock_exposure, index=cal))


# ---------------------------------------------------------------- metrics
def segment_metrics(equity: pd.Series, trades: pd.DataFrame, start: str, end: str,
                    bench: Optional[pd.Series] = None, max_loss: float = 0.10,
                    exposure: Optional[pd.Series] = None) -> dict:
    eq_all = equity
    seg = eq_all.loc[start:end]
    if len(seg) < 5:
        return {"error": "segment too short"}
    prev = eq_all.loc[:seg.index[0]]
    base = prev.iloc[-2] if len(prev) >= 2 else seg.iloc[0]
    path = pd.concat([pd.Series([base], index=[seg.index[0] - pd.Timedelta(days=1)]), seg])
    rets = path.pct_change().dropna()
    years = (seg.index[-1] - path.index[0]).days / 365.25
    total = path.iloc[-1] / path.iloc[0]
    cagr = total ** (1 / years) - 1 if years > 0 and total > 0 else -1.0
    dd = path / path.cummax() - 1
    mdd = float(-dd.min())
    sd = rets.std()
    sharpe = float(rets.mean() / sd * np.sqrt(252)) if sd > 0 else 0.0
    out = {"start": str(seg.index[0].date()), "end": str(seg.index[-1].date()), "years": round(years, 2),
           "total_return": float(total - 1), "cagr": float(cagr), "max_drawdown": mdd, "sharpe": sharpe,
           "calmar": float(cagr / mdd) if mdd > 0 else 0.0}
    if exposure is not None:
        out["avg_exposure"] = float(exposure.loc[start:end].mean())
    if bench is not None:
        b = bench.loc[:end]
        bseg = b.loc[start:end]
        bprev = b.loc[:bseg.index[0]]
        bbase = bprev.iloc[-2] if len(bprev) >= 2 else bseg.iloc[0]
        btot = bseg.iloc[-1] / bbase
        bcagr = btot ** (1 / years) - 1
        bpath = pd.concat([pd.Series([bbase], index=[path.index[0]]), bseg])
        bdd = float(-(bpath / bpath.cummax() - 1).min())
        brets = bpath.pct_change().dropna()
        al = pd.concat([rets, brets.reindex(rets.index)], axis=1).dropna()
        corr = float(al.iloc[:, 0].corr(al.iloc[:, 1])) if len(al) > 10 and al.iloc[:, 0].std() > 0 else 0.0
        out.update({"spy_cagr": float(bcagr), "spy_max_drawdown": bdd, "excess_cagr": float(cagr - bcagr),
                    "corr_spy": corr if not np.isnan(corr) else 0.0})
    if trades is not None and len(trades):
        t = trades[(trades["entry_date"] >= pd.Timestamp(start)) & (trades["entry_date"] <= pd.Timestamp(end))]
    else:
        t = pd.DataFrame(columns=["ret", "pnl"])
    n_tr = int(len(t))
    wins, losses = t[t["pnl"] > 0], t[t["pnl"] <= 0]
    gross_win, gross_loss = float(wins["pnl"].sum()), float(-losses["pnl"].sum())
    out.update({
        "trades": n_tr,
        "win_rate": float(len(wins) / n_tr) if n_tr else 0.0,
        "avg_trade_ret": float(t["ret"].mean()) if n_tr else 0.0,
        "payoff_ratio": float(wins["ret"].mean() / -losses["ret"].mean()) if len(wins) and len(losses) and losses["ret"].mean() < 0 else 0.0,
        "profit_factor": float(gross_win / gross_loss) if gross_loss > 0 else (10.0 if gross_win > 0 else 0.0),
        "worst_trade_ret": float(t["ret"].min()) if n_tr else 0.0,
        "trades_loss_gt_max": int((t["ret"] < -max_loss).sum()) if n_tr else 0,
    })
    return out


def window_stats(equity: pd.Series, bench: pd.Series, start: str, end: str) -> dict:
    seg = equity.loc[start:end]
    b = bench.loc[start:end]
    if len(seg) < 2:
        return {}
    return {"strategy_return": float(seg.iloc[-1] / seg.iloc[0] - 1),
            "strategy_max_drawdown": float(-(seg / seg.cummax() - 1).min()),
            "spy_return": float(b.iloc[-1] / b.iloc[0] - 1),
            "spy_max_drawdown": float(-(b / b.cummax() - 1).min())}
