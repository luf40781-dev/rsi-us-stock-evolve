#!/usr/bin/env python3
"""搜索总控（C124；用户 t736u 2026-12-02 18:18 America/Toronto 批准「按这个建，7:30 跑」；方案 results/search_controller_2026-12-02/REPORT.md §6.2）。

每天 7:30（America/Toronto）由用户建的例程跑一次：读四样东西，把「今日派单」写进 x_collection/search_directions.md。
  1 环节家底/缺口矩阵：robust_candidates/candidates.json 的 skeleton_element × status × situation（动量 M1–M9、稳健 R0–R7；M0 是判断层不是 tip 桶，不派）
  2 最近一次周六周析：results/rules_usage_weekly/YYYY-Www.json 的 regime_gaps（自身为负的格子）
  3 当天行情标签：results/situation_daily/<日期>.json（没有当天就用最近一个，并写明）
  4 昨天派单结果：results/search_controller/dispatch_<昨天>.json + 各渠道查询日志 + 当天新收的保留 tip
每个渠道 1–3 个环节题：渠道 G 3 个、x-40 2 个、youtube-daily 1 个（只派视频能复现的环节）。
不派：x-10-15（它自己有每天 500 页和当日增量规则）、博主深扒（改排队优先级要用户批）、x-10 / Reddit / Form 4 / 书和访谈。
不改渠道清单、不写正式渠道条数、不降任何入库标准；打分只决定「今天先搜哪一环」，不是收录门槛。

打分（越高越该搜）：
  score = 10/(1+该环节保留 tip 数) − min(0.8×base, 0.03×待测数) + 4/(1+保留 tip 里属于今天行情格的数) + 3/(1+保留 tip 里属于周析负格的数)×(该环节与周析负格同线)
          − 0.5×min(昨天新收的该环节保留 tip, 4) − 3×(该渠道×环节连续两天空手) − 2×(同题已连续派 3 天)
幂等：当天小节已存在就不重写（--force 才在原位按原编号重写）；--dry-run 只打印、不写任何文件。
用法：python3 tools/search_controller.py run [--date YYYY-MM-DD] [--dry-run] [--force] [--preview FILE]
      python3 tools/search_controller.py --self-test
"""
from __future__ import annotations

import argparse
import datetime as dt
import glob
import json
import os
import re
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SD_REL = "x_collection/search_directions.md"
STATE_DIR = "results/search_controller"
BEGIN = "<!-- SD-CONTROLLER:BEGIN {d} 自动生成，勿手改：python3 tools/search_controller.py run -->"
END = "<!-- SD-CONTROLLER:END {d} -->"
TAG = "【总控派单】"

# 环节：名称、英文/中文搜索词（取自 COLLECTION_SPEC.md §5.3 的定义；只是搜索词，不是收录门槛）、视频是否能复现
ELEMENTS = {
    "M1": ("动量·选股与排序", 'RS rating leaders "relative strength" ranking stock selection industry group IPO leaders', "选股 排序 相对强弱 龙头 行业 EPS", False),
    "M2": ("动量·形态与入场触发", 'breakout pullback VCP "episodic pivot" gap "new high" entry trigger backtest', "突破 回踩 形态 跳空 新高 入场触发", True),
    "M3": ("动量·止损", '"initial stop" "stop loss" ATR stop placement momentum breakout study', "初始止损 ATR 止损位置", False),
    "M4": ("动量·出场与持仓管理", 'trailing stop "sell into strength" partial profits "time stop" climax exit momentum stocks', "移动止盈 分批卖 时间止损 高潮卖", True),
    "M5": ("动量·仓位与加仓", 'pyramiding "position sizing" "risk per trade" volatility-based sizing momentum', "仓位 加仓 每笔风险 波动定仓", True),
    "M6": ("动量·大势与环境开关", '"market filter" breadth "distribution days" "follow-through day" "market health" exposure rules', "大盘过滤 宽度 派发日 市场健康度 环境开关", False),
    "M7": ("动量·组合风控与回撤刹车", '"drawdown brake" portfolio heat "equity curve" exposure "losing streak" cut size', "回撤刹车 组合风控 连亏减仓 敞口", False),
    "M8": ("动量·执行与盘中", 'intraday "opening range" VWAP "minute bars" execution momentum entry slippage', "盘中 开盘区间 VWAP 分钟 滑点", True),
    "M9": ("动量·跌市进攻/做空对冲", 'short setups bear market "failed breakout" hedge inverse ETF momentum short rules backtest', "做空 对冲 跌市 反向ETF 熊市", False),
    "R0": ("稳健·行情判断/宏观识别", 'regime detection VIX yield curve recession breadth sentiment indicator backtest', "行情判断 VIX 利率 衰退 宽度 情绪", False),
    "R1": ("稳健·资产池与配置/轮动", 'asset allocation sector rotation ETF momentum rotation "all weather" backtest', "资产配置 行业轮动 ETF 轮动", False),
    "R2": ("稳健·进出场开关/趋势择时", '200-day moving average trend timing "dual momentum" crossover tactical asset allocation', "200日线 趋势择时 双动量 均线交叉", True),
    "R3": ("稳健·防守与空仓资金去处", 'defensive rotation TLT IEF gold T-bill "cash sleeve" safe haven bear market backtest', "防守 债 金 短债 空仓资金 避险", False),
    "R4": ("稳健·短线叠加", '"mean reversion" RSI(2) IBS oversold "turn of the month" overnight calendar effect backtest', "均值回归 超卖 月末 隔夜 日历", True),
    "R5": ("稳健·杠杆与仓位上量", 'leveraged ETF "volatility target" "risk parity" Kelly leverage backtest drawdown', "杠杆 波动目标 风险平价 仓位上量", True),
    "R6": ("稳健·止损与回撤风控", 'drawdown control stop loss circuit breaker portfolio protection rules backtest', "止损 回撤风控 刹车", False),
    "R7": ("稳健·执行与再平衡", 'rebalancing frequency transaction costs slippage execution tactical portfolio', "再平衡 成本 滑点 执行", True),
}
# 「体系完善」类（P-sys；2026-12-02 用户 t744u 批准，总纲 v1.18 §17.10）：每天最多 1 个方向，**额外追加**、不占用赚钱方法的 6 个名额；
# 按日期轮换（8 个方向各 8 天一轮），派给 x-40（x-40 当天共 ≤3 题）。搜的是「怎样把研究 / 治理 / 验证体系做得更可靠」，不是赚钱方法，
# 不进候选库的环节桶（元素名 SYS1–SYS8，不是 M/R 环节），收录门槛不降。
SYS_DIRS = [
    ("SYS1", "体系·回测统计检验与过拟合", 'backtest overfitting "deflated Sharpe" "probability of backtest overfitting" bootstrap permutation walk-forward validation', "回测过拟合 夏普检验 置换检验 前向验证"),
    ("SYS2", "体系·前视偏差与数据泄漏", 'lookahead bias data leakage point-in-time survivorship bias backtest checklist', "前视偏差 数据泄漏 时点数据 幸存者偏差"),
    ("SYS3", "体系·策略衰减与上下线管理", 'strategy decay monitoring alpha decay "strategy retirement" regime-dependent performance live vs backtest', "策略衰减 监控 上下线 实盘对比回测"),
    ("SYS4", "体系·研究治理与审计留痕", 'research governance pre-registration experiment tracking audit trail trial ledger quant research process', "研究治理 预注册 实验记录 审计留痕"),
    ("SYS5", "体系·对立复核与同行评审", 'adversarial review red team quant research peer review multi-agent verification trading strategy', "对立复核 红队 同行评审 多智能体核对"),
    ("SYS6", "体系·数据质量与指标口径", 'market data quality checks reconciliation corporate actions adjusted prices data validation backtest', "数据质量 对账 复权 口径一致"),
    ("SYS7", "体系·成本滑点与执行现实", 'transaction cost model slippage realistic backtest execution shortfall retail trading', "交易成本 滑点 执行偏差 真实回测"),
    ("SYS8", "体系·自动化运行健康与报警", 'trading automation monitoring alerting kill switch runbook paper trading reconciliation', "自动化监控 报警 熔断 运行手册 模拟盘对账"),
]
NOT_DISPATCHED = {"M0": "M0 是判断层不是 tip 桶（知识搜集规范草案），由 R0 与行情标签承接"}
# 渠道（方向本里「执行：」写法）→ 查询日志通道码、每天题数
CHANNELS = [("渠道 G", "g", 3), ("x-40", "x40", 2), ("youtube-daily", "yt", 1)]
# 周析 regime_gaps 的格 → 偏防守/偏进攻的环节（同线内）
CELL_RX = {"S1": r"S1(?!\d)|牛市|上升趋势", "S2": r"S2(?!\d)|跌破 ?200|熊", "S3": r"S3(?!\d)|高波动", "S5": r"S5(?!\d)",
           "S7": r"S7(?!\d)|利率", "S10": r"S10(?!\d)|中回撤", "S11": r"S11(?!\d)|崩盘|深回撤"}
KEPT_PREFIX = "keep"


def jload(p: Path, default=None):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def kept(t: dict) -> bool:
    return str(t.get("vetting_verdict") or "").startswith(KEPT_PREFIX)


def elems(t: dict) -> list:
    sk = t.get("skeleton_element", t.get("主线环节"))
    items = sk if isinstance(sk, list) else [x for x in re.split(r"[、,，/ ]+", str(sk or "")) if x]
    return [e for e in items if e in ELEMENTS or e == "M0"]


def cells_of(text: str) -> set:
    return {c for c, rx in CELL_RX.items() if re.search(rx, text or "")}


def sit_text(t: dict) -> str:
    s = t.get("situation", t.get("情景"))
    return " ".join(s) if isinstance(s, list) else str(s or "")


# ---------- 输入 1：环节家底 / 缺口矩阵 ----------
def inventory(repo: Path) -> dict:
    cands = (jload(repo / "robust_candidates/candidates.json", {}) or {}).get("candidates", [])
    inv = {e: {"kept": 0, "pending": 0, "total": 0, "cells": {}, "new": {}} for e in ELEMENTS}
    for t in cands:
        for e in elems(t):
            if e not in inv:
                continue
            r = inv[e]
            r["total"] += 1
            if t.get("status") == "待测":
                r["pending"] += 1
            if kept(t):
                r["kept"] += 1
                for c in cells_of(sit_text(t)):
                    r["cells"][c] = r["cells"].get(c, 0) + 1
                if t.get("collected_on"):
                    r["new"][t["collected_on"]] = r["new"].get(t["collected_on"], 0) + 1
    return inv


# ---------- 输入 2：最近一次周析 ----------
def weekly(repo: Path, day: str) -> dict:
    fs = sorted(glob.glob(str(repo / "results/rules_usage_weekly/*.json")))
    if not fs:
        return {"file": None, "neg_cells": {"M": [], "R": []}, "note": "没有周析文件"}
    d = jload(Path(fs[-1]), {}) or {}
    neg = {"M": set(), "R": set()}
    for g in d.get("regime_gaps") or []:
        if (g.get("ann") or 0) < 0:
            code = next(iter(cells_of(str(g.get("cell")))), None)
            if code:
                neg["M" if str(g.get("line", "")).startswith("mom") else "R"].add(code)
    wd = d.get("write_day") or ""
    age = (dt.date.fromisoformat(day) - dt.date.fromisoformat(wd)).days if wd else None
    return {"file": os.path.relpath(fs[-1], repo), "week": d.get("week"), "write_day": wd, "age_days": age,
            "neg_cells": {k: sorted(v) for k, v in neg.items()}, "note": "" if age is not None and age <= 8 else "周析超过 8 天未更新"}


# ---------- 输入 3：当天行情标签 ----------
def regime(repo: Path, day: str) -> dict:
    fs = sorted(f for f in glob.glob(str(repo / "results/situation_daily/????-??-??.json")) if os.path.basename(f)[:10] <= day)
    if not fs:
        return {"file": None, "label": [], "cells": [], "note": "没有行情标签文件"}
    d = jload(Path(fs[-1]), {}) or {}
    d0 = os.path.basename(fs[-1])[:10]
    off = d.get("official")
    if isinstance(off, dict) and off.get("cells"):   # 正式格式（detect_regime label 写的当天标签）
        return {"file": os.path.relpath(fs[-1], repo), "label_date": d0, "label": [off.get("label") or "+".join(off["cells"])],
                "cells": sorted(set(off["cells"]) & set(CELL_RX)), "all_cells": off["cells"],
                "note": "" if d0 == day else f"没有 {day} 的标签，用最近的 {d0}"}
    blk = d.get("after") or d.get("before") or {}
    fb = d.get("before") or {}
    label, cells = [], set()
    for k, v in blk.items():
        off = (v or {}).get("official")
        if off in (None, "-", "未知"):
            off = (fb.get(k) or {}).get("official")
        if off and off not in ("-", "未知"):
            label.append(f"{k}:{off}")
            cells |= cells_of(off)
    return {"file": os.path.relpath(fs[-1], repo), "label_date": d0, "label": label, "cells": sorted(cells),
            "note": "" if d0 == day else f"没有 {day} 的标签，用最近的 {d0}"}


# ---------- 输入 4：昨天派单结果 ----------
def logged_sd_ids(repo: Path, ch: str, days: list) -> set:
    ids = set()
    for d in days:
        p = repo / "x_collection/youtube/query_log" / f"{d}.jsonl" if ch == "yt" else repo / "x_collection/query_log" / f"{d}-{ch}.jsonl"
        if not p.exists():
            continue
        for l in p.read_text(encoding="utf-8").splitlines():
            if l.strip():
                try:
                    r = json.loads(l)
                except ValueError:
                    continue
                ids |= set(re.findall(r"SD-\d{4}-\d{2}-\d{2}-\d+", f"{r.get('direction', '')} {r.get('note', '')}"))
    return ids


def kept_found(repo: Path, element: str, days: list) -> dict:
    """days 内新收的保留 tip：strict=search_direction 写了本派单 id 的由调用方另算；这里给 loose=环节相符。"""
    cands = (jload(repo / "robust_candidates/candidates.json", {}) or {}).get("candidates", [])
    ids = [t["id"] for t in cands if kept(t) and element in elems(t) and t.get("collected_on") in days and not t.get("backfill") == t.get("collected_on")]
    return {"loose": len(ids), "tips": ids}


def evaluate_dispatch(repo: Path, rec: dict, upto: str) -> list:
    """对一份派单记录逐题核对：搜了没（SD id 在 D..D+1 且 ≤upto 的日志里）、搜出了什么。"""
    D = dt.date.fromisoformat(rec["date"])
    days = [(D + dt.timedelta(k)).isoformat() for k in (0, 1) if D + dt.timedelta(k) <= dt.date.fromisoformat(upto)]
    cands = (jload(repo / "robust_candidates/candidates.json", {}) or {}).get("candidates", [])
    out = []
    for tp in rec.get("topics", []):
        searched = tp["id"] in logged_sd_ids(repo, tp["log_channel"], days)
        strict = [t["id"] for t in cands if tp["id"] in str(t.get("search_direction") or "") and kept(t)]
        loose = kept_found(repo, tp["element"], days)
        out.append({"id": tp["id"], "channel": tp["channel"], "element": tp["element"], "searched": searched,
                    "found_strict": strict, "found_loose": loose["tips"],
                    "empty": searched and not strict and not loose["tips"], "window": [days[0], days[-1]]})
    return out


def prev_records(repo: Path, day: str, n: int = 3) -> list:
    out = []
    for k in range(1, n + 1):
        d = (dt.date.fromisoformat(day) - dt.timedelta(k)).isoformat()
        r = jload(repo / STATE_DIR / f"dispatch_{d}.json")
        if r:
            out.append(r)
    return out


# ---------- 打分与派单 ----------
def score_all(repo: Path, day: str) -> dict:
    inv, wk, rg = inventory(repo), weekly(repo, day), regime(repo, day)
    yday = (dt.date.fromisoformat(day) - dt.timedelta(1)).isoformat()
    prev = prev_records(repo, day)
    yrec = next((r for r in prev if r["date"] == yday), None)
    yres = evaluate_dispatch(repo, yrec, day) if yrec else []
    empty_pairs = set()
    if len(prev) >= 2 and prev[0]["date"] == yday and prev[1]["date"] == (dt.date.fromisoformat(day) - dt.timedelta(2)).isoformat():
        e0 = {(x["channel"], x["element"]) for x in evaluate_dispatch(repo, prev[0], day) if x["empty"]}
        e1 = {(x["channel"], x["element"]) for x in evaluate_dispatch(repo, prev[1], day) if x["empty"]}
        empty_pairs = e0 & e1
    streak3 = set()
    if len(prev) >= 3:
        s = [{(t["channel"], t["element"]) for t in r.get("topics", [])} for r in prev[:3]]
        streak3 = s[0] & s[1] & s[2]
    rows = {}
    for e, r in inv.items():
        base = 10.0 / (1 + r["kept"])
        pen = min(0.8 * base, 0.03 * r["pending"])
        cell_n = sum(r["cells"].get(c, 0) for c in rg["cells"])
        cellgap = 4.0 / (1 + cell_n) if rg["cells"] else 0.0
        negs = wk["neg_cells"].get(e[0], [])
        wk_n = sum(r["cells"].get(c, 0) for c in negs)
        wkgap = 3.0 / (1 + wk_n) if negs else 0.0
        ynew = r["new"].get(yday, 0)
        rows[e] = {"score": base - pen + cellgap + wkgap - 0.5 * min(ynew, 4), "kept": r["kept"], "pending": r["pending"],
                   "cell_n": cell_n, "wk_n": wk_n, "yday_new": ynew, "base": round(base, 2), "backlog_pen": round(pen, 2),
                   "cellgap": round(cellgap, 2), "wkgap": round(wkgap, 2)}
    return {"day": day, "inv": inv, "weekly": wk, "regime": rg, "yday": yday, "yday_results": yres, "empty_pairs": sorted(empty_pairs),
            "streak3": sorted(streak3), "rows": rows}


def choose(ctx: dict) -> list:
    rows = ctx["rows"]
    used, topics = set(), []
    for ch, logch, n in CHANNELS:
        pool = [e for e in rows if e not in used and (ch != "youtube-daily" or ELEMENTS[e][3])]
        adj = {}
        for e in pool:
            s = rows[e]["score"]
            if (ch, e) in {tuple(x) for x in ctx["empty_pairs"]}:
                s -= 3
            if (ch, e) in {tuple(x) for x in ctx["streak3"]}:
                s -= 2
            adj[e] = s
        for e in sorted(pool, key=lambda x: (-adj[x], x))[:n]:
            used.add(e)
            topics.append({"channel": ch, "log_channel": logch, "element": e, "score": round(adj[e], 2)})
    key = SYS_DIRS[dt.date.fromisoformat(ctx["day"]).toordinal() % len(SYS_DIRS)][0] if ctx.get("day") else None
    if key:   # 额外 1 题，不占赚钱方法名额
        topics.append({"channel": "x-40", "log_channel": "x40", "element": key, "score": 0.0})
    return topics


# ---------- 方向本 ----------
def next_number(text: str, day: str, exclude_block: tuple | None = None) -> int:
    base = text
    if exclude_block:
        base = text[:exclude_block[0]] + text[exclude_block[1]:]
    cur, nums = None, []
    for line in base.splitlines():
        m = re.match(r"^##+\s*(\d{4}-\d{2}-\d{2})", line)
        if m:
            cur = m.group(1)
            continue
        m = re.match(r"^\s*(\d+)[.、)]\s*", line)
        if cur == day and m:
            nums.append(int(m.group(1)))
    return max(nums) + 1 if nums else 1


def block_span(text: str, day: str):
    m = re.search(re.escape(f"<!-- SD-CONTROLLER:BEGIN {day}") + r".*?" + re.escape(END.format(d=day)) + r"\n?", text, re.S)
    return (m.start(), m.end()) if m else None


def fmt_section(day: str, ctx: dict, topics: list, start: int) -> str:
    rg, wk = ctx["regime"], ctx["weekly"]
    lines = [f"## {day}（搜索总控今日派单，tools/search_controller.py；C124 / t736u）",
             BEGIN.format(d=day),
             f"> 今日行情标签：{'、'.join(rg['label']) or '无'}（{rg.get('file') or '无文件'}{('；' + rg['note']) if rg['note'] else ''}）。"
             f"周析：{wk.get('week') or '无'}，自身为负的格子 动量 {wk['neg_cells']['M'] or '无'} / 稳健 {wk['neg_cells']['R'] or '无'}。",
             f"> 每个渠道今天只派 1–3 个环节题，不降入库标准；查询用 `python3 tools/x_query_log.py add <通道> <tag> '<query>' --direction SD-{day}-N` 标方向 id。"
             f"次日核对「搜了没」「搜出了什么」，同一渠道×环节连续两天空手报警。"]
    n = start
    for t in topics:
        e = t["element"]
        t["id"] = f"SD-{day}-{n}"; t["n"] = n
        if e.startswith("SYS"):
            name, en, cn = next((x[1], x[2], x[3]) for x in SYS_DIRS if x[0] == e)
            lines.append(f"{n}. {TAG}【体系完善】{name}：{en} / {cn}；这是额外的第 7 题（每天最多 1 个，按日期轮换，不占赚钱方法名额）：找「怎样把我们的研究和验证体系做得更可靠」的做法，不是赚钱方法；"
                         f"收录门槛不变。【方向 id {t['id']}；环节：{e}；执行：{t['channel']}】")
            n += 1
            continue
        name, en, cn, _ = ELEMENTS[e]; r = ctx["rows"][e]
        why = (f"该环节保留 tip {r['kept']} 条、待测 {r['pending']} 条、今天行情格里 {r['cell_n']} 条、周析负格里 {r['wk_n']} 条；得分 {t['score']}")
        lines.append(f"{n}. {TAG}{name}：{en} / {cn}；{why}。"
                     f"【方向 id {t['id']}；环节：{e}；执行：{t['channel']}】")
        n += 1
    lines.append(END.format(d=day))
    return "\n".join(lines) + "\n\n"


def insert_section(text: str, section: str) -> str:
    m = re.search(r"^## ", text, re.M)
    pos = m.start() if m else len(text)
    return text[:pos] + section + text[pos:]


def run(repo: Path, day: str, dry: bool, force: bool = False) -> dict:
    sdp = repo / SD_REL
    text = sdp.read_text(encoding="utf-8") if sdp.exists() else "# 知识来源搜索方向\n\n"
    span = block_span(text, day)
    ctx = score_all(repo, day)
    if span and not force:
        existing = jload(repo / STATE_DIR / f"dispatch_{day}.json")
        return {"date": day, "status": "already_dispatched", "dispatch": existing, "ctx": ctx}
    topics = choose(ctx)
    start = next_number(text, day, span)
    if span:  # --force：按原编号原位重写
        m0 = re.search(r"^## [^\n]*\n(?=" + re.escape(f"<!-- SD-CONTROLLER:BEGIN {day}") + ")", text[:span[0]][-400:], re.M)
        hdr_start = span[0] - (len(text[:span[0]][-400:]) - m0.start()) if m0 else span[0]
        mnum = re.search(r"^(\d+)[.、)]", text[span[0]:span[1]], re.M)
        start = int(mnum.group(1)) if mnum else start
        text = text[:hdr_start] + text[span[1]:]
    section = fmt_section(day, ctx, topics, start)
    new = insert_section(text, section)
    rec = {"date": day, "generated": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
           "regime": ctx["regime"], "weekly": {k: ctx["weekly"].get(k) for k in ("file", "week", "neg_cells", "age_days")},
           "topics": [{k: t[k] for k in ("id", "channel", "log_channel", "element", "score")} for t in topics],
           "yesterday_results": ctx["yday_results"], "empty_pairs": ctx["empty_pairs"]}
    out = {"date": day, "status": "dry_run" if dry else "written", "dispatch": rec, "section": section, "ctx": ctx}
    if not dry:
        (repo / STATE_DIR).mkdir(parents=True, exist_ok=True)
        tmp = sdp.with_suffix(".md.tmp")
        tmp.write_text(new, encoding="utf-8"); os.replace(tmp, sdp)
        (repo / STATE_DIR / f"dispatch_{day}.json").write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
        try:  # 汇总块跟着最新小节走（总控小节就是当天最新小节）
            sys.path.insert(0, str(Path(__file__).resolve().parent))
            import search_directions_rollup as ru
            ru.refresh(sdp)
        except Exception as ex:  # noqa: BLE001
            out["rollup_error"] = str(ex)
    return out


def cands_all(repo: Path) -> list:
    return (jload(repo / "robust_candidates/candidates.json", {}) or {}).get("candidates", [])


def n_tagged(repo: Path) -> int:
    return sum(1 for t in cands_all(repo) if elems(t))


def self_test() -> int:
    with tempfile.TemporaryDirectory() as d:
        r = Path(d)
        (r / "x_collection").mkdir(); (r / "robust_candidates").mkdir(); (r / "results/situation_daily").mkdir(parents=True)
        (r / "results/rules_usage_weekly").mkdir(parents=True)
        mk = lambda i, el, st="待测", v="keep", on="2026-12-01", sit="S1 牛市": {"id": i, "skeleton_element": el, "status": st, "vetting_verdict": v,
                                                                                    "collected_on": on, "situation": sit}
        cands = [mk("tip_1", ["M2"]), mk("tip_2", ["M2"]), mk("tip_3", ["M9"], sit="S2 跌破200日线"), mk("tip_4", ["R4"], v="reject"),
                 mk("tip_5", ["R4"]), mk("tip_6", ["R3"], on="2026-12-02")]
        (r / "robust_candidates/candidates.json").write_text(json.dumps({"candidates": cands}), encoding="utf-8")
        (r / "results/situation_daily/2026-12-02.json").write_text(json.dumps({"after": {"trend": {"official": "S1"}, "vix": {"official": "未知"}},
                                                                              "before": {"vix": {"official": "S3"}}}), encoding="utf-8")
        (r / "results/rules_usage_weekly/2026-W48.json").write_text(json.dumps({"week": "2026-W48", "write_day": "2026-11-30",
            "regime_gaps": [{"cell": "S2 趋势下", "line": "mom_x", "ann": -0.2}, {"cell": "S11 回撤", "line": "whole_2_3", "ann": 0.1}]}), encoding="utf-8")
        (r / SD_REL).write_text("# 方向\n\n## 2026-12-03（别的小节）\n1. 旧方向 执行：x-40\n\n## 2026-11-30（x）\n1. 旧 执行：x-40\n", encoding="utf-8")
        assert n_tagged(r) == 6 and len(cands_all(r)) == 6
        inv = inventory(r)
        assert inv["M2"]["kept"] == 2 and inv["R4"]["kept"] == 1 and inv["R4"]["total"] == 2 and "M0" not in inv
        rg = regime(r, "2026-12-03")
        assert set(rg["cells"]) == {"S1", "S3"} and "最近的" in rg["note"], rg
        wk = weekly(r, "2026-12-03")
        assert wk["neg_cells"]["M"] == ["S2"] and wk["neg_cells"]["R"] == [], wk
        o = run(r, "2026-12-03", dry=True)
        assert o["status"] == "dry_run" and "总控派单" in o["section"]
        assert (r / SD_REL).read_text(encoding="utf-8").count("SD-CONTROLLER") == 0, "dry-run 不许写文件"
        ts = o["dispatch"]["topics"]
        assert [t["channel"] for t in ts] == ["渠道 G"] * 3 + ["x-40"] * 2 + ["youtube-daily"] + ["x-40"], ts
        assert ts[-1]["element"].startswith("SYS") and sum(1 for t in ts if t["element"].startswith("SYS")) == 1, "体系完善每天最多 1 个且是额外追加"
        assert len({t["element"] for t in ts}) == 7, "同一天一个环节只派一个渠道"
        assert all(ELEMENTS[t["element"]][3] for t in ts if t["channel"] == "youtube-daily")
        assert len({t["element"] for t in ts if not t["element"].startswith("SYS")}) == 6, "赚钱方法仍是 6 题，没被挤掉"
        assert ts[0]["id"] == "SD-2026-12-03-2", ts[0]  # 接在已有的 12-03 小节编号后
        o1 = run(r, "2026-12-03", dry=False)
        assert o1["status"] == "written" and (r / STATE_DIR / "dispatch_2026-12-03.json").exists()
        t1 = (r / SD_REL).read_text(encoding="utf-8")
        assert t1.count("SD-CONTROLLER:BEGIN") == 1 and t1.index("搜索总控今日派单") < t1.index("别的小节")
        o2 = run(r, "2026-12-03", dry=False)
        assert o2["status"] == "already_dispatched" and (r / SD_REL).read_text(encoding="utf-8") == t1, "幂等"
        o3 = run(r, "2026-12-03", dry=False, force=True)
        t3 = (r / SD_REL).read_text(encoding="utf-8")
        assert o3["status"] == "written" and t3.count("SD-CONTROLLER:BEGIN") == 1 and o3["dispatch"]["topics"][0]["id"] == "SD-2026-12-03-2", o3["dispatch"]["topics"]
        # 昨天结果：没搜 → searched False；搜了且没新 tip → empty
        rec = jload(r / STATE_DIR / "dispatch_2026-12-03.json")
        res = evaluate_dispatch(r, rec, "2026-12-04")
        assert all(not x["searched"] for x in res)
        tp = rec["topics"][0]
        ql = r / "x_collection/query_log"; ql.mkdir()
        (ql / f"2026-12-04-{tp['log_channel']}.jsonl").write_text(json.dumps({"direction": tp["id"]}) + "\n", encoding="utf-8")
        res = evaluate_dispatch(r, rec, "2026-12-04")
        x = next(i for i in res if i["id"] == tp["id"])
        assert x["searched"] and x["empty"] == (not x["found_loose"]), x
    print("SELF-TEST OK search_controller：只读四类输入、每渠道 1–3 题、同日环节不重复、dry-run 不写、幂等、--force 原编号重写、搜了没/搜出了什么核对")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", nargs="?", default="run", choices=["run"])
    ap.add_argument("--date", default=dt.date.today().isoformat())
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--preview")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    o = run(REPO, a.date, a.dry_run, a.force)
    ctx = o["ctx"]
    inv = ctx["inv"]
    tagged = sum(r["total"] for r in inv.values())
    msg = [f"[{o['status']}] 搜索总控 {a.date}",
           f"环节标签覆盖（现算，M104 防线）：候选库 {len(cands_all(REPO))} 条里 {n_tagged(REPO)} 条带 skeleton_element（各环节记数合计 {tagged}）", f"行情：{ctx['regime']['label']}（{ctx['regime'].get('note') or '当天'}）",
           f"周析：{ctx['weekly'].get('week')}（{ctx['weekly'].get('note') or 'ok'}），负格 {ctx['weekly']['neg_cells']}",
           f"昨天（{ctx['yday']}）派单核对：{len(ctx['yday_results'])} 题" + ("" if ctx['yday_results'] else "（没有昨天的派单记录）")]
    for x in ctx["yday_results"]:
        msg.append(f"  - {x['id']} {x['channel']} {x['element']} 搜了={x['searched']} 搜出(严格/宽)={len(x['found_strict'])}/{len(x['found_loose'])} 空手={x['empty']}")
    if o.get("section"):
        msg.append("\n" + o["section"])
    elif o.get("dispatch"):
        msg.append("今日派单已存在，未改动：" + json.dumps([t["id"] for t in o["dispatch"]["topics"]], ensure_ascii=False))
    if o.get("rollup_error"):
        msg.append("汇总块刷新失败：" + o["rollup_error"])
    txt = "\n".join(msg)
    print(txt)
    if a.preview:
        Path(a.preview).write_text(txt + "\n", encoding="utf-8")
    return 1 if o.get("rollup_error") else 0


if __name__ == "__main__":
    sys.exit(main())
