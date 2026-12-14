#!/usr/bin/env python3
"""行情格子每月体检（C103 / C107；用户 2026-12-01 15:07 卡片 t714s3931「行情格子规则和夜检写进宪法和总纲」，依据 t712u/t713u/t714u）。

只出报告、只提方案，**绝不改格子定义**（tools/regime/grid_v1.json）：改格子只能先样本外回测、再经你批准。
  run             读 results/situation_daily/<该月>*.json，查：缺标签 / 补写的天、各格天数、各格里各条线的日收益均值和分散度、
                  「极端/未知」出现比例、正式切换与盘中报警次数；给出拆格 / 并格 / 可能的新格候选（门槛都是待测建议，样本不足就不出建议）。
                  写 results/regime_health/<YYYY-MM>/REPORT.md 与 summary.json。
  record-delivery 体检报告送达你之后记一笔：governance/regime_grid_health_log.jsonl（月份、送达时间、送达方式、消息编号、报告 sha256）。
用法：
  python3 tools/regime/health_check.py run [--month YYYY-MM]          （默认上一个月）
  python3 tools/regime/health_check.py record-delivery --month YYYY-MM --ref <消息编号，例如 t720s4001> --how "聊天发送"
"""
from __future__ import annotations
import argparse, datetime as dt, hashlib, json, math, os, statistics as stt, sys
from pathlib import Path
from zoneinfo import ZoneInfo

REPO = Path(__file__).resolve().parents[2]
TZ = ZoneInfo("America/Toronto")
DAILY = REPO / "results/situation_daily"
OUTROOT = REPO / "results/regime_health"
LOG = REPO / "governance/regime_grid_health_log.jsonl"
CAL = REPO / "governance/regime_event_calendar.json"
MIN_DAYS_PER_CELL = 20          # 待测建议
SPLIT_CV = 3.0                  # 待测建议：格内日收益标准差 / |均值| 太大 → 考虑拆
MERGE_DIFF = 0.0002             # 待测建议：两格各线日收益均值差 < 2bp → 考虑并
U0_SHARE = 0.10                 # 待测建议：极端/未知超过 10% 的天 → 可能有新行情没单列


def now():
    s = os.environ.get("REGIME_NOW")
    return dt.datetime.fromisoformat(s).astimezone(TZ) if s else dt.datetime.now(TZ)


def trading_days(month: str) -> list:
    cal = json.loads(CAL.read_text(encoding="utf-8")); hol = set(cal["NYSE_HOLIDAYS"])
    y, m = map(int, month.split("-")); d = dt.date(y, m, 1); out = []
    while d.month == m:
        if d.weekday() < 5 and d.isoformat() not in hol:
            out.append(d)
        d += dt.timedelta(days=1)
    return out


def run(month: str, daily: Path = DAILY, outroot: Path = OUTROOT) -> dict:
    days = trading_days(month)
    recs, missing, late = {}, [], []
    for d in days:
        p = daily / f"{d.isoformat()}.json"
        if not p.is_file():
            missing.append(d.isoformat()); continue
        r = json.loads(p.read_text(encoding="utf-8")); recs[d.isoformat()] = r
        if r.get("late"):
            late.append(d.isoformat())
    cells: dict = {}
    u0 = 0; alarms = 0
    for d, r in recs.items():
        off = r.get("official", {})
        if str(off.get("primary", "")).startswith("U0"):
            u0 += 1
        alarms += sum(1 for x in r.get("intraday") or [] if x.get("hits"))
        by = (r.get("pnl") or {}).get("by_line")
        for c in off.get("cells", []):
            e = cells.setdefault(c, {"days": 0, "lines": {}})
            e["days"] += 1
            if isinstance(by, dict):
                for line, v in by.items():
                    if isinstance(v.get("day_return"), (int, float)):
                        e["lines"].setdefault(line, []).append(v["day_return"])
    sw = 0
    swp = daily / "switches.jsonl"
    if swp.is_file():
        for l in swp.read_text(encoding="utf-8").splitlines():
            try:
                x = json.loads(l)
            except json.JSONDecodeError:
                continue
            if str(x.get("date", "")).startswith(month) and x.get("kind") == "official":
                sw += 1
    stats, split, merge = {}, [], []
    for c, e in sorted(cells.items()):
        st = {"days": e["days"]}
        for line, xs in e["lines"].items():
            mu = sum(xs) / len(xs); sd = stt.stdev(xs) if len(xs) > 1 else None
            st[line] = {"n": len(xs), "mean": round(mu, 6), "sd": None if sd is None else round(sd, 6)}
            if len(xs) >= MIN_DAYS_PER_CELL and sd is not None and abs(mu) > 0 and sd / abs(mu) > SPLIT_CV:
                split.append(f"{c} / {line}：{len(xs)} 天，标准差 / |均值| = {sd / abs(mu):.1f}")
        stats[c] = st
    cs = [c for c in cells if cells[c]["days"] >= MIN_DAYS_PER_CELL]
    for i, a in enumerate(cs):
        for b in cs[i + 1:]:
            common = set(stats[a]) & set(stats[b]) - {"days"}
            if common and all(abs(stats[a][l]["mean"] - stats[b][l]["mean"]) < MERGE_DIFF for l in common):
                merge.append(f"{a} 与 {b}：各线日收益均值差都 < {MERGE_DIFF * 1e4:.0f}bp")
    n = len(recs)
    newcell = (n > 0 and u0 / n > U0_SHARE)
    enough = any(e["days"] >= MIN_DAYS_PER_CELL and e["lines"] for e in cells.values())
    summ = {"month": month, "made_at": now().isoformat(timespec="seconds"), "trading_days": len(days), "labeled": n,
            "missing": missing, "late": late, "u0_days": u0, "u0_share": (round(u0 / n, 4) if n else None),
            "official_switches": sw, "intraday_alarm_days": alarms, "cells": stats,
            "proposals": {"split": split, "merge": merge, "maybe_new_cell": newcell},
            "enough_sample": enough, "thresholds": {"min_days_per_cell": MIN_DAYS_PER_CELL, "split_cv": SPLIT_CV, "merge_diff": MERGE_DIFF,
                                                     "u0_share": U0_SHARE, "status": "待测建议"},
            "grid_changed": False, "note": "只出报告和方案；任何拆、并、新开都要先样本外回测，再经你批准，另存新格子版本"}
    out = outroot / month; out.mkdir(parents=True, exist_ok=True)
    (out / "summary.json").write_text(json.dumps(summ, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    L = [f"# 行情格子每月体检 {month}", "",
         f"- 生成：{summ['made_at']}（America/Toronto）。只出报告和方案，没改任何格子；改格子只能先回测、再经你批准。",
         f"- 交易日 {len(days)} 天，有正式标签 {n} 天，缺 {len(missing)} 天{('（' + '、'.join(missing) + '）') if missing else ''}，开盘后补写 {len(late)} 天。",
         f"- 极端/未知 {u0} 天" + (f"（占 {u0 / n:.0%}）" if n else "") + f"；正式切换 {sw} 次；盘中硬触发报警 {alarms} 天。", "",
         "## 各格天数与各线日收益", "", "| 格 | 天数 | 各线日收益均值（天数） |", "|---|---|---|"]
    for c, st in stats.items():
        ls = "；".join(f"{l} {v['mean']:+.4%}（{v['n']}）" for l, v in st.items() if l != "days") or "未知（还没挂上盈亏）"
        L.append(f"| {c} | {st['days']} | {ls} |")
    L += ["", "## 体检结论（门槛都是待测建议）", ""]
    if not enough:
        L.append(f"- **样本不足：** 没有任何一格攒够 {MIN_DAYS_PER_CELL} 天且挂上了盈亏，本月不出拆格 / 并格建议。")
    L.append("- 拆格候选：" + ("；".join(split) if split else "无"))
    L.append("- 并格候选：" + ("；".join(merge) if merge else "无"))
    L.append("- 可能的新格：" + (f"是（极端/未知占比超过 {U0_SHARE:.0%}，要复查这些天）" if newcell else "否"))
    L += ["", "## 下一步", "", "- 有候选时：先写 PREREG 做样本外回测，证明新切法更赚钱（或同样赚钱但更稳、更清楚），再送你批；批准后另存格子新版本、旧版归档、受影响工具重测。",
          "- 本报告送达你之后，记一笔：`python3 tools/regime/health_check.py record-delivery --month " + month + " --ref <消息编号> --how \"…\"`。"]
    (out / "REPORT.md").write_text("\n".join(L) + "\n", encoding="utf-8")
    print(f"REGIME-HEALTH {month}：标签 {n}/{len(days)} 天，缺 {len(missing)}，U0 {u0}，切换 {sw}，"
          f"拆 {len(split)} 并 {len(merge)} 新格 {'是' if newcell else '否'}{'' if enough else '（样本不足，不出建议）'} → {out.relative_to(REPO) if out.is_relative_to(REPO) else out}/REPORT.md")
    return summ


def record_delivery(month: str, ref: str, how: str) -> int:
    rep = OUTROOT / month / "REPORT.md"
    if not rep.is_file():
        print(f"没有 {rep.relative_to(REPO)}，先跑 run"); return 1
    row = {"month": month, "delivered_at": now().isoformat(timespec="seconds"), "how": how, "ref": ref,
           "report": str(rep.relative_to(REPO)), "report_sha256": hashlib.sha256(rep.read_bytes()).hexdigest()}
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    print(f"REGIME-HEALTH 已记送达：{month} {ref}"); return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(); sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("run"); a.add_argument("--month")
    b = sub.add_parser("record-delivery"); b.add_argument("--month", required=True); b.add_argument("--ref", required=True); b.add_argument("--how", required=True)
    x = ap.parse_args(argv)
    if x.cmd == "run":
        t = now().date().replace(day=1) - dt.timedelta(days=1)
        run(x.month or t.strftime("%Y-%m")); return 0
    return record_delivery(x.month, x.ref, x.how)


if __name__ == "__main__":
    sys.exit(main())
