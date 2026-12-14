"""P3 hypothesis -> experiment -> feedback cards, failure archive, and lightweight retrieval.

One card per trial-ledger row (key = trial_id; the ledger entry_hash is stored for traceability).
Cards live in governance/cards/<safe_trial_id>.json + .md; failure archive = governance/cards/failure_archive.jsonl/.md.

Red line: cards NEVER contain 2021+ results. Only train_* and val_* metrics are copied; free-text fields pass
through `sanitize_text`, which removes any sentence that mentions a 2021+ year / holdout unless the sentence only
says the period was NOT used (e.g. "2021+ 未用"). `validate_card` re-checks every card before it is written.

Retrieval: TF-IDF cosine over ASCII words + CJK character bigrams (no embeddings, no network). `related_cards`
returns the top-k most relevant cards, guaranteeing at least one failure card when one is relevant.
"""
from __future__ import annotations

import io
import json
import math
import os
import re
from collections import Counter
from typing import Dict, Iterable, List, Optional

from . import common as C

CARDS_DIR = os.environ.get("GUARD_CARDS_DIR", os.path.join(C.ROOT, "governance", "cards"))
LEDGER = os.path.join(C.ROOT, "governance", "trial_ledger.jsonl")
CARD_SCHEMA_VERSION = 1

METRIC_KEYS = ("train_cagr", "train_mdd", "train_sharpe", "val_cagr", "val_mdd", "val_sharpe")
TEXT_FIELDS = ("hypothesis", "rule_diff", "failure_reason", "notes", "feedback")
FAIL_VERDICTS = {"rejected"}

YEAR_RE = re.compile(r"(?<![0-9A-Za-z])20(?:2[1-9]|[3-9][0-9])(?![0-9])")
HOLDOUT_WORDS = re.compile(r"holdout|hold-out|out-of-sample 2021|保留期|留存期|封存期|LOCKED", re.I)
SAFE_PHRASES = re.compile(r"未用|未碰|没有碰|没碰|未加载|未看|没看|不看|不写入|未写入|封锁|封存|sealed|not used|never used|"
                          r"untouched|not loaded|not viewed|locked|不参与|只报告不回喂|不得", re.I)
SENT_SPLIT = re.compile(r"(?<=[。；;！!？?\n])|(?<=\.)\s+")


def sanitize_text(text) -> Optional[str]:
    if text is None:
        return None
    text = str(text)
    out = []
    for sent in [s for s in SENT_SPLIT.split(text) if s and s.strip()]:
        if YEAR_RE.search(sent) or HOLDOUT_WORDS.search(sent):
            # keep only "we did not use it" statements that carry no numbers other than the year itself
            stripped = YEAR_RE.sub("", sent)
            if SAFE_PHRASES.search(sent) and not re.search(r"\d+(\.\d+)?\s*%|[-+]?\d+\.\d+", stripped):
                out.append(sent)
            else:
                out.append("[已删去一句：涉及锁定期]")
        else:
            out.append(sent)
    return "".join(out).strip()


def validate_card(card: dict) -> List[str]:
    errs = []
    for k in card.get("metrics", {}):
        if k not in METRIC_KEYS:
            errs.append(f"metric key {k} not allowed (only train_*/val_*)")
    for k in card:
        if re.search(r"holdout|2021|oos|test_", k, re.I) and k not in ("holdout_status",):
            errs.append(f"top-level key {k} not allowed")
    if card.get("data_window", {}).get("holdout") not in ("sealed", "never shown"):
        errs.append("data_window.holdout must be 'sealed' or 'never shown'")
    for f in TEXT_FIELDS:
        v = card.get(f)
        if not v:
            continue
        for sent in [s for s in SENT_SPLIT.split(str(v)) if s.strip()]:
            if (YEAR_RE.search(sent) or HOLDOUT_WORDS.search(sent)) and not SAFE_PHRASES.search(sent):
                errs.append(f"{f}: sentence mentions 2021+/holdout: {sent[:80]!r}")
    return errs


def safe_id(trial_id: str) -> str:
    return re.sub(r"[^0-9A-Za-z_.\-]+", "_", trial_id)[:180]


def make_card(*, trial_id: str, hypothesis: str, verdict: str, study_id: str = "", variant_name: str = "",
              line: str = "", rule_diff: Optional[str] = None, metrics: Optional[dict] = None,
              failure_reason: Optional[str] = None, notes: Optional[str] = None, feedback: Optional[str] = None,
              data_window: Optional[dict] = None, ledger_entry_hash: Optional[str] = None, date: str = "",
              source_report: Optional[str] = None, tags: Optional[List[str]] = None, backfilled: bool = False,
              holdout_status: str = "sealed", extra: Optional[dict] = None) -> dict:
    card = {
        "schema": CARD_SCHEMA_VERSION, "trial_id": trial_id, "ledger_entry_hash": ledger_entry_hash,
        "study_id": study_id, "variant_name": variant_name, "line": line, "date": date,
        "hypothesis": sanitize_text(hypothesis), "rule_diff": sanitize_text(rule_diff),
        "data_window": data_window or {"train": "1999-01-01..2014-12-31", "val": "2015-01-01..2020-12-31",
                                       "holdout": "sealed"},
        "metrics": {k: v for k, v in (metrics or {}).items() if k in METRIC_KEYS and v is not None},
        "verdict": verdict, "failure_reason": sanitize_text(failure_reason), "notes": sanitize_text(notes),
        "feedback": sanitize_text(feedback), "source_report": source_report, "tags": tags or [],
        "holdout_status": holdout_status, "backfilled": backfilled, "created_at": C.now_iso(),
    }
    if extra:
        card["extra"] = {k: v for k, v in extra.items() if not re.search(r"holdout|2021|oos", k, re.I)}
    errs = validate_card(card)
    if errs:
        raise ValueError("card failed 2021+ validation: " + "; ".join(errs))
    return card


def card_md(c: dict) -> str:
    m = c.get("metrics", {})
    def f(k):
        v = m.get(k)
        return "—" if v is None else (f"{v:.3f}" if isinstance(v, float) else str(v))
    lines = [f"# {c['trial_id']}", "",
             f"- 线：{c.get('line') or '—'}｜研究：{c.get('study_id') or '—'}｜结论：**{c['verdict']}**",
             f"- 假设：{c.get('hypothesis') or '—'}",
             f"- 规则改动：{c.get('rule_diff') or '（未重建）'}",
             f"- 数据窗：训练 {c['data_window'].get('train')}，验证 {c['data_window'].get('val')}，2021+ {c['data_window'].get('holdout')}",
             f"- 训练 CAGR/MDD/Sharpe：{f('train_cagr')} / {f('train_mdd')} / {f('train_sharpe')}",
             f"- 验证 CAGR/MDD/Sharpe：{f('val_cagr')} / {f('val_mdd')} / {f('val_sharpe')}",
             f"- 失败原因：{c.get('failure_reason') or '—'}",
             f"- 来源：{c.get('source_report') or '—'}；总账 entry_hash `{(c.get('ledger_entry_hash') or '')[:16]}`"]
    return "\n".join(lines) + "\n"


def write_card(card: dict, cards_dir: str = None) -> str:
    cards_dir = cards_dir or CARDS_DIR
    errs = validate_card(card)
    if errs:
        raise ValueError("refusing to write card: " + "; ".join(errs))
    os.makedirs(cards_dir, exist_ok=True)
    base = os.path.join(cards_dir, safe_id(card["trial_id"]))
    with io.open(base + ".json", "w", encoding="utf-8") as fh:
        json.dump(card, fh, ensure_ascii=False, indent=1)
    with io.open(base + ".md", "w", encoding="utf-8") as fh:
        fh.write(card_md(card))
    return base + ".json"


def load_cards(cards_dir: str = None) -> List[dict]:
    cards_dir = cards_dir or CARDS_DIR
    out = []
    if not os.path.isdir(cards_dir):
        return out
    for fn in sorted(os.listdir(cards_dir)):
        if fn.endswith(".json") and fn != "index.json":
            with io.open(os.path.join(cards_dir, fn), encoding="utf-8") as fh:
                out.append(json.load(fh))
    return out


# ------------------------------------------------------------------ backfill from the ledger
def card_from_ledger_row(r: dict) -> dict:
    hyp = f"{r.get('study_id')} / {r.get('variant_name')}"
    note = (r.get("notes") or "").strip()
    if note:
        hyp += " — " + note.split("。")[0][:200]
    return make_card(
        trial_id=r["trial_id"], hypothesis=hyp, verdict=r.get("verdict", ""), study_id=r.get("study_id", ""),
        variant_name=r.get("variant_name", ""), line=r.get("line", ""), rule_diff=None,
        metrics={k: r.get(k) for k in METRIC_KEYS}, failure_reason=r.get("failure_reason"), notes=note,
        data_window={"train": "per study PREREG (pre-2015)", "val": "per study PREREG (2015-2020)",
                     "holdout": "sealed"},
        ledger_entry_hash=r.get("entry_hash"), date=r.get("date", ""), source_report=r.get("report_path"),
        tags=[t for t in (r.get("line"), r.get("prereg_status"), r.get("verdict")) if t], backfilled=True,
        holdout_status=r.get("holdout_status") or "sealed",
        extra={"search_units": r.get("search_units"), "variant_count": r.get("variant_count"),
               "prereg_sha256": r.get("prereg_sha256"), "data_cutoff": r.get("data_cutoff")})


def backfill(ledger_path: str = LEDGER, cards_dir: str = None) -> dict:
    rows = [json.loads(l) for l in io.open(ledger_path, encoding="utf-8") if l.strip()]
    n_new = n_upd = n_fail = 0
    errors = []
    existing = {c["trial_id"]: c for c in load_cards(cards_dir)}
    for r in rows:
        old = existing.get(r["trial_id"])
        if old and not old.get("backfilled"):
            continue  # never overwrite a hand-written / live card
        try:
            card = card_from_ledger_row(r)
            write_card(card, cards_dir)
            n_upd += bool(old)
            n_new += not old
        except Exception as e:
            n_fail += 1
            errors.append(f"{r.get('trial_id')}: {e}")
    write_failure_archive(cards_dir)
    return {"ledger_rows": len(rows), "new": n_new, "updated": n_upd, "failed": n_fail, "errors": errors[:10]}


def write_failure_archive(cards_dir: str = None) -> str:
    cards_dir = cards_dir or CARDS_DIR
    fails = [c for c in load_cards(cards_dir) if c.get("verdict") in FAIL_VERDICTS]
    os.makedirs(cards_dir, exist_ok=True)
    p = os.path.join(cards_dir, "failure_archive.jsonl")
    with io.open(p, "w", encoding="utf-8") as fh:
        for c in fails:
            fh.write(json.dumps({"trial_id": c["trial_id"], "line": c.get("line"), "hypothesis": c.get("hypothesis"),
                                 "failure_reason": c.get("failure_reason"), "metrics": c.get("metrics")},
                                ensure_ascii=False) + "\n")
    with io.open(os.path.join(cards_dir, "failure_archive.md"), "w", encoding="utf-8") as fh:
        fh.write(f"# 失败档案（{len(fails)} 条，自动生成；只含训练/验证段结论，不含 2021+）\n\n")
        for c in fails:
            fh.write(f"- `{c['trial_id']}`：{c.get('failure_reason') or '—'}\n")
    return p


# ------------------------------------------------------------------ retrieval
_WORD = re.compile(r"[A-Za-z][A-Za-z0-9_]{1,}")
_CJK = re.compile(r"[\u4e00-\u9fff]+")
_STOP = {"the", "and", "for", "with", "from", "this", "that", "def", "return", "import", "self", "none", "true",
         "false", "params", "data", "close", "np", "pd", "if", "else", "in", "of", "to", "is", "on", "as"}


def tokenize(text: str) -> List[str]:
    text = text or ""
    toks = [w.lower() for w in _WORD.findall(text)]
    parts = []
    for w in toks:
        parts.extend(p for p in w.split("_") if len(p) > 1)
    toks = [t for t in toks + parts if t not in _STOP]
    for run in _CJK.findall(text):
        toks.extend(run[i:i + 2] for i in range(len(run) - 1))
    return toks


def _card_text(c: dict) -> str:
    return " ".join(str(c.get(k) or "") for k in ("study_id", "variant_name", "line", "hypothesis", "rule_diff",
                                                  "failure_reason", "notes", "verdict"))


class Index:
    def __init__(self, cards: List[dict]):
        self.cards = cards
        self.tfs = [Counter(tokenize(_card_text(c))) for c in cards]
        df = Counter()
        for tf in self.tfs:
            df.update(tf.keys())
        n = max(len(cards), 1)
        self.idf = {t: math.log((1 + n) / (1 + d)) + 1.0 for t, d in df.items()}
        self.vecs = [self._vec(tf) for tf in self.tfs]

    def _vec(self, tf: Counter) -> Dict[str, float]:
        v = {t: (1 + math.log(c)) * self.idf.get(t, 0.0) for t, c in tf.items() if t in self.idf}
        nrm = math.sqrt(sum(x * x for x in v.values())) or 1.0
        return {t: x / nrm for t, x in v.items()}

    def query(self, text: str, k: int = 4, min_fail: int = 1) -> List[dict]:
        q = self._vec(Counter(tokenize(text)))
        scored = []
        for c, v in zip(self.cards, self.vecs):
            s = sum(q[t] * v.get(t, 0.0) for t in q)
            if s > 0:
                scored.append((s, c))
        scored.sort(key=lambda x: -x[0])
        top = scored[:k]
        if min_fail and not any(c.get("verdict") in FAIL_VERDICTS for _, c in top):
            extra = [x for x in scored[k:k * 3] if x[1].get("verdict") in FAIL_VERDICTS][:min_fail]
            if extra:
                top = top[:k - len(extra)] + extra
        return [dict(c, _score=round(s, 4)) for s, c in top]


_INDEX: Optional[Index] = None


def related_cards(text: str, k: int = 4, cards: Optional[List[dict]] = None) -> List[dict]:
    global _INDEX
    k = max(3, min(5, k))
    if cards is not None:
        return Index(cards).query(text, k)
    if _INDEX is None:
        _INDEX = Index(load_cards())
    return _INDEX.query(text, k)


def format_for_prompt(cards: Iterable[dict], max_chars: int = 1800) -> str:
    lines = ["RELEVANT PAST EXPERIMENTS (from the trial ledger; train/validation only, 2021+ never shown):"]
    for c in cards:
        m = c.get("metrics", {})
        met = ", ".join(f"{k}={m[k]:.3f}" for k in ("train_sharpe", "val_sharpe", "val_mdd") if isinstance(m.get(k), (int, float)))
        lines.append(f"- [{c['verdict']}] {c.get('hypothesis') or c['trial_id']}"
                     + (f" | {met}" if met else "")
                     + (f" | why: {c['failure_reason']}" if c.get("failure_reason") else ""))
    out = "\n".join(lines)
    return out[:max_chars]


def inject_into_config(cfg_in: str, cfg_out: str, query: str, k: int = 4) -> str:
    """Write a copy of an OpenEvolve config whose system_message AND every island_system_message get the
    retrieved-cards block appended (OpenEvolve's island messages REPLACE the common one)."""
    import yaml
    with io.open(cfg_in, encoding="utf-8") as fh:
        cfg = yaml.safe_load(fh)
    block = "\n\n# " + format_for_prompt(related_cards(query, k))
    p = cfg.setdefault("prompt", {})
    if p.get("system_message"):
        p["system_message"] += block
    db = cfg.get("database", {})
    ism = db.get("island_system_messages") or p.get("island_system_messages")
    if isinstance(ism, list):
        for i, msg in enumerate(ism):
            if isinstance(msg, str):
                ism[i] = msg + block
    elif isinstance(ism, dict):
        for kk, msg in ism.items():
            if isinstance(msg, str):
                ism[kk] = msg + block
    with io.open(cfg_out, "w", encoding="utf-8") as fh:
        yaml.safe_dump(cfg, fh, allow_unicode=True, sort_keys=False, width=120)
    return cfg_out


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("backfill")
    q = sub.add_parser("query"); q.add_argument("text"); q.add_argument("-k", type=int, default=4)
    inj = sub.add_parser("inject"); inj.add_argument("cfg_in"); inj.add_argument("cfg_out"); inj.add_argument("--query", required=True)
    sub.add_parser("validate")
    a = ap.parse_args()
    if a.cmd == "backfill":
        print(json.dumps(backfill(), ensure_ascii=False, indent=1))
    elif a.cmd == "query":
        print(format_for_prompt(related_cards(a.text, a.k)))
    elif a.cmd == "inject":
        print(inject_into_config(a.cfg_in, a.cfg_out, a.query))
    else:
        cs = load_cards()
        bad = {c["trial_id"]: validate_card(c) for c in cs if validate_card(c)}
        print(json.dumps({"cards": len(cs), "invalid": len(bad), "examples": dict(list(bad.items())[:5])}, ensure_ascii=False, indent=1))
