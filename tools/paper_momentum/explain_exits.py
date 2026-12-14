#!/usr/bin/env python3
"""给动量线虚拟盘「待卖」标出规则名（只解释，不改成交、不下单）。

直播端信号日永远是价格日历的最后一根 K 线。engine/sim_orr.py 用
`ex = (not on) or t>=lastv[j]` 处理退市/数据末日，回测里只在序列真正结束时
触发；拿到实盘信号日上，凡是当天还有收盘价的股票 lastv 也等于最后一根，
于是全部持仓被标成卖出。稳健线 paper_core 把 end_of_data 仍视为持有，
动量线 IB 镜像却按「虚拟盘出场」去下开盘卖单。本模块把这种误伤标出来，
不改 sim_orr 的交易判断（改了会动到订单，需用户批准）。

用法（只读 prices.pkl 和已有信号，不写 plans/signals_*.json）：
  python3 tools/paper_momentum/explain_exits.py --date 2026-12-02
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd

D = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, f"{D}/engine")
sys.path.insert(0, D)

OUT = Path("./results/paper_momentum")
CACHE = OUT / "plans"
PRICES = OUT / "data" / "prices.pkl"

TOOL_META = {
    "T3": {
        "base": "e2_template_breakout",
        "short": "T3·e2突破模板",
        "const_exit": "收盘跌破SMA200、8%止损、门关闭或退市",
        "xs_label": "收盘跌破SMA200",
    },
    "T1": {
        "base": "kell_V3",
        "short": "T1·Kell",
        "const_exit": "收盘跌破0.98×EMA20、止损、门关闭或退市",
        "xs_label": "收盘跌破0.98×EMA20",
    },
    "T2": {
        "base": "csmom_12_1_V2",
        "short": "T2·12-1动量",
        "const_exit": "月末不再进入前10、止损、门关闭或退市",
        "xs_label": "月末不再进入前10（出场信号）",
    },
}

FORBIDDEN_UNKNOWN = ("未知", "请知悉是「未知」", "卖出原因的规则名称本次未从日志取到")


def cache_path(signal_date: str) -> Path:
    return CACHE / f"sell_reasons_{signal_date}.json"


def format_reason(tool: str, tags: list[str]) -> str:
    meta = TOOL_META.get(tool, {"short": tool, "const_exit": "宪法出场"})
    if not tags:
        raise RuntimeError(f"{tool} 待卖持仓没有标到任何出场条件，禁止写成未知")
    # 直播端误伤且没有真正的宪法出场时，把误伤放在最前面
    live = [t for t in tags if "数据末日" in t or "t>=lastv" in t or "t≥lastv" in t]
    real = [t for t in tags if t not in live]
    if live and not real:
        return (
            f"{meta['short']}虚拟盘出场：{live[0]}；"
            f"不满足宪法出场（{meta['const_exit']}）"
        )
    parts = real + live
    return f"{meta['short']}虚拟盘出场：{'；'.join(parts)}"


def annotate_from_sim(tool: str, cols: list[str], m: dict, exitsig, gate, result, live_edge: bool = False) -> dict[str, dict]:
    """根据已经跑完的 simulate_tips 结果，解释 pend_sell。不改变 result。"""
    fs = result["final"]
    T = fs["t"]
    c = m["c"]
    lastv = (c.shape[0] - 1) - c.notna().to_numpy()[::-1].argmax(0)
    gate_on = bool(gate.iloc[-1])
    bs = int(result["brake"].iloc[-1]) if "brake" in result else 0
    xs = exitsig
    out: dict[str, dict] = {}
    for j in fs["pend_sell"]:
        tkr = cols[j]
        tags: list[str] = []
        if not gate_on:
            tags.append("门关闭")
        if bs == 2:
            tags.append("子账回撤刹车清仓")
        has_px = bool(pd.notna(c.iloc[T, j])) if tkr in c.columns else False
        if T >= int(lastv[j]) and not (live_edge and has_px and int(lastv[j]) == T):
            if has_px and int(lastv[j]) == T:
                tags.append("直播端误把信号日当数据末日（t≥lastv，非真退市）")
            else:
                last = c[tkr].last_valid_index() if tkr in c.columns else None
                last_s = last.date().isoformat() if last is not None else "无"
                tags.append(f"退市或不再有价格（最后有效日 {last_s}）")
        if xs is not None:
            try:
                if tkr in xs.columns:
                    val = xs.iloc[T, xs.columns.get_loc(tkr)]
                else:
                    val = xs.iloc[T, j]
                if bool(val):
                    tags.append(TOOL_META.get(tool, {}).get("xs_label", "策略出场信号"))
            except Exception as exc:
                tags.append(f"出场信号读取失败（{type(exc).__name__}）")
        p = fs["pos"].get(j)
        if p and p.get("stop", 0) and has_px:
            close = float(c.ffill().iloc[T, j])
            if close <= float(p["stop"]):
                tags.append(f"收盘触及止损（{close:.4f}≤{float(p['stop']):.4f}）")
        reason = format_reason(tool, tags)
        for bad in FORBIDDEN_UNKNOWN:
            if bad in reason:
                raise RuntimeError(f"解释结果含禁止用语 {bad!r}: {reason}")
        out[tkr] = {
            "tool": tool,
            "reason": reason,
            "tags": tags,
            "gate_on": gate_on,
            "brake": bs,
            "lastv": int(lastv[j]),
            "t": int(T),
            "has_px_on_signal_day": has_px,
            "code": "live_edge_lastv" if any("数据末日" in t for t in tags) and not any(
                "跌破" in t or "出场信号" in t or "门关闭" in t or "刹车" in t or "止损" in t or "退市或不再" in t
                for t in tags
            ) else "tagged",
        }
    return out


def _build_through(signal_date: str):
    """复现 signals.build 到指定信号日（含当天），离线读 prices.pkl，不写盘、不拉网。"""
    import signals as S
    from lib import universes, regime_features, GATES
    from methods import Ind
    from common import cand_spec
    from sim_orr import simulate_tips

    CFG = json.load(open(f"{D}/mom_config.json"))
    UNI = json.load(open(f"{D}/universe_frozen.json"))
    if not PRICES.exists():
        raise FileNotFoundError(f"没有价格文件 {PRICES}，无法解释卖出原因")
    P = __import__("pickle").load(open(PRICES, "rb"))
    cutoff = pd.Timestamp(signal_date) + pd.Timedelta(days=1)
    spyc = P["Adj Close"]["SPY"].dropna()
    cal = spyc.index[spyc.index < cutoff]
    if len(cal) == 0 or str(cal[-1].date()) != signal_date:
        last = str(cal[-1].date()) if len(cal) else "空"
        raise RuntimeError(f"prices.pkl 截到 {signal_date} 时最后一天是 {last}，对不上")

    def M(f, cols):
        return P[f].reindex(cal)[cols].astype("float64")

    stk = [t for t in UNI["stock_universe_top1000_by_adv"] if t in P["Close"].columns and P["Close"][t].notna().sum() > 0]
    C, AC = M("Close", stk), M("Adj Close", stk)
    fac = AC / C
    m = dict(o=M("Open", stk) * fac, h=M("High", stk) * fac, l=M("Low", stk) * fac, c=AC, v=M("Volume", stk), pu=C)
    m["adv"] = (C * m["v"]).rolling(20, min_periods=15).mean()
    m["elig"] = (m["pu"] > 5) & (m["adv"] > 5e6)
    spy = pd.DataFrame({
        "closeadj": P["Adj Close"]["SPY"], "close": P["Close"]["SPY"], "open": P["Open"]["SPY"],
        "high": P["High"]["SPY"], "low": P["Low"]["SPY"], "volume": P["Volume"]["SPY"],
    }).reindex(cal)
    mem = [t for t in UNI["sp500_members_for_breadth"] if t in P["Adj Close"].columns]
    A = P["Adj Close"].reindex(cal)[mem]
    s200 = A.rolling(200, min_periods=200).mean()
    valid = s200.notna()
    br = pd.DataFrame({"breadth": ((A > s200) & valid).sum(1) / valid.sum(1).replace(0, np.nan)})
    U = universes(m)
    f = regime_features(spy, br)
    gate = GATES["G11_50>200&rising"](f).reindex(cal).fillna(False).astype(bool)
    d1 = f.d1.reindex(cal).fillna(False).astype(bool)
    offhold = f.above200.reindex(cal).fillna(False)
    I = Ind(m)
    tb = (P["tb"].reindex(cal.union(P["tb"].index)).ffill().reindex(cal) / 100.0).fillna(0)
    R = json.load(open(f"{D}/engine/frozen_rules_momentum_formal_v1.json"))
    BASES = {"T3": "e2_template_breakout", "T1": "kell_V3", "T2": "csmom_12_1_V2"}
    EXTRA_KW = {"T3": {}, "T1": dict(risk=dict(base=0.005, wcap=0.20), half_pct=0.10), "T2": dict(risk=dict(base=0.0125))}
    start = pd.Timestamp(CFG["sim_start_t0"])
    lev = gate & d1
    COMMON = dict(e21=I.e21, e10=I.e10, cash_rate=tb, gate=gate, offhold=offhold, lever=lev, start=str(start.date()))
    cols = list(m["c"].columns)
    return dict(m=m, spy=spy, U=U, I=I, gate=gate, R=R, BASES=BASES, EXTRA_KW=EXTRA_KW, COMMON=COMMON, cols=cols, cand_spec=cand_spec, simulate_tips=simulate_tips)


LIVE_EDGE_FIX_FROM = "2026-12-03"   # t790u：从这个信号日起直播端用 live_edge=True（信号日不算数据末日）


def live_edge_for(signal_date: str) -> bool:
    return signal_date >= LIVE_EDGE_FIX_FROM


def explain_signal_date(signal_date: str, write_cache: bool = True) -> dict:
    """解释某信号日 T1/T2/T3 全部待卖。可写 cache，但不改 signals_*.json。"""
    ctx = _build_through(signal_date)
    all_reasons: dict[str, dict] = {}
    by_tool: dict[str, dict] = {}
    for tool in ("T3", "T1", "T2"):
        rule = ctx["R"]["strategies"][ctx["BASES"][tool]]
        d = ctx["cand_spec"](ctx["I"], ctx["m"], ctx["U"], rule["base_spec"])
        kw = dict(d["kw"])
        kw.update(rule["overrides"])
        kw.update(ctx["EXTRA_KW"][tool])
        if "tranches" in kw:
            kw["tranches"] = tuple(kw["tranches"])
        r = ctx["simulate_tips"](
            ctx["m"], ctx["spy"], d["cand"], d["score"], d.get("exitsig"),
            stop_level=d.get("stop_level"), block_new=None, live_edge=live_edge_for(signal_date), **ctx["COMMON"], **kw,
        )
        explained = annotate_from_sim(tool, ctx["cols"], ctx["m"], d.get("exitsig"), ctx["gate"], r, live_edge=live_edge_for(signal_date))
        by_tool[tool] = explained
        for tkr, info in explained.items():
            all_reasons[f"{tool}:{tkr}"] = info
    payload = {
        "signal_date": signal_date,
        "source": "tools/paper_momentum/explain_exits.py（离线复现 sim，只解释）",
        "by_tool": {t: {k: {kk: vv for kk, vv in info.items() if kk != "tags"} | {"tags": info["tags"]}
                        for k, info in d.items()} for t, d in by_tool.items()},
        "by_key": {k: v["reason"] for k, v in all_reasons.items()},
    }
    if write_cache:
        CACHE.mkdir(parents=True, exist_ok=True)
        p = cache_path(signal_date)
        p.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    return payload


def load_cached(signal_date: str) -> dict | None:
    p = cache_path(signal_date)
    if not p.exists():
        return None
    return json.loads(p.read_text(encoding="utf-8"))


def reason_for(signal_date: str, tool: str, ticker: str, compute_if_missing: bool = True) -> dict | None:
    cache = load_cached(signal_date)
    if cache is None and compute_if_missing:
        cache = explain_signal_date(signal_date, write_cache=True)
    if cache is None:
        return None
    info = (cache.get("by_tool") or {}).get(tool, {}).get(ticker)
    return info


def attach_to_targets(tool: str, cols, m, exitsig, gate, result, targets: list[dict], live_edge: bool = False) -> list[dict]:
    """给已有 targets 里 action=sell 的项补 exit_reason，不改 action。"""
    explained = annotate_from_sim(tool, cols, m, exitsig, gate, result, live_edge=live_edge)
    out = []
    for x in targets:
        item = dict(x)
        if item.get("action") == "sell" and item.get("ticker") in explained:
            item["exit_reason"] = explained[item["ticker"]]["reason"]
            item["exit_reason_code"] = explained[item["ticker"]]["code"]
        out.append(item)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", required=True, help="信号日 YYYY-MM-DD")
    ap.add_argument("--no-cache", action="store_true")
    args = ap.parse_args()
    payload = explain_signal_date(args.date, write_cache=not args.no_cache)
    for tool, d in payload["by_tool"].items():
        print(f"== {tool} {len(d)} 笔待卖 ==")
        for tkr, info in d.items():
            print(f"  {tkr}: {info['reason']}")
    if not args.no_cache:
        print(f"已写 {cache_path(args.date)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
