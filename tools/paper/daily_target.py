#!/usr/bin/env python3
"""每日 +$300 目标与结转（t907u；总纲 v1.30 第 22 节）——程序版。只读交易数据，只写 results/paper 的台账。

规则（总纲第 22 节第 1–3 条，按已发报告的数字反推）：
  当天目标 = 300 + 之前累计的缺口；缺口 = max(0, −上一交易日累计差额)。
  当天差额 = 实际赚亏 − 当天目标。
  累计差额 = 当天差额（当天差额 ≥ 0 时；超出部分不带入以后）；
             当天差额 < 0 时 = min(上一交易日累计差额, 0) + 当天差额。
  下一交易日目标 = 300 + max(0, −累计差额)。超出的部分不抵扣以后的缺口。
  只算交易日（周末、NYSE 全日休市跳过），从 2026-12-08 起。

实际赚亏 = 三线合计（run8 + run6b + 动量线）当天净值变动。官方行不是暂估时一律用官方；只有官方行仍是暂估时才用改正文件
tools/paper/daily_target_corrections.json（正式 daily_summary 的稳健线估值仍是暂估时，记已发改正报告的数字）；
官方行不是暂估时一律用官方 daily_summary.csv 的 total 行 nav_change，若该行 provisional 则标「暂估」。

用法：
  python3 tools/paper/daily_target.py                       打印台账（Markdown）
  python3 tools/paper/daily_target.py --write               写 results/paper/daily_target_ledger.json / .md
  python3 tools/paper/daily_target.py --next-target [--asof 日期]   打印下一交易日目标
  python3 tools/paper/daily_target.py --check [--asof 日期]  夜检核对（不一致或暂估 → 退出码 1）
  --asof 日期：只算到该日（含）；非交易日沿用上一交易日。--out-dir 改写出台账的目录（测试用）。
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
DAILY_CSV = PAPER / "daily_summary.csv"
# 改正值的正式副本放在 tools/paper/（进 git）；results/paper/ 下若有同名文件则覆盖它（results/ 不进 git）。
CORRECTIONS = Path(__file__).resolve().parent / "daily_target_corrections.json"
CORRECTIONS_OVERRIDE = PAPER / "daily_target_corrections.json"
LEDGER_JSON = PAPER / "daily_target_ledger.json"
LEDGER_MD = PAPER / "daily_target_ledger.md"
START = "2026-12-08"
BASE = 300.00
TZ = ZoneInfo("America/Toronto")

sys.path.insert(0, str(REPO / "tools" / "ib"))
import daily_summary as ds  # noqa: E402  NYSE 交易日历


def _d(s: str) -> dt.date:
    return dt.date.fromisoformat(s)


def is_trading_day(s: str) -> bool:
    return ds.is_trading_day(_d(s))


def next_trading_day_after(s: str) -> str:
    d = _d(s) + dt.timedelta(days=1)
    while not ds.is_trading_day(d):
        d += dt.timedelta(days=1)
    return d.isoformat()


def prev_trading_day_or_same(s: str) -> str:
    d = _d(s)
    while not ds.is_trading_day(d):
        d -= dt.timedelta(days=1)
    return d.isoformat()


def _r(x: float) -> float:
    return round(x + 0.0, 2)


def compute_rows(actuals: dict[str, float], start: str = START) -> list[dict]:
    """actuals: 日期 -> 实际赚亏。只取交易日、>= start，按日期排序后逐日结转。"""
    days = sorted(d for d in actuals if d >= start and is_trading_day(d))
    rows: list[dict] = []
    prev_cum = 0.0
    for d in days:
        target = _r(BASE + max(0.0, -prev_cum))
        actual = _r(float(actuals[d]))
        gap = _r(actual - target)
        cum = gap if gap >= 0 else _r(min(prev_cum, 0.0) + gap)
        rows.append({"date": d, "target": target, "actual": actual, "day_gap": gap, "cum_gap": cum})
        prev_cum = cum
    return rows


def next_target(rows: list[dict]) -> float:
    if not rows:
        return BASE
    return _r(BASE + max(0.0, -rows[-1]["cum_gap"]))


def load_corrections(path: Path | None = None) -> dict[str, dict]:
    days: dict[str, dict] = {}
    for p in ([path] if path else [CORRECTIONS, CORRECTIONS_OVERRIDE]):
        if p.is_file():
            days.update(json.loads(p.read_text(encoding="utf-8")).get("days", {}))
    return days


def load_daily_total(path: Path = DAILY_CSV) -> dict[str, dict]:
    out: dict[str, dict] = {}
    if not path.is_file():
        return out
    with path.open(encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            if r.get("sleeve") == "total":
                out[r["date"]] = r
    return out


def collect_actuals(asof: str | None = None) -> tuple[dict[str, float], dict[str, dict]]:
    """返回 (日期 -> 实际赚亏, 日期 -> 来源信息)。

    2026-12-10 21:01 决定：官方 daily_summary 的数字更准。官方 total 行不是暂估时一律用官方；
    改正文件只在官方行仍是暂估（或没有官方行）时使用，用了改正值的那天仍标「暂估」。"""
    corr = load_corrections()
    daily = load_daily_total()
    actuals: dict[str, float] = {}
    meta: dict[str, dict] = {}
    for d in sorted(set(corr) | set(daily)):
        if d < START or not is_trading_day(d):
            continue
        if asof and d > asof:
            continue
        row = daily.get(d)
        prov = True
        val = None
        if row is not None:
            try:
                val = float(row.get("nav_change") or 0.0)
            except ValueError:
                val = None
            prov = (row.get("reconciled") == "provisional") or ("provisional" in (row.get("nav_source") or ""))
        if row is not None and val is not None and not prov:
            actuals[d] = val
            meta[d] = {"source": "daily_summary.csv", "detail": row.get("nav_source", ""), "provisional": False}
        elif d in corr:
            actuals[d] = float(corr[d]["actual"])
            meta[d] = {"source": "改正文件", "detail": corr[d].get("source", ""), "provisional": True}
        elif val is not None:
            actuals[d] = val
            meta[d] = {"source": "daily_summary.csv", "detail": row.get("nav_source", ""), "provisional": prov}
    return actuals, meta


def today_toronto() -> str:
    return dt.datetime.now(TZ).date().isoformat()


def build_ledger(asof: str | None = None) -> dict:
    asof_req = asof or today_toronto()
    asof_eff = prev_trading_day_or_same(asof_req)
    actuals, meta = collect_actuals(asof_eff)
    rows = compute_rows(actuals)
    for r in rows:
        m = meta.get(r["date"], {})
        r["source"] = m.get("source", "")
        r["provisional"] = bool(m.get("provisional"))
    last = rows[-1]["date"] if rows else None
    nxt = next_trading_day_after(last) if last else next_trading_day_after(
        (_d(START) - dt.timedelta(days=1)).isoformat())
    return {
        "rule": "t907u 每个交易日 +$300；不足结转下一天，超出不抵扣（总纲第 22 节）",
        "generated_at": dt.datetime.now(TZ).strftime("%Y-%m-%d %H:%M America/Toronto"),
        "asof_requested": asof_req,
        "asof": asof_eff,
        "start": START,
        "rows": rows,
        "last_trading_day": last,
        "next_trading_day": nxt,
        "next_target": next_target(rows),
        "missing_trading_days": missing_days(rows, asof_eff),
    }


def missing_days(rows: list[dict], asof: str) -> list[str]:
    have = {r["date"] for r in rows}
    out = []
    d = _d(START)
    while d <= _d(asof):
        if ds.is_trading_day(d) and d.isoformat() not in have:
            out.append(d.isoformat())
        d += dt.timedelta(days=1)
    return out


def _money(x: float, sign: bool = True) -> str:
    s = f"{abs(x):,.2f}"
    if x < 0:
        return f"−${s}"
    return f"+${s}" if sign else f"${s}"


def _md(d: str) -> str:
    x = _d(d)
    return f"{x.month}/{x.day:02d}"


def render_md(led: dict, heading: bool = True) -> str:
    L: list[str] = []
    if heading:
        L.append(f"# 每日 +$300 目标台账（截至 {led['asof']}）")
        L.append("")
    L.append("每天 +$300 目标（t907u）：不足的部分结转到下一天，超出的部分不抵扣。由 `tools/paper/daily_target.py` 计算。")
    L.append("")
    L.append("（真实模拟盘）")
    L.append("")
    L.append("| 日期 | 当天目标 | 实际赚亏 | 当天差额 | 累计差额 |")
    L.append("|---|---:|---:|---:|---:|")
    for r in led["rows"]:
        tag = "（暂估）" if r.get("provisional") else ""
        L.append(f"| {_md(r['date'])} | {_money(r['target'])} | {_money(r['actual'])}{tag} | {_money(r['day_gap'])} | {_money(r['cum_gap'])} |")
    L.append("")
    gap = max(0.0, -led["rows"][-1]["cum_gap"]) if led["rows"] else 0.0
    L.append(f"{_md(led['next_trading_day'])}（下一交易日）的目标 = +$300.00 + 累计缺口 ${gap:,.2f} = **{_money(led['next_target'])}**。")
    if led.get("missing_trading_days"):
        L.append("")
        L.append("⚠ 缺数据的交易日：" + "、".join(led["missing_trading_days"]))
    return "\n".join(L) + "\n"


def write_ledger(led: dict, out_dir: Path = PAPER) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    j = out_dir / "daily_target_ledger.json"
    m = out_dir / "daily_target_ledger.md"
    j.write_text(json.dumps(led, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    m.write_text(render_md(led), encoding="utf-8")
    return j, m


def check(asof: str | None = None, ledger_path: Path = LEDGER_JSON) -> list[str]:
    """夜检：台账文件存在、与重算一致、最近交易日已入账、没有未改正的暂估。"""
    probs: list[str] = []
    led = build_ledger(asof)
    if not ledger_path.is_file():
        return [f"台账文件不存在：{ledger_path}（先跑 daily_target.py --write）"]
    saved = json.loads(ledger_path.read_text(encoding="utf-8"))
    keys = ("date", "target", "actual", "day_gap", "cum_gap")
    a = [tuple(r[k] for k in keys) for r in saved.get("rows", [])]
    b = [tuple(r[k] for k in keys) for r in led["rows"]]
    # 台账可能比 asof 多算了后来的日子：只比到 asof
    a = [t for t in a if t[0] <= led["asof"]]
    if a != b:
        probs.append(f"台账与重算不一致：台账 {a} ≠ 重算 {b}")
    if saved.get("next_target") != led["next_target"] and not [t for t in saved.get("rows", []) if t["date"] > led["asof"]]:
        probs.append(f"下一交易日目标不一致：台账 {saved.get('next_target')} ≠ 重算 {led['next_target']}")
    if led["missing_trading_days"]:
        probs.append("缺数据的交易日：" + "、".join(led["missing_trading_days"]))
    prov = [r["date"] for r in led["rows"] if r.get("provisional")]
    if prov:
        probs.append("以下交易日的实际赚亏仍是暂估（官方行未定稿；改正文件的值只作临时用）：" + "、".join(prov))
    if led["rows"] and led["rows"][-1]["date"] < led["asof"]:
        probs.append(f"最近交易日 {led['asof']} 还没入账（台账最后一天 {led['rows'][-1]['date']}）")
    return probs


def self_test() -> int:
    """自测：规则、日历、改正文件、台账核对的正例和反例。"""
    import tempfile
    fails = []

    def ok(cond, name):
        print(("PASS " if cond else "FAIL ") + name)
        if not cond:
            fails.append(name)

    rows = compute_rows({"2026-12-08": 433.18, "2026-12-09": -332.47, "2026-12-10": -1991.60})
    ok([(r["target"], r["day_gap"], r["cum_gap"]) for r in rows] ==
       [(300.0, 133.18, 133.18), (300.0, -632.47, -632.47), (932.47, -2924.07, -3556.54)], "已知三天逐项复现")
    ok(next_target(rows) == 3856.54, "12/11 目标 3856.54")
    ok(next_trading_day_after("2026-12-11") == "2026-12-14", "周末跳过")
    ok(next_trading_day_after("2026-12-24") == "2026-12-28", "圣诞休市跳过")
    with tempfile.TemporaryDirectory() as td:
        led = build_ledger("2026-12-10")
        write_ledger(led, Path(td))
        probs = check("2026-12-10", Path(td) / "daily_target_ledger.json")
        ok(all("暂估" in p for p in probs), "台账与重算一致 → 通过（只允许「暂估」提醒）")
        bad = json.loads((Path(td) / "daily_target_ledger.json").read_text(encoding="utf-8"))
        bad["rows"][-1]["cum_gap"] = -1.0
        (Path(td) / "daily_target_ledger.json").write_text(json.dumps(bad, ensure_ascii=False), encoding="utf-8")
        ok(any("不一致" in p for p in check("2026-12-10", Path(td) / "daily_target_ledger.json")), "台账被改 → 报警")
        ok(check("2026-12-10", Path(td) / "nope.json") != [], "台账缺失 → 报警")
    print("自测：%d 项失败" % len(fails))
    return 1 if fails else 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="每日 +$300 目标与结转（t907u）")
    ap.add_argument("--asof", help="只算到该日（含），默认今天（America/Toronto）")
    ap.add_argument("--write", action="store_true", help="写台账 json / md")
    ap.add_argument("--out-dir", help="台账输出目录（默认 results/paper）")
    ap.add_argument("--next-target", action="store_true", help="打印下一交易日目标")
    ap.add_argument("--check", action="store_true", help="夜检核对")
    ap.add_argument("--json", action="store_true", help="打印台账 json")
    ap.add_argument("--self-test", action="store_true", help="自测")
    a = ap.parse_args(argv)
    if a.self_test:
        return self_test()
    out_dir = Path(a.out_dir) if a.out_dir else PAPER
    if a.check:
        probs = check(a.asof, out_dir / "daily_target_ledger.json")
        if probs:
            print("FAIL 每日 +$300 目标台账：")
            for p in probs:
                print("  - " + p)
            return 1
        led = build_ledger(a.asof)
        print(f"PASS 每日 +$300 目标台账：截至 {led['asof']}，{len(led['rows'])} 个交易日；"
              f"{led['next_trading_day']} 目标 {led['next_target']:.2f}")
        return 0
    led = build_ledger(a.asof)
    if a.write:
        j, m = write_ledger(led, out_dir)
        print(f"wrote {j} and {m}")
    if a.next_target:
        print(f"{led['next_trading_day']} 目标 {led['next_target']:.2f}")
        return 0
    if a.json:
        print(json.dumps(led, ensure_ascii=False, indent=2))
        return 0
    if not a.write:
        sys.stdout.write(render_md(led))
    return 0


if __name__ == "__main__":
    sys.exit(main())
