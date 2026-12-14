#!/usr/bin/env python3
"""排期标签校验（ROA-140 / t626u，2026-11-30 建）。

唯一的「什么算合法排期标签」定义。tip_store.commit、tools/schedule_assign.py 和
tools/test_schedule_check.py 都从这里导入，不另写一份。

合法标签只有两种：
  1. governance/dated_jobs.json 里真实存在的任务 id（大小写不敏感，必须完全相同；
     不接受 c19 / C37 这类光秃秃的承诺代码，也不接受 "c37 later" 这类占位词）；
  2. 当天测标签（SAME_DAY_LABELS）。

数据受阻（blocked）不是批次：schedule 写成
  {"kind": "blocked", "label": <复核任务 id，必须是真实 dated job>,
   "blocked_on": <缺什么数据>, "unblock_condition": <到什么条件才可排进测试批>,
   "reason": ...}
复核任务到期时逐条重查；status 仍是「待测」，不得丢弃、不得降低标准。

11/30 的 70 条（c19-crd1-reread / needs-alt-data / c37 later / c19-daily-sharadar）
都是一次性入库脚本自己发明的占位标签，dated_jobs 里从来没有这些 id。
"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

SAME_DAY_LABELS = frozenset({"same-day", "sameday", "same_day", "当天测", "当天"})
PENDING_STATUSES = frozenset({"待测", "queued", "pending", "Queued", "Pending"})
BLOCKED_REQUIRED = ("blocked_on", "unblock_condition", "reason")


class ScheduleLabelError(ValueError):
    pass


def dated_jobs_path(root: Path | None = None) -> Path:
    return Path(root or ROOT) / "governance" / "dated_jobs.json"


def load_job_ids(root: Path | None = None) -> dict[str, dict]:
    p = dated_jobs_path(root)
    doc = json.loads(p.read_text(encoding="utf-8"))
    out = {}
    for j in doc.get("jobs") or []:
        jid = str(j.get("id") or "").strip()
        if jid:
            out[jid.lower()] = j
    return out


def is_same_day(label: str) -> bool:
    s = (label or "").strip()
    return s in SAME_DAY_LABELS or s.lower() in SAME_DAY_LABELS


def label_problem(sched, jobs_by_lower: dict[str, dict]) -> str | None:
    """返回问题描述；合法则返回 None。只查「标签是不是真实 id / 受阻字段齐不齐」，
    不查到期（到期未果由 test_schedule_check 负责）。"""
    if not isinstance(sched, dict):
        return "schedule 不是对象"
    label = str(sched.get("label") or "").strip()
    if not label:
        return "schedule.label 为空"
    if not str(sched.get("reason") or "").strip():
        return f"标签 {label} 缺少一行原因"
    kind = str(sched.get("kind") or "").strip()
    if is_same_day(label):
        if kind == "blocked":
            return "受阻条目不能标当天测"
        return None
    job = jobs_by_lower.get(label.lower())
    if job is None:
        return (f"标签 {label!r} 不是 governance/dated_jobs.json 里的真实任务 id"
                "（不许写占位标签；先建任务或改标到已有任务，受阻条目用 kind=blocked + 复核任务 id）")
    if str(job.get("id")) != label:
        return f"标签 {label!r} 与任务 id {job.get('id')!r} 大小写不一致，必须原样写 id"
    if kind == "blocked":
        miss = [k for k in BLOCKED_REQUIRED if not str(sched.get(k) or "").strip()]
        if miss:
            return f"受阻条目缺字段 {miss}"
    elif kind:
        return f"未知 schedule.kind {kind!r}（只允许空或 blocked）"
    return None


def check_records(records, jobs_by_lower: dict[str, dict], *, require_for_ids: set[str] | None = None) -> list[str]:
    """检查所有带 schedule 的记录；require_for_ids 里状态为待测的必须有 schedule。"""
    bad = []
    for rec in records or []:
        tid = str((rec or {}).get("id") or "?")
        sched = (rec or {}).get("schedule")
        status = str((rec or {}).get("status") or "").strip()
        if sched is None:
            if require_for_ids is not None and tid in require_for_ids and status in PENDING_STATUSES:
                bad.append(f"{tid}: 新入库的待测条目没有 schedule 排期标签")
            continue
        p = label_problem(sched, jobs_by_lower)
        if p:
            bad.append(f"{tid}: {p}")
    return bad
