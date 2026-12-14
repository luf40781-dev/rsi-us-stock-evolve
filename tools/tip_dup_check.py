#!/usr/bin/env python3
"""想法级查重（t571u，2026-11-28）。

给定一条草稿（标题 / 关键词 / 规则正文），在 candidates.json、seeds/all_tips.json、
pending_daily_observation.md、最新动量线/交易宪法、situational_tools.jsonl 里找最相近的已有条目，
打印带分数的 top 匹配。

命令（仓库根目录）：
  python3 tools/tip_dup_check.py check --title T [--text BODY] [--id tip_NNN] [--top 8]
  python3 tools/tip_dup_check.py nightly [--date YYYY-MM-DD]   # 夜检 4i：当天新 tip 高相似且无 variant_of/dup_check
  python3 tools/tip_dup_check.py audit [--threshold 0.62] [--json]

YouTube / X 例程在每次 TipStore.add 之前必须跑 check，并把结果写进 tip 的 note：
  dup_check: top match tip_NNN score=0.73
TipStore 里有软检查：默认只警告；规范化标题完全相同才拒绝写入。
夜检从 2026-11-29 起对「当天新 tip」硬失败（11/28 及更早的已有 tip 只出现在 audit 报告里）。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
import unicodedata
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
CAND_PATH = ROOT / "robust_candidates" / "candidates.json"
TIPS_PATH = ROOT / "seeds" / "all_tips.json"
OBS_PATH = ROOT / "x_collection" / "pending_daily_observation.md"
SIT_PATH = ROOT / "governance" / "situational_tools.jsonl"
CONST_DIR = ROOT / "constitution"
OUT_DIR = ROOT / "results" / "tip_dup_check"
TZ = ZoneInfo("America/Toronto")

# 夜检：分数超过此值、又没有 variant_of / dup_check 标注 → 报警
THRESHOLD = 0.55
AUDIT_THRESHOLD = 0.50
NIGHTLY_START = dt.date(2026, 11, 29)
TOP_N = 8

GENERIC = {
    "the", "a", "an", "of", "and", "or", "to", "in", "on", "for", "with", "by", "from", "at", "as",
    "is", "be", "are", "was", "this", "that", "it", "its", "into", "over", "under", "when", "then",
    "after", "before", "using", "use", "used", "than", "vs", "via", "per", "if", "not", "no",
    "strategy", "strategies", "trading", "trade", "trades", "trader", "method", "rule", "rules",
    "setup", "long", "short", "buy", "sell", "stock", "stocks", "market", "price", "prices",
    "entry", "exit", "stop", "target", "video", "youtube", "https", "http", "www", "com",
    "的", "了", "在", "是", "和", "与", "或", "并", "就", "都", "也", "要", "把", "被", "从", "对",
    "等", "这", "那", "一个", "以及", "之后", "之前", "如果", "可以", "没有", "不是",
    "方法", "策略", "规则", "交易", "入场", "出场", "止损", "做多", "做空", "标的", "原版", "变体",
}

STOP_MARK = re.compile(r"https?://\S+", re.I)
TIP_ID_RE = re.compile(r"tip_(\d+)")
HAS_DUP_NOTE_RE = re.compile(r"\bdup_check\s*:|\bvariant_of\s*:", re.I)


def today() -> str:
    return dt.datetime.now(TZ).date().isoformat()


def norm_text(s: str) -> str:
    s = unicodedata.normalize("NFKC", s or "")
    s = s.lower()
    s = STOP_MARK.sub(" ", s)
    s = re.sub(r"[^a-z0-9\u4e00-\u9fff%.\-]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def norm_title(s: str) -> str:
    return norm_text(s)


def tokens(text: str) -> set[str]:
    t = norm_text(text)
    out: set[str] = set()
    for m in re.finditer(r"[a-z][a-z0-9+\-]{1,}|\d+(?:\.\d+)?%?|rsi\d*", t):
        w = m.group(0)
        if w not in GENERIC and len(w) >= 2:
            out.add(w)
    for run in re.findall(r"[\u4e00-\u9fff]+", t):
        if len(run) == 1:
            if run not in GENERIC:
                out.add(run)
        else:
            for ch in run:
                if ch not in GENERIC:
                    out.add(ch)
            for i in range(len(run) - 1):
                bg = run[i:i + 2]
                if bg[0] not in GENERIC or bg[1] not in GENERIC:
                    out.add(bg)
    return out


def jaccard(a: set, b: set) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def overlap(a: set, b: set) -> float:
    """较短集合被覆盖的比例。变体（一边多几个过滤条件）比纯 Jaccard 更稳。"""
    if not a or not b:
        return 0.0
    return len(a & b) / min(len(a), len(b))


def token_sim(a: set, b: set) -> float:
    return 0.4 * jaccard(a, b) + 0.6 * overlap(a, b)


def _flatten(obj) -> str:
    if obj is None:
        return ""
    if isinstance(obj, str):
        return obj
    if isinstance(obj, (int, float, bool)):
        return str(obj)
    if isinstance(obj, dict):
        return " ".join(_flatten(v) for v in obj.values())
    if isinstance(obj, (list, tuple)):
        return " ".join(_flatten(v) for v in obj)
    return str(obj)


def score_pair(q_name: str, q_body: str, d_name: str, d_body: str, d_id: str = "") -> float:
    qn, dn = tokens(q_name), tokens(d_name)
    qb = tokens((q_name or "") + " " + (q_body or ""))
    db = tokens((d_name or "") + " " + (d_body or ""))
    name_s = token_sim(qn, dn)
    body_s = token_sim(qb, db)
    s = 0.40 * name_s + 0.60 * body_s
    # 草稿自己点名了对方编号，略加分，但不超过 1
    if d_id and d_id in (q_name or "") + " " + (q_body or ""):
        s = min(1.0, s + 0.15)
    return round(s, 4)


def _rec_date(rec: dict) -> str:
    for k in ("collected_on", "analyzed_at"):
        v = rec.get(k)
        if v:
            return str(v)[:10]
    ca = rec.get("collected_at")
    if ca:
        return str(ca)[:10]
    return ""


def _rec_body(rec: dict) -> str:
    parts = [
        rec.get("summary_zh") or rec.get("summary") or "",
        rec.get("entry") or "",
        rec.get("exit") or "",
        rec.get("stop") or "",
        rec.get("regime") or rec.get("regime_zh") or "",
        rec.get("family") or "",
        rec.get("note") or "",
        _flatten(rec.get("rule")),
        _flatten(rec.get("params")),
    ]
    return " ".join(str(p) for p in parts if p)


def _rec_name(rec: dict) -> str:
    return (rec.get("name") or rec.get("title") or "").strip()


def has_dup_annotation(rec: dict) -> bool:
    if rec.get("variant_of") or rec.get("dup_check"):
        return True
    blob = " ".join(str(rec.get(k) or "") for k in ("note", "family", "variant_of", "dup_check", "duplicate_of"))
    return bool(HAS_DUP_NOTE_RE.search(blob))


# ---------------------------------------------------------------- corpus
class Doc:
    __slots__ = ("id", "name", "body", "source", "date", "rec")

    def __init__(self, id, name, body, source, date="", rec=None):
        self.id = id
        self.name = name or ""
        self.body = body or ""
        self.source = source
        self.date = date or ""
        self.rec = rec


def latest_constitution(const_dir: Path, prefix: str) -> Path | None:
    best, best_key = None, None
    if not const_dir.is_dir():
        return None
    for p in const_dir.iterdir():
        if not p.name.startswith(prefix) or not p.suffix == ".md" or ".bak" in p.name:
            continue
        m = re.search(r"v(\d+(?:\.\d+)*)", p.name)
        if not m:
            continue
        key = tuple(int(x) for x in m.group(1).split("."))
        if best_key is None or key > best_key:
            best, best_key = p, key
    return best


def _docs_from_json_list(path: Path, key: str, source: str) -> list[Doc]:
    if not path.is_file():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    out = []
    for rec in data.get(key) or []:
        tid = rec.get("id") or ""
        if not tid:
            continue
        out.append(Doc(tid, _rec_name(rec), _rec_body(rec), source, _rec_date(rec), rec))
    return out


def _docs_from_observation(path: Path) -> list[Doc]:
    if not path.is_file():
        return []
    text = path.read_text(encoding="utf-8")
    out = []
    blocks = re.split(r"(?m)^## ", text)
    for i, block in enumerate(blocks):
        if i == 0 and not text.startswith("## "):
            continue
        heading, _, rest = block.partition("\n")
        heading = heading.strip()
        ids = TIP_ID_RE.findall(heading + "\n" + rest[:800])
        tid = f"tip_{ids[0]}" if ids else f"obs_{i}"
        date_m = re.match(r"(\d{4}-\d{2}-\d{2})", heading)
        date = date_m.group(1) if date_m else ""
        out.append(Doc(tid, heading, rest, "pending_daily_observation.md", date))
    return out


def _docs_from_constitution(path: Path | None, source: str) -> list[Doc]:
    if path is None or not path.is_file():
        return []
    text = path.read_text(encoding="utf-8")
    out = []
    blocks = re.split(r"(?m)^#{1,3} ", text)
    for i, block in enumerate(blocks[1:], 1):
        heading, _, rest = block.partition("\n")
        heading = heading.strip()
        body = (heading + "\n" + rest)[:4000]
        ids = TIP_ID_RE.findall(body)
        tid = f"tip_{ids[0]}" if ids else f"{source}:{i}"
        out.append(Doc(tid, heading, rest[:3000], source, rec=None))
    return out


def _docs_from_situational(path: Path) -> list[Doc]:
    if not path.is_file():
        return []
    out = []
    for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        tip = rec.get("tip") or rec.get("trial_id") or f"sit_{i}"
        name = rec.get("family_rep") or rec.get("starting_point") or str(tip)
        body = " ".join(str(rec.get(k) or "") for k in (
            "starting_point", "regime_tag", "why_not_terminal", "regime_evidence", "family_rep", "tip"))
        out.append(Doc(str(tip), str(name), body, "situational_tools.jsonl", str(rec.get("decided_at") or "")[:10], rec))
    return out


def load_corpus(root: Path = ROOT) -> list[Doc]:
    cand = root / "robust_candidates" / "candidates.json"
    tips = root / "seeds" / "all_tips.json"
    obs = root / "x_collection" / "pending_daily_observation.md"
    sit = root / "governance" / "situational_tools.jsonl"
    const = root / "constitution"
    docs = []
    docs.extend(_docs_from_json_list(tips, "techniques", "all_tips.json"))
    # candidates 里与 all_tips 同 id 的不重复加正文（用 candidates 补缺的字段已在 techniques 里）
    have = {d.id for d in docs}
    for d in _docs_from_json_list(cand, "candidates", "candidates.json"):
        if d.id not in have:
            docs.append(d)
    docs.extend(_docs_from_observation(obs))
    mom = latest_constitution(const, "动量线宪法")
    trd = latest_constitution(const, "交易宪法")
    docs.extend(_docs_from_constitution(mom, "动量线宪法"))
    docs.extend(_docs_from_constitution(trd, "交易宪法"))
    docs.extend(_docs_from_situational(sit))
    return docs


def search_idea(title: str, text: str = "", *, corpus: list[Doc] | None = None,
                exclude_id: str | None = None, top: int = TOP_N,
                sources: set[str] | None = None) -> list[dict]:
    docs = corpus if corpus is not None else load_corpus()
    hits = []
    for d in docs:
        if exclude_id and d.id == exclude_id:
            continue
        if sources and d.source not in sources:
            continue
        s = score_pair(title, text, d.name, d.body, d.id)
        if s <= 0:
            continue
        hits.append({"id": d.id, "name": d.name, "source": d.source, "date": d.date, "score": s})
    hits.sort(key=lambda h: (-h["score"], h["id"]))
    # 同一 id 可能来自观察库和 all_tips，只留最高分一条
    seen, uniq = set(), []
    for h in hits:
        if h["id"] in seen:
            continue
        seen.add(h["id"])
        uniq.append(h)
        if len(uniq) >= top:
            break
    return uniq


def format_dup_check_note(matches: list[dict]) -> str:
    if not matches:
        return "dup_check: no match"
    top = matches[0]
    return f"dup_check: top match {top['id']} score={top['score']:.2f}"


# ---------------------------------------------------------------- TipStore soft check
class ExactTitleDup(Exception):
    """规范化标题与已有 tip 完全相同。TipStore 应当拒绝写入。"""

    def __init__(self, new_id: str, existing_id: str, title: str):
        self.new_id = new_id
        self.existing_id = existing_id
        self.title = title
        super().__init__(f"exact-title dup: {new_id} 与 {existing_id} 标题相同（{title!r}）")


def existing_titles(techniques, candidates) -> list[tuple[str, str]]:
    out = []
    for rec in list(techniques or []) + list(candidates or []):
        tid = rec.get("id")
        name = _rec_name(rec)
        nt = norm_title(name)
        if tid and nt:
            out.append((tid, nt))
    return out


def tipstore_check(rec: dict, techniques, candidates, *, warn_threshold: float = THRESHOLD) -> dict:
    """给 TipStore 用：exact title → block；高分 → warn（不拦）。"""
    name = _rec_name(rec)
    body = _rec_body(rec)
    tid = rec.get("id") or ""
    nt = norm_title(name)
    result = {"block": False, "existing_id": None, "warnings": [], "matches": []}
    if not nt and not norm_text(body):
        return result
    if nt:
        for oid, ont in existing_titles(techniques, candidates):
            if oid == tid:
                continue
            if ont == nt:
                result["block"] = True
                result["existing_id"] = oid
                raise ExactTitleDup(tid or "?", oid, name)
    # 软警告：只跟 all_tips / candidates 比（不把宪法章节当入库冲突）
    docs = []
    for rec2 in techniques or []:
        docs.append(Doc(rec2.get("id") or "", _rec_name(rec2), _rec_body(rec2), "all_tips.json", _rec_date(rec2), rec2))
    have = {d.id for d in docs}
    for rec2 in candidates or []:
        if rec2.get("id") in have:
            continue
        docs.append(Doc(rec2.get("id") or "", _rec_name(rec2), _rec_body(rec2), "candidates.json", _rec_date(rec2), rec2))
    matches = search_idea(name, body, corpus=docs, exclude_id=tid, top=5)
    result["matches"] = matches
    for m in matches:
        if m["score"] >= warn_threshold:
            result["warnings"].append(m)
    return result


# ---------------------------------------------------------------- nightly / audit
def _tip_records(root: Path) -> list[dict]:
    path = root / "seeds" / "all_tips.json"
    if not path.is_file():
        return []
    return list((json.loads(path.read_text(encoding="utf-8")).get("techniques") or []))


def _cand_index(root: Path) -> dict[str, dict]:
    path = root / "robust_candidates" / "candidates.json"
    if not path.is_file():
        return {}
    return {r["id"]: r for r in (json.loads(path.read_text(encoding="utf-8")).get("candidates") or []) if r.get("id")}


def _merged(rec: dict, cand: dict | None) -> dict:
    if not cand:
        return rec
    out = dict(rec)
    for k in ("note", "family", "variant_of", "dup_check", "duplicate_of", "collected_on", "name"):
        if not out.get(k) and cand.get(k):
            out[k] = cand[k]
    return out


def audit_pairs(root: Path = ROOT, threshold: float = AUDIT_THRESHOLD,
                sources: set[str] | None = None) -> list[dict]:
    """已有 tip 两两比较（只比 all_tips / candidates，避免宪法章节制造大量对）。"""
    tips = _tip_records(root)
    cidx = _cand_index(root)
    docs = []
    for rec in tips:
        rec = _merged(rec, cidx.get(rec.get("id")))
        docs.append(Doc(rec.get("id") or "", _rec_name(rec), _rec_body(rec), "all_tips.json", _rec_date(rec), rec))
    pairs = []
    for i, a in enumerate(docs):
        for b in docs[i + 1:]:
            s = score_pair(a.name, a.body, b.name, b.body)
            if s >= threshold:
                annotated = has_dup_annotation(a.rec or {}) or has_dup_annotation(b.rec or {})
                pairs.append({
                    "a": a.id, "b": b.id, "score": s,
                    "name_a": a.name, "name_b": b.name,
                    "annotated": annotated,
                })
    pairs.sort(key=lambda p: (-p["score"], p["a"], p["b"]))
    return pairs


def nightly_flags(date: str, root: Path = ROOT, threshold: float = THRESHOLD) -> list[dict]:
    """当天新 tip 对更早 tip 的高相似、且自身没有 variant_of/dup_check。"""
    tips = _tip_records(root)
    cidx = _cand_index(root)
    new, old = [], []
    for rec in tips:
        rec = _merged(rec, cidx.get(rec.get("id")))
        d = _rec_date(rec)
        doc = Doc(rec.get("id") or "", _rec_name(rec), _rec_body(rec), "all_tips.json", d, rec)
        if d == date:
            new.append(doc)
        else:
            old.append(doc)
    # 同一天里编号更小的也算「更早」
    new_sorted = sorted(new, key=lambda d: (d.id or ""))
    flags = []
    earlier = list(old)
    for doc in new_sorted:
        matches = []
        for o in earlier:
            s = score_pair(doc.name, doc.body, o.name, o.body, o.id)
            if s >= threshold:
                matches.append({"id": o.id, "name": o.name, "score": s})
        matches.sort(key=lambda m: (-m["score"], m["id"]))
        earlier.append(doc)
        if not matches:
            continue
        annotated = has_dup_annotation(doc.rec or {})
        if not annotated:
            flags.append({
                "id": doc.id, "name": doc.name, "date": date,
                "top": matches[0], "matches": matches[:5], "annotated": False,
            })
    return flags


def cmd_check(a) -> int:
    matches = search_idea(a.title, a.text or "", exclude_id=a.id, top=a.top)
    print(format_dup_check_note(matches))
    for m in matches:
        print(f"  {m['score']:.4f}  {m['id']}  [{m['source']}]  {m['name'][:80]}")
    return 0


def cmd_audit(a) -> int:
    pairs = audit_pairs(threshold=a.threshold)
    unann = [p for p in pairs if not p["annotated"]]
    out = {
        "generated": dt.datetime.now(TZ).isoformat(timespec="seconds"),
        "threshold": a.threshold,
        "n_pairs": len(pairs),
        "n_unannotated": len(unann),
        "pairs": pairs,
    }
    if a.json:
        print(json.dumps(out, ensure_ascii=False, indent=1))
    else:
        print(f"已有 tip 对中分数 ≥ {a.threshold} 的有 {len(pairs)} 对，其中 {len(unann)} 对没有 variant_of/dup_check 标注")
        for p in pairs[:40]:
            tag = "已标注" if p["annotated"] else "未标注"
            print(f"  {p['score']:.4f}  {p['a']} ≈ {p['b']}  ({tag})")
        if len(pairs) > 40:
            print(f"  … 另有 {len(pairs) - 40} 对")
    return 0


def cmd_nightly(a) -> int:
    d = a.date or today()
    flags = nightly_flags(d, threshold=THRESHOLD)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    payload = {
        "generated": dt.datetime.now(TZ).isoformat(timespec="seconds"),
        "date": d,
        "threshold": THRESHOLD,
        "rule_start": NIGHTLY_START.isoformat(),
        "n_flags": len(flags),
        "flags": flags,
    }
    (OUT_DIR / "latest.json").write_text(json.dumps(payload, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    start = dt.date.fromisoformat(d)
    hard = start >= NIGHTLY_START
    if not flags:
        print(f"想法级查重夜检 {d}：无高相似未标注新 tip（阈值 {THRESHOLD}）")
        return 0
    print(f"想法级查重夜检 {d}：{len(flags)} 条新 tip 与旧 tip 相似 ≥ {THRESHOLD} 且没有 variant_of/dup_check")
    for f in flags:
        t = f["top"]
        print(f"  {f['id']} ≈ {t['id']} score={t['score']:.4f}  {f['name'][:60]}")
    if hard:
        print("自 2026-11-29 起此项为硬失败，请补 dup_check / variant_of 或确认并非重复后写入 note。")
        return 1
    print("2026-11-29 前只汇报，不作为硬失败（规则从首个 youtube-daily 正式日生效）。")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    c = sp.add_parser("check")
    c.add_argument("--title", required=True)
    c.add_argument("--text", default="")
    c.add_argument("--id")
    c.add_argument("--top", type=int, default=TOP_N)
    n = sp.add_parser("nightly")
    n.add_argument("--date")
    au = sp.add_parser("audit")
    au.add_argument("--threshold", type=float, default=AUDIT_THRESHOLD)
    au.add_argument("--json", action="store_true")
    a = ap.parse_args()
    return {"check": cmd_check, "nightly": cmd_nightly, "audit": cmd_audit}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
