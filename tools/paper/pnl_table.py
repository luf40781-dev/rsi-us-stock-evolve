#!/usr/bin/env python3
"""统一盈亏表（C149 / t767u）。

以后发给用户的模拟盘盈亏，都用同一张表，数字全部从源文件现算，不手写。

口径（只留这一套）：
  - 「当前净值」= results/paper/daily_summary.csv 当日 nav
  - 「今天赚/亏」= 当日 nav_change（相对前一交易日 nav）。
    非交易日（周末或 NYSE 全日休市）列名改为「最近交易日（MM/DD 周X）赚/亏」，
    表上方注明「今天休市，数据沿用 MM/DD 周X 收盘」；交易日列名不变。
  - 「11/30 起赚/亏」（10 天 +$1,000 目标，C78）= 当日净值 − 2026-11-27 收盘基线
    − 基线之后该线累计本金调整（transfer_in）。合计 = 当日合计净值 − $149,182.11。
    本金调整不算盈亏。窗口是 11/30–12/11，起点是 11/27 收盘。
  - 「开始以来赚/亏」= daily_summary 的 total_pnl（相对当前本金窗口），格子里写起算日
    （csv 的 spy_baseline_date）。
  - SPY 只作参照一行，不算成绩；不得把「比 SPY 亏得少」写成好消息（C74）。

源文件：
  - results/paper/daily_summary.csv
  - results/paper/goal_10d_baseline_2026-11-27.json
  - results/paper/ib_fills.csv、results/paper_momentum/ib_fills.csv（今日卖出逐笔）
  - results/paper_momentum/orders_log.csv、plans/signals_*.json、plans/sell_reasons_*.json（卖出原因规则名；取不到就大声失败，禁止写「未知」）
  - results/paper/data/SPY.csv.gz（参照行；缺当日收盘就写暂无，不编）
  - 账户暴露 / 持仓与止损距离 / 近日暴露时间线：见 tools/paper/exposure_table.py（C201）

用法：
  python3 tools/paper/pnl_table.py
  python3 tools/paper/pnl_table.py --date 2026-12-02
  python3 tools/paper/pnl_table.py --date 2026-12-05
  python3 tools/paper/pnl_table.py --date 2026-12-02 --write
  python3 tools/paper/pnl_table.py --date 2026-12-02 --write-goal-csv
  python3 tools/paper/pnl_table.py --date 2026-12-02 --emit-claims results/paper/pnl_table_latest.claims.json
  python3 tools/paper/pnl_table.py --check
  python3 tools/paper/pnl_table.py --self-test

非交易日（周末或假日）若 csv 没有当天行，沿用上一交易日收盘出表，不报错、不编造当天行（C213）。
交易日缺行仍报错（对账缺口，不得静默改用前一天）。

不改订单、资金、仓位、网格触发，不改任何例程提示词。
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

REPO = Path(__file__).resolve().parents[2]
PAPER = REPO / "results" / "paper"
MOM = REPO / "results" / "paper_momentum"
BASELINE_PATH = PAPER / "goal_10d_baseline_2026-11-27.json"
DAILY_CSV = PAPER / "daily_summary.csv"
GOAL_CSV = PAPER / "goal_10d_2026-11-30.csv"
OUT_MD = PAPER / "pnl_table_latest.md"
OUT_JSON = PAPER / "pnl_table_latest.json"

# sell_reason 与本文件同目录（tools/paper）
_PAPER_TOOLS = Path(__file__).resolve().parent
if str(_PAPER_TOOLS) not in sys.path:
    sys.path.insert(0, str(_PAPER_TOOLS))
import sell_reason  # 卖出原因查找；禁止静默写「未知」
import exposure_table as exposure  # C201 账户暴露时间线；禁止写「未知」
import exec_split  # 2026-12-06 修复清单第 3 条：规则盈亏 vs 执行盈亏（EO-20261206-005/012）
TZ = ZoneInfo("America/Toronto")

sys.path.insert(0, str(REPO / "tools" / "ib"))
import daily_summary as ds  # noqa: E402
import trade_detail_check as tdc  # noqa: E402

SLEEVES = ("momentum", "run8", "run6b", "total")
SLEEVE_ZH = {"momentum": "动量线", "run8": "run8", "run6b": "run6b", "total": "三线合计"}
WINDOW_START = "2026-11-30"
WINDOW_END = "2026-12-11"
GOAL_USD = 1000.0
TOL = 0.01


def money(x) -> str:
    if x is None or x == "":
        return "—"
    v = float(x)
    sign = "−" if v < 0 else ""
    return f"{sign}${abs(v):,.2f}"


def money_pnl(x) -> str:
    """盈亏：正数带 +，负数用 −。"""
    if x is None or x == "":
        return "—"
    v = float(x)
    if abs(v) < 5e-12:
        return "$0.00"
    sign = "−" if v < 0 else "+"
    return f"{sign}${abs(v):,.2f}"


def pct(x) -> str:
    if x is None or x == "":
        return "—"
    v = float(x)
    if abs(v) < 5e-12:
        return "0.00%"
    sign = "−" if v < 0 else "+"
    return f"{sign}{abs(v) * 100:.2f}%"


def md_date_short(iso: str) -> str:
    """2026-11-27 -> 11/27；2026-12-01 -> 12/01"""
    _y, m, d = iso.split("-")
    return f"{m}/{d}"


WEEKDAY_ZH = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


def md_date_weekday(iso: str) -> str:
    """2026-12-04 -> 12/04 周五"""
    d = dt.date.fromisoformat(iso)
    return f"{md_date_short(iso)} {WEEKDAY_ZH[d.weekday()]}"


def session_closed(data: dict) -> bool:
    """请求出表的日期是否为周末或 NYSE 全日休市。"""
    req = data.get("requested_date") or data.get("date")
    if not req:
        return False
    return not ds.is_trading_day(dt.date.fromisoformat(req))


def today_toronto() -> str:
    return dt.datetime.now(TZ).date().isoformat()


def load_baseline() -> dict:
    raw = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))
    nav = raw["nav"]
    after = raw.get("per_line_baseline_after_realloc") or {}
    return {
        "asof": (raw.get("window") or {}).get("baseline_asof") or "2026-11-27",
        "start_nav": float(nav["total"]),
        "sleeve_nav": {
            "run8": float(nav["run8"]),
            "run6b": float(nav["run6b"]),
            "momentum": float(nav["momentum"]),
            "total": float(nav["total"]),
        },
        "after_realloc": {
            "run8": float(after.get("run8", nav["run8"])),
            "run6b": float(after.get("run6b", nav["run6b"])),
            "momentum": float(after.get("momentum", nav["momentum"])),
            "total": float(after.get("total", nav["total"])),
        },
        "goal_usd": float(raw.get("goal_usd") or GOAL_USD),
        "raw": raw,
    }


def load_daily() -> dict:
    """date -> sleeve -> row (floats where numeric)."""
    if not DAILY_CSV.is_file():
        raise FileNotFoundError(DAILY_CSV)
    out = {}
    with DAILY_CSV.open(encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            day, sl = r["date"], r["sleeve"]
            row = dict(r)
            for k, v in list(row.items()):
                if k in (
                    "date", "sleeve", "price_source", "nav_source",
                    "reconciled", "notes", "spy_baseline_date", "spy_asof",
                ):
                    continue
                if v is None or v == "":
                    row[k] = None
                    continue
                try:
                    row[k] = float(v)
                except ValueError:
                    pass
            out.setdefault(day, {})[sl] = row
    return out


def resolve_asof(day: str, daily: dict) -> str:
    """选定用来出表的 daily_summary 日期。

    该日已有行：原样返回。
    非交易日（周末或假日）且没有当天行：沿用上一交易日收盘，不编造当天行。
    交易日缺行：仍报错（对账缺口，例如 C212），不得静默改用前一天。
    """
    if day in daily:
        return day
    d = dt.date.fromisoformat(day)
    if ds.is_trading_day(d):
        raise ValueError(f"daily_summary.csv 没有 {day} 的行")
    asof = ds.prev_trading_day(d).isoformat()
    if asof not in daily:
        raise ValueError(
            f"{day} 为非交易日，上一交易日 {asof} 在 daily_summary.csv 中也没有行"
        )
    return asof


def transfers_after(daily: dict, sleeve: str, baseline_asof: str, day: str) -> float:
    """基线日之后、截至 day（含）的 transfer_in 合计。"""
    total = 0.0
    for d, sleeves in daily.items():
        if d <= baseline_asof or d > day:
            continue
        row = sleeves.get(sleeve)
        if row and row.get("transfer_in") is not None:
            total += float(row["transfer_in"])
    return total


def contribution(nav: float, base_nav: float, xfer: float) -> float:
    return round(nav - base_nav - xfer, 2)


def is_provisional(row: dict) -> bool:
    rec = (row.get("reconciled") or "").strip().lower()
    src = (row.get("nav_source") or "").strip().lower()
    return rec in {"provisional", "no", "mixed"} or "provisional" in src


def day_n_for(day: str) -> int:
    start = dt.date.fromisoformat(WINDOW_START)
    end = dt.date.fromisoformat(day)
    n = 0
    d = start
    while d <= end:
        if ds.is_trading_day(d):
            n += 1
        d += dt.timedelta(days=1)
    return n


def _ratio(num, den):
    if num is None or den in (None, 0, 0.0):
        return None
    return float(num) / float(den)


def compute_sleeves(day: str, daily: dict, baseline: dict) -> dict:
    if day not in daily:
        raise ValueError(f"daily_summary.csv 没有 {day} 的行")
    by = daily[day]
    missing = [s for s in SLEEVES if s not in by]
    if missing:
        raise ValueError(f"{day} 缺线路：{missing}")
    out = {}
    for sl in SLEEVES:
        row = by[sl]
        nav = float(row["nav"])
        prev = row.get("prev_nav")
        today_pnl = row.get("nav_change")
        if today_pnl is None and prev is not None:
            today_pnl = nav - float(prev)
        today_pnl = round(float(today_pnl or 0.0), 2)
        xfer = 0.0 if sl == "total" else transfers_after(daily, sl, baseline["asof"], day)
        base_nav = baseline["sleeve_nav"][sl]
        since_goal = contribution(nav, base_nav, xfer)
        after = baseline["after_realloc"][sl]
        since_start = round(float(row.get("total_pnl") or 0.0), 2)
        start_date = row.get("spy_baseline_date") or ""
        prov = is_provisional(row)
        out[sl] = {
            "sleeve": sl,
            "name": SLEEVE_ZH[sl],
            "nav": round(nav, 2),
            "prev_nav": None if prev is None else round(float(prev), 2),
            "today": today_pnl,
            "today_pct": _ratio(today_pnl, prev),
            "since_goal": since_goal,
            "since_goal_pct": _ratio(since_goal, after),
            "since_start": since_start,
            "since_start_pct": _ratio(since_start, row.get("start_capital")),
            "start_date": start_date,
            "start_capital": row.get("start_capital"),
            "realized_today": None if row.get("realized_pnl") is None else round(float(row["realized_pnl"]), 2),
            "n_sells": int(row.get("n_sells") or 0),
            "n_buys": int(row.get("n_buys") or 0),
            "provisional": prov,
            "nav_source": row.get("nav_source") or "",
            "reconciled": row.get("reconciled") or "",
            "notes": row.get("notes") or "",
            "transfer_after_baseline": round(xfer, 2),
        }
    total_nav = out["total"]["nav"]
    pnl_vs_start = round(total_nav - baseline["start_nav"], 2)
    # 合计必须等于净值减起点，也必须等于三线贡献之和（容差 $0.01）
    summed = round(sum(out[s]["since_goal"] for s in ("momentum", "run8", "run6b")), 2)
    out["goal"] = {
        "start_nav": baseline["start_nav"],
        "baseline_asof": baseline["asof"],
        "total_nav": total_nav,
        "pnl_vs_start": pnl_vs_start,
        "pnl_vs_start_sum": summed,
        "gap_to_1000": round(baseline["goal_usd"] - pnl_vs_start, 2),
        "day_n": day_n_for(day),
        "window_start": WINDOW_START,
        "window_end": WINDOW_END,
        "goal_usd": baseline["goal_usd"],
        "identity_ok": abs(pnl_vs_start - (total_nav - baseline["start_nav"])) <= TOL
        and abs(pnl_vs_start - summed) <= TOL,
    }
    return out


def compute_sells(day: str) -> list[dict]:
    robust, mom = ds.load_fills()
    ann = tdc.annotate_fills(robust + mom, ds.LotBook)
    rows = []
    for f in ann:
        if f.get("trade_date") != day:
            continue
        if not (f.get("is_close") or f.get("is_cover") or abs(float(f.get("realized") or 0)) > 1e-12):
            continue
        avg = float(f.get("avg_cost") or 0)
        px = float(f["price"])
        sh = float(f["shares"])
        realized = round(float(f["realized"]), 2)
        px_ret = (px - avg) / avg if avg else None
        rec = {
            "sleeve": f.get("sleeve") or "",
            "ticker": f.get("ticker") or f.get("tool") or "",
            "shares": sh,
            "avg_cost": round(avg, 4),
            "sell_price": round(px, 4),
            "realized": realized,
            "pct_price": px_ret,
            "kind": f.get("kind") or "",
            "commission": float(f.get("commission") or 0),
            "tool": f.get("tool") or "",
            "order_ref": f.get("order_ref") or "",
            "trade_date": f.get("trade_date") or day,
        }
        why = sell_reason.lookup(rec, compute=True)
        rec["reason"] = why["reason"]
        rec["reason_ok"] = bool(why["ok"])
        rec["reason_code"] = why.get("code")
        rec["signal_date"] = why.get("signal_date")
        rec["ib_why"] = why.get("ib_why")
        if not why["ok"] or any(tok in (why["reason"] or "") for tok in sell_reason.FORBIDDEN):
            # 不把「未知」写进格子；用已查来源的失败说明
            rec["reason"] = why["reason"]
            rec["reason_ok"] = False
        rows.append(rec)
    rows.sort(key=lambda r: r["realized"], reverse=True)
    return rows


def compute_spy(day: str, baseline_asof: str, inception: str) -> dict:
    prices = ds.PriceStore()
    close_day = prices.spy_close(day)
    last = prices.last_close_date("SPY", day)
    last_px = prices.spy_close(last) if last else None
    prev = ds.prev_trading_day(dt.date.fromisoformat(day)).isoformat()
    prev_px = prices.spy_close(prev)
    base_px = prices.spy_close(baseline_asof)
    inc_px = prices.spy_close(inception) if inception else None

    def ret(new, old):
        if new is None or old in (None, 0, 0.0):
            return None
        return float(new) / float(old) - 1.0

    today = ret(close_day, prev_px) if close_day is not None else None
    return {
        "asof": last,
        "close": None if last_px is None else round(float(last_px), 2),
        "close_today": None if close_day is None else round(float(close_day), 2),
        "today": today,
        "today_missing": close_day is None,
        "since_goal": ret(last_px, base_px),
        "since_goal_from": baseline_asof,
        "since_goal_to": last,
        "since_start": ret(last_px, inc_px) if inc_px is not None else None,
        "since_start_from": inception,
        "since_start_to": last,
        "prev_date": prev,
    }


def status_mark(today, since_start) -> str:
    if today is None and since_start is None:
        return "—"
    if (today is not None and today < -TOL) or (since_start is not None and since_start < -TOL):
        return "⚠"
    return "✅"


def build(day: str) -> dict:
    baseline = load_baseline()
    daily = load_daily()
    requested = day
    asof = resolve_asof(day, daily)
    sleeves = compute_sleeves(asof, daily, baseline)
    sells = compute_sells(asof)
    spy = compute_spy(
        asof,
        baseline["asof"],
        sleeves["total"]["start_date"] or "2026-11-16",
    )
    generated = dt.datetime.now(TZ).strftime("%Y-%m-%d %H:%M America/Toronto")
    exp = exposure.compute_exposure(asof, daily, sleeves)
    try:
        split = exec_split.compute(asof)
    except Exception as _e:  # 不吞：写进表里，说明查了哪些来源
        split = {"error": f"{type(_e).__name__}: {_e}（已查 results/paper_momentum/ledger.csv、plans/signals_*.json、results/paper/ib_fills.csv）"}
    return {
        "exec_split": split,
        "date": asof,
        "requested_date": requested,
        "asof_fallback": asof != requested,
        "generated_at": generated,
        "sleeves": {k: sleeves[k] for k in SLEEVES},
        "goal": sleeves["goal"],
        "sells": sells,
        "sells_sum": round(sum(s["realized"] for s in sells), 2),
        "spy": spy,
        "exposure": exp,
        "sources": {
            "daily_summary": "results/paper/daily_summary.csv",
            "baseline": "results/paper/goal_10d_baseline_2026-11-27.json",
            "ib_fills": "results/paper/ib_fills.csv",
            "mom_fills": "results/paper_momentum/ib_fills.csv",
            "spy": "results/paper/data/SPY.csv.gz",
            "ib_log": "results/paper/ib_log.txt",
            "mom_log": "results/paper_momentum/log.txt",
        },
    }


def _flag(prov: bool) -> str:
    return " 暂估" if prov else ""


def _pnl_cell(dollars, ratio, prov=False) -> str:
    return f"{money_pnl(dollars)}（{pct(ratio)}）{_flag(prov)}".rstrip()


def render_md(data: dict) -> str:
    day = data["date"]
    g = data["goal"]
    spy = data["spy"]
    lines = []
    lines.append(f"# 统一盈亏表（{day}）")
    lines.append("")
    lines.append(f"生成于 {data['generated_at']}。数字全部由 `tools/paper/pnl_table.py` 从源文件现算。")
    lines.append("")
    closed = session_closed(data)
    asof_label = md_date_weekday(day)
    lines.append(
        f"10 天目标（C78）第 {g['day_n']}/10 天，窗口 {md_date_short(g['window_start'])}–"
        f"{md_date_short(g['window_end'])}。起点是 {md_date_short(g['baseline_asof'])} 收盘三条线合计。"
        "「11/30 起」= 当日净值减去该起点，再减去之后的本金调整（本金调整不算进目标）。数字见下表。"
    )
    lines.append("")
    lines.append("| 10 天进度 | 第几天 | 起点净值 | 较起点赚/亏 | 离目标还差 |")
    lines.append("|---|---|---:|---:|---:|")
    lines.append(
        f"| 检查点 | {g['day_n']}/10 | {money(g['start_nav'])} | {money_pnl(g['pnl_vs_start'])} | {money(g['gap_to_1000'])} |"
    )
    lines.append("")
    # t907u 每日 +$300 目标与结转（总纲第 22 节）：由 tools/paper/daily_target.py 现算，只改报告文字，不碰交易。
    try:
        import daily_target as _dtl
        _led = _dtl.build_ledger(asof=day)
        if _led["rows"]:
            lines.extend(_dtl.render_md(_led, heading=False).rstrip("\n").split("\n"))
            lines.append("")
    except Exception as _e:  # 目标表算不出来不能拖垮统一盈亏表，但要写明
        lines.append(f"每天 +$300 目标（t907u）：这次没算出来（{type(_e).__name__}）")
        lines.append("")
    if closed:
        lines.append(f"今天休市，数据沿用 {asof_label} 收盘")
        lines.append("")
    today_col = f"最近交易日（{asof_label}）赚/亏" if closed else "今天赚/亏"
    lines.append(f"| 线 | 当前净值 | {today_col} | 11/30 起赚/亏（10 天目标口径） | 开始以来赚/亏 | 状态 |")
    lines.append("|---|---:|---:|---:|---:|---|")
    for sl in SLEEVES:
        r = data["sleeves"][sl]
        start = f"自 {md_date_short(r['start_date'])}" if r.get("start_date") else "起算日未知"
        since_start = f"{money_pnl(r['since_start'])}（{pct(r['since_start_pct'])}，{start}）"
        nav_cell = money(r["nav"]) + _flag(r["provisional"])
        today_cell = _pnl_cell(r["today"], r["today_pct"], r["provisional"])
        goal_cell = _pnl_cell(r["since_goal"], r["since_goal_pct"], r["provisional"])
        st = status_mark(r["today"], r["since_start"])
        lines.append(
            f"| {r['name']} | {nav_cell} | {today_cell} | {goal_cell} | {since_start} | {st} |"
        )
    # SPY
    if spy.get("close") is not None and spy.get("asof"):
        spy_nav = f"{money(spy['close'])}（{md_date_short(spy['asof'])} 收）"
    else:
        spy_nav = "—"
    if spy.get("today_missing"):
        spy_today = f"暂无 {md_date_short(day)} 收盘（本地价最新到 {md_date_short(spy['asof']) if spy.get('asof') else '未知'}）"
    else:
        spy_today = pct(spy.get("today"))
    if spy.get("since_goal") is None:
        spy_goal = "—"
    else:
        spy_goal = (
            f"{pct(spy['since_goal'])}（{md_date_short(spy['since_goal_from'])} 收"
            f"→{md_date_short(spy['since_goal_to'])} 收）"
        )
    if spy.get("since_start") is None:
        spy_start = "—"
    else:
        spy_start = (
            f"{pct(spy['since_start'])}（{md_date_short(spy['since_start_from'])} 收"
            f"→{md_date_short(spy['since_start_to'])} 收）"
        )
    lines.append(f"| SPY（仅参照） | {spy_nav} | {spy_today} | {spy_goal} | {spy_start} | 参照 |")
    lines.append("")

    prov = [data["sleeves"][s]["name"] for s in ("momentum", "run8", "run6b") if data["sleeves"][s]["provisional"]]
    if prov:
        lines.append(
            "「暂估」表示该线当日尚未正式对账，净值沿用上一收盘，晚间对账后会重跑。"
            + "本次：" + "、".join(prov) + "。"
        )
        lines.append("")
    lines.append(
        "「开始以来」是各线相对当前本金窗口的总盈亏，和 10 天目标不是同一个起点，"
        "所以同一条线两列的数字会不同，不是算错。"
    )
    lines.append("")
    day_word = f"最近交易日（{asof_label}）" if closed else "今天"
    lines.append(f"状态：⚠ = {day_word}亏了，或开始以来是亏的；✅ = {day_word}和开始以来都赚。SPY 只作参照，不算赚亏。")
    lines.append("")
    _sp = data.get("exec_split")
    if _sp is not None:
        if "error" in _sp:
            lines.append("## 规则盈亏 vs 执行盈亏")
            lines.append("")
            lines.append(f"取数失败：{_sp['error']}")
            lines.append("")
        else:
            lines.extend(exec_split.render_lines(_sp, day_label=("最近交易日" if closed else "今天")))

    sells_title = f"## 最近交易日（{asof_label}）卖出逐笔" if closed else "## 今日卖出逐笔"
    lines.append(sells_title)
    lines.append("")
    lines.append("| 代码 | 股数 | 买价→卖价 | 盈亏$ | % | 卖出原因 |")
    lines.append("|---|---:|---|---:|---:|---|")
    sells = data["sells"]
    if not sells:
        lines.append("| — | — | 当日无卖出平仓 | — | — | — |")
    else:
        for s in sells:
            path = f"{money(s['avg_cost'])}→{money(s['sell_price'])}"
            sh = int(s["shares"]) if float(s["shares"]).is_integer() else s["shares"]
            reason = (s.get("reason") or "").replace("|", "/")
            if (not s.get("reason_ok", True)) or reason in {"未知", "「未知」"} or "未从日志取到" in reason:
                # 仍写出已查来源，绝不写「未知」
                reason = s.get("reason") or "取不到规则名（已查 orders_log / signals / explain_exits）"
            lines.append(
                f"| {s['ticker']} | {sh} | {path} | {money_pnl(s['realized'])} | {pct(s['pct_price'])} | {reason} |"
            )
        lines.append(
            f"| 合计 | {len(sells)} 笔 | — | {money_pnl(data['sells_sum'])} | — | — |"
        )
    lines.append("")
    lines.append("盈亏$含佣金，%按买价→卖价、不含佣金。卖出原因由 orders_log 和虚拟盘出场规则自动对上，禁止写「未知」。")
    lines.append("")

    tot = data["sleeves"]["total"]
    mom = data["sleeves"]["momentum"]
    concl = (
        f"三条线加起来，从 {md_date_short(g['baseline_asof'])} 收盘起一共"
        f"{'赚了' if g['pnl_vs_start'] >= 0 else '亏了'} {money(abs(g['pnl_vs_start']))}，"
        f"离 10 天 +$1,000 还差 {money(g['gap_to_1000'])}。"
        f"{day_word}{'亏了' if tot['today'] < 0 else '赚了' if tot['today'] > 0 else '持平'} "
        f"{money(abs(tot['today']))}"
    )
    if mom["realized_today"] is not None and mom["n_sells"]:
        word = "亏" if mom["realized_today"] < 0 else "赚"
        concl += (
            f"，其中动量线{day_word}卖掉的 {mom['n_sells']} 只合计已实现{word}了 "
            f"{money(abs(mom['realized_today']))}"
        )
    concl += "。"
    if data.get("exposure"):
        lines.append(exposure.render_exposure_md(data["exposure"]).rstrip())
        lines.append("")

    lines.append("## 一句结论")
    lines.append("")
    lines.append(concl)
    lines.append("")
    return "\n".join(lines)


def goal_rows(daily: dict, baseline: dict, through: str) -> list[dict]:
    """重算窗口内截至 through 的每一天（只写 daily_summary 已有的交易日）。"""
    days = sorted(
        d for d in daily
        if WINDOW_START <= d <= min(through, WINDOW_END) and all(s in daily[d] for s in SLEEVES)
    )
    rows = []
    for d in days:
        sl = compute_sleeves(d, daily, baseline)
        g = sl["goal"]
        rows.append({
            "date": d,
            "day_n": g["day_n"],
            "total_nav": f"{g['total_nav']:.2f}",
            "pnl_vs_start": f"{g['pnl_vs_start']:.2f}",
            "gap_to_1000": f"{g['gap_to_1000']:.2f}",
            "run8": f"{sl['run8']['since_goal']:.2f}",
            "run6b": f"{sl['run6b']['since_goal']:.2f}",
            "momentum": f"{sl['momentum']['since_goal']:.2f}",
        })
    return rows


def write_goal_csv(rows: list[dict], path: Path = GOAL_CSV) -> None:
    fields = ["date", "day_n", "total_nav", "pnl_vs_start", "gap_to_1000", "run8", "run6b", "momentum"]
    with path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fields)
        w.writeheader()
        for r in rows:
            w.writerow(r)


def emit_claims(data: dict) -> list[dict]:
    """给 presend_check.py 用的声明（json 数值 + money/pct 格式）。"""
    src = "results/paper/pnl_table_latest.json"
    claims = []

    def add(label, path, fmt, value_text):
        claims.append({
            "label": label,
            "value_text": value_text,
            "source": src,
            "extract": {"json": path},
            "format": fmt,
        })

    for sl in SLEEVES:
        r = data["sleeves"][sl]
        zh = r["name"]
        add(f"{zh}净值", f"sleeves.{sl}.nav", "money", money(r["nav"]))
        add(f"{zh}今天", f"sleeves.{sl}.today", "money_pnl", money_pnl(r["today"]))
        add(f"{zh}11/30起", f"sleeves.{sl}.since_goal", "money_pnl", money_pnl(r["since_goal"]))
        add(f"{zh}开始以来", f"sleeves.{sl}.since_start", "money_pnl", money_pnl(r["since_start"]))
    g = data["goal"]
    add("10天合计盈亏", "goal.pnl_vs_start", "money_pnl", money_pnl(g["pnl_vs_start"]))
    add("离1000还差", "goal.gap_to_1000", "money", money(g["gap_to_1000"]))
    add("起点净值", "goal.start_nav", "money", money(g["start_nav"]))
    for sl in SLEEVES:
        r = data["sleeves"][sl]
        zh = r["name"]
        if r.get("today_pct") is not None:
            add(f"{zh}今天%", f"sleeves.{sl}.today_pct", "pct", pct(r["today_pct"]))
        if r.get("since_goal_pct") is not None:
            add(f"{zh}11/30起%", f"sleeves.{sl}.since_goal_pct", "pct", pct(r["since_goal_pct"]))
        if r.get("since_start_pct") is not None:
            add(f"{zh}开始以来%", f"sleeves.{sl}.since_start_pct", "pct", pct(r["since_start_pct"]))
    spy = data.get("spy") or {}
    if spy.get("close") is not None:
        add("SPY最新收盘", "spy.close", "money", money(spy["close"]))
    if spy.get("today") is not None and not spy.get("today_missing"):
        add("SPY今天%", "spy.today", "pct", pct(spy["today"]))
    if spy.get("since_goal") is not None:
        add("SPY11/30起%", "spy.since_goal", "pct", pct(spy["since_goal"]))
    if spy.get("since_start") is not None:
        add("SPY开始以来%", "spy.since_start", "pct", pct(spy["since_start"]))
    if data["sells"]:
        add("今日卖出合计", "sells_sum", "money_pnl", money_pnl(data["sells_sum"]))
        for i, s in enumerate(data["sells"]):
            tk = s["ticker"]
            add(f"{tk}买价", f"sells.{i}.avg_cost", "money", money(s["avg_cost"]))
            add(f"{tk}卖价", f"sells.{i}.sell_price", "money", money(s["sell_price"]))
            add(f"{tk}盈亏", f"sells.{i}.realized", "money_pnl", money_pnl(s["realized"]))
            if s.get("pct_price") is not None:
                add(f"{tk}%", f"sells.{i}.pct_price", "pct", pct(s["pct_price"]))
    if data.get("exposure"):
        claims.extend(exposure.emit_claims(data["exposure"], src))
    sp = data.get("exec_split") or {}
    if "summary" in sp:
        names = {"today": "今天", "goal": "11/30起", "start": "开始以来"}
        for ln, per in sp["summary"].items():
            for k, zh in names.items():
                add(f"{ln}{zh}规则盈亏", f"exec_split.summary.{ln}.{k}.0", "money_pnl", money_pnl(per[k][0]))
                add(f"{ln}{zh}执行盈亏", f"exec_split.summary.{ln}.{k}.1", "money_pnl", money_pnl(per[k][1]))
        for t, v in sp.get("by_tool_since_start", {}).items():
            add(f"{t}开始以来规则盈亏", f"exec_split.by_tool_since_start.{t}.0", "money_pnl", money_pnl(v[0]))
            add(f"{t}开始以来执行盈亏", f"exec_split.by_tool_since_start.{t}.1", "money_pnl", money_pnl(v[1]))
    return claims


def write_outputs(data: dict, md_path: Path = OUT_MD, json_path: Path = OUT_JSON) -> None:
    md_path.write_text(render_md(data), encoding="utf-8")
    json_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def check_consistency(day: str) -> list[str]:
    """核对：10 天盈亏 = 净值 − 起点 = 三线贡献之和；卖出逐笔之和 = 各线已实现。"""
    data = build(day)
    probs = []
    g = data["goal"]
    if abs(g["pnl_vs_start"] - (g["total_nav"] - g["start_nav"])) > TOL:
        probs.append(
            f"合计 10 天盈亏 {g['pnl_vs_start']} ≠ 净值 {g['total_nav']} − 起点 {g['start_nav']}"
        )
    if abs(g["pnl_vs_start"] - g["pnl_vs_start_sum"]) > TOL:
        probs.append(
            f"合计 10 天盈亏 {g['pnl_vs_start']} ≠ 三线贡献之和 {g['pnl_vs_start_sum']}"
        )
    # 卖出逐笔 vs daily_summary 已实现（只加当日有卖出的线）
    by_sl = {}
    for s in data["sells"]:
        by_sl[s["sleeve"]] = by_sl.get(s["sleeve"], 0.0) + s["realized"]
    for sl, sm in by_sl.items():
        official = data["sleeves"][sl].get("realized_today")
        if official is None:
            continue
        if abs(round(sm, 2) - official) > TOL:
            probs.append(f"{sl} 逐笔已实现合计 {sm:.2f} ≠ daily_summary {official:.2f}")
    if data["sells"] and abs(data["sells_sum"] - sum(by_sl.values())) > TOL:
        probs.append("卖出合计与分线之和对不上")
    for s in data["sells"]:
        r = s.get("reason") or ""
        if (not s.get("reason_ok", False)) or r in {"未知", "「未知」"} or "未从日志取到" in r or r.startswith("取不到规则名"):
            probs.append(f"{s.get('ticker')} 卖出原因取数失败（禁止写未知）：{r or '空'}")

    if data.get("exposure"):
        emd = exposure.render_exposure_md(data["exposure"])
        # 只拦表格单元格里的「未知」，不拦说明文字
        import re as _re
        for m in _re.finditer(r"^\|.*未知.*\|$", emd, _re.M):
            probs.append(f"账户暴露表单元格出现「未知」：{m.group(0).strip()}")
        if "## 账户暴露" not in emd or "## 持仓与止损距离" not in emd or "## 近日暴露时间线" not in emd:
            probs.append("账户暴露三节标题缺失")

    return probs


def self_test() -> int:
    # 纯公式：不依赖当天文件
    assert contribution(85219.63, 50142.78, 34780.0) == 296.85
    assert contribution(30243.87, 49424.09, -19250.0) == 69.78
    assert contribution(34170.99, 49615.24, -15530.0) == 85.75
    assert round(69.78 + 85.75 + 296.85, 2) == 452.38
    assert round(149634.49 - 149182.11, 2) == 452.38
    assert money_pnl(-384.57) == "−$384.57"
    assert money_pnl(452.38) == "+$452.38"
    assert money(85219.63) == "$85,219.63"
    assert pct(-0.004493) == "−0.45%"
    assert status_mark(-384.57, 439.63) == "⚠"
    assert status_mark(10, 10) == "✅"
    # 若仓库里已有 12/02 的 daily_summary，再跑一遍实数回归
    # 公式回归（不依赖 csv）。12/02 的冻结净值是 C149 当时的快照，
    # 日后 daily_summary 重跑后数字会变（C201 核对：旧脚本同样不再等于 452.38），
    # 所以实数回归改核对口径自洽、禁止「未知」、以及暴露三节都在。
    daily = load_daily()
    if "2026-12-02" in daily:
        data = build("2026-12-02")
        probs = check_consistency("2026-12-02")
        assert not probs, probs
        md = render_md(data)
        assert "比 SPY 亏得少" not in md
        assert "## 账户暴露（当日截面）" in md
        assert "## 持仓与止损距离" in md
        assert "## 近日暴露时间线" in md
        cell_unknown = [ln for ln in md.splitlines() if ln.startswith("|") and "未知" in ln]
        assert not cell_unknown, cell_unknown
        assert "统一盈亏表（2026-12-02）" in md
    if "2026-12-04" in daily and "2026-12-05" not in daily:
        sat = build("2026-12-05")
        fri = build("2026-12-04")
        assert sat["asof_fallback"] and sat["date"] == "2026-12-04"
        assert sat["sleeves"]["total"]["nav"] == fri["sleeves"]["total"]["nav"]
        sat_md = render_md(sat)
        assert "今天休市，数据沿用 12/04 周五 收盘" in sat_md
        assert "最近交易日（12/04 周五）赚/亏" in sat_md
        assert "| 线 | 当前净值 | 今天赚/亏 |" not in sat_md
        assert not check_consistency("2026-12-05")
    exposure._stop_self_test()
    print("SELF-TEST OK pnl_table")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="统一盈亏表（C149）")
    ap.add_argument("--date", help="YYYY-MM-DD，默认今天（America/Toronto）；非交易日沿用上一交易日收盘；交易日若 csv 还没有今天（且未显式传 --date）则用最新一天")
    ap.add_argument("--write", action="store_true", help=f"写入 {OUT_MD} 和 {OUT_JSON}")
    ap.add_argument("--write-goal-csv", action="store_true", help=f"按正确口径重写 {GOAL_CSV}")
    ap.add_argument("--emit-claims", metavar="PATH", help="写出 presend_check 用的 claims.json")
    ap.add_argument("--check", action="store_true", help="核对口径，不对则退出码 1")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args(argv)
    if args.self_test:
        return self_test()

    daily = load_daily()
    requested = args.date or today_toronto()
    # 未显式传 --date、且今天是交易日但行还没写入（收盘日线次日早才落地）：沿用最新已有行。
    # 非交易日交给 build()/resolve_asof，沿用上一交易日并注明，不报错。
    # 显式传入的交易日缺行仍报错，避免把对账缺口藏掉。
    if (
        requested not in daily
        and args.date is None
        and ds.is_trading_day(dt.date.fromisoformat(requested))
    ):
        day = max(daily)
    else:
        day = requested
    data = build(day)

    if args.check:
        probs = check_consistency(day)
        if probs:
            print("FAIL:\n  " + "\n  ".join(probs))
            return 1
        print(f"PASS pnl_table {day}：净值−起点={data['goal']['pnl_vs_start']:.2f}，与三线贡献之和一致")

    if args.write_goal_csv:
        baseline = load_baseline()
        rows = goal_rows(daily, baseline, day)
        write_goal_csv(rows)
        print(f"wrote {GOAL_CSV} ({len(rows)} rows through {day})")

    if args.write:
        write_outputs(data)
        print(f"wrote {OUT_MD} and {OUT_JSON}")

    if args.emit_claims:
        path = Path(args.emit_claims)
        if not path.is_absolute():
            path = REPO / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(emit_claims(data), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"wrote {path}")

    if not (args.write or args.write_goal_csv or args.emit_claims or args.check):
        sys.stdout.write(render_md(data))
    return 0


if __name__ == "__main__":
    sys.exit(main())
