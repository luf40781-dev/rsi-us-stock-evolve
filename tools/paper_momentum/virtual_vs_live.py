#!/usr/bin/env python3
"""虚拟盘 vs 模拟盘偏离表（专家意见 EO-20261206-004 丹尼斯 / 005 费雪；修复清单第 2 条，2026-12-06）。

只读。比对动量线 T1–T3：宪法虚拟盘（signals.py 用 engine/sim_orr.py 按宪法算出的持仓，plans/signals_<日>.json）
与模拟盘实际持仓（results/paper_momentum/ib_fills.csv 按 工具×代码 净股数）。
  · 虚拟盘持仓 = targets 里 action ∈ {hold, trim} 的票（new/add 是明天的待办，sell 是明天要卖的，都不算当前持仓）；
    虚拟目标金额 = w × 该工具模拟盘净值（ledger.csv 当日 T*_nav）。
  · 模拟盘金额 = 净股数 × 当日收盘（signals 的 px）。
  · 偏离额 = Σ|模拟盘金额 − 虚拟目标金额|；偏离率 = 偏离额 / 工具净值。
  · 累计偏离盈亏 = 模拟盘按时间加权收益 − 虚拟盘收益（同一段，自模拟盘开始那天收盘起），× 当前工具净值，参考值（虚拟盘不含滑点佣金）。
报警线（事先写定，不凭感觉）：任一工具 偏离率 > 15%，或 虚拟盘持有而模拟盘缺 ≥3 只 → 打印「报警」行，退出码 2。
T4 不比对：T4 目标权重由 mom_ib 换成 ETF 替身（SPY→IVV、QQQ→QQQM）并受空头 30% 红线约束，另有 test_t4_short_gate.py。
不下单、不改资金/仓位/参数。输出：results/paper_momentum/deviation/<信号日>.md / .json 与 latest.md / latest.json。
用法：python3 tools/paper_momentum/virtual_vs_live.py [--date YYYY-MM-DD] [--self-test]
"""
from __future__ import annotations
import argparse, csv, glob, json, os, sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PM = ROOT / "results" / "paper_momentum"
OUT = PM / "deviation"
TOOLS = ["T1", "T2", "T3"]
ALARM_GAP = 0.15      # 偏离率报警线
ALARM_MISSING = 3     # 缺票报警线


def latest_signal_date(upto=None):
    ds = sorted(Path(p).stem.split("_")[1] for p in glob.glob(str(PM / "plans" / "signals_*.json")))
    ds = [d for d in ds if upto is None or d <= upto]
    if not ds:
        raise SystemExit("没有 plans/signals_*.json（已查 results/paper_momentum/plans/）")
    return ds[-1]


def live_shares(fills_path, upto):
    pos = defaultdict(float)
    with open(fills_path, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if r["trade_date"] > upto:
                continue
            q = float(r["shares"]) * (1 if r["side"] == "BUY" else -1)
            pos[(r["tool"], r["ticker"])] += q
    return {k: v for k, v in pos.items() if abs(v) > 1e-9}


def ledger_rows(path):
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def transfers(path):
    t = defaultdict(float)
    if Path(path).is_file():
        with open(path, newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                t[(r["date"], r["tool"])] += float(r["amount"])
    return t


def vnav_series():
    out = {}
    for p in glob.glob(str(PM / "plans" / "signals_*.json")):
        d = json.load(open(p, encoding="utf-8"))
        out[d["signal_date"]] = {t: (d.get("tools", {}).get(t) or {}).get("virtual_nav") for t in TOOLS}
    return out


CFG_PATH = ROOT / "tools" / "paper_momentum" / "mom_config.json"


def _csv_rows(p):
    p = Path(p)
    if not p.is_file():
        return []
    with open(p, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def x_action_hold(sig, tool, ticker):
    return any(t["ticker"] == ticker and t.get("action") in ("hold", "trim")
               for t in (sig.get("tools", {}).get(tool) or {}).get("targets", []))


def _virtual_entry_date(sig, x):
    """虚拟盘这一段持仓的入场成交日：信号日往前数 age 个交易日（交易日取 prices.pkl 的日期）。
    不用旧 signals 文件里的 action 倒推：12/03 之前的文件是 lastv 误卖修好前生成的，里面的 sell 本身就是误标。"""
    age = x.get("age")
    if age is None:
        return None
    try:
        import pickle
        import pandas as pd  # noqa: F401
        cal = [str(d)[:10] for d in pickle.load(open(PM / "data" / "prices.pkl", "rb"))["Close"].index]
    except Exception:  # noqa: BLE001
        return None
    sd = sig.get("signal_date")
    if sd not in cal:
        return None
    i = cal.index(sd) - int(age)
    return cal[i] if i >= 0 else None


def explain_missing(tool, ticker, sig, fills, orders, cfg):
    """2026-12-08：给「虚拟盘持有而模拟盘缺」的票写明原因（只读，只解释，不改报警线、不改订单）。
    看模拟盘这只票最后一次清仓是怎么卖的（ib_fills.csv order_type），再看之后为什么没买回
    （orders_log.csv 里有没有买单；虚拟盘持有天数 age 是否超过 missed_entry_max_age；工具是否暂停新开仓）。"""
    fs = [f for f in fills if f.get("tool") == tool and f.get("ticker") == ticker]
    fs.sort(key=lambda f: f.get("time_toronto") or "")
    net, last_exit, avg = 0.0, None, 0.0
    for f in fs:
        q = float(f["shares"] or 0)
        if f["side"] == "BUY":
            avg = (avg * net + float(f["price"]) * q) / (net + q) if net + q else 0.0
            net += q
        else:
            net -= q
            if abs(net) < 1e-9:
                last_exit = dict(f, _avg=avg); net, avg = 0.0, 0.0
    x = next((t for t in (sig.get("tools", {}).get(tool) or {}).get("targets", []) if t["ticker"] == ticker and t.get("action") in ("hold", "trim")), {})
    parts = []
    if not fs:
        parts.append("模拟盘从未买过")
    elif last_exit is not None:
        ot = (last_exit.get("order_type") or "").lower()
        d = last_exit.get("trade_date")
        cost = last_exit.get("_avg") or 0.0
        if ot == "stop":
            parts.append(f"模拟盘 {d} 被 GTC 保护止损卖出（成本 {cost:.2f} → 卖 {float(last_exit['price']):.2f}）")
        else:
            ref = last_exit.get("order_ref") or ""
            why = next((o.get("why") for o in reversed(orders) if o.get("tool") == tool and o.get("ticker") == ticker
                        and o.get("side") == "SELL" and o.get("mode", "").startswith("live") and o.get("order_id") not in ("", None)), "")
            parts.append(f"模拟盘 {d} 卖出" + (f"（{why}）" if why else "") + (f"，order_ref {ref}" if ref else ""))
            # 当前虚拟盘是 hold，且虚拟入场日不晚于这次卖出 → 当时的「虚拟盘出场」是直播端 lastv 误卖（M119，12/03 修好）
            ent = _virtual_entry_date(sig, x)
            if ent and d and ent <= d and x_action_hold(sig, tool, ticker):
                parts.append(f"当时的待卖是直播端 lastv 误卖（M119，12/03 已修）：修正后的虚拟盘自 {ent} 起一直持有")
    # 虚拟盘这只票的持有天数、虚拟止损
    age = x.get("age")
    if last_exit is not None and (last_exit.get("order_type") or "").lower() == "stop" and x.get("entry_adj") and x.get("stop_ratio"):
        vstop = x["entry_adj"] * x["stop_ratio"]
        cost = last_exit.get("_avg") or 0.0
        pstop = cost * x["stop_ratio"]
        if pstop > vstop + 0.005:
            parts.append(f"止损按 IB 成本 {cost:.2f} × {x['stop_ratio']:.2f} = {pstop:.2f}，虚拟盘止损按虚拟入场 {x['entry_adj']:.2f} × {x['stop_ratio']:.2f} = {vstop:.2f}，模拟盘止损更高、先被打掉，虚拟盘仍持有")
    # 之后有没有买回
    exit_t = (last_exit or {}).get("time_toronto") or ""
    rebuy = [o for o in orders if o.get("tool") == tool and o.get("ticker") == ticker and o.get("side") == "BUY"
             and o.get("mode", "").startswith("live") and (o.get("logged_at") or "") > exit_t and o.get("order_id") not in ("", "FAILED", None)]
    if not rebuy:
        max_age = cfg.get("missed_entry_max_age")
        if age is not None and max_age is not None and age > max_age:
            parts.append(f"之后没买回：虚拟盘已持有 {age} 天 > missed_entry_max_age {max_age}，「错过入场不追」")
        elif age is not None:
            parts.append(f"之后没买回（虚拟盘持有 {age} 天）")
    paused = (cfg.get("pause_new_opens") or {}).get(tool)
    if paused and not rebuy:
        parts.append(f"{tool} 暂停新开仓（{paused}），明早也不补")
    return "；".join(parts) if parts else "原因待查（已查 ib_fills.csv、orders_log.csv）"


def compute(sig_date, sig, live, ledger, trs, vnav):
    row = next((r for r in ledger if r["date"] == sig_date), None)
    if row is None:
        raise SystemExit(f"ledger.csv 没有 {sig_date} 的行（已查 results/paper_momentum/ledger.csv）")
    px = sig["px"]
    res = {"signal_date": sig_date, "tools": {}, "alarms": []}
    for t in TOOLS:
        nav = float(row[f"{t}_nav"])
        virt = {x["ticker"]: x["w"] * nav for x in sig["tools"][t]["targets"] if x["action"] in ("hold", "trim")}
        lv = {k[1]: q for k, q in live.items() if k[0] == t}
        names = sorted(set(virt) | set(lv))
        rows, gap = [], 0.0
        for n in names:
            p = px.get(n)
            if p is None:
                raise SystemExit(f"{sig_date} signals px 里没有 {n} 的收盘价（已查 plans/signals_{sig_date}.json）")
            l_d = lv.get(n, 0.0) * p
            v_d = virt.get(n, 0.0)
            gap += abs(l_d - v_d)
            rows.append({"ticker": n, "virtual_usd": round(v_d, 2), "live_shares": lv.get(n, 0.0), "live_usd": round(l_d, 2), "diff_usd": round(l_d - v_d, 2)})
        missing = [n for n in virt if n not in lv]
        extra = [n for n in lv if n not in virt]
        fills_all = _csv_rows(PM / "ib_fills.csv")
        orders_all = _csv_rows(PM / "orders_log.csv")
        try:
            cfg = json.load(open(CFG_PATH, encoding="utf-8"))
        except Exception:  # noqa: BLE001
            cfg = {}
        reasons = {n: explain_missing(t, n, sig, fills_all, orders_all, cfg) for n in missing}
        # 累计偏离：模拟盘第一天收盘起
        dates = [r["date"] for r in ledger if r["date"] <= sig_date]
        start = next((d for d in dates if float(next(r for r in ledger if r["date"] == d)[f"{t}_nav"]) > 0 and vnav.get(d, {}).get(t)), None)
        twr_live, prev = 1.0, None
        for r in ledger:
            if r["date"] < start or r["date"] > sig_date:
                continue
            n_ = float(r[f"{t}_nav"])
            if prev is not None:
                twr_live *= (n_ - trs.get((r["date"], t), 0.0)) / prev
            prev = n_
        v0, v1 = vnav.get(start, {}).get(t), vnav.get(sig_date, {}).get(t)
        twr_virt = (v1 / v0) if (v0 and v1) else None
        cum_gap = None if twr_virt is None else round((twr_live - twr_virt) * nav, 2)
        rate = gap / nav if nav else 0.0
        info = {"nav": round(nav, 2), "gap_usd": round(gap, 2), "gap_rate": round(rate, 4), "n_virtual": len(virt), "n_live": len(lv),
                "missing_in_live": missing, "extra_in_live": extra, "since": start,
                "live_return": round(twr_live - 1, 4), "virtual_return": None if twr_virt is None else round(twr_virt - 1, 4),
                "cum_deviation_usd_ref": cum_gap, "rows": rows, "missing_reasons": reasons}
        res["tools"][t] = info
        if rate > ALARM_GAP or len(missing) >= ALARM_MISSING:
            res["alarms"].append(f"{t} 偏离率 {rate:.1%}（报警线 {ALARM_GAP:.0%}），虚拟盘持有而模拟盘缺 {len(missing)} 只（报警线 {ALARM_MISSING}）：{'、'.join(missing) or '无'}")
    return res


def render(res):
    L = [f"# 虚拟盘 vs 模拟盘偏离表（信号日 {res['signal_date']}）", "",
         "只读。虚拟盘 = 宪法按 engine/sim_orr.py 算出的持仓；模拟盘 = ib_fills.csv 净持仓。累计偏离是参考值（虚拟盘按收盘价、不含滑点佣金）。", "",
         f"报警线：偏离率 > {ALARM_GAP:.0%}，或虚拟盘持有而模拟盘缺 ≥{ALARM_MISSING} 只。T4 不在本表（ETF 替身 + 空头红线，另有 test_t4_short_gate.py）。", "",
         "| 工具 | 工具净值 | 虚拟盘只数 | 模拟盘只数 | 偏离额 | 偏离率 | 模拟盘缺 | 模拟盘多 | 同期收益 模拟盘 / 虚拟盘 | 累计偏离（参考） |",
         "|---|---:|---:|---:|---:|---:|---|---|---|---:|"]
    for t, i in res["tools"].items():
        vr = "—" if i["virtual_return"] is None else f"{i['virtual_return']:+.2%}"
        c = i["cum_deviation_usd_ref"]
        cg = "—" if c is None else ("+" if c >= 0 else "−") + f"${abs(c):,.2f}"
        L.append(f"| {t} | ${i['nav']:,.2f} | {i['n_virtual']} | {i['n_live']} | ${i['gap_usd']:,.2f} | {i['gap_rate']:.1%} | "
                 f"{'、'.join(i['missing_in_live']) or '—'} | {'、'.join(i['extra_in_live']) or '—'} | {i['live_return']:+.2%} / {vr}（自 {i['since']}） | {cg} |")
    L.append("")
    if res["alarms"]:
        L += ["**报警：**", ""] + [f"- 报警 {a}" for a in res["alarms"]]
    else:
        L.append("没有越过报警线。")
    ex = [(t, n, r) for t, i in res["tools"].items() for n, r in (i.get("missing_reasons") or {}).items()]
    if ex:
        L += ["", "**模拟盘缺的票：原因（只解释，不改报警线）**", "", "| 工具 | 代码 | 原因 |", "|---|---|---|"]
        L += [f"| {t} | {n} | {r} |" for t, n, r in ex]
    return "\n".join(L) + "\n"


def self_test():
    sig = {"px": {"A": 10.0, "B": 20.0, "C": 5.0}, "tools": {
        "T1": {"targets": [{"ticker": "A", "action": "hold", "w": 0.5}, {"ticker": "B", "action": "hold", "w": 0.5}, {"ticker": "C", "action": "new", "w": 0.1}]},
        "T2": {"targets": [{"ticker": "A", "action": "hold", "w": 0.1}]},
        "T3": {"targets": [{"ticker": "C", "action": "sell", "w": 0.0}]}}}
    ledger = [{"date": "2026-01-01", "T1_nav": "1000", "T2_nav": "1000", "T3_nav": "1000"},
              {"date": "2026-01-02", "T1_nav": "1000", "T2_nav": "1000", "T3_nav": "1000"}]
    vnav = {"2026-01-01": {"T1": 1.0, "T2": 1.0, "T3": 1.0}, "2026-01-02": {"T1": 1.1, "T2": 1.0, "T3": 1.0}}
    live = {("T2", "A"): 10.0, ("T3", "C"): 200.0}
    r = compute("2026-01-02", sig, live, ledger, {}, vnav)
    assert r["tools"]["T1"]["gap_usd"] == 1000.0 and r["tools"]["T1"]["missing_in_live"] == ["A", "B"], r["tools"]["T1"]
    assert "C" not in [x["ticker"] for x in r["tools"]["T1"]["rows"]], "new 不算当前持仓"
    assert r["tools"]["T2"]["gap_usd"] == 0.0
    assert r["tools"]["T3"]["extra_in_live"] == ["C"], "sell 不算虚拟持仓，模拟盘仍持有要标出来"
    assert any(a.startswith("T1") for a in r["alarms"]) and any(a.startswith("T3") for a in r["alarms"]) and not any(a.startswith("T2") for a in r["alarms"])
    assert abs(r["tools"]["T1"]["cum_deviation_usd_ref"] - (-100.0)) < 1e-6
    # 2026-12-08：缺票原因解释（止损基准不同 / lastv 误卖 / 错过入场不追 / 暂停）
    fills = [
        {"time_toronto": "2026-01-02T09:30", "trade_date": "2026-01-02", "tool": "T2", "ticker": "S", "side": "BUY", "shares": "100", "price": "20", "order_type": "open", "order_ref": "b"},
        {"time_toronto": "2026-01-06T10:00", "trade_date": "2026-01-06", "tool": "T2", "ticker": "S", "side": "SELL", "shares": "100", "price": "18.6", "order_type": "stop", "order_ref": "rsi-mom-t2-stop-S"},
        {"time_toronto": "2025-12-30T09:30", "trade_date": "2025-12-30", "tool": "T3", "ticker": "Q", "side": "BUY", "shares": "7", "price": "180", "order_type": "open", "order_ref": "b"},
        {"time_toronto": "2025-12-31T09:30", "trade_date": "2025-12-31", "tool": "T3", "ticker": "Q", "side": "SELL", "shares": "7", "price": "179", "order_type": "open", "order_ref": "rsi-mom-t3-Q-SELL"},
    ]
    orders = [{"logged_at": "2025-12-31T09:00", "mode": "live-paper", "tool": "T3", "ticker": "Q", "side": "SELL", "why": "虚拟盘出场", "order_id": "1"}]
    cfg = {"missed_entry_max_age": 3, "pause_new_opens": {"T2": "暂停新开仓，待情境重测"}}
    sg = {"signal_date": "2026-01-08", "tools": {"T2": {"targets": [{"ticker": "S", "action": "hold", "age": 5, "entry_adj": 15.0, "stop_ratio": 0.93}]},
                                                "T3": {"targets": [{"ticker": "Q", "action": "hold", "age": 8, "entry_adj": 179.5, "stop_ratio": 0.92}]}}}
    rs = explain_missing("T2", "S", sg, fills, orders, cfg)
    assert "GTC 保护止损卖出" in rs and "20.00 × 0.93 = 18.60" in rs and "15.00 × 0.93 = 13.95" in rs, rs
    assert "missed_entry_max_age 3" in rs and "T2 暂停新开仓" in rs, rs
    rq = explain_missing("T3", "Q", sg, fills, orders, cfg)
    assert "虚拟盘出场" in rq and "T2 暂停" not in rq, rq
    print("PASS virtual_vs_live 自测：hold/trim 才算虚拟持仓 / 缺票与多票 / 报警线 / 累计偏离")
    return 0


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--date"); ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    d = latest_signal_date(a.date)
    sig = json.load(open(PM / "plans" / f"signals_{d}.json", encoding="utf-8"))
    res = compute(d, sig, live_shares(PM / "ib_fills.csv", d), ledger_rows(PM / "ledger.csv"), transfers(PM / "transfers.csv"), vnav_series())
    OUT.mkdir(parents=True, exist_ok=True)
    md = render(res)
    for stem in (d, "latest"):
        (OUT / f"{stem}.md").write_text(md, encoding="utf-8")
        (OUT / f"{stem}.json").write_text(json.dumps(res, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    if res["alarms"]:
        print("报警 虚拟盘 vs 模拟盘偏离超线：" + "；".join(res["alarms"]))
    else:
        print("OK 虚拟盘 vs 模拟盘偏离未超线（T1–T3）")
    print(md)
    return 2 if res["alarms"] else 0


if __name__ == "__main__":
    sys.exit(main())
