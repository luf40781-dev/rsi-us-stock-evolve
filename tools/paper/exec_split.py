#!/usr/bin/env python3
"""规则盈亏 vs 执行盈亏拆分（修复清单第 3 条，专家意见 EO-20261206-005 费雪 / 012 赛克塔，2026-12-06）。只读。

口径（事先写定）：
  动量线 T1–T3：规则盈亏 = 宪法虚拟盘当日收益（plans/signals_<日>.json 的 virtual_nav 相邻两日之比 − 1）× 该工具前一日模拟盘净值；
               执行盈亏 = 模拟盘当日盈亏（ledger.csv T*_nav 差，扣 transfers.csv 本金调整）− 规则盈亏。
               含误卖、补仓缺口、没成交、滑点和佣金（虚拟盘按收盘价、不含成本）。缺任一日 virtual_nav → 当天整笔记规则盈亏，并在 notes 写明。
  动量线 T4：没有虚拟净值序列（只有目标权重），当日盈亏全记规则盈亏，notes 写明。
  稳健线 run8 / run6b：冻结策略按信号直接下开盘单；执行盈亏 = 当日成交相对开盘参考价 ref_open_raw 的偏差 + 佣金（results/paper/ib_fills.csv）；
               规则盈亏 = 当日盈亏 − 执行盈亏。没有参考价的成交只计佣金，notes 写明。
不下单、不改资金/仓位/参数。
用法：python3 tools/paper/exec_split.py [--date YYYY-MM-DD] [--self-test]
"""
from __future__ import annotations
import argparse, csv, glob, json, sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PM = ROOT / "results" / "paper_momentum"
PAPER = ROOT / "results" / "paper"
GOAL_START = "2026-11-30"


def _csv(p):
    with open(p, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def momentum_daily(asof, ledger=None, trs=None, vnav=None):
    ledger = ledger if ledger is not None else _csv(PM / "ledger.csv")
    if trs is None:
        trs = defaultdict(float)
        for r in _csv(PM / "transfers.csv"):
            trs[(r["date"], r["tool"])] += float(r["amount"])
    if vnav is None:
        vnav = {}
        for p in glob.glob(str(PM / "plans" / "signals_*.json")):
            d = json.load(open(p, encoding="utf-8"))
            vnav[d["signal_date"]] = {t: (d.get("tools", {}).get(t) or {}).get("virtual_nav") for t in ("T1", "T2", "T3")}
    rows, notes = [], []
    led = [r for r in ledger if r["date"] <= asof]
    for i in range(1, len(led)):
        d, p = led[i]["date"], led[i - 1]["date"]
        for t in ("T1", "T2", "T3", "T4"):
            n0, n1 = float(led[i - 1][f"{t}_nav"]), float(led[i][f"{t}_nav"])
            live = n1 - trs.get((d, t), 0.0) - n0
            v0, v1 = (vnav.get(p) or {}).get(t), (vnav.get(d) or {}).get(t)
            if t == "T4":
                rule = live
            elif v0 and v1:
                rule = (v1 / v0 - 1.0) * n0
            else:
                rule = live
                notes.append(f"{d} {t} 缺虚拟净值（signals_{p if not v0 else d}.json），当天整笔记规则盈亏")
            rows.append({"date": d, "line": "动量线", "tool": t, "live": live, "rule": rule, "exec": live - rule})
    return rows, notes


def robust_daily(asof, daily=None, fills=None):
    daily = daily if daily is not None else _csv(PAPER / "daily_summary.csv")
    fills = fills if fills is not None else _csv(PAPER / "ib_fills.csv")
    ex = defaultdict(float); notes = []
    for f in fills:
        if f["trade_date"] > asof:
            continue
        q, px, c = float(f["shares"]), float(f["price"]), float(f["commission"] or 0)
        cost = c
        if f.get("ref_open_raw"):
            ref = float(f["ref_open_raw"])
            cost += (px - ref) * q if f["side"] == "BUY" else (ref - px) * q
        else:
            notes.append(f"{f['trade_date']} {f['sleeve']} {f['ticker']} {f['side']} 没有开盘参考价，只计佣金")
        ex[(f["trade_date"], f["sleeve"])] -= cost
    out = []
    for sl in ("run8", "run6b"):
        xs = sorted((r for r in daily if r["sleeve"] == sl and r["date"] <= asof), key=lambda r: r["date"])
        live = [float(r["nav_change"] or 0) - float(r.get("transfer_in") or 0) for r in xs]
        # daily_summary 里本金划出（C77）在 11/27 的净值已经扣了，transfer_in 却记在 11/30：识别「前一天 nav_change 恰等于本日 transfer_in」并挪回前一天
        for i in range(1, len(xs)):
            tin = float(xs[i].get("transfer_in") or 0)
            if tin and abs(float(xs[i - 1]["nav_change"] or 0) - tin) < 0.01:
                live[i - 1] = float(xs[i - 1]["nav_change"] or 0) - tin
                live[i] = float(xs[i]["nav_change"] or 0)
                notes.append(f"{sl} 本金调整 {tin:,.0f}：净值在 {xs[i-1]['date']} 已扣、transfer_in 记在 {xs[i]['date']}，按净值实际变动那天扣除")
        for r, lv in zip(xs, live):
            e = ex.get((r["date"], sl), 0.0)
            out.append({"date": r["date"], "line": "稳健线", "tool": sl, "live": lv, "rule": lv - e, "exec": e})
    return out, notes


def summarize(rows, asof):
    agg = defaultdict(lambda: {"today": [0.0, 0.0], "goal": [0.0, 0.0], "start": [0.0, 0.0]})
    for r in rows:
        for key in [r["line"], "合计"]:
            a = agg[key]
            a["start"][0] += r["rule"]; a["start"][1] += r["exec"]
            if r["date"] >= GOAL_START:
                a["goal"][0] += r["rule"]; a["goal"][1] += r["exec"]
            if r["date"] == asof:
                a["today"][0] += r["rule"]; a["today"][1] += r["exec"]
    return {k: {kk: [round(v[0], 2), round(v[1], 2)] for kk, v in a.items()} for k, a in agg.items()}


def compute(asof):
    m, n1 = momentum_daily(asof)
    r, n2 = robust_daily(asof)
    rows = m + r
    by_tool = defaultdict(lambda: [0.0, 0.0])
    for x in rows:
        by_tool[x["tool"]][0] += x["rule"]; by_tool[x["tool"]][1] += x["exec"]
    dev = None
    try:  # 偏离表与本表同一天、同一份数据：当场算并落盘（只读交易文件，只写 results/paper_momentum/deviation/）
        sys.path.insert(0, str(ROOT / "tools" / "paper_momentum"))
        import virtual_vs_live as VL
        if (PM / "plans" / f"signals_{asof}.json").is_file():
            sig = json.load(open(PM / "plans" / f"signals_{asof}.json", encoding="utf-8"))
            dev = VL.compute(asof, sig, VL.live_shares(PM / "ib_fills.csv", asof), VL.ledger_rows(PM / "ledger.csv"),
                             VL.transfers(PM / "transfers.csv"), VL.vnav_series())
            VL.OUT.mkdir(parents=True, exist_ok=True)
            (VL.OUT / f"{asof}.md").write_text(VL.render(dev), encoding="utf-8")
            (VL.OUT / f"{asof}.json").write_text(json.dumps(dev, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    except SystemExit as e:
        dev = {"error": str(e)}
    return {"asof": asof, "deviation": dev, "summary": summarize(rows, asof), "by_tool_since_start": {k: [round(v[0], 2), round(v[1], 2)] for k, v in by_tool.items()},
            "notes": n1 + n2, "sources": ["results/paper_momentum/ledger.csv", "results/paper_momentum/transfers.csv", "results/paper_momentum/plans/signals_*.json",
                                         "results/paper/daily_summary.csv", "results/paper/ib_fills.csv"]}


def _m(x):
    """与 pnl_table.money_pnl 同格式：0 写 $0.00，正数带 +，负数用 −。"""
    x = round(x, 2)
    if x == 0:
        return "$0.00"
    return ("+" if x > 0 else "−") + f"${abs(x):,.2f}"


def render_lines(data, day_label="今天"):
    L = ["## 规则盈亏 vs 执行盈亏", "",
         "规则盈亏 = 严格照宪法做会赚/亏多少（动量线 T1–T3 用宪法虚拟盘；T4 与稳健线见口径）；执行盈亏 = 实际与规则之差（误卖、补仓缺口、没成交、滑点、佣金）。"
         "口径见 `tools/paper/exec_split.py` 文件头。两列相加 = 实际盈亏。", "",
         f"| 线 | {day_label} 规则 | {day_label} 执行 | 11/30 起 规则 | 11/30 起 执行 | 开始以来 规则 | 开始以来 执行 |",
         "|---|---:|---:|---:|---:|---:|---:|"]
    for k in ("动量线", "稳健线", "合计"):
        s = data["summary"].get(k)
        if not s:
            continue
        L.append(f"| {k} | {_m(s['today'][0])} | {_m(s['today'][1])} | {_m(s['goal'][0])} | {_m(s['goal'][1])} | {_m(s['start'][0])} | {_m(s['start'][1])} |")
    bt = data["by_tool_since_start"]
    L += ["", "开始以来按工具（规则 / 执行）：" + "；".join(f"{t} {_m(v[0])} / {_m(v[1])}" for t, v in sorted(bt.items())), ""]
    j = data.get("deviation")
    if not j:
        L += [f"虚拟盘 vs 模拟盘偏离：{data['asof']} 没有动量线信号文件 plans/signals_{data['asof']}.json，不出偏离表。", ""]
    elif "error" in j:
        L += [f"虚拟盘 vs 模拟盘偏离取数失败：{j['error']}", ""]
    elif j.get("alarms"):
        L += [f"虚拟盘 vs 模拟盘偏离（信号日 {j['signal_date']}，`results/paper_momentum/deviation/{j['signal_date']}.md`）报警：" + "；".join(j["alarms"]), ""]
    else:
        L += [f"虚拟盘 vs 模拟盘偏离（信号日 {j['signal_date']}）未超报警线。", ""]
    if data["notes"]:
        L += ["口径说明：" + "；".join(sorted(set(data["notes"]))[:8]), ""]
    return L


def self_test():
    led = [{"date": "d1", "T1_nav": "1000", "T2_nav": "1000", "T3_nav": "1000", "T4_nav": "1000"},
           {"date": "d2", "T1_nav": "1010", "T2_nav": "990", "T3_nav": "1000", "T4_nav": "1020"}]
    v = {"d1": {"T1": 1.0, "T2": 1.0, "T3": None}, "d2": {"T1": 1.05, "T2": 1.0, "T3": 1.0}}
    rows, notes = momentum_daily("d2", led, defaultdict(float), v)
    g = {r["tool"]: r for r in rows}
    assert abs(g["T1"]["rule"] - 50) < 1e-9 and abs(g["T1"]["exec"] + 40) < 1e-9
    assert abs(g["T2"]["rule"]) < 1e-9 and abs(g["T2"]["exec"] + 10) < 1e-9
    assert g["T3"]["exec"] == 0 and any("T3 缺虚拟净值" in n for n in notes)
    assert g["T4"]["rule"] == 20 and g["T4"]["exec"] == 0
    daily = [{"date": "d0", "sleeve": "run8", "nav_change": "-500", "transfer_in": "0"}, {"date": "d1", "sleeve": "run8", "nav_change": "3", "transfer_in": "-500"},
             {"date": "d2", "sleeve": "run8", "nav_change": "-100", "transfer_in": "0"}]
    fills = [{"trade_date": "d2", "sleeve": "run8", "ticker": "SPY", "side": "BUY", "shares": "10", "price": "101", "commission": "1", "ref_open_raw": "100"}]
    rr, _ = robust_daily("d2", daily, fills)
    x = [r for r in rr if r["date"] == "d2"][0]
    assert [round(r["live"], 6) for r in rr] == [0.0, 3.0, -100.0], rr
    assert abs(x["exec"] + 11) < 1e-9 and abs(x["rule"] + 89) < 1e-9 and abs(x["rule"] + x["exec"] - x["live"]) < 1e-9
    print("PASS exec_split 自测：虚拟盘拆分 / 缺虚拟净值记规则并注明 / T4 全记规则 / 稳健线开盘偏差+佣金 / 两列相加=实际")
    return 0


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--date"); ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    asof = a.date or max(r["date"] for r in _csv(PAPER / "daily_summary.csv"))
    d = compute(asof)
    print("\n".join(render_lines(d)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
