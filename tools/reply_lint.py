#!/usr/bin/env python3
"""M016 / M017：给用户的消息发前核对。

- M016：词表里的内部词（test_ledger、DSR、snapshot、状态字段 等）出现在给用户的消息里就标红。
- M017：「之后补 / 以后再 / 回头补」出现时，同一条必须带明确日期，且能对上承诺表里的登记行。

默认只扫 --since（含）之后的助手消息。退出码 0 无违规；1 有违规。
"""
from __future__ import annotations
import argparse, json, re, sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

REPO = Path(__file__).resolve().parent.parent
TZ = ZoneInfo("America/Toronto")
DEFAULT_SINCE = "2026-11-29"

# 内部术语：出现即标红（允许后面紧跟口语解释仍算违规——对人说话不要用这些词）
JARGON = [
    r"\btest_ledger\b", r"\bDSR\b", r"\bsnapshot\b", r"状态字段",
    r"\bguard_cmd\b", r"\brecurrence_count\b", r"\bPREREG\b",
    r"verify --reconcile", r"\bCANDIDATE_ALLOWED_STATUSES\b",
    r"\block_path\b", r"\btip_store_write_log\b",
]
JARGON_RE = re.compile("|".join(JARGON))
DEFER_RE = re.compile(r"(之后补|以后再|回头补|稍后补|过后再补)")
# 「以后再漏/再犯/再报警」是在说以后若再出错会怎么拦，不是把眼下能做的事往后推。
DEFER_FALSE_POS_RE = re.compile(r"以后再(漏|犯|出问题|出错|失败|报警)")
DATE_RE = re.compile(r"(20\d{2}-\d{2}-\d{2}|11/\d{1,2}|12/\d{1,2}|明天|后天|周一|周二|周三|周四|周五|周六|周日|\d{1,2} 日)")
CID_RE = re.compile(r"\bC\d{1,3}\b")


def parse_ts(s):
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except Exception:
        return None


def load_messages(path: Path):
    rows = []
    if not path.exists():
        return rows
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(json.loads(line))
    return rows


def commitment_ids(path: Path):
    if not path.exists():
        return set()
    return set(CID_RE.findall(path.read_text(encoding="utf-8")))


def scan(msgs, since, cids=None):
    cids = cids or set()
    hits = []
    for m in msgs:
        if m.get("role", "assistant") != "assistant":
            continue
        ts = parse_ts(m.get("timestamp"))
        if since and ts and ts < since:
            continue
        text = m.get("content") or ""
        jm = JARGON_RE.search(text)
        if jm:
            hits.append({"pos": m.get("pos", m.get("id")), "why": f"内部术语 {jm.group()!r}",
                         "time": m.get("timestamp"), "clip": text[:160].replace("\n", " ")})
            continue
        real_defer = None
        for dm in DEFER_RE.finditer(text):
            # 同一句里的「以后再漏会自动报警」不算推延；「以后再补」仍要抓。
            if dm.group() == "以后再" and DEFER_FALSE_POS_RE.match(text, dm.start()):
                continue
            real_defer = dm
            break
        if real_defer:
            has_date = bool(DATE_RE.search(text))
            has_cid = bool(set(CID_RE.findall(text)) & cids) if cids else bool(CID_RE.search(text))
            if not (has_date and has_cid):
                hits.append({"pos": m.get("pos", m.get("id")),
                             "why": f"推延用语 {real_defer.group()!r} 但没有同时写日期和承诺编号",
                             "time": m.get("timestamp"), "clip": text[:160].replace("\n", " ")})
    return hits


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--messages")
    ap.add_argument("--commitments", default=str(REPO / "governance" / "commitments.md"))
    ap.add_argument("--since", default=DEFAULT_SINCE)
    a = ap.parse_args(argv)
    since = datetime.fromisoformat(a.since + "T00:00:00").replace(tzinfo=TZ) if a.since else None
    path = Path(a.messages) if a.messages else REPO / "results" / "commitment_scan" / f"messages_{a.since}.jsonl"
    if not path.exists():
        print(f"REPLY-LINT OK no messages file {path.name} (nothing to check yet)")
        return 0
    hits = scan(load_messages(path), since, commitment_ids(Path(a.commitments)))
    if hits:
        print(f"REPLY-LINT FAIL hits={len(hits)}")
        for h in hits:
            print(f"  pos={h['pos']} {h['why']}: {h['clip']}")
        return 1
    print(f"REPLY-LINT OK hits=0 since={a.since}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
