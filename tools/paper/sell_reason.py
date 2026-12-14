#!/usr/bin/env python3
"""把每一笔模拟盘卖出对上规则名。查不到就大声失败，禁止静默写成「未知」。

查找顺序（都是已有日志/账本，不下单、不连 IB）：
  1. 成交 order_ref（rsi-mom-t3-YYYYMMDD-TICKER-SELL）解析出工具和信号日
  2. results/paper_momentum/orders_log.csv 的 why
  3. plans/signals_{信号日}.json 里该标的 exit_reason（若 signals.py 已写入）
  4. plans/sell_reasons_{信号日}.json 或离线复现 explain_exits
  5. T4：orders_log 的「周调仓 …」就是规则名
  6. 稳健线：results/paper/trades.csv 的 reason，及其它已记录字段

用法：
  python3 tools/paper/sell_reason.py --date 2026-12-03
  python3 tools/paper/sell_reason.py --check-draft results/paper/presend/2026-12-03_evening.md
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
MOM = REPO / "results" / "paper_momentum"
PAPER = REPO / "results" / "paper"
ORDERS = MOM / "orders_log.csv"
TRADES = PAPER / "trades.csv"

# 用户 t785u：未先查日志不得打印「未知」
FORBIDDEN = (
    "未知",
    "请知悉是「未知」",
    "卖出原因的规则名称本次未从日志取到",
)
REF_RE = re.compile(
    r"^rsi-mom-t([1-6])-(\d{8})-([A-Za-z0-9.\-]+?)-(SELL|BUY|COVER)(?:-FB)?$",   # t832s4992：9:45 兜底单 cOID 末尾加 -FB
    re.I,
)
STOP_REF_RE = re.compile(r"^rsi-mom-t([1-6])-stop-([A-Za-z0-9.\-]+?)-(\d+)-(\d{8,14})(?:-FB)?$", re.I)
SOURCES = (
    "results/paper_momentum/ib_fills.csv 的 order_ref",
    "results/paper_momentum/orders_log.csv 的 why",
    "results/paper_momentum/plans/signals_<信号日>.json 的 exit_reason",
    "results/paper_momentum/plans/sell_reasons_<信号日>.json 或 tools/paper_momentum/explain_exits.py 离线复现",
    "results/paper/trades.csv 的 reason（稳健线）",
)


def parse_mom_ref(order_ref: str) -> dict | None:
    m = REF_RE.match((order_ref or "").strip())
    if not m:
        return None
    ymd = m.group(2)
    return {
        "tool": f"T{m.group(1)}",
        "signal_date": f"{ymd[:4]}-{ymd[4:6]}-{ymd[6:8]}",
        "ticker": m.group(3).upper(),
        "side": m.group(4).upper(),
    }


def _read_orders() -> list[dict]:
    if not ORDERS.exists():
        return []
    with ORDERS.open(encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def _read_robust_trades() -> list[dict]:
    if not TRADES.exists():
        return []
    with TRADES.open(encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def orders_why(ticker: str, tool: str | None, signal_date: str | None, trade_date: str | None) -> list[str]:
    hits = []
    for r in _read_orders():
        if (r.get("ticker") or "").upper() != (ticker or "").upper():
            continue
        if (r.get("side") or "").upper() != "SELL":
            continue
        if tool and (r.get("tool") or "") != tool:
            continue
        if signal_date and (r.get("signal_date") or "") != signal_date:
            continue
        if trade_date and not (
            (r.get("logged_at") or "").startswith(trade_date)
            or (r.get("signal_date") or "") == trade_date
        ):
            # 开盘卖出的 logged_at 通常就是成交日
            if not (r.get("logged_at") or "").startswith(trade_date):
                continue
        why = (r.get("why") or "").strip()
        if why:
            hits.append(why)
    return hits


def plan_exit_reason(signal_date: str, ticker: str, tool: str) -> str | None:
    p = MOM / "plans" / f"signals_{signal_date}.json"
    if not p.exists():
        return None
    data = json.loads(p.read_text(encoding="utf-8"))
    targets = ((data.get("tools") or {}).get(tool) or {}).get("targets") or []
    for x in targets:
        if (x.get("ticker") or "").upper() == ticker.upper() and x.get("action") == "sell":
            r = (x.get("exit_reason") or "").strip()
            if r:
                return r
    return None


def explain_reason(signal_date: str, ticker: str, tool: str) -> dict | None:
    sys.path.insert(0, str(REPO / "tools" / "paper_momentum"))
    import explain_exits as ex  # noqa: WPS433

    info = ex.reason_for(signal_date, tool, ticker, compute_if_missing=True)
    return info


# 2026-12-08 roa263：止损比例查找。优先 signals 里该票的 stop_ratio，其次偏离表「缺仓原因」，最后宪法默认值。
DEFAULT_STOP_RATIO = {"T1": 0.95, "T2": 0.93, "T3": 0.92}  # 与 plans/signals_*.json 里 BBY/SLS/A 的 stop_ratio 一致


def stop_ratio_for(tool: str, ticker: str, trade_date: str | None) -> tuple[float | None, str]:
    plans = sorted((MOM / "plans").glob("signals_*.json"), reverse=True)
    for p in plans:
        day = p.stem.replace("signals_", "")
        if trade_date and day > trade_date:
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        for x in ((data.get("tools") or {}).get(tool) or {}).get("targets") or []:
            if (x.get("ticker") or "").upper() == ticker and x.get("stop_ratio"):
                return float(x["stop_ratio"]), f"{p.name} stop_ratio"
    dev = MOM / "deviation" / f"{trade_date}.md" if trade_date else None
    if dev and dev.exists():
        for line in dev.read_text(encoding="utf-8").splitlines():
            if line.startswith("|") and f"| {tool} | {ticker} |" in line:
                m = re.search(r"IB 成本 [\d.]+ × ([\d.]+)", line)
                if m:
                    return float(m.group(1)), f"deviation/{trade_date}.md 缺仓原因"
    if tool in DEFAULT_STOP_RATIO:
        return DEFAULT_STOP_RATIO[tool], "宪法默认止损比例"
    return None, "未取到"


def lookup(fill: dict, compute: bool = True) -> dict:
    """fill 至少要有 ticker；动量线最好有 order_ref 或 tool+signal_date。"""
    tried: list[str] = []
    ticker = (fill.get("ticker") or "").upper()
    sleeve = fill.get("sleeve") or ""
    tool = fill.get("tool") or None
    order_ref = fill.get("order_ref") or ""
    trade_date = fill.get("trade_date") or fill.get("date") or ""
    signal_date = fill.get("signal_date") or None
    reasons: list[str] = []
    code = None

    # 2026-12-08 修复：GTC 保护止损单 cOID 形如 rsi-mom-t2-stop-SLS-162-20261204162041，REF_RE 不匹配
    stop_m = STOP_REF_RE.match((order_ref or "").strip())
    if stop_m:
        tool = tool or f"T{stop_m.group(1)}"
        ts = stop_m.group(4)
        placed = f"{ts[4:6]}/{ts[6:8]} {ts[8:10]}:{ts[10:12]}" if len(ts) >= 12 else ts
        ratio, ratio_src = stop_ratio_for(tool, stop_m.group(2).upper(), trade_date)
        pct = f"×{ratio:.2f}" if ratio is not None else "×（比例未取到）"
        reasons.append(f"{tool} GTC 保护止损（按 IB 成本 {pct}；{placed} 挂的止损单成交，ib_fills order_type=stop；比例来源：{ratio_src}）")
        tried.append("order_ref 止损单格式")
        tried.append("plans/signals stop_ratio / deviation 缺仓原因 / 默认止损比例")

    parsed = parse_mom_ref(order_ref)
    tried.append("order_ref")
    if parsed:
        tool = tool or parsed["tool"]
        signal_date = signal_date or parsed["signal_date"]
        ticker = ticker or parsed["ticker"]

    why_hits = orders_why(ticker, tool, signal_date, trade_date or None)
    tried.append("orders_log.csv")
    ib_why = why_hits[0] if why_hits else None

    if signal_date and tool and tool in {"T1", "T2", "T3"}:
        pr = plan_exit_reason(signal_date, ticker, tool)
        tried.append(f"signals_{signal_date}.json")
        if pr:
            reasons.append(pr)
            code = "plan"
        if compute and not pr:
            tried.append(f"explain_exits/{signal_date}")
            try:
                info = explain_reason(signal_date, ticker, tool)
            except Exception as exc:
                info = None
                reasons.append(f"explain_exits 失败：{type(exc).__name__}: {exc}")
                code = code or "explain_failed"
            if info and info.get("reason"):
                reasons.insert(0, info["reason"])
                code = info.get("code") or "explained"
    elif tool == "T4" or (parsed and parsed["tool"] == "T4"):
        tried.append("orders_log T4 周调仓")
        if ib_why:
            reasons.append(ib_why)
            code = "t4_rebalance"

    if sleeve in {"run8", "run6b"} or (not tool and sleeve not in {"momentum", ""}):
        tried.append("results/paper/trades.csv")
        for r in _read_robust_trades():
            if (r.get("ticker") or "").upper() != ticker:
                continue
            if (r.get("side") or "").upper() != "SELL":
                continue
            if trade_date and (r.get("date") or "") != trade_date:
                continue
            if sleeve and r.get("strategy") and r["strategy"] != sleeve:
                continue
            rr = (r.get("reason") or "").strip()
            if rr:
                reasons.append(f"{sleeve or r.get('strategy')}: {rr}")
                code = code or "robust_trade"

    if not reasons and ib_why:
        # 至少保住 orders_log 的 why，并标明这是 IB 镜像层用语，不是宪法规则名
        if ib_why.startswith("周调仓"):
            reasons.append(ib_why)
            code = "t4_rebalance"
        elif "已不持有" in ib_why:
            extra = ""
            if signal_date and tool:
                extra = f"；信号日 {signal_date} 虚拟盘已无此持仓，IB 按 {tool} 同步卖出"
            reasons.append(ib_why + extra)
            code = "sync_flat"
        else:
            reasons.append(f"{tool or sleeve or '动量线'}：{ib_why}（orders_log；未复现到更细的宪法规则名）")
            code = "ib_why_only"

    reason = reasons[0] if reasons else None
    ok = bool(reason) and not any(bad in (reason or "") for bad in FORBIDDEN if bad == "未知" and (reason or "") == "未知")
    # 「未知」作为整格或唯一内容才算违规；解释句子里不应出现
    if reason and any(tok in reason for tok in FORBIDDEN):
        ok = False
    if not reason:
        searched = "、".join(SOURCES)
        reason = f"取不到规则名（已查：{searched}；ticker={ticker} tool={tool} signal_date={signal_date} trade_date={trade_date} order_ref={order_ref}）"
        ok = False
        code = "missing"
    return {
        "ok": ok,
        "reason": reason,
        "code": code,
        "ticker": ticker,
        "tool": tool,
        "signal_date": signal_date,
        "ib_why": ib_why,
        "sources_tried": tried,
        "all_reasons": reasons,
    }


def lookup_required(fill: dict, compute: bool = True) -> str:
    rec = lookup(fill, compute=compute)
    if not rec["ok"]:
        raise RuntimeError(
            "卖出原因取数失败，禁止写成「未知」。"
            f" {rec['reason']} sources_tried={rec['sources_tried']}"
        )
    return rec["reason"]


UNKNOWN_FOOTNOTE_RE = re.compile(
    r"卖出原因的规则名称本次未从日志取到|请知悉是「未知」"
)
def _sells_block(text: str) -> str:
    """Only the sell table; ignore unknown stop prices in the holdings table."""
    m = re.search(r"(?:##\s*)?今日卖出逐笔[\s\S]*", text)
    if not m:
        return ""
    block = m.group(0)
    cut_marks = ["\n「暂估」", "\n**持仓", "\n持仓与止损", "\n## ", "\n| 线 | 股票"]
    cuts = [block.find(s) for s in cut_marks if block.find(s) >= 0]
    if cuts:
        block = block[: min(cuts)]
    out = []
    for line in block.splitlines():
        out.append(line)
        if "合计" in line and line.strip().startswith("|"):
            break
    return "\n".join(out)


def check_text(text: str) -> list[str]:
    """Fail if the report called a sell reason unknown or skipped the log lookup."""
    probs = []
    if UNKNOWN_FOOTNOTE_RE.search(text):
        probs.append("底稿把卖出原因写成「未从日志取到 / 未知」，必须先查 orders_log 和 explain_exits，不得这样写")
    block = _sells_block(text)
    data_rows = []
    for line in block.splitlines():
        if not line.strip().startswith("|"):
            continue
        if "合计" in line or "---" in line or "代码" in line or "买价" in line or "卖出原因" in line:
            continue
        if "当日无卖出" in line:
            continue
        data_rows.append(line)
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) >= 6 and cells[-1] in {"未知", "「未知」"}:
            probs.append("卖出表行把原因写成未知：" + line.strip())
    if data_rows and "卖出原因" not in block:
        probs.append("今日卖出逐笔表有成交，但缺少「卖出原因」列；必须跑 pnl_table 自动取规则名，不得省略，也不得写未知")
    return probs



def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", help="成交日 YYYY-MM-DD，打印当日卖出及规则名")
    ap.add_argument("--check-draft", help="检查汇报底稿不得写未知卖出原因")
    ap.add_argument("--no-compute", action="store_true")
    args = ap.parse_args()
    if args.check_draft:
        text = Path(args.check_draft).read_text(encoding="utf-8")
        probs = check_text(text)
        if probs:
            print("SELL-REASON FAIL")
            for p in probs:
                print(" ", p)
            return 1
        print("SELL-REASON DRAFT OK")
        return 0
    if not args.date:
        ap.error("需要 --date 或 --check-draft")
    # 读动量线 + 稳健线成交
    rows = []
    for path, sleeve_key, tool_key in (
        (MOM / "ib_fills.csv", None, "tool"),
        (PAPER / "ib_fills.csv", "sleeve", None),
    ):
        if not path.exists():
            continue
        with path.open(encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                if r.get("trade_date") != args.date or (r.get("side") or "").upper() != "SELL":
                    continue
                rec = dict(r)
                if tool_key:
                    rec["tool"] = r.get("tool")
                    rec["sleeve"] = rec.get("sleeve") or "momentum"
                rows.append(rec)
    if not rows:
        print(f"{args.date} 无卖出成交")
        return 0
    bad = 0
    for r in rows:
        rec = lookup(r, compute=not args.no_compute)
        mark = "OK" if rec["ok"] else "FAIL"
        if not rec["ok"]:
            bad += 1
        print(f"{mark} {rec['tool'] or r.get('sleeve')} {rec['ticker']} {rec['reason']}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
