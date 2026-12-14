#!/usr/bin/env python3
"""Shared locked read-modify-write for the tip registers.

Every writer of these three files must use this helper:

  * robust_candidates/candidates.json
  * seeds/all_tips.json
  * x_collection/pending_daily_observation.md

It takes flock locks/tips.lock, re-reads the current files under the lock,
applies in-memory edits, and refuses to write if any tip_id that was on
disk at load time would disappear (append-only safety check).

M024 / M015: every candidate ``status`` must be in ledger.CANDIDATE_ALLOWED_STATUSES
(imported from governance/ledger.py, not copied). Remarks go in a ``note`` field,
not the status. Each successful write appends one line to
governance/tip_store_write_log.jsonl so a later check can tell a tip_store
write from a direct edit of candidates.json.

ROA-140（t626u，2026-11-30）：commit 前校验每个 schedule.label 必须是
governance/dated_jobs.json 的真实任务 id（或当天测；数据受阻用 kind=blocked + 复核任务 id），
本轮新入库的待测条目必须带 schedule。定义在 tools/schedule_labels.py。改标请用
tools/schedule_assign.py（同时写 dated_jobs 成员名单）。

t571u: add_candidates / add_techniques 写入前做想法级软查重（tools/tip_dup_check.py）：高相似只警告，规范化标题完全相同才拒绝。

Usage::

    from tools.tip_store import TipStore
    with TipStore() as store:
        store.add_candidates([{"id": "tip_761", ...}])
        store.add_techniques([{"id": "tip_761", ...}])
        store.insert_observation(markdown, before_heading="## [tip_764")
        store.commit()

CLI::

    python3 tools/tip_store.py ids
    python3 tools/tip_store.py would-drop --candidates-json /tmp/new_c.json

Historical one-shot collectors under tools/collect/build_daily_2026-11-*.py
and tools/apply_tip_numbering_2026-11-27.py also wrote these files; they
must not be re-run against a stale in-memory copy. apply_tip_numbering
now refuses if it would drop ids.
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
LOCK_PATH = ROOT / "locks" / "tips.lock"
CAND_PATH = ROOT / "robust_candidates" / "candidates.json"
TIPS_PATH = ROOT / "seeds" / "all_tips.json"
OBS_PATH = ROOT / "x_collection" / "pending_daily_observation.md"
TIP_RE = re.compile(r"^tip_(\d+)$")
HEADING_TIP_RE = re.compile(r"tip_\d+")
# 观察项标题若明显是元信息（不是一条想法），可不写 tip_NNN
OBS_META_HEAD_RE = re.compile(r"每日 X 搜集|只记录的风险提示|审计|抽样|对照样本")
HIGH_ID_MIN = 640  # C80/C82 起 all_tips 与 candidates 必须成对
TZ = ZoneInfo("America/Toronto")


class TipStoreError(RuntimeError):
    pass


LOG_PATH = ROOT / "governance" / "tip_store_write_log.jsonl"
_ALLOWED_STATUSES = None  # lazy; always from ledger.py, never a local copy


def allowed_candidate_statuses():
    """总账认的状态词表。从 governance/ledger.py 导入，这里不另维护一份。"""
    global _ALLOWED_STATUSES
    if _ALLOWED_STATUSES is None:
        import importlib.util
        path = ROOT / "governance" / "ledger.py"
        spec = importlib.util.spec_from_file_location("_rsi_ledger_statuses", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _ALLOWED_STATUSES = mod.CANDIDATE_ALLOWED_STATUSES
    return _ALLOWED_STATUSES


def file_fingerprint(path: Path) -> dict:
    data = path.read_bytes()
    st = path.stat()
    return {"bytes": st.st_size, "mtime_ns": st.st_mtime_ns, "sha256": hashlib.sha256(data).hexdigest()}


def append_write_log(entry: dict, log_path: Path | None = None) -> None:
    path = Path(log_path) if log_path is not None else LOG_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def rel_posix(path: Path, root: Path) -> str:
    return path.resolve().relative_to(Path(root).resolve()).as_posix()


_SCHED_MOD = None


def _schedule_labels_mod():
    """tools/schedule_labels.py（排期标签唯一定义）；按文件路径导入，不依赖 sys.path。"""
    global _SCHED_MOD
    if _SCHED_MOD is None:
        import importlib.util
        path = Path(__file__).resolve().parent / "schedule_labels.py"
        spec = importlib.util.spec_from_file_location("_rsi_schedule_labels", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _SCHED_MOD = mod
    return _SCHED_MOD


def check_status_value(status, tip_id="?") -> str:
    s = "" if status is None else str(status).strip()
    if s not in allowed_candidate_statuses():
        raise TipStoreError(
            f"非法候选状态 {s!r}（id={tip_id}）。只能用总账词表 "
            f"CANDIDATE_PRETEST_STATUSES ∪ CANDIDATE_TESTED_STATUSES；"
            f"说明写 note 字段，不要写进 status。"
        )
    return s


def check_candidate_records(records, *, where="candidates") -> None:
    bad = []
    for rec in records or []:
        tid = (rec or {}).get("id") or "?"
        s = "" if rec is None or rec.get("status") is None else str(rec.get("status")).strip()
        if s not in allowed_candidate_statuses():
            bad.append((tid, s))
    if bad:
        shown = ", ".join(f"{t}={v!r}" for t, v in bad[:8])
        more = "" if len(bad) <= 8 else f" 等 {len(bad)} 条"
        raise TipStoreError(
            f"{where} 有总账不认的状态：{shown}{more}。"
            f"只能用 CANDIDATE_ALLOWED_STATUSES（governance/ledger.py），备注写 note。"
        )


# t852u（2026-12-05 23:05，总纲第一性原理节）：新 tip 必填 edge_source（谁付钱给我们）。
# 缺失或讲不清（unknown-needs-review / other 无文字说明）→ 降为观察级 intake_tier=观察：不删、测试排期与别的条目一样
# （总纲 §20 第 3 条），过了行情格测试照样按 UP7 写进宪法，也不挡第 19 节自动上模拟盘（UP1 / UP3）；
# 观察级只是标签 + 每周复盘分批复核（行情格合格 7 天还没复核的，tools/check_tip_edge_source.py 提醒）。
EDGE_SOURCES = ("behavioral", "flows", "risk_premium", "info_speed", "structural", "other", "unknown-needs-review")


def _edge_gate(records) -> None:
    for r in records or []:
        es = r.get("edge_source")
        note = r.get("edge_note")
        unclear = es not in EDGE_SOURCES or es == "unknown-needs-review" or (es == "other" and not (isinstance(note, str) and len(note.strip()) >= 8))
        if unclear and r.get("intake_tier") != "观察":
            r["intake_tier"] = "观察"
            r.setdefault("intake_tier_reason", "t852u：edge_source 缺失或讲不清，降为观察级（不删，测试排期不变；过了行情格测试照样按 UP7 写进宪法；不挡自动上模拟盘；每周复盘分批复核）")



def now_str() -> str:
    return datetime.now(TZ).strftime("%Y-%m-%d %H:%M EST (America/Toronto)")


def tip_num(tid) -> int:
    m = TIP_RE.fullmatch(str(tid or ""))
    return int(m.group(1)) if m else -1


def ids_from_items(items) -> set[str]:
    out = set()
    for it in items or []:
        tid = str(it.get("id") or "")
        if TIP_RE.fullmatch(tid):
            out.add(tid)
    return out


def ids_from_observation(text: str) -> set[str]:
    return set(re.findall(r"tip_\d+", text or ""))


def insert_by_id(items: list, new_items: list) -> list[str]:
    existing = {it.get("id") for it in items}
    added = []
    for rec in new_items:
        tid = rec.get("id")
        if tid in existing:
            continue
        n = tip_num(tid)
        pos = len(items)
        for i, it in enumerate(items):
            if tip_num(it.get("id")) > n:
                pos = i
                break
        items.insert(pos, rec)
        existing.add(tid)
        added.append(tid)
    return added


def recompute_counts(techniques, items_note=""):
    ch = Counter(t.get("channel") for t in techniques)
    verd = Counter((t.get("vetting") or {}).get("verdict") for t in techniques)
    by = {}
    for t in techniques:
        ln = t.get("line") or "其他"
        by.setdefault(ln, {"total": 0, "keep_total": 0})
        by[ln]["total"] += 1
        if ((t.get("vetting") or {}).get("verdict") or "").startswith("keep"):
            by[ln]["keep_total"] += 1
    keep = verd.get("keep", 0)
    kwp = verd.get("keep_with_defined_params", 0)
    other_keep = sum(
        v for k, v in verd.items()
        if k and str(k).startswith("keep") and k not in ("keep", "keep_with_defined_params")
    )
    return {
        "total": len(techniques),
        "channel_A": ch.get("A", 0),
        "channel_B": ch.get("B", 0),
        "channel_bookmark": ch.get("bookmark", 0),
        "channel_user": ch.get("user", 0),
        "daily_backtestable": sum(1 for t in techniques if t.get("daily_backtestable")),
        "keep": keep,
        "keep_with_defined_params": kwp,
        "reject": verd.get("reject", 0),
        "needs_verification": verd.get("needs_verification", 0),
        "keep_total": keep + kwp + other_keep,
        "by_line": by,
        "items_note_zh": items_note,
    }


def atomic_write_json(path: Path, obj, indent: int) -> None:
    tmp = Path(str(path) + ".tmp.tip_store")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=indent)
        f.write("\n")
    os.replace(tmp, path)


def atomic_write_text(path: Path, text: str) -> None:
    tmp = Path(str(path) + ".tmp.tip_store")
    if not text.endswith("\n"):
        text += "\n"
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


class TipStore:
    def __init__(self, root: Path = ROOT, lock_path: Path = LOCK_PATH):
        self.root = Path(root)
        self.lock_path = Path(lock_path)
        self.cand_path = self.root / "robust_candidates" / "candidates.json"
        self.tips_path = self.root / "seeds" / "all_tips.json"
        self.obs_path = self.root / "x_collection" / "pending_daily_observation.md"
        self._lockf = None
        self.cand = None
        self.tips = None
        self.obs = None
        self._loaded_ids = set()
        self._loaded_obs_ids = set()
        self._committed = False
        self._dirty = False
        self._added_candidates: list[str] = []
        self._added_techniques: list[str] = []
        self.log_path = self.root / "governance" / "tip_store_write_log.jsonl"

    def __enter__(self):
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        self._lockf = open(self.lock_path, "a+")
        fcntl.flock(self._lockf.fileno(), fcntl.LOCK_EX)
        self._load()
        return self

    def __exit__(self, exc_type, exc, tb):
        if self._lockf is not None:
            fcntl.flock(self._lockf.fileno(), fcntl.LOCK_UN)
            self._lockf.close()
            self._lockf = None
        return False

    def _load(self):
        self.cand = json.loads(self.cand_path.read_text(encoding="utf-8"))
        self.tips = json.loads(self.tips_path.read_text(encoding="utf-8"))
        self.obs = self.obs_path.read_text(encoding="utf-8")
        self._loaded_ids = ids_from_items(self.cand.get("candidates")) | ids_from_items(self.tips.get("techniques"))
        self._loaded_obs_ids = ids_from_observation(self.obs)
        self._committed = False
        self._dirty = False
        self._added_candidates = []
        self._added_techniques = []

    def current_ids(self) -> set[str]:
        return ids_from_items(self.cand.get("candidates")) | ids_from_items(self.tips.get("techniques"))


    def _soft_dup_check(self, records: list) -> None:
        """想法级软查重（t571u）：高相似警告，规范化标题完全相同则拒绝。"""
        try:
            import tip_dup_check as tdc
        except ImportError:
            return
        techs = (self.tips or {}).get("techniques") or []
        cands = (self.cand or {}).get("candidates") or []
        warnings = []
        for rec in records or []:
            try:
                result = tdc.tipstore_check(rec, techs, cands)
            except tdc.ExactTitleDup as e:
                raise TipStoreError(str(e)) from e
            for m in result.get("warnings") or []:
                msg = "TIP_DUP_WARN %s ~ %s score=%.2f" % (rec.get("id") or "?", m["id"], m["score"])
                print(msg, file=sys.stderr)
                warnings.append(msg)
        if warnings:
            self.last_dup_warnings = list(getattr(self, "last_dup_warnings", [])) + warnings

    def add_candidates(self, records: list) -> list[str]:
        check_candidate_records(records, where="add_candidates")
        _edge_gate(records)
        self._soft_dup_check(records)
        added = insert_by_id(self.cand.setdefault("candidates", []), records)
        if added:
            self._dirty = True
            self._added_candidates.extend(added)
        return added

    def set_candidate_status(self, tip_id: str, status: str, note: str | None = None) -> None:
        """改一条已有候选的状态（唯一允许的改状态入口）。状态必须在总账词表里。"""
        check_status_value(status, tip_id)
        found = False
        for rec in self.cand.setdefault("candidates", []):
            if rec.get("id") == tip_id:
                rec["status"] = str(status).strip()
                if note is not None:
                    rec["note"] = note
                found = True
                break
        if not found:
            raise TipStoreError(f"candidates.json 里没有 {tip_id}，不能改状态")
        self._dirty = True

    def _sync_status_mirror(self) -> list[str]:
        """tip 总册里带 status 的条目，status 与候选库不同就改成候选库的值（候选库为唯一状态源，C217 / U03）。"""
        cs = {c.get("id"): c.get("status") for c in (self.cand or {}).get("candidates") or []}
        fixed = []
        for t in (self.tips or {}).get("techniques") or []:
            k = t.get("id")
            if t.get("status") and k in cs and cs[k] and t["status"] != cs[k]:
                t["status"] = cs[k]
                fixed.append(k)
        if fixed:
            self._dirty = True
            self.mirror_synced = list(getattr(self, "mirror_synced", [])) + fixed
        return fixed

    def add_techniques(self, records: list) -> list[str]:
        _edge_gate(records)
        self._soft_dup_check(records)
        added = insert_by_id(self.tips.setdefault("techniques", []), records)
        if added:
            self._dirty = True
            self._added_techniques.extend(added)
        return added

    def set_family(self, name: str, tip_ids: list[str], merge=True) -> None:
        fam = self.cand.setdefault("families", {})
        if merge and name in fam:
            seen = list(fam[name])
            for tid in tip_ids:
                if tid not in seen:
                    seen.append(tid)
            fam[name] = seen
        else:
            fam[name] = list(tip_ids)
        self._dirty = True

    def insert_observation(self, block: str, before_heading: str | None = None,
                           after_heading: str | None = None) -> bool:
        block = block.strip("\n")
        if not block:
            return False
        # idempotency: if the first heading already exists, skip
        first = None
        for ln in block.splitlines():
            if ln.startswith("## "):
                first = ln
                break
        if first and first in self.obs:
            return False
        # M014: 想法条目的标题必须带 tip_NNN，避免只写在正文里、对账当成未编号
        if first and not HEADING_TIP_RE.search(first) and not OBS_META_HEAD_RE.search(first):
            raise TipStoreError(
                "insert_observation 标题必须含 tip_NNN（或链到已有编号），"
                f"否则帖子总账会把这条记成未编号：{first[:80]}"
            )
        text = self.obs
        insertion = "\n" + block + "\n"
        if before_heading and before_heading in text:
            text = text.replace(before_heading, insertion + before_heading, 1)
        elif after_heading and after_heading in text:
            # insert after the section that starts with after_heading: before the next ##
            idx = text.find(after_heading)
            nxt = text.find("\n## ", idx + 1)
            if nxt == -1:
                text = text.rstrip() + insertion
            else:
                text = text[:nxt] + insertion + text[nxt:]
        else:
            if not text.endswith("\n"):
                text += "\n"
            text += block + "\n"
        self.obs = text
        self._dirty = True
        return True

    def replace_observation_heading(self, old_heading: str, new_heading: str) -> bool:
        """把一条已有观察项的标题换成带 tip_NNN 的标题。只改标题，不删正文。
        commit() 仍会拒绝任何 tip_id 消失。"""
        old = (old_heading or "").rstrip("\n")
        new = (new_heading or "").rstrip("\n")
        if not old or not new or old == new:
            return False
        lines = self.obs.splitlines(keepends=True)
        out, done = [], False
        for ln in lines:
            raw = ln.rstrip("\n")
            if not done and raw == old:
                nl = "\n" if ln.endswith("\n") else ""
                out.append(new + nl)
                done = True
            else:
                out.append(ln)
        if not done:
            return False
        if not HEADING_TIP_RE.search(new) and not OBS_META_HEAD_RE.search(new):
            raise TipStoreError(f"新标题必须含 tip_NNN：{new[:80]}")
        self.obs = "".join(out)
        self._dirty = True
        return True

    def add_source_urls(self, tip_id: str, urls: list) -> list[str]:
        """给已有 tip 追加来源链接（只增不删），technique 与 candidate 两边都补。"""
        added = []
        recs = []
        for rec in self.tips.setdefault("techniques", []):
            if rec.get("id") == tip_id:
                recs.append(rec)
        for rec in self.cand.setdefault("candidates", []):
            if rec.get("id") == tip_id:
                recs.append(rec)
        if not recs:
            raise TipStoreError(f"{tip_id} 不在 all_tips.json 也不在 candidates.json")
        for rec in recs:
            lst = rec.setdefault("source_urls", [])
            for u in urls or []:
                if u and u not in lst:
                    lst.append(u)
                    if u not in added:
                        added.append(u)
        if added:
            self._dirty = True
        return added

    def high_ids_missing_from_candidates(self) -> list[str]:
        tips = ids_from_items(self.tips.get("techniques"))
        cands = ids_from_items(self.cand.get("candidates"))
        missing = [t for t in tips if tip_num(t) >= HIGH_ID_MIN and t not in cands]
        return sorted(missing, key=lambda s: int(s[4:]))

    def _check_schedule_labels(self) -> None:
        sl = _schedule_labels_mod()
        cands = self.cand.get("candidates") or []
        new_ids = set(self._added_candidates)
        dj = sl.dated_jobs_path(self.root)
        if not dj.is_file():
            if Path(self.root).resolve() == ROOT.resolve():
                raise TipStoreError("refusing to write: 读不到 governance/dated_jobs.json，无法校验排期标签")
            # 临时测试目录没有 dated_jobs：带标签或新增待测都无法校验，一律拒绝
            if any(isinstance(c, dict) and c.get("schedule") is not None for c in cands):
                raise TipStoreError("refusing to write: 有 schedule 标签但没有 governance/dated_jobs.json")
            return
        bad = sl.check_records(cands, sl.load_job_ids(self.root), require_for_ids=new_ids)
        if bad:
            shown = "；".join(bad[:6])
            more = "" if len(bad) <= 6 else f" 等 {len(bad)} 条"
            raise TipStoreError("refusing to write: 排期标签不合法（ROA-140）：" + shown + more)

    def dropped_ids(self) -> set[str]:
        now = self.current_ids()
        obs_now = ids_from_observation(self.obs)
        return (self._loaded_ids - now) | (self._loaded_obs_ids - obs_now)

    def repoint_vetting_routes(self) -> list[str]:
        """M154（2026-12-07 渠道 G 发现）：vetting_route.ref 是「观察记录:行号」，任何在文件中间插入的块
        （如 insert_observation(after_heading=...)）都会让其后所有行号漂移，check_tip_vetting 报 FAIL。
        这里把行号对不上的 ref 重新指向该 tip 的审读条目当前行（优先 ## 标题行）；只改 ref，不动其他字段。"""
        obs_rel = "x_collection/pending_daily_observation.md"
        lines = self.obs.split("\n")
        idx = {}
        for i, l in enumerate(lines, 1):
            for m in re.finditer(r"\btip_\d+\b", l):
                t = m.group(0)
                if l.startswith("## ") and (t not in idx or not idx[t][1]):
                    idx[t] = (i, True)
                elif t not in idx:
                    idx[t] = (i, False)
        fixed = []
        for t in self.tips.get("techniques") or []:
            vr = t.get("vetting_route")
            tid = t.get("id")
            if t.get("vetting") or not isinstance(vr, dict) or not vr.get("ref"):
                continue
            f, _, ln = str(vr["ref"]).rpartition(":")
            if f != obs_rel or tid not in idx:
                continue
            try:
                ok = re.search(r"\b" + re.escape(tid) + r"\b", lines[int(ln) - 1]) is not None
            except Exception:
                ok = False
            if not ok:
                vr["ref"] = f"{obs_rel}:{idx[tid][0]}"
                fixed.append(tid)
        if fixed:
            self._dirty = True
        return fixed

    def commit(self, updated_at: str | None = None) -> None:
        dropped = self.dropped_ids()
        if dropped:
            raise TipStoreError(
                "refusing to write: would drop existing tip ids: "
                + ", ".join(sorted(dropped, key=lambda s: int(s[4:])))
            )
        check_candidate_records(self.cand.get("candidates"), where="commit")
        # ROA-140 / t626u：排期标签必须是 dated_jobs.json 里的真实任务 id（或当天测 /
        # kind=blocked + 复核任务 id）；本轮新入库的待测条目必须带 schedule。
        self._check_schedule_labels()
        # M001：编号 >= 640 的 all_tips 必须同时出现在 candidates（同一轮提交）
        missing = self.high_ids_missing_from_candidates()
        if missing:
            raise TipStoreError(
                "refusing to write: all_tips id>=640 missing from candidates: "
                + ", ".join(missing)
            )
        # C217（2026-12-05，全流程审查 U03 重犯）：tip 总册 status 只是候选库 status 的镜像。
        # 根因：tools/apply_label_sync.py 只改候选库 status=已测，不碰 all_tips 镜像，12/04–12/05 族批回写后 19 条又对不上。
        # 防线放在唯一写入口：每次提交前把带 status 的 tip 总册条目对齐候选库（候选库为唯一状态源）。
        self._sync_status_mirror()
        # M154：观察记录中间插块会让 vetting_route 行号漂移；每次提交前自动重指
        self.repoint_vetting_routes()
        if not self._dirty:
            self._committed = True
            return
        stamp = updated_at or now_str()
        self.cand["updated_at"] = stamp
        self.tips["updated_at"] = stamp
        items_note = (self.tips.get("counts") or {}).get("items_note_zh") or ""
        self.tips["counts"] = recompute_counts(self.tips["techniques"], items_note)
        atomic_write_json(self.cand_path, self.cand, indent=1)
        atomic_write_json(self.tips_path, self.tips, indent=2)
        atomic_write_text(self.obs_path, self.obs)
        files = {}
        for path in (self.cand_path, self.tips_path, self.obs_path):
            files[rel_posix(path, self.root)] = file_fingerprint(path)
        append_write_log({
            "ts": stamp,
            "via": "tip_store.commit",
            "added_candidates": list(self._added_candidates),
            "added_techniques": list(self._added_techniques),
            "files": files,
        }, log_path=self.log_path)
        self._added_candidates = []
        self._added_techniques = []
        self._committed = True
        self._dirty = False
        # refresh loaded sets so a second commit in the same lock is based on what we just wrote
        self._loaded_ids = self.current_ids()
        self._loaded_obs_ids = ids_from_observation(self.obs)


def _cli(argv=None) -> int:
    p = argparse.ArgumentParser(description="Tip store lock + append-only helper")
    sub = p.add_subparsers(dest="cmd")
    sub.add_parser("ids", help="print current tip id union and gaps")
    chk = sub.add_parser("would-drop", help="exit 1 if a proposed JSON would drop ids")
    chk.add_argument("--candidates-json")
    chk.add_argument("--all-tips-json")
    base = sub.add_parser("log-baseline", help="给当前 candidates.json 等文件补一条写入日志（只在日志对不上且确认文件合法时用）")
    base.add_argument("--why", required=True, help="为什么补这条（例如 bootstrap_m024）")
    args = p.parse_args(argv)
    if args.cmd == "ids":
        with TipStore() as store:
            ids = sorted(store.current_ids(), key=lambda s: int(s[4:]))
            nums = [int(s[4:]) for s in ids]
            gaps = [i for i in range(min(nums), max(nums) + 1) if f"tip_{i}" not in store.current_ids()] if nums else []
            print("n", len(ids), "min", nums[0] if nums else None, "max", nums[-1] if nums else None)
            print("gaps", gaps)
        return 0
    if args.cmd == "would-drop":
        with TipStore() as store:
            if args.candidates_json:
                store.cand = json.loads(Path(args.candidates_json).read_text(encoding="utf-8"))
            if args.all_tips_json:
                store.tips = json.loads(Path(args.all_tips_json).read_text(encoding="utf-8"))
            dropped = store.dropped_ids()
            if dropped:
                print("WOULD DROP", " ".join(sorted(dropped, key=lambda s: int(s[4:]))))
                return 1
            print("OK would not drop ids")
        return 0
    if args.cmd == "log-baseline":
        with TipStore() as store:
            check_candidate_records(store.cand.get("candidates"), where="log-baseline")
            files = {rel_posix(path, store.root): file_fingerprint(path)
                     for path in (store.cand_path, store.tips_path, store.obs_path)}
            append_write_log({
                "ts": now_str(),
                "via": "tip_store.log-baseline",
                "why": args.why,
                "added_candidates": [],
                "added_techniques": [],
                "files": files,
            }, log_path=store.log_path)
            print("OK logged baseline", files["robust_candidates/candidates.json"]["sha256"][:16],
                  "->", store.log_path)
        return 0
    p.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(_cli())
