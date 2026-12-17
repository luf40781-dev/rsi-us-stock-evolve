#!/usr/bin/env python
"""动量线开盘前偏离预检（t1070u，2026-12-13；同类错误第二次 → 固化成脚本，t940u 第 3 条）。

只读、离线：不连 IB、不登录、不下单、不改任何账本/状态。在 run_momentum_ib.sh morning 交开盘单「之前」自动跑：
  1. 用最新信号文件（plans/signals_*.json）+ 本地子账本（ib_fills.csv）按 mom_ib.build_plan 算出今天开盘要下的单；
  2. 算「开盘后预计」每个股票工具（T1–T3）虚拟盘 vs 模拟盘的偏离率（偏离额 = Σ|模拟盘金额 − 虚拟目标金额|，同 virtual_vs_live.py）；
  3. 虚拟盘持有、开盘后模拟盘仍缺的每只票，按 stock_targets 给出的原因分类：
       PAUSE   T2/T3 暂停新开仓（宪法 v2.75 第 9 节，t890u）
       MAX_AGE 超过 missed_entry_max_age=3 天「错过入场不追」（宪法参数）
       BRAKE   T5 刹车 / 红线
       CAP     总仓位上限缩小
       UNEXPLAINED 没有任何规则原因 → 执行程序漏单（bug）
  4. 止损口径硬检查：mom_ib.want_stops 给出的 GTC 止损价必须等于虚拟盘绝对止损价（虚拟入场 × 比例），不等 → 代码回退。
退出码：0 正常；2 有 UNEXPLAINED 缺票或止损口径不一致（执行 bug，⚠ 报警）；3 偏离超线但全部是规则内原因（⚠ 报警 + 列出需用户决定的选项和金额）。
退出码只打印、不改变交易退出码（不会挡住开盘单）。报告：results/paper_momentum/preopen_check/<信号日>.md / .json / latest.*

用法：
  preopen_deviation_check.py [--signals PATH] [--no-write]
  preopen_deviation_check.py --self-test
"""
from __future__ import annotations
import argparse, copy, csv, glob, json, math, os, sys
from types import SimpleNamespace

ROOT = os.environ.get("RSI_ROOT", os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE); sys.path.insert(0, f"{ROOT}/tools/ib")
OUTDIR = f"{ROOT}/results/paper_momentum/preopen_check"
ALARM_GAP = 0.15
ALARM_MISSING = 3
STK = ("T1", "T2", "T3")


def classify(why):
    w = why or ""
    if "暂停" in w: return "PAUSE"
    if "错过入场" in w or "不追" in w: return "MAX_AGE"
    if "刹车" in w or "红线" in w: return "BRAKE"
    if "总仓位上限" in w or "硬顶" in w or "毛敞口" in w: return "CAP"
    return "UNEXPLAINED"


CLS_CN = {"PAUSE": "T2/T3 暂停新开仓（宪法 v2.75 第 9 节 t890u）", "MAX_AGE": "超过 3 天不追（宪法 missed_entry_max_age=3）",
          "BRAKE": "刹车/红线", "CAP": "总仓位上限/硬顶", "UNEXPLAINED": "没有规则原因 = 执行程序漏单"}


def virtual_usd(sig_tool, nav):
    """开盘后的虚拟盘：hold/trim/new 按 w，add 再加 w。"""
    v = {}
    for x in sig_tool["targets"]:
        if x["action"] in ("hold", "trim", "new", "add"):
            v[x["ticker"]] = v.get(x["ticker"], 0.0) + x["w"] * nav
    return v


def project(sig, books_shares, navs, plan, whys, px, stops, last_exit=None):
    """纯函数（自测用）：books_shares {tool:{t:q}}；plan [{tool,ticker,target,skip}]；whys {tool:{t:why}}；stops = want_stops 输出。"""
    res = {"tools": {}, "alarms": [], "bugs": [], "options": [], "stop_issues": [], "stop_changes": []}
    for tool in STK:
        held = dict(books_shares.get(tool, {}))
        after = dict(held)
        for od in plan:
            if od["tool"] == tool and not od.get("skip"):
                after[od["ticker"]] = od["target"]
        nav = navs[tool]
        st = sig["tools"][tool]
        virt_now = {x["ticker"]: x["w"] * nav for x in st["targets"] if x["action"] in ("hold", "trim")}
        virt_after = virtual_usd(st, nav)

        def gap(live, virt):
            return sum(abs(live.get(n, 0) * (px.get(n) or 0) - virt.get(n, 0.0)) for n in set(live) | set(virt))
        live_now = {t: q for t, q in held.items() if q}
        live_after = {t: q for t, q in after.items() if q}
        g0, g1 = gap(live_now, virt_now), gap(live_after, virt_after)
        missing = [n for n in virt_after if n not in live_after]
        mrows = []
        for n in missing:
            why = whys.get(tool, {}).get(n, "")
            skipped = next((od.get("skip") for od in plan if od["tool"] == tool and od["ticker"] == n and od.get("skip")), None)
            cls = classify(why) if not skipped else "UNEXPLAINED"
            x = next((y for y in st["targets"] if y["ticker"] == n), {})
            p = px.get(n) or 0
            sh = int(math.floor(x.get("w", 0) * nav / p)) if p else 0
            row = dict(ticker=n, cls=cls, why=why + (f"；订单被跳过：{skipped}" if skipped else ""), age=x.get("age"), shares=sh,
                       usd=round(sh * p, 2), last_exit=(last_exit or {}).get((tool, n)))
            mrows.append(row)
            if cls == "UNEXPLAINED":
                res["bugs"].append(f"{tool} {n}：虚拟盘持有，开盘后模拟盘仍缺，原因「{row['why'] or '无'}」没有对应规则 → 执行漏单")
            else:
                res["options"].append(dict(tool=tool, **row))
        info = dict(nav=round(nav, 2), gap_now=round(g0, 2), rate_now=round(g0 / nav, 4) if nav else 0, gap_after=round(g1, 2),
                    rate_after=round(g1 / nav, 4) if nav else 0, missing_after=mrows, n_virtual=len(virt_after), n_live_after=len(live_after),
                    orders=[dict(ticker=od["ticker"], side=od.get("side"), qty=od.get("qty"), target=od["target"], why=od.get("why"), skip=od.get("skip"))
                            for od in plan if od["tool"] == tool])
        res["tools"][tool] = info
        if info["rate_after"] > ALARM_GAP or len(missing) >= ALARM_MISSING:
            res["alarms"].append(f"{tool} 开盘后预计偏离率 {info['rate_after']:.1%}（报警线 {ALARM_GAP:.0%}），缺 {len(missing)} 只：{'、'.join(missing) or '无'}")
    for w in stops:
        if w.get("v_px") is not None and abs(w["px"] - w["v_px"]) > 0.011:
            res["stop_issues"].append(f"{w['tool']} {w['ticker']} 计划止损 {w['px']} ≠ 虚拟盘绝对止损 {w['v_px']}（代码回退到 IB 成本口径？）")
        if w.get("v_px") is not None and w.get("ib_px") is not None and abs(w["ib_px"] - w["v_px"]) > 0.011:
            last = w.get("last")
            old_eff = w["ib_px"] if (not last or w["ib_px"] < last) else w["v_px"]   # 12/08 旧补丁：成本止损 ≥ 收盘时已改挂虚拟绝对价
            if abs(old_eff - w["px"]) > 0.011:
                res["stop_changes"].append(dict(tool=w["tool"], ticker=w["ticker"], qty=w["qty"], old=old_eff, new=w["px"], last=last,
                                                cushion_old=(last / old_eff - 1) if last else None))
    res["exit_code"] = 2 if (res["bugs"] or res["stop_issues"]) else (3 if res["alarms"] else 0)
    return res


def last_exits(fills_rows):
    out = {}
    for r in fills_rows:
        if r.get("side") == "SELL" and r.get("tool") in STK:
            kind = "GTC 保护止损" if r.get("order_type") == "stop" else "开盘单"
            out[(r["tool"], r["ticker"])] = f"{r['trade_date']} {kind}卖 {float(r['shares']):g} @ {r['price']}（{r['order_ref']}）"
    return out


def load_real(sig_path=None):
    import mom_ib as M
    if not sig_path:
        sig_path = sorted(glob.glob(f"{M.OUT}/plans/signals_*.json"))[-1]
    sig = json.load(open(sig_path, encoding="utf-8"))
    M.get_signals = lambda args, state, t6_live=False: copy.deepcopy(sig)   # 不下载、不写信号文件
    M.log = lambda msg: None                                                 # 预检不写 log.txt
    state = copy.deepcopy(M.jload(M.STATE, {}))
    as_of = M.order_session_date()
    books = M.books_from(M.read_fills(), M.read_transfers(), as_of=as_of)
    args = SimpleNamespace(offline_data=True, live_paper=False)
    s2, px, plan, meta = M.build_plan(args, state, books, [], persist=False, persist_lock=False, as_of=as_of)
    whys = {}
    for tool in STK:
        b = books[tool]
        _, why = M.stock_targets(tool, s2, b, M.nav(b, px), px, meta["brake"], meta["halve_now"], [], t6_live=meta.get("t6_live"), red=False, as_of=as_of)
        whys[tool] = why
    navs = {t: M.nav(books[t], px) for t in STK}
    shares = {t: {k: int(round(p["shares"])) for k, p in books[t]["pos"].items()} for t in STK}
    stops = M.want_stops(books, sig, px)
    fills_rows = list(csv.DictReader(open(f"{M.OUT}/ib_fills.csv", encoding="utf-8")))
    res = project(sig, shares, navs, plan, whys, px, stops, last_exits(fills_rows))
    res.update(signal_date=sig["signal_date"], session=str(as_of), signals_file=os.path.relpath(sig_path, ROOT), version=meta.get("version"))
    return res


def render(res):
    L = [f"# 动量线开盘前偏离预检（信号日 {res.get('signal_date')}，开盘日 {res.get('session')}）", "",
         "只读、离线，不连 IB、不下单。开盘后预计 = 今天开盘单全部成交后的模拟盘 vs 开盘后的宪法虚拟盘（含今天新开）。报警线：偏离率 > 15% 或缺 ≥3 只。", "",
         "| 工具 | 工具净值 | 现在偏离率 | 开盘后预计偏离率 | 开盘后仍缺 |", "|---|---:|---:|---:|---|"]
    for t, i in res["tools"].items():
        L.append(f"| {t} | \u0024{i['nav']:,.2f} | {i['rate_now']:.1%} | {i['rate_after']:.1%} | {'、'.join(m['ticker'] for m in i['missing_after']) or '—'} |")
    L += ["", "## 今天开盘单（计划）", "", "| 工具 | 代码 | 方向 | 股数 | 目标 | 原因 | 跳过 |", "|---|---|---|---:|---:|---|---|"]
    for t, i in res["tools"].items():
        for o in i["orders"]:
            L.append(f"| {t} | {o['ticker']} | {o['side']} | {o['qty']} | {o['target']} | {o['why']} | {o['skip'] or ''} |")
    L += ["", "## 开盘后仍缺的票：原因", "", "| 工具 | 代码 | 原因分类 | 程序原话 | 上次模拟盘卖出 | 若补齐：股数 / 约金额 |", "|---|---|---|---|---|---:|"]
    for t, i in res["tools"].items():
        for m in i["missing_after"]:
            L.append(f"| {t} | {m['ticker']} | {CLS_CN[m['cls']]} | {m['why']} | {m['last_exit'] or '—'} | {m['shares']} 股 / \u0024{m['usd']:,.0f} |")
    if res["stop_changes"]:
        L += ["", "## 止损口径：按虚拟盘绝对止损价（t1070u）", "", "| 工具 | 代码 | 股数 | 旧口径实际止损（IB 成本×比例） | 新止损（虚拟盘绝对价） | 最新收盘 | 旧止损离收盘 |", "|---|---|---:|---:|---:|---:|---:|"]
        for c in res["stop_changes"]:
            last = f"{c['last']:.2f}" if c.get("last") else "—"
            cu = f"{c['cushion_old']:.1%}" if c.get("cushion_old") is not None else "—"
            L.append(f"| {c['tool']} | {c['ticker']} | {c['qty']} | {c['old']} | {c['new']} | {last} | {cu} |")
    L += [""]
    for b in res["bugs"]: L.append(f"⚠ 执行漏单：{b}")
    for s in res["stop_issues"]: L.append(f"⚠ 止损口径不一致：{s}")
    for a in res["alarms"]: L.append(f"⚠ 偏离超线：{a}")
    if res["options"]:
        tot = sum(o["usd"] for o in res["options"])
        L.append(f"⚠ 规则内缺口 {len(res['options'])} 只、补齐约 \u0024{tot:,.0f}：要补只能由用户改规则/批准一次性对齐（暂停 → C257 情境重测；3 天不追 → 一次性对齐例外），程序不自动追单。")
    concl = {0: "正常", 2: "有执行 bug（漏单或止损口径不一致），需要当天修", 3: "偏离超线，但缺口全部是规则内原因（需用户决定）"}[res["exit_code"]]
    L.append(f"**结论：退出码 {res['exit_code']}，{concl}**")
    return "\n".join(L) + "\n"


def self_test():
    bad = []

    def ck(n, c):
        print(("PASS " if c else "FAIL ") + n)
        if not c: bad.append(n)
    T = lambda tg: {"targets": tg}
    sig = {"tools": {"T1": T([{"ticker": "AAA", "action": "hold", "w": .5, "age": 1}, {"ticker": "BBB", "action": "hold", "w": .5, "age": 9}]),
                     "T2": T([{"ticker": "CCC", "action": "hold", "w": .5, "age": 9}]),
                     "T3": T([{"ticker": "DDD", "action": "new", "w": .5}])}}
    px = {"AAA": 10.0, "BBB": 10.0, "CCC": 10.0, "DDD": 10.0}
    navs = {"T1": 1000.0, "T2": 1000.0, "T3": 1000.0}
    shares = {"T1": {"AAA": 50}, "T2": {}, "T3": {}}
    plan = [dict(tool="T3", ticker="DDD", side="BUY", qty=50, target=50, why="新开仓", skip=None)]
    whys = {"T1": {"AAA": "持有", "BBB": "虚拟盘持有但已错过入场，不追"}, "T2": {"CCC": "暂停新开仓，待情境重测：虚拟盘持有但不补仓"}, "T3": {"DDD": "新开仓"}}
    r = project(sig, shares, navs, plan, whys, px, [])
    ck("1 规则内缺口（3 天不追 / 暂停）→ 退出码 3、不算 bug", r["exit_code"] == 3 and not r["bugs"] and {o["cls"] for o in r["options"]} == {"MAX_AGE", "PAUSE"})
    ck("2 新开仓按计划成交后 T3 开盘后偏离 0", r["tools"]["T3"]["rate_after"] == 0 and r["tools"]["T3"]["rate_now"] == 0)
    ck("3 T1 缺 BBB → 预计偏离率 50%", abs(r["tools"]["T1"]["rate_after"] - 0.5) < 1e-9)
    ck("3b 补齐股数 = floor(w×净值/价)", next(o for o in r["options"] if o["ticker"] == "BBB")["shares"] == 50)
    whys2 = copy.deepcopy(whys); whys2["T1"]["BBB"] = "补仓（虚拟盘 1 天前买入）"
    r = project(sig, shares, navs, plan, whys2, px, [])
    ck("4 有补仓原因但计划没下单 → UNEXPLAINED、退出码 2", r["exit_code"] == 2 and any("BBB" in b for b in r["bugs"]))
    plan5 = plan + [dict(tool="T1", ticker="BBB", side="BUY", qty=50, target=50, why="补仓", skip="美元不够")]
    r = project(sig, shares, navs, plan5, whys2, px, [])
    ck("5 补仓单被跳过（美元不够）→ 仍判缺、退出码 2", r["exit_code"] == 2)
    stops = [dict(tool="T1", ticker="AAA", qty=50, px=9.5, v_px=9.5, ib_px=9.8, last=10.0)]
    r = project(sig, shares, navs, plan, whys, px, stops)
    ck("6 止损 = 虚拟绝对价 → 无口径问题，列出改价", not r["stop_issues"] and r["stop_changes"] and r["stop_changes"][0]["new"] == 9.5)
    stops_bad = [dict(tool="T1", ticker="AAA", qty=50, px=11.0, v_px=9.5, ib_px=11.0, last=10.0)]
    r = project(sig, shares, navs, plan, whys, px, stops_bad)
    ck("7 止损退回 IB 成本口径 → 退出码 2", r["exit_code"] == 2 and r["stop_issues"])
    sig8 = copy.deepcopy(sig); sig8["tools"]["T1"]["targets"] = sig8["tools"]["T1"]["targets"][:1]; sig8["tools"]["T2"]["targets"] = []
    r = project(sig8, {"T1": {"AAA": 50}, "T2": {}, "T3": {}}, navs, plan, whys, px, [])
    ck("8 全部对齐 → 退出码 0", r["exit_code"] == 0)
    ck("9 原因分类", classify("刹车 30% / 50% 红线：清仓") == "BRAKE" and classify("x（总仓位上限，按 0.5 缩小）") == "CAP" and classify("") == "UNEXPLAINED")
    import mom_ib as M
    books = {t: {"pos": {}} for t in M.STK_TOOLS}
    books["T1"]["pos"]["ZZZ"] = {"shares": 3, "avg": 301.5}
    s = {"tools": {t: {"targets": [], "stop_pct": 0.05} for t in M.STK_TOOLS}}
    s["tools"]["T1"]["targets"] = [{"ticker": "ZZZ", "action": "hold", "w": .05, "age": 12, "entry_adj": 260.19, "stop_ratio": 1.002}]
    w = M.want_stops(books, s, {"ZZZ": 305.0})
    ck("10 want_stops：BIIB 情形 IB 成本 301.50 → 止损 260.71（虚拟绝对价），不是 302.10", bool(w) and w[0]["px"] == 260.71 and w[0]["ib_px"] == 302.10)
    s["tools"]["T1"]["targets"] = [{"ticker": "ZZZ", "action": "new", "w": .05, "stop_ratio": 0.97}]
    w = M.want_stops(books, s, {"ZZZ": 305.0})
    ck("11 want_stops：虚拟盘没有入场价（当天新开）→ 退回 IB 成本 × 比例", bool(w) and w[0]["px"] == round(301.5 * 0.97, 2) and w[0]["v_px"] is None)
    print(f"\n开盘前偏离预检自测：失败 {len(bad)} 项：{bad}")
    return 1 if bad else 0


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--signals"); ap.add_argument("--no-write", action="store_true"); ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args(argv)
    if a.self_test:
        return self_test()
    res = load_real(a.signals)
    md = render(res)
    print(md)
    if not a.no_write:
        os.makedirs(OUTDIR, exist_ok=True)
        for name in (res["signal_date"], "latest"):
            open(f"{OUTDIR}/{name}.md", "w", encoding="utf-8").write(md)
            json.dump(res, open(f"{OUTDIR}/{name}.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1, default=str)
    return res["exit_code"]


if __name__ == "__main__":
    sys.exit(main())
