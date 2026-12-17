#!/usr/bin/env python3
"""ROA-280（t946u，t940u 第 3 条）动量线「信号 → 下单 → 成交/兜底 → 账本 vs IB」闭环检查。只读：不连 IB、不下单、不撤单、不登录。

检查项（每项结果 OK / COMPLIANT（合规不做）/ WARN / FAIL）：
  E 信号自洽：前一信号日某票 action=sell，本信号日它仍在虚拟持仓里（hold/trim/sell/add）→ FAIL。
    虚拟盘照规则在下一个开盘出场，第二天不可能还在；11/24–12/02 lastv 直播端误卖（M119）每天都是这个特征。
  A 信号目标 vs 实际下单（T1–T3）：sell/trim 且模拟盘有持仓 → 必须有卖单；new / hold（模拟盘没有）→ 必须有买单，
    除非：工具暂停新开仓（mom_config pause_new_opens）、虚拟持有天数 > missed_entry_max_age（错过入场不追）、刹车 / 红线、
    按目标权重不足 1 股；模拟盘持有而虚拟盘不再持有 → 必须有卖单。orders_log 里 order_id 为空或 FAILED 且没有 skip → FAIL。
    T4：只认 skip 原因含「T4 空头超界」为合规（宪法 30% 空头红线）。
  B 已提交单 vs 成交 / 9:45 兜底：order_outcomes（含兜底账本）NO_FILL / PARTIAL / FALLBACK_FAILED 且没登记 → FAIL。
  C 账本 vs IB：ib_fills.csv 重建的动量线持仓 vs ib_positions_latest.json（mom_ib 每次只读查 IB 持仓时写）；
    快照早于最后一笔成交 → WARN（过期，不比）；对不上 → FAIL。
  S 止损口径：t1070u（2026-12-13）起模拟盘 GTC 止损 = 虚拟盘绝对止损价（mom_ib.want_stops）；只有虚拟盘缺入场价/比例、退回 IB 成本 × 比例且比虚拟盘紧 > 2% 时才 WARN。下单前的止损口径硬检查在 preopen_deviation_check.py（不一致退出码 2）。
退出码：0 = 没有未解释偏离；2 = 有 FAIL（输出缺失代码与原因）；3 = 输入文件缺失。
用法：check_exec_parity.py [--signal-date D] [--stage morning|fallback|evening|manual] [--now ISO] [--no-write] [--self-test]
结果：results/paper_momentum/exec_parity/<signal_date>_<stage>.md / .json 和 latest.md / latest.json
"""
from __future__ import annotations
import argparse, csv, glob, json, math, os, sys
from datetime import date, datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(os.environ.get("RSI_ROOT", Path(__file__).resolve().parents[2]))
PM = ROOT / "results" / "paper_momentum"
OUTDIR = PM / "exec_parity"
CFG_PATH = ROOT / "tools" / "paper_momentum" / "mom_config.json"
STATUS_DIR = ROOT / "results" / "ib_order_status"
TOR = ZoneInfo("America/Toronto")
STK = ("T1", "T2", "T3")
NON_STOCK = {"IVV", "VTWO"}            # 闲置 IVV、T6 VTWO 不是 T1–T3 的个股目标
STOP_WARN = 0.02
sys.path.insert(0, str(ROOT / "tools" / "ib"))


def _csv(p):
    p = Path(p)
    return list(csv.DictReader(open(p, newline="", encoding="utf-8"))) if p.is_file() else []


def holdings(fills, before_date=None, upto_time=None):
    """(tool, ticker) → 净股数。before_date：只算 trade_date < before_date 的成交（开盘前的持仓）。"""
    out = {}
    for f in fills:
        if before_date and (f.get("trade_date") or "") >= before_date:
            continue
        if upto_time and (f.get("time_toronto") or "") > upto_time:
            continue
        k = (f["tool"], f["ticker"])
        out[k] = out.get(k, 0.0) + float(f["shares"] or 0) * (1 if f["side"] == "BUY" else -1)
    return {k: v for k, v in out.items() if abs(v) > 1e-9}


def avg_cost(fills, tool, ticker):
    net, avg = 0.0, 0.0
    for f in sorted((f for f in fills if f["tool"] == tool and f["ticker"] == ticker), key=lambda r: r.get("time_toronto") or ""):
        q = float(f["shares"] or 0); px = float(f["price"])
        if f["side"] == "BUY":
            avg = (avg * net + px * q) / (net + q) if net + q > 0 else 0.0; net += q
        else:
            net -= q
            if abs(net) < 1e-9:
                net, avg = 0.0, 0.0
    return avg


def _item(res, chk, level, tool, ticker, msg):
    res["items"].append(dict(check=chk, level=level, tool=tool, ticker=ticker, msg=msg))


def check_signal_consistency(res, sig, prev_sig):
    if not prev_sig:
        _item(res, "E", "WARN", "", "", "找不到前一个信号文件，信号自洽检查跳过"); return
    for t in STK:
        ps = {x["ticker"] for x in (prev_sig["tools"].get(t) or {}).get("targets", []) if x["action"] == "sell"}
        for x in (sig["tools"].get(t) or {}).get("targets", []):
            if x["ticker"] in ps and x["action"] != "new":
                _item(res, "E", "FAIL", t, x["ticker"],
                      f"信号前后矛盾：{prev_sig['signal_date']} 已是待卖（sell），{sig['signal_date']} 虚拟盘仍持有（action={x['action']}，age={x.get('age')}）——疑似直播端误卖（M119 类），开盘前人工核对")


def check_targets_vs_orders(res, sig, orders, fills, cfg, ledger_row, session):
    sd = sig["signal_date"]
    rows = [o for o in orders if o.get("mode") == "live-paper" and o.get("signal_date") == sd]
    if not rows and not any(o.get("signal_date") == sd for o in orders):
        _item(res, "A", "WARN", "", "", f"orders_log.csv 没有信号日 {sd} 的 live-paper 记录（还没下单 / 只做了 dry-run）")
    by = {}
    for o in rows:
        by.setdefault((o["tool"], o["ticker"], o["side"]), []).append(o)
    # orders_log 每一行自身：没交上去又没写原因 → FAIL；T4 空头红线 → 合规
    for o in rows:
        oid, skip = (o.get("order_id") or "").strip(), (o.get("skip") or "").strip()
        if oid and oid != "FAILED":
            continue
        if skip and "T4 空头超界" in skip:
            _item(res, "A", "COMPLIANT", o["tool"], o["ticker"], f"T4 空头 30% 红线拦下 {o['side']} {o['qty']}（宪法风控，不是漏单）")
        elif skip:
            _item(res, "A", "WARN", o["tool"], o["ticker"], f"{o['side']} {o['qty']} 没下，原因：{skip[:80]}")
        else:
            _item(res, "A", "FAIL", o["tool"], o["ticker"], f"{o['side']} {o['qty']} 交单失败（order_id={oid or '空'}，没有跳过原因）")
    held = holdings(fills, before_date=session)
    paused = cfg.get("pause_new_opens") or {}
    max_age = cfg.get("missed_entry_max_age", 3)
    brake = str((ledger_row or {}).get("brake", "0")) not in ("0", "", "0.0") or str((ledger_row or {}).get("killed", "False")) == "True"
    tnav = {t: float((ledger_row or {}).get(f"{t}_nav") or 0) for t in STK}
    px = sig.get("px", {})

    def placed(tool, tk, side):
        return [o for o in by.get((tool, tk, side), []) if (o.get("order_id") or "").strip() not in ("", "FAILED")]

    def why_missing(t, tk):
        try:
            sys.path.insert(0, str(ROOT / "tools" / "paper_momentum"))
            import virtual_vs_live as VL
            return "；模拟盘为什么没有：" + VL.explain_missing(t, tk, sig, fills, orders, cfg)
        except Exception:  # noqa: BLE001
            return ""

    for t in STK:
        s = sig["tools"].get(t) or {}
        tg = {}
        for x in s.get("targets", []):
            tg.setdefault(x["ticker"], []).append(x)
        for tk, xs in tg.items():
            acts = {x["action"] for x in xs}; x = xs[0]; h = held.get((t, tk), 0.0)
            if "sell" in acts:
                if h > 0 and not placed(t, tk, "SELL"):
                    _item(res, "A", "FAIL", t, tk, f"虚拟盘出场，模拟盘持有 {h:g} 股却没有卖单")
                continue
            if "trim" in acts and h > 0:
                tr = next(y for y in xs if y["action"] == "trim")
                if int(math.floor(h * (1 - tr.get("trim_frac", 0)))) < h and not placed(t, tk, "SELL"):
                    _item(res, "A", "FAIL", t, tk, f"虚拟盘先卖 {tr.get('trim_frac', 0):.0%}，模拟盘持有 {h:g} 股却没有卖单")
                continue
            if h > 0:
                continue
            want_buy = acts & {"new", "hold", "add"}
            if not want_buy:
                continue
            if placed(t, tk, "BUY"):
                continue
            w = max(y.get("w", 0) or 0 for y in xs)
            p = px.get(tk)
            if paused.get(t):
                _item(res, "A", "COMPLIANT", t, tk, f"虚拟盘{'新开仓' if 'new' in acts else '持有'}，{t} 暂停新开仓（{paused[t][:30]}），不补" + ("" if "new" in acts else why_missing(t, tk)))
            elif brake:
                _item(res, "A", "COMPLIANT", t, tk, "刹车 / 红线中，不开新仓")
            elif "new" not in acts and (x.get("age") or 0) > max_age:
                _item(res, "A", "COMPLIANT", t, tk, f"虚拟盘已持有 {x.get('age')} 天 > missed_entry_max_age {max_age}，错过入场不追" + why_missing(t, tk))
            elif p and tnav[t] and int(math.floor(w * tnav[t] / p)) < 1:
                _item(res, "A", "COMPLIANT", t, tk, f"目标权重 {w:.4f} × 净值不足 1 股")
            elif "总仓位上限" in ((ledger_row or {}).get("flags") or ""):
                _item(res, "A", "WARN", t, tk, "虚拟盘要买、模拟盘没下买单；当天有「总仓位上限按比例缩小」，可能被缩成 0 股")
            else:
                _item(res, "A", "FAIL", t, tk, f"虚拟盘{'新开仓' if 'new' in acts else '持有（' + str(x.get('age')) + ' 天）'}、模拟盘 0 股，却没有买单（漏单）")
        for (tool, tk), h in held.items():
            if tool != t or tk in NON_STOCK or tk in tg or h <= 0:
                continue
            if not placed(t, tk, "SELL"):
                _item(res, "A", "FAIL", t, tk, f"虚拟盘已不持有，模拟盘还有 {h:g} 股却没有卖单")


def check_outcomes(res, oc_rows, session):
    for r in oc_rows:
        if r.get("session") != session:
            continue
        if r["outcome"] in ("NO_FILL", "PARTIAL", "FALLBACK_FAILED") and not (r.get("acknowledged") and r["outcome"] != "FALLBACK_FAILED"):
            fb = f"；兜底：{r.get('fb_decision') or '没有记录'} {r.get('fb_reason') or ''}".rstrip()
            _item(res, "B", "FAIL", r["ref"], r["ticker"], f"{r['side']} {r['qty']} orderId={r['order_id']} {r['outcome']}（IB 状态 {r.get('ib_status') or '没抓到'}）{fb}")
        elif r["outcome"] == "FILLED_BY_FALLBACK":
            _item(res, "B", "OK", r["ref"], r["ticker"], f"{r['side']} {r['qty']} 原单没成交，9:45 兜底补成")
        elif r["outcome"] == "PENDING":
            _item(res, "B", "WARN", r["ref"], r["ticker"], f"{r['side']} {r['qty']} 还没到核对时间（等待成交）")


def check_fallback(res, oc_rows, fb_rows, session):
    """9:45 兜底刚跑完：成交还没同步进 ib_fills.csv（收盘对账才同步），所以按兜底账本判定。
    本执行日每张动量线开盘单都要有一条兜底判定；兜底交单失败 / 结果不明 → FAIL；兜底没查到这张单 → FAIL。"""
    mine = [r for r in fb_rows if r.get("session") == session and r.get("line") == "momentum" and (r.get("mode") or "live-paper") == "live-paper"]
    seen = {str(r.get("orig_order_id")) for r in mine}
    for r in mine:
        if r.get("decision") in ("SUBMIT_FAILED", "SUBMIT_UNKNOWN"):
            _item(res, "B", "FAIL", r.get("ref", ""), r.get("ticker", ""), f"{r.get('side')} {r.get('planned_qty')} 兜底 {r['decision']}：{r.get('reason', '')[:80]}")
        elif r.get("decision") == "SUBMIT":
            _item(res, "B", "OK", r.get("ref", ""), r.get("ticker", ""), f"{r.get('side')} 原单没足额成交，兜底已补交 {r.get('remaining')} 股（orderId={r.get('new_order_id')}）")
    for o in oc_rows:
        if o.get("session") == session and not str(o.get("coid", "")).endswith("-FB") and str(o["order_id"]) not in seen:
            _item(res, "B", "FAIL", o["ref"], o["ticker"], f"{o['side']} {o['qty']} orderId={o['order_id']} 9:45 兜底没有检查这张单（兜底没跑 / 没登录？）")
    if mine and not any(i["check"] == "B" and i["level"] == "FAIL" for i in res["items"]):
        _item(res, "B", "OK", "", "", f"9:45 兜底已逐张检查 {len(mine)} 张动量线开盘单")


def check_ib_snapshot(res, fills, snap):
    if not snap:
        _item(res, "C", "WARN", "", "", "没有 ib_positions_latest.json（mom_ib 还没在本版本下查过 IB 持仓），账本 vs IB 跳过"); return
    last_fill = max((f.get("time_toronto") or "" for f in fills), default="")
    if snap.get("taken_at", "") < last_fill:
        _item(res, "C", "WARN", "", "", f"IB 持仓快照 {snap.get('taken_at')} 早于最后一笔成交 {last_fill}，已过期不比（收盘对账会刷新）"); return
    led = {}
    for (tool, tk), q in holdings(fills, upto_time=snap["taken_at"]).items():
        led[tk] = led.get(tk, 0.0) + q
    ib = snap.get("positions", {})
    for tk in sorted(set(ib)):
        if abs(ib.get(tk, 0.0) - led.get(tk, 0.0)) > 1e-6:
            _item(res, "C", "FAIL", "", tk, f"账本 {led.get(tk, 0.0):g} 股 vs IB {ib.get(tk, 0.0):g} 股（快照 {snap['taken_at']}）")
    if not any(i["check"] == "C" and i["level"] == "FAIL" for i in res["items"]):
        _item(res, "C", "OK", "", "", f"账本与 IB 持仓一致（{len(ib)} 只，快照 {snap['taken_at']}）")


def check_stops(res, sig, fills, cfg):
    held = holdings(fills)
    for t in STK:
        s = sig["tools"].get(t) or {}
        vr = {x["ticker"]: x for x in s.get("targets", [])}
        for (tool, tk), h in held.items():
            if tool != t or h <= 0 or tk in NON_STOCK:
                continue
            x = vr.get(tk) or {}
            if not (x.get("stop_ratio") and x.get("entry_adj")):
                continue
            vstop = x["entry_adj"] * x["stop_ratio"]
            lstop = round(vstop, 2)   # t1070u 2026-12-13：与 mom_ib.want_stops 一致，虚拟盘有入场价/比例就挂虚拟盘绝对止损价
            if vstop > 0 and lstop > vstop * (1 + STOP_WARN):
                _item(res, "S", "WARN", t, tk, f"模拟盘止损 {lstop:.2f} 比虚拟盘 {vstop:.2f} 紧 {lstop / vstop - 1:.1%}")


def evaluate(sig, prev_sig, orders, fills, cfg, ledger_row, oc_rows, snap, session, stage, fb_rows=()):
    res = {"signal_date": sig["signal_date"], "session": session, "stage": stage, "items": []}
    check_signal_consistency(res, sig, prev_sig)
    check_targets_vs_orders(res, sig, orders, fills, cfg, ledger_row, session)
    if stage == "fallback":
        check_fallback(res, oc_rows, list(fb_rows), session)
    if stage in ("evening", "manual"):
        check_outcomes(res, oc_rows, session)
        check_ib_snapshot(res, fills, snap)
    check_stops(res, sig, fills, cfg)
    res["fail"] = [i for i in res["items"] if i["level"] == "FAIL"]
    res["exit_code"] = 2 if res["fail"] else 0
    return res


def render(res):
    L = [f"# 动量线执行闭环检查（信号日 {res['signal_date']}，执行日 {res['session']}，阶段 {res['stage']}）", "",
         "只读：不连 IB、不下单。E 信号自洽 / A 目标 vs 下单 / B 下单 vs 成交兜底 / C 账本 vs IB / S 止损口径（WARN）。", "",
         f"**结论：{'⚠️ 有未解释偏离 %d 项（退出码 2）' % len(res['fail']) if res['fail'] else '✅ 没有未解释偏离（退出码 0）'}**", "",
         "| 检查 | 结果 | 工具 | 代码 | 说明 |", "|---|---|---|---|---|"]
    order = {"FAIL": 0, "WARN": 1, "COMPLIANT": 2, "OK": 3}
    for i in sorted(res["items"], key=lambda i: (order.get(i["level"], 9), i["check"], i["tool"], i["ticker"])):
        L.append(f"| {i['check']} | {i['level']} | {i['tool']} | {i['ticker']} | {i['msg']} |")
    return "\n".join(L) + "\n"


def session_of(sig_date, orders):
    import order_outcomes as OO
    lp = [o for o in orders if o.get("mode") == "live-paper" and o.get("signal_date") == sig_date]
    if lp:
        ts = datetime.fromisoformat(lp[0]["logged_at"]).astimezone(TOR)
        return str(OO.session_for(ts.date(), ts.time(), "OPG"))
    return str(OO.next_session(date.fromisoformat(sig_date)))


def load_real(sig_date=None, now=None):
    import order_outcomes as OO
    sigs = sorted(glob.glob(str(PM / "plans" / "signals_*.json")))
    if not sigs:
        raise FileNotFoundError("没有 plans/signals_*.json")
    dates = [Path(p).stem.split("_", 1)[1] for p in sigs]
    orders = _csv(PM / "orders_log.csv")
    if sig_date is None:
        lp = sorted({o["signal_date"] for o in orders if o.get("mode") == "live-paper"})
        sig_date = lp[-1] if lp else dates[-1]
    i = dates.index(sig_date)
    sig = json.load(open(sigs[i], encoding="utf-8")); prev = json.load(open(sigs[i - 1], encoding="utf-8")) if i > 0 else None
    fills = _csv(PM / "ib_fills.csv")
    cfg = json.load(open(CFG_PATH, encoding="utf-8"))
    led = [r for r in _csv(PM / "ledger.csv") if r["date"] <= sig_date]
    ledger_row = led[-1] if led else None
    oc = OO.outcomes(OO.submitted_orders(str(PM / "log.txt"), "momentum"), OO.booked_by_ref(str(PM / "ib_fills.csv")),
                     OO.read_status_ledger(str(STATUS_DIR / "status_ledger.csv")), OO.load_ack(str(STATUS_DIR / "acknowledged.json")),
                     now=now, fb=OO.read_fb_ledger(str(STATUS_DIR / "fallback_ledger.csv")))
    snap_p = PM / "ib_positions_latest.json"
    snap = json.load(open(snap_p, encoding="utf-8")) if snap_p.is_file() else None
    fb_rows = _csv(STATUS_DIR / "fallback_ledger.csv")
    return sig, prev, orders, fills, cfg, ledger_row, oc, snap, session_of(sig_date, orders), fb_rows


# ------------------------------------------------------------------ 自测（纯假数据）
def self_test():
    bad = []

    def ck(name, cond):
        print(("PASS " if cond else "FAIL ") + name)
        if not cond: bad.append(name)

    def F(tool, tk, side, q, d, t="09:30:01", ot="open", px=100.0):
        return dict(exec_id=f"{tk}{d}{side}", time_toronto=f"{d}T{t}-05:00", trade_date=d, tool=tool, order_ref=f"rsi-mom-{tool.lower()}-x-{tk}-{side}",
                    ticker=tk, side=side, shares=str(q), price=str(px), commission="1", order_type=ot)

    def O(tool, tk, side, q, sd, oid="1", skip=""):
        return dict(logged_at=f"2026-12-15T09:05:00-05:00", mode="live-paper", signal_date=sd, tool=tool, ticker=tk, side=side, qty=str(q), skip=skip, order_id=oid, why="")

    cfg = {"missed_entry_max_age": 3, "pause_new_opens": {"T2": "暂停新开仓（t890u）"}}
    led = {"date": "2026-12-14", "T1_nav": "20000", "T2_nav": "20000", "T3_nav": "20000", "brake": "0", "killed": "False", "flags": ""}
    px = {"AAA": 100.0, "BBB": 100.0, "CCC": 100.0, "DDD": 100.0, "EEE": 100.0, "FFF": 100.0}
    prev = {"signal_date": "2026-12-11", "tools": {"T1": {"targets": [{"ticker": "ZZZ", "action": "sell", "w": 0}]}, "T2": {"targets": []}, "T3": {"targets": []}}}

    def SIG(t1, t2=(), t3=()):
        return {"signal_date": "2026-12-14", "px": px, "tools": {"T1": {"targets": list(t1)}, "T2": {"targets": list(t2)}, "T3": {"targets": list(t3)}}}

    fills = [F("T1", "AAA", "BUY", 10, "2026-12-10"), F("T1", "BBB", "BUY", 10, "2026-12-10"), F("T1", "OLD", "BUY", 5, "2026-12-10")]
    # 1) 全部对上：AAA 卖、BBB 持有、CCC 新开仓有买单、OLD 不在虚拟盘有卖单 → 0
    s = SIG([{"ticker": "AAA", "action": "sell", "w": 0}, {"ticker": "BBB", "action": "hold", "w": .05, "age": 5, "entry_adj": 100, "stop_ratio": .95},
             {"ticker": "CCC", "action": "new", "w": .05}])
    orders = [O("T1", "AAA", "SELL", 10, "2026-12-14"), O("T1", "CCC", "BUY", 10, "2026-12-14"), O("T1", "OLD", "SELL", 5, "2026-12-14")]
    r = evaluate(s, prev, orders, fills, cfg, led, [], None, "2026-12-15", "morning")
    ck("1 全部对上 → 退出码 0", r["exit_code"] == 0)
    # 2) 漏卖单 + 漏买单 + 虚拟盘已不持有没卖 → FAIL ×3
    r = evaluate(s, prev, [], fills, cfg, led, [], None, "2026-12-15", "morning")
    f = {(i["ticker"]) for i in r["fail"]}
    ck("2 漏卖 AAA / 漏买 CCC / OLD 没卖 → 3 项 FAIL", f == {"AAA", "CCC", "OLD"} and r["exit_code"] == 2)
    # 3) 合规不做：T2 暂停新开仓、T1 持有 5 天 > 3 不追、T4 空头红线
    s3 = SIG([{"ticker": "DDD", "action": "hold", "w": .05, "age": 5}], t2=[{"ticker": "EEE", "action": "new", "w": .05}])
    o3 = [O("T4", "FXE", "SELL", 40, "2026-12-14", oid="", skip="⚠ T4 空头超界，不下单：空头名义额 …")]
    r = evaluate(s3, prev, o3, [], cfg, led, [], None, "2026-12-15", "morning")
    comp = {i["ticker"] for i in r["items"] if i["level"] == "COMPLIANT"}
    ck("3 暂停 / 不追 / T4 红线都算合规、不判失败", comp == {"DDD", "EEE", "FXE"} and r["exit_code"] == 0)
    # 4) 持有 2 天、没暂停、模拟盘 0 股、没买单 → 漏单 FAIL
    r = evaluate(SIG([{"ticker": "FFF", "action": "hold", "w": .05, "age": 2}]), prev, [], [], cfg, led, [], None, "2026-12-15", "morning")
    ck("4 年龄 ≤3 没补仓 → FAIL", [i["ticker"] for i in r["fail"]] == ["FFF"])
    # 5) 交单失败（order_id=FAILED、没有原因）→ FAIL
    r = evaluate(SIG([{"ticker": "CCC", "action": "new", "w": .05}]), prev, [O("T1", "CCC", "BUY", 10, "2026-12-14", oid="FAILED")], [], cfg, led, [], None, "2026-12-15", "morning")
    ck("5 交单失败 → FAIL", any(i["check"] == "A" and "交单失败" in i["msg"] for i in r["fail"]))
    # 6) 信号自洽：前一天 ZZZ sell，今天 ZZZ 仍 hold → FAIL（lastv 误卖特征）
    r = evaluate(SIG([{"ticker": "ZZZ", "action": "hold", "w": .05, "age": 6}]), prev, [], [F("T1", "ZZZ", "BUY", 1, "2026-12-01")], cfg, led, [], None, "2026-12-15", "morning")
    ck("6 昨天 sell 今天还在 → E FAIL", any(i["check"] == "E" for i in r["fail"]))
    # 7) 成交闭环：没成交没兜底 → FAIL；兜底补成 → OK
    oc = [dict(session="2026-12-15", outcome="NO_FILL", acknowledged=False, ref="rsi-mom-t1", ticker="CCC", side="BUY", qty=10, order_id="9", ib_status="Cancelled", fb_decision="", fb_reason=""),
          dict(session="2026-12-15", outcome="FILLED_BY_FALLBACK", acknowledged=False, ref="rsi-mom-t2", ticker="HPE", side="BUY", qty=55, order_id="8", ib_status="Cancelled", fb_decision="SUBMIT", fb_reason="")]
    r = evaluate(s, prev, orders, fills, cfg, led, oc, None, "2026-12-15", "evening")
    ck("7 没成交没兜底 → B FAIL；兜底补成 → B OK", [i["ticker"] for i in r["fail"] if i["check"] == "B"] == ["CCC"]
       and any(i["check"] == "B" and i["level"] == "OK" and i["ticker"] == "HPE" for i in r["items"]))
    # 7b) 9:45 阶段：按兜底账本判定；兜底交单失败 → FAIL；兜底漏查一张 → FAIL；全查过 → OK
    oc2 = [dict(session="2026-12-15", outcome="PENDING", ref="rsi-mom-t1", ticker="CCC", side="BUY", qty=10, order_id="9", coid="rsi-mom-t1-x-CCC-BUY"),
           dict(session="2026-12-15", outcome="PENDING", ref="rsi-mom-t1", ticker="AAA", side="SELL", qty=10, order_id="7", coid="rsi-mom-t1-x-AAA-SELL")]
    fbr = [dict(session="2026-12-15", line="momentum", mode="live-paper", orig_order_id="9", ref="rsi-mom-t1", ticker="CCC", side="BUY", planned_qty="10", decision="SUBMIT_FAILED", reason="IB 拒绝")]
    r = evaluate(s, prev, orders, fills, cfg, led, oc2, None, "2026-12-15", "fallback", fbr)
    ck("7b 兜底交单失败 + 兜底漏查 AAA → 2 项 B FAIL", sorted(i["ticker"] for i in r["fail"] if i["check"] == "B") == ["AAA", "CCC"])
    fbr2 = [dict(fbr[0], decision="SKIP_IB_FILLED", reason="原单已足额成交"), dict(fbr[0], orig_order_id="7", ticker="AAA", decision="SKIP_IB_FILLED")]
    r = evaluate(s, prev, orders, fills, cfg, led, oc2, None, "2026-12-15", "fallback", fbr2)
    ck("7c 兜底逐张查过、都已成交 → 退出码 0", r["exit_code"] == 0 and any(i["check"] == "B" and i["level"] == "OK" for i in r["items"]))
    # 8) 账本 vs IB：对不上 → FAIL；快照过期 → WARN 不比
    snap = {"taken_at": "2026-12-10T16:30:00-05:00", "positions": {"AAA": 10.0, "BBB": 7.0}}
    r = evaluate(s, prev, orders, fills, cfg, led, [], snap, "2026-12-15", "evening")
    ck("8a 账本 BBB 10 vs IB 7 → C FAIL", [i["ticker"] for i in r["fail"] if i["check"] == "C"] == ["BBB"])
    r = evaluate(s, prev, orders, fills, cfg, led, [], dict(snap, taken_at="2026-12-09T16:30:00-05:00"), "2026-12-15", "evening")
    ck("8b 快照早于最后成交 → WARN、不判失败", not any(i["check"] == "C" for i in r["fail"]) and any(i["check"] == "C" and "过期" in i["msg"] for i in r["items"]))
    # 9) 止损口径（t1070u）：IB 成本 120 × 0.95 = 114 vs 虚拟 100 × 0.95 = 95 → 实际挂 95，不报 WARN
    f9 = [F("T1", "BBB", "BUY", 10, "2026-12-10", px=120.0)]
    s9 = SIG([{"ticker": "BBB", "action": "hold", "w": .05, "age": 5, "entry_adj": 100.0, "stop_ratio": .95}]); s9["px"] = dict(px, BBB=130.0)
    r = evaluate(s9, prev, [], f9, cfg, led, [], None, "2026-12-15", "morning")
    ck("9 t1070u：IB 成本更高时止损也按虚拟盘绝对价，不报 S WARN，退出码 0", not any(i["check"] == "S" for i in r["items"]) and r["exit_code"] == 0)
    # 9b 与 mom_ib.want_stops 一致：IB 成本止损 114 ≥ 收盘 110 → 实际挂虚拟绝对价 95，不报 WARN
    s9b = dict(s9, px=dict(px, BBB=110.0))
    r = evaluate(s9b, prev, [], f9, cfg, led, [], None, "2026-12-15", "morning")
    ck("9b 成本止损 ≥ 收盘时按虚拟绝对价，不报 S WARN", not any(i["check"] == "S" for i in r["items"]))
    print(f"\ncheck_exec_parity 自测：失败 {len(bad)} 项：{bad}")
    return 1 if bad else 0


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--signal-date"); ap.add_argument("--stage", default="manual", choices=["morning", "fallback", "evening", "manual"])
    ap.add_argument("--now"); ap.add_argument("--no-write", action="store_true"); ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args(argv)
    if a.self_test:
        return self_test()
    now = datetime.fromisoformat(a.now).astimezone(TOR) if a.now else datetime.now(TOR)
    try:
        sig, prev, orders, fills, cfg, led, oc, snap, session, fb_rows = load_real(a.signal_date, now)
    except (FileNotFoundError, ValueError) as e:
        print(f"⚠ 执行闭环检查没法跑：{e}"); return 3
    res = evaluate(sig, prev, orders, fills, cfg, led, oc, snap, session, a.stage, fb_rows)
    md = render(res)
    print(md)
    if not a.no_write:
        OUTDIR.mkdir(parents=True, exist_ok=True)
        for name in (f"{res['signal_date']}_{a.stage}", "latest"):
            (OUTDIR / f"{name}.md").write_text(md, encoding="utf-8")
            (OUTDIR / f"{name}.json").write_text(json.dumps(res, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    for i in res["fail"]:
        print(f"⚠ 未解释偏离 [{i['check']}] {i['tool']} {i['ticker']}：{i['msg']}")
    return res["exit_code"]


if __name__ == "__main__":
    sys.exit(main())
