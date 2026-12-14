#!/usr/bin/env python3
"""Research-trial ledger and multiple-testing utilities (stdlib only).

This module is the official lock for the top-level Research & Evolution Charter.
It does not load market prices, does not talk to the network, and must not be
pointed at paper-trading, IB, or frozen constitution files.

Hash chain
----------
Each JSONL row stores ``prev_hash`` and ``entry_hash``. The first row uses
``prev_hash="GENESIS"``. ``entry_hash`` is sha256 of the canonical JSON of every
field except ``entry_hash`` itself, in ``FIELD_ORDER``. Annotation fields
(``ANNOTATION_FIELDS``, currently ``missed_by``) are stored on the row but are
not part of the canonical payload or the hash; they may be backfilled later
without rewriting the chain.

Bailey & López de Prado (2014)
------------------------------
``deflated_sharpe_ratio`` returns the DSR probability

    Φ( (SR - E[max SR]) / σ_SR )

where ``E[max SR]`` is the expected maximum of ``n_trials`` independent
N(0, sr_std²) draws, using the Euler-Mascheroni extreme-value approximation,
and ``σ_SR`` is the non-normal standard error of the Sharpe ratio
(Mertens / Bailey–LdP):

    σ_SR = sqrt( (1 - skew·SR + ((kurt-1)/4)·SR²) / (n_obs - 1) )

``SR`` and ``sr_std`` must be in the same units as implied by ``n_obs``
(daily SR with daily observations, or annualized SR with n_obs in years).
In Bailey & López de Prado (2014), ``sr_std`` is the *empirical* cross-trial
standard deviation of Sharpe ratios, not a fixed prior. ``summarize`` and the
``hurdle`` CLI therefore default to the sample std of recorded Sharpes in the
ledger (conservative ``max(train_sharpe std, val_sharpe std)``; fallback 0.30
if fewer than two valid values), and still accept an explicit ``sr_std``
override. The CLI annualizes by converting an annualized SR to a daily SR
with 252 periods/year when ``n_obs`` is a day count.
"""

from __future__ import annotations

import argparse
import csv
import fcntl
import hashlib
import json
import math
import re
import statistics
import sys
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional


GOVERNANCE_DIR = Path(__file__).resolve().parent
DEFAULT_LEDGER = GOVERNANCE_DIR / "trial_ledger.jsonl"
DEFAULT_SUMMARY = GOVERNANCE_DIR / "trial_ledger_summary.json"
DATA_CUTOFF_MAX = "2020-12-31"
GENESIS = "GENESIS"
SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
EULER_MASCHERONI = 0.5772156649015328606
PERIODS_PER_YEAR = 252
N_OBS_VALIDATION_6Y = 1510   # ~2015-01-02 to 2020-12-31 trading days
N_OBS_FULL_SAMPLE_21Y = 5292  # ~2000-01-03 to 2020-12-31 trading days (21 calendar years)
SR_STD_FALLBACK = 0.30

FIELD_ORDER = (
    "trial_id",
    "date",
    "line",
    "study_id",
    "variant_name",
    "source",
    "prereg_status",
    "prereg_sha256",
    "data_cutoff",
    "verdict",
    "train_cagr",
    "train_mdd",
    "train_sharpe",
    "val_cagr",
    "val_mdd",
    "val_sharpe",
    "report_path",
    "failure_reason",
    "recorded_at",
    "variant_count",
    "search_units",
    "holdout_status",
    "notes",
    "prev_hash",
    "entry_hash",
)

# Stored on the JSONL row but excluded from the hash chain (t545s2679).
ANNOTATION_FIELDS = ("missed_by",)

ALLOWED_LINES = frozenset({"robust", "momentum", "portfolio"})
ALLOWED_VERDICTS = frozenset(
    {"adopted", "standby", "observation", "rejected", "diagnostic"}
)
VERDICT_ORDER = ("adopted", "standby", "observation", "rejected", "diagnostic")

# Momentum constitution v2.11 catalog (section 4/5/7). O23 and O25 were
# measured, rejected, and logged under earnings_edgar_2026-11-23.
MOMENTUM_ACTIVE_TOOL_IDS = ("T1", "T2", "T3", "T4", "T5", "T6")
MOMENTUM_STANDBY_IDS = ("C2", "C5a", "C5b")
MOMENTUM_OBSERVATION_IDS = tuple(f"O{i}" for i in range(1, 23)) + ("O24",)
MOMENTUM_FORWARD_TRACKING_IDS = ("O4", "O5", "O10", "O11", "O15", "O16", "O17")
MOMENTUM_INITIAL_TEST_IDS = (
    "O1", "O2", "O3", "O6", "O7", "O8", "O9", "O12", "O13", "O14", "O18",
)
MOMENTUM_UNTESTED_BACKLOG_IDS = ("O19", "O20", "O21", "O22", "O24")
CONSTITUTION_TAG_RE = re.compile(
    r"\[constitution\s+(T\d+|C\d+[ab]?|O\d+)\]",
    re.IGNORECASE,
)
ALLOWED_PREREG = frozenset(
    {"preregistered", "pre_prereg_legacy", "declared_unhashed"}
)
ALLOWED_HOLDOUT = frozenset(
    {"sealed", "consumed_historical_record_unexpanded", "not_applicable"}
)
NUMERIC_FIELDS = (
    "train_cagr",
    "train_mdd",
    "train_sharpe",
    "val_cagr",
    "val_mdd",
    "val_sharpe",
)
LEGACY_PREREG = frozenset({"pre_prereg_legacy", "declared_unhashed"})


class LedgerError(ValueError):
    """Invalid ledger operation or corrupted chain."""


# ---------------------------------------------------------------------------
# Canonical JSON / hashing
# ---------------------------------------------------------------------------

def _canonical_payload(record: Mapping[str, Any]) -> str:
    payload = {}
    for key in FIELD_ORDER:
        if key == "entry_hash":
            continue
        payload[key] = record.get(key, None)
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=False)


def dump_record(record: Mapping[str, Any]) -> str:
    """Serialize a ledger row. Annotation fields sit just before prev_hash."""
    payload = {}
    for key in FIELD_ORDER:
        if key == "prev_hash":
            for ak in ANNOTATION_FIELDS:
                if record.get(ak) is not None:
                    payload[ak] = record[ak]
        payload[key] = record.get(key, None)
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def compute_entry_hash(record: Mapping[str, Any]) -> str:
    return hashlib.sha256(_canonical_payload(record).encode("utf-8")).hexdigest()


def _as_optional_float(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise LedgerError("numeric field cannot be a boolean")
    try:
        out = float(value)
    except (TypeError, ValueError) as exc:
        raise LedgerError(f"not a number: {value!r}") from exc
    if not math.isfinite(out):
        raise LedgerError(f"non-finite number: {value!r}")
    return out


def _as_optional_int(value: Any, default: int = 1) -> int:
    if value is None or value == "":
        return default
    try:
        out = int(value)
    except (TypeError, ValueError) as exc:
        raise LedgerError(f"not an int: {value!r}") from exc
    if out < 0:
        raise LedgerError(f"negative count: {value!r}")
    return out


def normalize_record(raw: Mapping[str, Any], *, require_hash: bool = False) -> dict:
    rec = {key: raw.get(key, None) for key in FIELD_ORDER}
    rec["trial_id"] = str(rec["trial_id"] or "").strip()
    rec["date"] = str(rec["date"] or "").strip()
    rec["line"] = str(rec["line"] or "").strip()
    rec["study_id"] = str(rec["study_id"] or "").strip()
    rec["variant_name"] = str(rec["variant_name"] or "").strip()
    rec["source"] = rec["source"] if rec["source"] not in (None, "") else None
    rec["prereg_status"] = str(rec["prereg_status"] or "").strip()
    rec["prereg_sha256"] = (
        str(rec["prereg_sha256"]).strip().lower()
        if rec["prereg_sha256"] not in (None, "")
        else None
    )
    rec["data_cutoff"] = (
        str(rec["data_cutoff"]).strip() if rec["data_cutoff"] not in (None, "") else None
    )
    rec["verdict"] = str(rec["verdict"] or "").strip()
    for key in NUMERIC_FIELDS:
        rec[key] = _as_optional_float(rec[key])
    rec["report_path"] = rec["report_path"] if rec["report_path"] not in (None, "") else None
    rec["failure_reason"] = (
        rec["failure_reason"] if rec["failure_reason"] not in (None, "") else None
    )
    rec["recorded_at"] = str(rec["recorded_at"] or "").strip()
    rec["variant_count"] = _as_optional_int(rec.get("variant_count"), 1)
    rec["search_units"] = _as_optional_int(rec.get("search_units"), 1)
    rec["holdout_status"] = (
        str(rec["holdout_status"]).strip()
        if rec["holdout_status"] not in (None, "")
        else "sealed"
    )
    rec["notes"] = rec["notes"] if rec["notes"] not in (None, "") else None
    for ak in ANNOTATION_FIELDS:
        if raw.get(ak) not in (None, ""):
            rec[ak] = raw[ak]
    rec["prev_hash"] = str(rec["prev_hash"] or "").strip()
    rec["entry_hash"] = (
        str(rec["entry_hash"]).strip().lower()
        if rec.get("entry_hash") not in (None, "")
        else None
    )
    _validate_fields(rec, require_hash=require_hash)
    return rec


def _validate_fields(rec: Mapping[str, Any], *, require_hash: bool) -> None:
    required = ("trial_id", "date", "line", "study_id", "variant_name", "prereg_status", "verdict", "recorded_at", "prev_hash")
    for key in required:
        if not rec.get(key):
            raise LedgerError(f"missing field: {key}")
    if rec["line"] not in ALLOWED_LINES:
        raise LedgerError(f"invalid line: {rec['line']!r}")
    if rec["verdict"] not in ALLOWED_VERDICTS:
        raise LedgerError(f"invalid verdict: {rec['verdict']!r}")
    if rec["prereg_status"] not in ALLOWED_PREREG:
        raise LedgerError(f"invalid prereg_status: {rec['prereg_status']!r}")
    if rec["holdout_status"] not in ALLOWED_HOLDOUT:
        raise LedgerError(f"invalid holdout_status: {rec['holdout_status']!r}")
    cutoff = rec.get("data_cutoff")
    if cutoff is None:
        if rec["prereg_status"] not in LEGACY_PREREG:
            raise LedgerError("data_cutoff is required unless the row is a legacy record")
    else:
        if cutoff > DATA_CUTOFF_MAX:
            raise LedgerError(
                f"data_cutoff {cutoff} exceeds sealed maximum {DATA_CUTOFF_MAX}"
            )
    sha = rec.get("prereg_sha256")
    if rec["prereg_status"] == "preregistered":
        if not (sha and SHA256_RE.match(sha)):
            raise LedgerError("preregistered rows require a 64-hex prereg_sha256")
    else:
        if sha is not None and not SHA256_RE.match(sha):
            raise LedgerError("prereg_sha256 must be 64 hex or null")
    if rec.get("search_units", 1) < 0 or rec.get("variant_count", 1) < 0:
        raise LedgerError("counts cannot be negative")
    if require_hash:
        if not rec.get("entry_hash") or not SHA256_RE.match(rec["entry_hash"]):
            raise LedgerError("missing or invalid entry_hash")
        if rec["prev_hash"] != GENESIS and not SHA256_RE.match(rec["prev_hash"]):
            raise LedgerError("invalid prev_hash")


# ---------------------------------------------------------------------------
# Chain I/O
# ---------------------------------------------------------------------------

def load_ledger(path: Path | str) -> list[dict]:
    path = Path(path)
    if not path.exists():
        return []
    rows = []
    with path.open("r", encoding="utf-8") as fh:
        for lineno, line in enumerate(fh, 1):
            text = line.strip()
            if not text:
                continue
            try:
                raw = json.loads(text)
            except json.JSONDecodeError as exc:
                raise LedgerError(f"{path}:{lineno}: invalid JSON") from exc
            if not isinstance(raw, dict):
                raise LedgerError(f"{path}:{lineno}: row is not an object")
            rows.append(normalize_record(raw, require_hash=True))
    return rows


def verify_chain(path: Path | str) -> dict:
    """Validate hash-chain integrity and field rules. Raises LedgerError on failure."""
    path = Path(path)
    rows = load_ledger(path)
    seen_ids = set()
    prev = GENESIS
    for i, rec in enumerate(rows):
        if rec["trial_id"] in seen_ids:
            raise LedgerError(f"duplicate trial_id: {rec['trial_id']}")
        seen_ids.add(rec["trial_id"])
        if rec["prev_hash"] != prev:
            raise LedgerError(
                f"broken prev_hash at {rec['trial_id']}: expected {prev}, got {rec['prev_hash']}"
            )
        expected = compute_entry_hash(rec)
        if rec["entry_hash"] != expected:
            raise LedgerError(
                f"entry_hash mismatch at {rec['trial_id']}: stored {rec['entry_hash']}, computed {expected}"
            )
        prev = rec["entry_hash"]
        if i == 0 and rec["prev_hash"] != GENESIS:
            raise LedgerError("first row prev_hash must be GENESIS")
    return {
        "ok": True,
        "path": str(path),
        "n_rows": len(rows),
        "tip_hash": prev if rows else GENESIS,
    }


def _now_iso() -> str:
    # America/Toronto is UTC-5 on 2026-11-23 (EST, no DST).
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _gov_path() -> None:
    if str(GOVERNANCE_DIR) not in sys.path:
        sys.path.insert(0, str(GOVERNANCE_DIR))


def _is_default_ledger(path: Path) -> bool:
    try:
        return Path(path).resolve() == DEFAULT_LEDGER.resolve()
    except OSError:
        return False


def _check_data_manifest_for_new_trial(raw: Mapping[str, Any], path: Path) -> None:
    """peer-compare 第 3 点（t545u，2026-11-28）：新研究行必须能对上一份数据清单（DATA_MANIFEST.json）。
    只对正式总账生效（测试用临时总账不受影响）；2026-12-02 之前只提示，不拒写（见 data_manifest.ENFORCE_FROM）。"""
    if not _is_default_ledger(path):
        return
    _gov_path()
    import data_manifest as dm  # governance/ 同目录
    try:
        r = dm.require_manifest_for_new_trial(str(raw.get("prereg_sha256") or ""))
    except dm.ManifestError as exc:
        raise LedgerError(str(exc)) from exc
    if not r.get("ok", False) or r.get("status") not in ("ok",):
        print("WARN ledger (数据指纹，%s 起拒写): %s" % (dm.ENFORCE_FROM, r.get("problems") or r.get("status")), file=sys.stderr)



def _check_mdd_sign_and_situation_section(raw: Mapping[str, Any], path: Path) -> None:
    """M057（2026-11-30，ROA-144）：① 最大回撤一律记负数（或 0），正数直接拒写；
    ② 正式总账新行：report_path 所在目录的 PREREG.md 必须有标题含「情境」的小节（总纲 §7.6 第 5 条「没有就不许跑」），
    目录名日期 ≥ 2026-12-01 的拒写，之前的只提示（M057 当天那份已追加更正说明）。只加强、不放宽。"""
    for key in ("train_mdd", "val_mdd"):
        v = raw.get(key)
        try:
            fv = None if v in (None, "") else float(v)
        except (TypeError, ValueError):
            fv = None
        if fv is not None and fv > 1e-12:
            raise LedgerError(f"refusing write: {key}={v} > 0；最大回撤必须记为负数（M057）")
    if not _is_default_ledger(path):
        return
    rp = str(raw.get("report_path") or "").strip()
    if not rp:
        return
    d = (GOVERNANCE_DIR.parent / rp).parent if not Path(rp).is_absolute() else Path(rp).parent
    pre = d / "PREREG.md"
    if not pre.exists():
        return
    m = re.search(r"(\d{4}-\d{2}-\d{2})", d.name)
    if not m or m.group(1) < "2026-11-30":
        return
    if re.search(r"^#{1,4} .*情境", pre.read_text(encoding="utf-8", errors="ignore"), re.M):
        return
    msg = f"{pre} 没有标题含「情境」的小节（总纲 §7.6 第 5 条，M057）"
    if m.group(1) >= "2026-12-01":
        raise LedgerError("refusing write: " + msg)
    print("WARN ledger: " + msg, file=sys.stderr)


_M039_ENTRY_RE = re.compile(r"入场")
_M039_TIMING_RE = re.compile(r"择时|过滤|开关|filter|timing", re.I)
_M039_RANDOM_RE = re.compile(r"随机入场|random[_ ]?entry", re.I)
_M039_SAMEEXP_RE = re.compile(r"同样平均仓位|同仓位|同敞口|相同平均仓位|same[_ ]?exposure", re.I)


def momentum_protocol_problems(pre_text: str, result_text: str) -> list:
    """动量线宪法第 10 节第 4 步（M039，t680u 2026-12-01 接线）：每边 5bp 与 10bp 两档成本都要报告；
    入场类要和同一批股票随机入场比；择时/过滤类要和同样平均仓位的对照比。result_text = summary.json + REPORT.md 全文。"""
    out = []
    if not (re.search(r"(?<!\d)5\s*bp", result_text, re.I) and re.search(r"10\s*bp", result_text, re.I)):
        out.append("结果里没有每边 5bp 与 10bp 两档成本")
    if _M039_ENTRY_RE.search(pre_text) and not _M039_RANDOM_RE.search(result_text):
        out.append("入场类没有同一批股票随机入场对照")
    if _M039_TIMING_RE.search(pre_text) and not _M039_SAMEEXP_RE.search(result_text):
        out.append("择时/过滤类没有同样平均仓位对照")
    return out


def _check_momentum_protocol(raw: Mapping[str, Any], path: Path) -> None:
    """M039（动量线宪法 v2.48 第 10 节第 4 步，t680u）：正式总账、line=momentum、非 diagnostic、
    report_path 目录名日期 ≥ 2026-12-01 的新行，缺成本两档 / 随机入场对照 / 同仓位对照就拒写。只加强、不放宽，不改已写行。"""
    if not _is_default_ledger(path) or str(raw.get("line") or "") != "momentum":
        return
    if str(raw.get("verdict") or "") == "diagnostic":
        return
    rp = str(raw.get("report_path") or "").strip()
    if not rp:
        raise LedgerError("refusing write: 动量线新行必须有 report_path（M039 要核对成本两档与对照组）")
    d = (GOVERNANCE_DIR.parent / rp).parent if not Path(rp).is_absolute() else Path(rp).parent
    m = re.search(r"(\d{4}-\d{2}-\d{2})", d.name)
    if not m or m.group(1) < "2026-12-01":
        return
    pre = d / "PREREG.md"
    pre_text = pre.read_text(encoding="utf-8", errors="ignore") if pre.exists() else ""
    res = ""
    for name in ("summary.json", "REPORT.md"):
        f = d / name
        if f.exists():
            res += f.read_text(encoding="utf-8", errors="ignore") + "\n"
    probs = momentum_protocol_problems(pre_text, res)
    if probs:
        raise LedgerError("refusing write: " + "；".join(probs) + f"（{d}，动量线宪法第 10 节第 4 步，M039）")


_C85_PREREG_RE = re.compile(r"C85.*诊断|诊断.*C85|四关筛子", re.S)
_C85_DISCLAIMER_RE = re.compile(r"(只作诊断|只是诊断|不是淘汰门|不当淘汰门|不作淘汰门)")


def prereg_c85_problem(pre_text: str) -> Optional[str]:
    """closeout-fix 2026-11-30（M055/M058 第 3 次重犯）：PREREG 必须锁前写明 C85 只作诊断。"""
    if _C85_PREREG_RE.search(pre_text) and _C85_DISCLAIMER_RE.search(pre_text):
        return None
    return "PREREG 没写明「C85 只作诊断、不是淘汰门」（M055/M058）"


def _check_prereg_c85_line(raw: Mapping[str, Any], path: Path) -> None:
    """closeout-fix 2026-11-30：总账写入时就核对 PREREG 的 C85 诊断句（原来只靠夜检，组合测试 21:10 写入后到 22:30 才被发现）。
    diagnostic 行不查；目录名日期 ≥ 2026-12-01 拒写；2026-11-30 只在没有迟补说明时提示。只加强、不放宽。"""
    if not _is_default_ledger(path) or str(raw.get("verdict") or "") == "diagnostic":
        return
    rp = str(raw.get("report_path") or "").strip()
    if not rp:
        return
    d = (GOVERNANCE_DIR.parent / rp).parent if not Path(rp).is_absolute() else Path(rp).parent
    pre = d / "PREREG.md"
    if not pre.exists():
        return
    m = re.search(r"(\d{4}-\d{2}-\d{2})", d.name)
    if not m or m.group(1) < "2026-11-30":
        return
    why = prereg_c85_problem(pre.read_text(encoding="utf-8", errors="ignore"))
    if why is None:
        return
    msg = f"{pre}：{why}"
    if m.group(1) >= "2026-12-01":
        raise LedgerError("refusing write: " + msg)
    if not (d / "PREREG_C85_ADDENDUM.md").exists():
        print("WARN ledger: " + msg, file=sys.stderr)

def _check_review_record_for_adoption(raw: Mapping[str, Any], path: Path) -> None:
    """peer-compare 第 1 点：verdict=adopted 的新行必须有独立复核记录（governance/review_records/<trial_id>.md）。"""
    if not _is_default_ledger(path) or str(raw.get("verdict") or "") != "adopted":
        return
    _gov_path()
    import review_records as rr
    try:
        if datetime.now().date().isoformat() < rr.REVIEW_FROM:
            return
        rr.require_review_for_adoption(str(raw.get("trial_id") or ""), str(raw.get("notes") or ""), check_notes=True)
    except rr.ReviewError as exc:
        raise LedgerError(str(exc)) from exc


VIBE_GATES_FROM = "2026-12-03"


def _check_vibe_gates(raw: Mapping[str, Any], path: Path) -> None:
    """总纲 v1.18 §17（2026-12-02，t744u 批准 P1/P3/P4/P6）：正式总账里 verdict 为 adopted / standby、report_path 目录名日期 ≥ 2026-12-03 的新行，
    ① stat_checks.json（自助区间 / 置换 / 前向切片，重算一致）且证据足够（P1+P4，证据不足 ≠ 淘汰，只是不许采用或列候补，条目留观察）；
    ② 目录里的 *.py 前视扫描无命中（P3）；③ ADVERSARIAL.md 反方复核有效（P6）。只拦采用/候补，不拦 rejected / observation / diagnostic，
    所以不会挡「情境盈利一律保留」（UP1）。只加强、不放宽。"""
    verdict = str(raw.get("verdict") or "")
    if not _is_default_ledger(path) or verdict not in ("adopted", "standby"):
        return
    rp = str(raw.get("report_path") or "").strip()
    if not rp:
        return
    d = (GOVERNANCE_DIR.parent / rp).parent if not Path(rp).is_absolute() else Path(rp).parent
    m = re.search(r"(\d{4}-\d{2}-\d{2})", d.name)
    if not m or m.group(1) < VIBE_GATES_FROM:
        return
    tools = str(GOVERNANCE_DIR.parent / "tools")
    if tools not in sys.path:
        sys.path.insert(0, tools)
    import stat_checks, lookahead_check, adversarial_review
    probs = list(stat_checks.verify_dir(d, verdict))
    hits = lookahead_check.scan_dir(d)
    if hits:
        probs.append("前视扫描命中 %d 处（总纲 §17.2）：%s" % (len(hits), hits[0]))
    probs += adversarial_review.verify_dir(d, verdict)
    if probs:
        raise LedgerError("refusing write: " + "；".join(probs) + "（总纲 v1.18 §17，P1/P3/P4/P6）")


def append_trial(
    record: Mapping[str, Any],
    path: Path | str | None = None,
    *,
    allow_legacy: bool = False,
    recorded_at: Optional[str] = None,
    allow_suspect_sharpe: bool = False,
) -> dict:
    """Append one trial and write the JSONL file.

    C66 append-time guard: a row with |Sharpe|>5, a Sharpe>3 with ~zero
    drawdown, or a cash-only / zero-trade row (zero drawdown, n_trades=0,
    avg_exposure=0, or a cash-only marker in notes) that still carries a
    non-null Sharpe is rejected with an ALERT unless ``allow_suspect_sharpe``.

    New research rows MUST have ``data_cutoff <= 2020-12-31`` and a valid
    64-hex ``prereg_sha256``. Historical pre-prereg rows may be imported only
    with ``allow_legacy=True``.
    """
    path = Path(path) if path is not None else DEFAULT_LEDGER
    raw = dict(record)
    if recorded_at:
        raw["recorded_at"] = recorded_at
    elif not raw.get("recorded_at"):
        raw["recorded_at"] = _now_iso()

    cutoff = raw.get("data_cutoff")
    sha = raw.get("prereg_sha256")
    if not allow_legacy:
        if cutoff in (None, ""):
            raise LedgerError("new trials require data_cutoff <= 2020-12-31")
        if str(cutoff) > DATA_CUTOFF_MAX:
            raise LedgerError(
                f"refusing write: data_cutoff {cutoff} exceeds {DATA_CUTOFF_MAX}"
            )
        if not (sha and SHA256_RE.match(str(sha).strip())):
            raise LedgerError("refusing write: new trials require a valid 64-hex prereg_sha256")
        raw["prereg_status"] = raw.get("prereg_status") or "preregistered"
        _check_data_manifest_for_new_trial(raw, path)
        _check_review_record_for_adoption(raw, path)
        _check_mdd_sign_and_situation_section(raw, path)
        _check_prereg_c85_line(raw, path)
        _check_momentum_protocol(raw, path)
        try:
            _check_robust_hard_vetoes(raw, path)
            _check_vibe_gates(raw, path)
        except LedgerError as exc:   # P9：拦截记账（记账失败不影响拒写）
            try:
                sys.path.insert(0, str(GOVERNANCE_DIR.parent / "tools"))
                import guard_hits
                guard_hits.record("governance/ledger.py", str(exc)[:160])
            except Exception:  # noqa: BLE001
                pass
            raise
    else:
        raw["prereg_status"] = raw.get("prereg_status") or "pre_prereg_legacy"

    if path.exists() and path.stat().st_size > 0:
        verify_chain(path)
        rows = load_ledger(path)
    else:
        rows = []
        path.parent.mkdir(parents=True, exist_ok=True)

    problems = suspect_row_reasons(raw)
    if problems:
        msg = "ALERT ledger.append_trial (C66): %s: %s" % (
            raw.get("trial_id"), "; ".join(problems))
        if not allow_suspect_sharpe:
            raise LedgerError(
                msg + " -- refusing write. Null the Sharpe (cash-only / zero-trade "
                "rows must carry Sharpe=null) or pass allow_suspect_sharpe=True "
                "after a manual check."
            )
        print(msg + " -- written anyway (allow_suspect_sharpe=True); "
              "the C63 sigma guard still excludes it.", file=sys.stderr)

    existing_ids = {r["trial_id"] for r in rows}
    trial_id = str(raw.get("trial_id") or "").strip()
    if not trial_id:
        raise LedgerError("trial_id is required")
    if trial_id in existing_ids:
        raise LedgerError(f"duplicate trial_id: {trial_id}")

    raw["prev_hash"] = rows[-1]["entry_hash"] if rows else GENESIS
    raw["entry_hash"] = None
    rec = normalize_record(raw, require_hash=False)
    rec["entry_hash"] = compute_entry_hash(rec)
    rec = normalize_record(rec, require_hash=True)

    with path.open("a", encoding="utf-8") as fh:
        fh.write(dump_record(rec) + "\n")
    return rec


# ---------------------------------------------------------------------------
# Pre-registration lock
# ---------------------------------------------------------------------------

def sha256_file(path: Path | str) -> str:
    data = Path(path).read_bytes()
    return hashlib.sha256(data).hexdigest()


SHA256_FIND_RE = re.compile(r"[0-9a-fA-F]{64}")


def parse_expected_sha256(text: str) -> str:
    match = SHA256_FIND_RE.search(text or "")
    if not match:
        raise LedgerError("no 64-hex digest found in expected sha256 file/text")
    return match.group(0).lower()


def verify_prereg(
    prereg_md_path: Path | str,
    expected_sha256_path: Path | str | None = None,
) -> dict:
    """Hash-lock check for a PREREG.md file.

    If ``expected_sha256_path`` is omitted, a sibling ``PREREG.sha256`` is used.
    """
    prereg_path = Path(prereg_md_path)
    if not prereg_path.is_file():
        raise LedgerError(f"PREREG.md not found: {prereg_path}")
    computed = sha256_file(prereg_path)
    expected_path = (
        Path(expected_sha256_path)
        if expected_sha256_path is not None
        else prereg_path.with_suffix(".sha256")
    )
    if not expected_path.is_file():
        raise LedgerError(f"expected sha256 file not found: {expected_path}")
    expected = parse_expected_sha256(expected_path.read_text(encoding="utf-8"))
    if computed != expected:
        raise LedgerError(
            f"PREREG hash mismatch for {prereg_path}: computed {computed}, expected {expected}"
        )
    result = {
        "ok": True,
        "prereg_path": str(prereg_path),
        "sha256": computed,
        "expected_path": str(expected_path),
    }
    _gov_path()
    try:  # 数据清单（t545u）：缺清单 / 清单不合格只在这里提示；总账拒写由 append_trial 负责
        import data_manifest as dm
        dm_res = dm.verify(prereg_path.parent)
        result["data_manifest"] = {"status": dm_res.get("status"), "ok": dm_res.get("ok"),
                                   "problems": dm_res.get("problems"),
                                   "data_manifest_sha256": dm_res.get("data_manifest_sha256")}
        if not dm_res.get("ok") and dm.dir_date(prereg_path.parent) and dm.dir_date(prereg_path.parent) >= dm.ENFORCE_FROM:
            raise LedgerError("PREREG 数据清单不合格：%s" % "；".join(dm_res.get("problems") or []))
    except ImportError:
        pass
    return result


# ---------------------------------------------------------------------------
# Deflated Sharpe ratio (Bailey & López de Prado, 2014)
# ---------------------------------------------------------------------------

def _phi(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _inv_phi(p: float) -> float:
    """Acklam inverse normal CDF. Accurate to ~1e-9."""
    if not 0.0 < p < 1.0:
        raise LedgerError(f"probability out of range for inv_phi: {p}")
    a = [
        -3.969683028665376e01,
        2.209460984351475e02,
        -2.759285104469687e02,
        1.383577518672690e02,
        -3.066479806614716e01,
        2.506628277459239e00,
    ]
    b = [
        -5.447609879822406e01,
        1.615858368580409e02,
        -1.556989798598866e02,
        6.680131188771972e01,
        -1.328068155288572e01,
    ]
    c = [
        -7.784894002430293e-03,
        -3.223964580411365e-01,
        -2.400758277161838e00,
        -2.549732539343734e00,
        4.374664141464858e00,
        2.938163982698783e00,
    ]
    d = [
        7.784695709041462e-03,
        3.224671290700398e-01,
        2.445134137142996e00,
        3.754408661907416e00,
    ]
    plow = 0.02425
    phigh = 1.0 - plow
    if p < plow:
        q = math.sqrt(-2.0 * math.log(p))
        num = ((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]
        den = (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0
        return num / den
    if p > phigh:
        q = math.sqrt(-2.0 * math.log(1.0 - p))
        num = ((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]
        den = (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0
        return -(num / den)
    q = p - 0.5
    r = q * q
    num = (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * q
    den = ((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1.0
    return num / den


def expected_max_sr(n_trials: int, sr_std: float = 1.0) -> float:
    """E[max] of n independent N(0, sr_std²) Sharpe ratios (Bailey–LdP 2014)."""
    if n_trials < 1:
        raise LedgerError("n_trials must be >= 1")
    if sr_std < 0:
        raise LedgerError("sr_std must be >= 0")
    if n_trials == 1 or sr_std == 0:
        return 0.0
    # Φ^{-1}(1 - 1/N) is defined for N >= 2.
    z1 = _inv_phi(1.0 - 1.0 / n_trials)
    z2 = _inv_phi(1.0 - 1.0 / (n_trials * math.e))
    return sr_std * ((1.0 - EULER_MASCHERONI) * z1 + EULER_MASCHERONI * z2)


def sharpe_standard_error(
    sr: float,
    n_obs: int | float,
    skew: float = 0.0,
    kurt: float = 3.0,
) -> float:
    """Non-normal SE of a Sharpe ratio (Bailey & López de Prado 2014).

    ``kurt`` is raw kurtosis (3 for a Gaussian), not excess kurtosis.
    """
    if n_obs <= 1:
        raise LedgerError("n_obs must be > 1")
    var = (1.0 - skew * sr + ((kurt - 1.0) / 4.0) * (sr ** 2)) / (n_obs - 1.0)
    if var <= 0:
        # Degenerate (extreme skew/kurt); fall back to the Gaussian SE floor.
        var = 1.0 / (n_obs - 1.0)
    return math.sqrt(var)


def _to_period_sr(sr: float, n_obs: float, periods_per_year: Optional[int]) -> tuple[float, float]:
    """If periods_per_year is set, treat sr as annualized and n_obs as a day count."""
    if not periods_per_year:
        return sr, n_obs
    if periods_per_year <= 0:
        raise LedgerError("periods_per_year must be positive")
    return sr / math.sqrt(periods_per_year), n_obs


def deflated_sharpe_ratio(
    sr: float,
    n_trials: int,
    n_obs: int | float,
    sr_std: float = 1.0,
    skew: float = 0.0,
    kurt: float = 3.0,
    *,
    periods_per_year: Optional[int] = None,
) -> float:
    """DSR probability that ``sr`` exceeds the multiple-testing threshold.

    By default ``sr`` and ``sr_std`` are in the same units as ``n_obs``.
    Pass ``periods_per_year=252`` when ``sr`` / ``sr_std`` are annualized and
    ``n_obs`` is a daily observation count: the test is then performed on the
    daily Sharpe and the result is still a probability (unitless).
    """
    sr_p, n_p = _to_period_sr(sr, n_obs, periods_per_year)
    std_p = (sr_std / math.sqrt(periods_per_year)) if periods_per_year else sr_std
    sr0 = expected_max_sr(n_trials, std_p)
    se = sharpe_standard_error(sr_p, n_p, skew=skew, kurt=kurt)
    if se == 0:
        return 1.0 if sr_p > sr0 else 0.0
    return _phi((sr_p - sr0) / se)


def required_sr_for_dsr(
    target_prob: float = 0.95,
    n_trials: int = 1,
    n_obs: int | float = 1510,
    sr_std: float = 1.0,
    skew: float = 0.0,
    kurt: float = 3.0,
    *,
    periods_per_year: Optional[int] = None,
) -> float:
    """Minimum raw Sharpe such that DSR >= target_prob.

    The returned Sharpe is in the same units as the input ``sr_std``
    (annualized if ``periods_per_year`` is set).
    """
    if not 0.0 < target_prob < 1.0:
        raise LedgerError("target_prob must be in (0, 1)")
    # Solve Φ((SR - E[max]) / SE(SR)) = target  (SE depends on SR).
    z = _inv_phi(target_prob)
    scale = math.sqrt(periods_per_year) if periods_per_year else 1.0

    def dsr_of(sr_ann: float) -> float:
        return deflated_sharpe_ratio(
            sr_ann,
            n_trials,
            n_obs,
            sr_std=sr_std,
            skew=skew,
            kurt=kurt,
            periods_per_year=periods_per_year,
        )

    # Bracket an annualized (or native) Sharpe that clears the hurdle.
    lo = expected_max_sr(n_trials, sr_std)
    hi = lo + 1.0
    # Guarantee a right bracket.
    for _ in range(80):
        if dsr_of(hi) >= target_prob:
            break
        hi = lo + (hi - lo) * 2.0 + 0.5
    else:
        raise LedgerError("failed to bracket required Sharpe")
    # lo may already be above the target for tiny N; search from a low floor.
    lo_search = min(lo - 2.0 * (sr_std or 1.0), -5.0 * scale)
    if dsr_of(lo_search) >= target_prob:
        return lo_search
    for _ in range(80):
        mid = 0.5 * (lo_search + hi)
        if dsr_of(mid) >= target_prob:
            hi = mid
        else:
            lo_search = mid
    return hi


# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------

def _count_by(rows: Iterable[Mapping[str, Any]], key: str) -> dict:
    out: dict[str, int] = {}
    for rec in rows:
        out[str(rec.get(key))] = out.get(str(rec.get(key)), 0) + 1
    return out


def _finite_floats(rows: Iterable[Mapping[str, Any]], key: str) -> list[float]:
    out: list[float] = []
    for rec in rows:
        value = rec.get(key)
        if value is None or value == "":
            continue
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if math.isfinite(number):
            out.append(number)
    return out


def sample_sharpe_std(values: Iterable[float]) -> Optional[float]:
    """Bessel-corrected (n-1) sample standard deviation, or None if n < 2."""
    xs = [float(x) for x in values]
    if len(xs) < 2:
        return None
    return statistics.stdev(xs)


CORRECTION_SUFFIX = "::CORR_sharpe_null"
SHARPE_ABS_LIMIT = 5.0          # |Sharpe| above this is treated as a data error
NEAR_ZERO_MDD = 1e-6            # |max drawdown| below this means (almost) never invested
NEAR_ZERO_VOL_SHARPE = 3.0      # ...and a Sharpe this large then comes from ~zero volatility


def correction_targets(rows: Iterable[Mapping[str, Any]]) -> set[str]:
    """trial_ids whose Sharpe values were nulled by an appended correction row."""
    out = set()
    for row in rows:
        tid = str(row.get("trial_id") or "")
        if tid.endswith(CORRECTION_SUFFIX):
            out.add(tid[: -len(CORRECTION_SUFFIX)])
    return out


def _suspect_sharpe(row: Mapping[str, Any], key: str) -> Optional[str]:
    """Return a reason if this row's Sharpe must not enter the sigma estimate."""
    val = _as_optional_float(row.get(key))
    if val is None or not math.isfinite(val):
        return None
    if abs(val) > SHARPE_ABS_LIMIT:
        return f"|{key}|={val:.3f}>{SHARPE_ABS_LIMIT:g}"
    prefix = key.split("_")[0]
    mdd = _as_optional_float(row.get(prefix + "_mdd"))
    if mdd is not None and abs(mdd) < NEAR_ZERO_MDD and abs(val) > NEAR_ZERO_VOL_SHARPE:
        return f"{key}={val:.3f} with ~zero drawdown (near-zero return volatility)"
    return None


def empirical_sr_std(rows: Iterable[Mapping[str, Any]]) -> dict:
    """Cross-trial Sharpe std used as Bailey-LdP sr_std.

    Per group, take the sample std of train_sharpe and of val_sharpe,
    then the conservative max of the two. If neither series has at least
    two finite values, fall back to SR_STD_FALLBACK (0.30).

    Guard (C63): Sharpe values from rows corrected by an appended
    ::CORR_sharpe_null row, or that look like cash/zero-volatility
    artefacts (|Sharpe|>5, or ~zero drawdown with Sharpe>3), are excluded from
    sigma and listed in excluded_suspect (alert on stderr). Trial count N is
    unaffected because it is computed from search_units.
    """
    material = list(rows)
    corrected = correction_targets(material)
    excluded: list[dict] = []
    train_vals: list[float] = []
    val_vals: list[float] = []
    for row in material:
        tid = str(row.get("trial_id") or "")
        for key, bucket in (("train_sharpe", train_vals), ("val_sharpe", val_vals)):
            raw = _as_optional_float(row.get(key))
            if raw is None or not math.isfinite(raw):
                continue
            if tid in corrected:
                excluded.append({"trial_id": tid, "field": key, "value": raw, "reason": "nulled by correction row"})
                continue
            reason = _suspect_sharpe(row, key)
            if reason:
                excluded.append({"trial_id": tid, "field": key, "value": raw, "reason": reason})
                continue
            bucket.append(raw)
    unlisted = [e for e in excluded if e["reason"] != "nulled by correction row"]
    if unlisted:
        print(
            "ALERT ledger.empirical_sr_std: excluded %d suspect Sharpe value(s) from sigma: %s"
            % (len(unlisted), "; ".join(f"{e['trial_id']}.{e['field']} ({e['reason']})" for e in unlisted)),
            file=sys.stderr,
        )
    train_std = sample_sharpe_std(train_vals)
    val_std = sample_sharpe_std(val_vals)
    candidates = [s for s in (train_std, val_std) if s is not None]
    if candidates:
        used = max(candidates)
        source = "empirical_max_train_val"
    else:
        used = SR_STD_FALLBACK
        source = "fallback_0.30"
    return {
        "sr_std_source": source,
        "train_sharpe_std": train_std,
        "val_sharpe_std": val_std,
        "sr_std_used": used,
        "train_sharpe_n": len(train_vals),
        "val_sharpe_n": len(val_vals),
        "excluded_suspect": excluded,
    }


CASH_ONLY_TEXT_RE = re.compile(
    r"零交易|0\s*笔交易|n_trades\s*=\s*0|cash[-_ ]only|全程空仓|全程现金"
)


def suspect_row_reasons(row: Mapping[str, Any]) -> list[str]:
    """C66 append-time check. Return reasons this row's Sharpe looks like a
    bookkeeping artefact (the C58 failure mode); empty list means OK.

    Extra keys ``n_trades`` / ``avg_exposure`` (or ``train_``/``val_``
    prefixed) may be passed in the record purely for this check; they are not
    stored in the ledger.
    """
    reasons: list[str] = []
    text = " ".join(str(row.get(k) or "") for k in ("notes", "failure_reason"))
    text_cash = bool(CASH_ONLY_TEXT_RE.search(text))
    for prefix in ("train", "val"):
        sr = _as_optional_float(row.get(prefix + "_sharpe"))
        if sr is None or not math.isfinite(sr):
            continue
        if abs(sr) > SHARPE_ABS_LIMIT:
            reasons.append(f"|{prefix}_sharpe|={sr:.3f}>{SHARPE_ABS_LIMIT:g}")
            continue
        mdd = _as_optional_float(row.get(prefix + "_mdd"))
        if mdd is not None and abs(mdd) < NEAR_ZERO_MDD:
            if abs(sr) > NEAR_ZERO_VOL_SHARPE:
                reasons.append(f"{prefix}_sharpe={sr:.3f} with ~zero drawdown (>{NEAR_ZERO_VOL_SHARPE:g})")
            else:
                reasons.append(f"{prefix}: zero drawdown (cash-only) but Sharpe={sr:.3f} is not null")
            continue
        trades = _as_optional_float(row.get(prefix + "_n_trades", row.get("n_trades")))
        expo = _as_optional_float(row.get(prefix + "_avg_exposure", row.get("avg_exposure")))
        if trades is not None and trades == 0:
            reasons.append(f"{prefix}: n_trades=0 but Sharpe={sr:.3f} is not null")
        elif expo is not None and abs(expo) < 1e-9:
            reasons.append(f"{prefix}: avg_exposure=0 but Sharpe={sr:.3f} is not null")
        elif text_cash:
            reasons.append(f"{prefix}: notes say cash-only/zero-trade but Sharpe={sr:.3f} is not null")
    return reasons


# ---------------------------------------------------------------------------
# C66 DSR threshold jump guard
# ---------------------------------------------------------------------------

DSR_HISTORY_NAME = "dsr_threshold_history.jsonl"
DSR_JUMP_REL = 0.25
DSR_JUMP_EXIT_CODE = 3
# label -> where it lives in the summary ("portfolio" = 全组合 = all rows)
DSR_TRACKED = (("momentum", ("by_line", "momentum")),
               ("portfolio", ("all_lines",)),
               ("robust", ("by_line", "robust")))
DSR_WINDOWS = (("req_6y", "validation_6y"), ("req_21y", "full_sample_21y"))


def default_dsr_history_path(ledger_path: Path | str | None = None) -> Path:
    base = Path(ledger_path) if ledger_path is not None else DEFAULT_LEDGER
    return base.with_name(DSR_HISTORY_NAME)


def dsr_thresholds_from_summary(summary: Mapping[str, Any]) -> dict:
    out: dict[str, dict] = {}
    for label, keypath in DSR_TRACKED:
        node: Any = summary
        for k in keypath:
            node = node[k]
        h = node["dsr_hurdle"]
        entry = {"n_trials": int(h["n_trials_used"]), "sr_std": float(h["sr_std_used"])}
        for short, win in DSR_WINDOWS:
            entry[short] = float(h[win]["required_sr_annualized_for_dsr"])
        out[label] = entry
    return out


def load_dsr_history(path: Path | str) -> list[dict]:
    path = Path(path)
    if not path.is_file():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            out.append(json.loads(line))
    return out


def _append_jsonl(path: Path, rec: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n")


def check_dsr_thresholds(
    summary: Mapping[str, Any],
    rows: list[dict],
    history_path: Path | str,
    *,
    record: bool = True,
    rel_limit: float = DSR_JUMP_REL,
) -> dict:
    """Compare current DSR thresholds with the last recorded ones (C66).

    status: baseline (first record), ok, acked (jump >rel_limit explained by
    an ack entry for this exact ledger tip, or by ::CORR_ correction rows
    appended since the last record), jump (ALERT; verify must fail), or
    tip_missing (the last recorded tip is no longer in the ledger -> history
    rewritten; treated like a jump). Only non-jump states are recorded, so an
    unacknowledged jump keeps alerting until fixed or acked. Any ledger row
    that fails ``suspect_row_reasons`` and has no ::CORR_sharpe_null
    correction also makes ``ok`` false (catches rows written around
    ``append_trial``).
    """
    history_path = Path(history_path)
    tip = summary.get("tip_hash") or (rows[-1]["entry_hash"] if rows else GENESIS)
    snap = dsr_thresholds_from_summary(summary)
    hist = load_dsr_history(history_path)
    prev = next((h for h in reversed(hist) if h.get("type") == "record"), None)
    changes: list[dict] = []
    jumps: list[dict] = []
    acked_by: list[str] = []
    status = "baseline"
    if prev is not None:
        status = "ok"
        for label, cur in snap.items():
            old_entry = (prev.get("thresholds") or {}).get(label) or {}
            for short, _ in DSR_WINDOWS:
                old = old_entry.get(short)
                new = cur[short]
                if old is None or old == 0:
                    continue
                rel = (new - old) / abs(old)
                if abs(rel) > 1e-9:
                    ch = {"group": label, "window": short, "old": old, "new": new,
                          "rel_change": round(rel, 4)}
                    changes.append(ch)
                    if abs(rel) > rel_limit:
                        jumps.append(ch)
        tips = [r["entry_hash"] for r in rows]
        prev_tip = prev.get("tip_hash")
        since = None
        if prev_tip in tips:
            since = rows[tips.index(prev_tip) + 1:]
        elif prev_tip != GENESIS:
            status = "tip_missing"
        if status == "ok" and jumps:
            prev_idx = hist.index(prev)
            for a in hist[prev_idx + 1:]:
                if a.get("type") == "ack" and a.get("tip_hash") == tip:
                    acked_by.append("ack: " + str(a.get("reason") or ""))
            corr = [r["trial_id"] for r in (since or []) if CORRECTION_SUFFIX in r["trial_id"]]
            if corr:
                acked_by.append("correction rows: " + ", ".join(corr[:10]) + (" ..." if len(corr) > 10 else ""))
            status = "acked" if acked_by else "jump"
        elif status == "tip_missing":
            for a in hist[hist.index(prev) + 1:]:
                if a.get("type") == "ack" and a.get("tip_hash") == tip:
                    acked_by.append("ack: " + str(a.get("reason") or ""))
            if acked_by:
                status = "acked"
    corrected = correction_targets(rows)
    suspect_rows = [
        {"trial_id": r["trial_id"], "reasons": suspect_row_reasons(r)}
        for r in rows
        if r["trial_id"] not in corrected and suspect_row_reasons(r)
    ]
    if suspect_rows:
        print(
            "ALERT ledger suspect rows (C66): %d row(s) with |Sharpe|>5 / zero-drawdown / "
            "cash-only Sharpe and no ::CORR_sharpe_null correction: %s"
            % (len(suspect_rows), "; ".join(f"{x['trial_id']} ({', '.join(x['reasons'])})" for x in suspect_rows[:10])),
            file=sys.stderr,
        )
    if status in ("jump", "tip_missing"):
        detail = "; ".join(
            f"{j['group']}.{j['window']} {j['old']:.3f}->{j['new']:.3f} ({j['rel_change']:+.0%})" for j in jumps
        ) or "last recorded tip %s not found in ledger" % str(prev.get("tip_hash"))[:12]
        print(
            "ALERT ledger DSR threshold guard (C66): %s vs record of %s: %s. "
            "Find the bad rows (|Sharpe|>5, zero-drawdown Sharpe, cash-only rows) and append "
            "::CORR_sharpe_null rows, or if the change is real run "
            "`ledger.py dsr-ack --reason ...`." % (status, prev.get("recorded_at"), detail),
            file=sys.stderr,
        )
    recorded = False
    if record and status in ("baseline", "ok", "acked") and not suspect_rows:
        if prev is None or prev.get("thresholds") != snap:
            _append_jsonl(history_path, {
                "type": "record",
                "recorded_at": _now_iso(),
                "tip_hash": tip,
                "n_rows": len(rows),
                "status": status,
                "acked_by": acked_by,
                "thresholds": snap,
            })
            recorded = True
    return {
        "status": status,
        "ok": status in ("baseline", "ok", "acked") and not suspect_rows,
        "uncorrected_suspect_rows": suspect_rows,
        "rel_limit": rel_limit,
        "history_path": str(history_path),
        "previous_record_at": prev.get("recorded_at") if prev else None,
        "thresholds": snap,
        "changes": changes,
        "jumps": jumps,
        "acked_by": acked_by,
        "recorded": recorded,
    }


def ack_dsr_change(summary: Mapping[str, Any], rows: list[dict], history_path: Path | str, reason: str) -> dict:
    if not reason or not reason.strip():
        raise LedgerError("dsr-ack needs a non-empty --reason")
    rec = {
        "type": "ack",
        "recorded_at": _now_iso(),
        "tip_hash": summary.get("tip_hash") or (rows[-1]["entry_hash"] if rows else GENESIS),
        "reason": reason.strip(),
        "thresholds": dsr_thresholds_from_summary(summary),
    }
    _append_jsonl(Path(history_path), rec)
    return rec


def _hurdle_window(n_trials: int, n_obs: int | float, sr_std: float, target_prob: float) -> dict:
    return {
        "n_obs_days": n_obs,
        "expected_max_sr_annualized": round(expected_max_sr(n_trials, sr_std), 6),
        "required_sr_annualized_for_dsr": round(
            required_sr_for_dsr(
                target_prob=target_prob,
                n_trials=n_trials,
                n_obs=n_obs,
                sr_std=sr_std,
                periods_per_year=PERIODS_PER_YEAR,
            ),
            6,
        ),
    }



def constitution_ids_from_row(row: Mapping[str, Any]) -> list[str]:
    """Return constitution tags such as T6, C2, O15 found in notes."""
    notes = row.get("notes") or ""
    found = []
    seen = set()
    for match in CONSTITUTION_TAG_RE.finditer(str(notes)):
        cid = match.group(1)
        # Normalize C5A -> C5a, keep O15/T2 as written except letter suffix case.
        if cid[0] in {"C", "c"} and len(cid) > 2:
            cid = cid[0].upper() + cid[1:-1] + cid[-1].lower()
        else:
            cid = cid[0].upper() + cid[1:]
        if cid not in seen:
            seen.add(cid)
            found.append(cid)
    return found


def _obs_bucket(cid: str) -> str | None:
    if cid in MOMENTUM_FORWARD_TRACKING_IDS:
        return "forward_tracking"
    if cid in MOMENTUM_INITIAL_TEST_IDS:
        return "initially_tested_pending"
    if cid in MOMENTUM_UNTESTED_BACKLOG_IDS:
        return "untested_backlog"
    return None


def momentum_constitution_mapping(rows: list[dict]) -> dict:
    """Map momentum-line ledger rows onto constitution v2.11 T/C/O catalogs."""
    by_id: dict[str, list[dict]] = {}
    for row in rows:
        if row.get("line") != "momentum":
            continue
        for cid in constitution_ids_from_row(row):
            by_id.setdefault(cid, []).append(row)

    def _entries(cids: tuple[str, ...]) -> list[dict]:
        out = []
        for cid in cids:
            hits = by_id.get(cid, [])
            out.append({
                "constitution_id": cid,
                "ledger_rows": len(hits),
                "trial_ids": [r["trial_id"] for r in hits],
                "search_units_sum": sum(
                    int(r["search_units"]) if r.get("search_units") is not None else 1
                    for r in hits
                ),
                "bucket": _obs_bucket(cid),
            })
        return out

    obs_entries = _entries(MOMENTUM_OBSERVATION_IDS)
    standby_entries = _entries(MOMENTUM_STANDBY_IDS)
    adopted_entries = []
    for cid in MOMENTUM_ACTIVE_TOOL_IDS:
        hits = by_id.get(cid, [])
        roles = []
        for r in hits:
            notes = r.get("notes") or ""
            if "40%" in notes or "安全红线" in notes or "red line" in notes.lower():
                roles.append("T2 的 40% 安全红线单测，不是第七件现役工具")
            else:
                roles.append("现役工具")
        adopted_entries.append({
            "constitution_id": cid,
            "ledger_rows": len(hits),
            "trial_ids": [r["trial_id"] for r in hits],
            "roles": roles,
        })

    obs_rows = sum(e["ledger_rows"] for e in obs_entries)
    missing_obs = [e["constitution_id"] for e in obs_entries if e["ledger_rows"] == 0]
    missing_standby = [e["constitution_id"] for e in standby_entries if e["ledger_rows"] == 0]
    missing_tools = [e["constitution_id"] for e in adopted_entries if e["ledger_rows"] == 0]
    return {
        "active_tools": len(MOMENTUM_ACTIVE_TOOL_IDS),
        "active_tool_ids": list(MOMENTUM_ACTIVE_TOOL_IDS),
        "adopted_ledger_rows": sum(e["ledger_rows"] for e in adopted_entries),
        "adopted_row_note": (
            "7 条 adopted 试验记录对应现役 T1–T6（含 T2 的 40% 安全红线单测，"
            "不是第七件现役工具）"
        ),
        "adopted_items": adopted_entries,
        "standby_tools": len(MOMENTUM_STANDBY_IDS),
        "standby_ids": list(MOMENTUM_STANDBY_IDS),
        "standby_ledger_rows": sum(e["ledger_rows"] for e in standby_entries),
        "standby_items": standby_entries,
        "observation_library_unique": len(MOMENTUM_OBSERVATION_IDS),
        "observation_library_ids": list(MOMENTUM_OBSERVATION_IDS),
        "observation_ledger_rows": obs_rows,
        "observation_row_note": (
            f"观察库去重条目数 = {len(MOMENTUM_OBSERVATION_IDS)} 条"
            f"（对应账本 {obs_rows} 行；O16 在 v21 里有 b1/b1r 两行变体，"
            "O15/O16 沿用 v21 行、不重复登记）"
        ),
        "forward_tracking": len(MOMENTUM_FORWARD_TRACKING_IDS),
        "forward_tracking_ids": list(MOMENTUM_FORWARD_TRACKING_IDS),
        "initially_tested_pending": len(MOMENTUM_INITIAL_TEST_IDS),
        "initially_tested_pending_ids": list(MOMENTUM_INITIAL_TEST_IDS),
        "untested_backlog": len(MOMENTUM_UNTESTED_BACKLOG_IDS),
        "untested_backlog_ids": list(MOMENTUM_UNTESTED_BACKLOG_IDS),
        "observation_items": obs_entries,
        "missing_ids": {
            "active_tools": missing_tools,
            "standby": missing_standby,
            "observation_library": missing_obs,
        },
    }



DEFAULT_REPO_ROOT = GOVERNANCE_DIR.parent
DEFAULT_CANDIDATES = DEFAULT_REPO_ROOT / "robust_candidates" / "candidates.json"
TIPS_LOCK_NAME = Path("locks") / "tips.lock"


@contextmanager
def acquire_tips_lock(repo_root: Path | str):
    """Exclusive flock on <repo>/locks/tips.lock (same file as tools/tip_store.py).

    Reconcile holds this so it cannot read candidates.json mid-write, and so a
    stale trial_ledger_summary.json can be regenerated against a stable snapshot.
    """
    lock_path = Path(repo_root) / TIPS_LOCK_NAME
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(lock_path, "a+")
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        finally:
            fh.close()

MOM_CONSTITUTION_NAME_RE = re.compile(
    r"^动量线宪法 v(\d+)(?:\.(\d+))?\.md$"
)
ROBUST_CONSTITUTION_NAME_RE = re.compile(
    r"^交易宪法 v(\d+)(?:\.(\d+))?\.md$"
)
DRAFT_NAME_RE = re.compile(r"草案|draft", re.IGNORECASE)

# Statuses that are not yet a back-test trial. Any other non-empty status is
# treated as "already tested" and the candidate id MUST appear in the ledger.
CANDIDATE_PRETEST_STATUSES = frozenset(
    {"待测", "审核淘汰", "重复", "不可回测", "不适用"}
)
CANDIDATE_TESTED_STATUSES = frozenset(
    {
        "已测",
        "已回测",
        "回测淘汰",
        "淘汰",
        "观察",
        "采用",
        "备用",
        "adopted",
        "standby",
        "observation",
        "rejected",
        "diagnostic",
        "tested",
    }
)
CANDIDATE_ALLOWED_STATUSES = CANDIDATE_PRETEST_STATUSES | CANDIDATE_TESTED_STATUSES

# M150（2026-12-06）：进化第 1 代（tools/evolve_cycle.py 旧版）总账 study_id 写成 "evolve_gen1"，而它的 PREREG 目录是
# results/evolve_cycle/gen1_2026-12-06，对账按目录相对路径找行 → 报"没有总账行"。总账哈希链不可改写，所以只在对账里登记别名；
# 新版 evolve_cycle.py 已改为直接用目录相对路径做 study_id，不再需要新别名。
STUDY_ID_ALIASES = {
    "evolve_cycle/gen1_2026-12-06": "evolve_gen1",
}

# Directories that look like robust-line research folders but are not
# independent trial batches. Reasons are always emitted in the reconcile
# report; nothing is skipped silently.
ROBUST_RESULT_DIR_WHITELIST = {
    "robust_b_wiring_2026-12-01": (
        "交易宪法 v5.9 五条 B 规则接线（R03/R08/R11/R21/R25）的只读守护证据目录，没有新跑回测、没有新候选，不计搜索。"
    ),
    "evolve_run4": (
        "OpenEvolve run4 的总控/编排目录，四个独立臂已分别记在 "
        "evolve_run4a_lessons / evolve_run4a_nolessons / "
        "evolve_run4b_lessons / evolve_run4b_nolessons，不另计一套搜索。"
    ),
    "robust_constitution_audit_2026-11-23": (
        "只读宪法与代码审计，README 写明没有新跑回测、没有加载 2021+ 数据。"
        "fixes/cost_sensitivity.csv 是对现役 run8/run6b 将单边成本从 1bp 改到 3bp "
        "的敏感性说明，不是新策略变体；现役成绩已记在 robust_incumbent。"
    ),
    "robust_loss_diagnosis_2026-11-30": (
        "t667u 稳健线亏损诊断：只读实盘成交与现役 run8/run6b 冻结代码的信号复算、"
        "≤2020 回测里 9 天窗口分布，没有新策略变体、没有挑参数、没读 2021+ 回测数据；"
        "后续开关测试另记在 robust_combo_regime_2026-11-30。"
    ),
}


def _version_tuple(match: re.Match) -> tuple[int, int]:
    major = int(match.group(1))
    minor = int(match.group(2) or 0)
    return (major, minor)


def find_latest_constitution(const_dir: Path | str, name_re: re.Pattern) -> Path:
    """Pick the highest vN.M file matching *name_re*, excluding drafts.

    Empty files (size 0) are alloc.py reservation placeholders, not the official
    text. Skip them so a reserved-but-uncommitted next version cannot be treated
    as the live constitution (C92 / 2026-12-01：x-10-15 reserved 动量线宪法 v2.49
    as an empty placeholder; official remains the last non-empty committed file).
    """
    const_dir = Path(const_dir)
    if not const_dir.is_dir():
        raise LedgerError(f"constitution directory not found: {const_dir}")
    found: list[tuple[tuple[int, int], Path]] = []
    for path in const_dir.iterdir():
        if not path.is_file():
            continue
        if path.stat().st_size == 0:
            continue
        if DRAFT_NAME_RE.search(path.name):
            continue
        match = name_re.match(path.name)
        if match:
            found.append((_version_tuple(match), path))
    if not found:
        raise LedgerError(f"no constitution matching {name_re.pattern} in {const_dir}")
    found.sort(key=lambda item: item[0])
    return found[-1][1]


def _section_lines(lines: list[str], start_pred, stop_pred) -> list[str]:
    started = False
    out: list[str] = []
    for line in lines:
        if not started and start_pred(line):
            started = True
            out.append(line)
            continue
        if started and stop_pred(line):
            break
        if started:
            out.append(line)
    return out


def parse_momentum_constitution_catalog(path: Path | str) -> dict:
    """Parse T*, C*, O* identifiers from momentum constitution sections 4/5/7."""
    path = Path(path)
    text = path.read_text(encoding="utf-8")
    if not text.strip():
        raise LedgerError(f"momentum constitution is empty: {path}")
    lines = text.splitlines()

    def _start(prefix: str):
        return lambda line: line.startswith(prefix)

    def _next_top(line: str) -> bool:
        return line.startswith("## ") and not line.startswith("## 7.")

    sec4 = _section_lines(lines, _start("## 4."), lambda line: line.startswith("## ") and not line.startswith("## 4."))
    sec5 = _section_lines(lines, _start("## 5."), lambda line: line.startswith("## ") and not line.startswith("## 5."))
    # Section 7 body stops at 7.1 or the next top-level section (## 8.).
    sec7 = _section_lines(
        lines,
        _start("## 7."),
        lambda line: line.startswith("## 7.") or (line.startswith("## ") and not line.startswith("## 7.")),
    )
    # The first line of sec7 is "## 7. ..."; keep only until "## 7.1"
    trimmed7: list[str] = []
    for line in sec7:
        if line.startswith("## 7.") and not line.startswith("## 7. "):
            # 7.1, 7.2, ...
            if re.match(r"^## 7\.\d+", line):
                break
        trimmed7.append(line)

    def _normalize_tool_id(raw: str) -> str:
        if raw[0] in {"C", "c"} and len(raw) > 2:
            return raw[0].upper() + raw[1:-1] + raw[-1].lower()
        return raw[0].upper() + raw[1:]

    def _heading_or_cell_ids(section: list[str], token: str) -> list[str]:
        """Collect ids only from '### 备用 C2' / '### T1' headings or table first cells.

        Body mentions such as '只在 C1 环境里用' must not be treated as tools.
        """
        found: list[str] = []
        heading_re = re.compile(r"^###\s+(?:备用\s+)?(" + token + r")\b")
        cell_re = re.compile(r"^(?:备用\s+)?(" + token + r")$")
        for line in section:
            heading = heading_re.match(line)
            if heading:
                cid = _normalize_tool_id(heading.group(1))
                if cid not in found:
                    found.append(cid)
                continue
            if line.startswith("|"):
                first = line.strip().strip("|").split("|")[0].strip()
                cell = cell_re.fullmatch(first)
                if cell:
                    cid = _normalize_tool_id(cell.group(1))
                    if cid not in found:
                        found.append(cid)
        return found

    t_ids = _heading_or_cell_ids(sec4, r"T\d+")
    c_ids = _heading_or_cell_ids(sec5, r"C\d+[a-zA-Z]?")
    o_ids: list[str] = []
    for line in trimmed7:
        if not line.startswith("|"):
            continue
        first = line.strip().strip("|").split("|")[0].strip()
        match = re.fullmatch(r"O\d+", first)
        if match and first not in o_ids:
            o_ids.append(first)
    if not t_ids:
        raise LedgerError(f"failed to parse any T* tools from section 4 of {path}")
    if not o_ids:
        raise LedgerError(f"failed to parse any O* observation ids from section 7 of {path}")
    return {
        "path": str(path),
        "name": path.name,
        "active_tools": t_ids,
        "standby_tools": c_ids,
        "observation_ids": o_ids,
    }


def parse_robust_constitution_catalog(path: Path | str) -> dict:
    """Read the latest robust-line constitution and reserve a T/C/O-style hook.

    v5.x is a narrative / YAML rulebook, not a T*/C*/O* catalog. If a future
    version grows structured active / standby / observation tables using the
    same heading or table conventions as the momentum constitution, those
    identifiers are collected here and go through the same coverage checks.
    """
    path = Path(path)
    text = path.read_text(encoding="utf-8")
    if not text.strip():
        raise LedgerError(f"robust constitution is empty: {path}")
    if "交易宪法" not in text.splitlines()[0] and "交易宪法" not in text[:200]:
        raise LedgerError(f"file does not look like a 交易宪法: {path}")
    # Future hook: reuse the momentum parser's heading/table conventions if
    # a later edition introduces them.
    tentative = {
        "active_tools": [],
        "standby_tools": [],
        "observation_ids": [],
    }
    # Only attempt structured parse when a section 4/5/7 heading exists.
    lines = text.splitlines()
    has_structured = any(line.startswith(("## 4.", "## 5.", "## 7.")) for line in lines)
    if has_structured:
        try:
            parsed = parse_momentum_constitution_catalog(path)
            tentative = {
                "active_tools": parsed["active_tools"],
                "standby_tools": parsed["standby_tools"],
                "observation_ids": parsed["observation_ids"],
            }
        except LedgerError:
            # Structured headings that don't follow the momentum layout are
            # not a parse failure of the current narrative constitution.
            pass
    return {
        "path": str(path),
        "name": path.name,
        "readable": True,
        "structured_catalog": bool(
            tentative["active_tools"] or tentative["standby_tools"] or tentative["observation_ids"]
        ),
        "active_tools": tentative["active_tools"],
        "standby_tools": tentative["standby_tools"],
        "observation_ids": tentative["observation_ids"],
        "note": (
            "稳健线现行《交易宪法》是叙事/YAML 规则书，尚未设立类似动量线 "
            "T*/C*/O* 的现役/备用/观察表。一旦出现，将自动适用同一套零漏项红牌。"
        ),
    }


def _row_constitution_ids(row: Mapping[str, Any]) -> list[str]:
    ids = list(constitution_ids_from_row(row))
    variant = str(row.get("variant_name") or "")
    match = re.match(r"^(?:备用\s+)?(T\d+|C\d+[a-zA-Z]?|O\d+)\b", variant)
    if match:
        raw = match.group(1)
        if raw[0] in {"C", "c"} and len(raw) > 2:
            cid = raw[0].upper() + raw[1:-1] + raw[-1].lower()
        else:
            cid = raw[0].upper() + raw[1:]
        if cid not in ids:
            ids.append(cid)
    return ids


def _catalog_coverage(rows: list[dict], ids: list[str], required_verdict: str) -> list[str]:
    present: set[str] = set()
    for row in rows:
        if row.get("verdict") != required_verdict:
            continue
        for cid in _row_constitution_ids(row):
            present.add(cid)
    return [cid for cid in ids if cid not in present]


def _incumbent_adopted(rows: list[dict], token: str) -> bool:
    pattern = re.compile(rf"(?:^|[^A-Za-z0-9]){re.escape(token)}(?:$|[^A-Za-z0-9])")
    for row in rows:
        if row.get("verdict") != "adopted":
            continue
        blob = " ".join(
            str(row.get(k) or "")
            for k in ("trial_id", "variant_name", "notes", "study_id")
        )
        if pattern.search(blob):
            return True
    return False


def load_robust_candidates(path: Path | str | None = None) -> dict:
    path = Path(path) if path is not None else DEFAULT_CANDIDATES
    if not path.is_file():
        raise LedgerError(f"robust candidates file not found: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    candidates = data.get("candidates")
    if not isinstance(candidates, list):
        raise LedgerError(f"{path} has no candidates list")
    ids = [str(c.get("id") or "") for c in candidates]
    if any(not i for i in ids):
        raise LedgerError(f"{path} has a candidate with empty id")
    dups = sorted({i for i in ids if ids.count(i) > 1})
    if dups:
        raise LedgerError(f"{path} has duplicate candidate ids: {dups}")
    statuses = [str(c.get("status") or "") for c in candidates]
    if any(not s for s in statuses):
        raise LedgerError(f"{path} has a candidate with empty status")
    illegal = sorted({s for s in statuses if s not in CANDIDATE_ALLOWED_STATUSES})
    if illegal:
        raise LedgerError(
            f"{path} has unknown candidate status values {illegal}; "
            "add them to CANDIDATE_PRETEST_STATUSES or CANDIDATE_TESTED_STATUSES"
        )
    counts = Counter(statuses)
    if sum(counts.values()) != len(candidates):
        raise LedgerError(f"{path} status counts do not sum to n_total")
    tested = [c for c in candidates if c.get("status") not in CANDIDATE_PRETEST_STATUSES]
    return {
        "path": str(path),
        "n_total": len(candidates),
        "status_counts": dict(counts),
        "pending_count": int(counts.get("待测", 0)),
        "tested_ids": [str(c["id"]) for c in tested],
        "candidates": candidates,
    }


def _candidate_tested_in_trial_ids(candidate: dict | None) -> list[str]:
    """C191 2026-12-04: exact ledger trial_ids a candidate points to.

    Old batches (11/23-11/30) logged trials under their own variant names, not
    the tip id, so the name-based match below cannot find them. Those
    candidates carry ``tested_in.ledger_trial_ids`` (exact ``trial_id``
    strings). They count only if EVERY listed id is an existing ledger row;
    nothing is inferred from free text, and no ledger row is added.
    """
    if not isinstance(candidate, dict):
        return []
    blocks = candidate.get("tested_in")
    if isinstance(blocks, dict):
        blocks = [blocks]
    if not isinstance(blocks, list):
        return []
    out: list[str] = []
    for blk in blocks:
        if isinstance(blk, dict):
            ids = blk.get("ledger_trial_ids")
            if isinstance(ids, list):
                out.extend(str(x) for x in ids if str(x).strip())
    return out


def _candidate_id_in_ledger(cid: str, rows: list[dict], candidate: dict | None = None) -> bool:
    linked = _candidate_tested_in_trial_ids(candidate)
    if linked:
        present = {str(r.get("trial_id") or "") for r in rows}
        if all(t in present for t in linked):
            return True
    tag = f"[candidate {cid}]"
    tag2 = f"[robust_candidate {cid}]"
    suffix = f"::{cid}"
    for row in rows:
        if row.get("variant_name") == cid:
            return True
        trial_id = str(row.get("trial_id") or "")
        if trial_id.endswith(suffix) or trial_id == cid:
            return True
        notes = str(row.get("notes") or "")
        if tag in notes or tag2 in notes:
            return True
    return False


def iter_prereg_dirs(results_dir: Path) -> list[Path]:
    if not results_dir.is_dir():
        return []
    try:
        import data_manifest as _dm  # governance/ 同目录
        _is_replay = _dm.is_replay_copy
    except Exception:  # 导入失败时不豁免（宁可多报）
        _is_replay = lambda _d: False
    return sorted(
        path.parent
        for path in results_dir.rglob("PREREG.sha256")
        if path.is_file() and not _is_replay(path.parent)
    )


def iter_robust_result_dirs(results_dir: Path) -> list[Path]:
    if not results_dir.is_dir():
        return []
    out = []
    for path in sorted(results_dir.iterdir()):
        if not path.is_dir():
            continue
        name = path.name
        if (
            name.startswith("evolve_run")
            or name.startswith("robust_")
            or name.startswith("crisis_hedge")
        ):
            out.append(path)
    return out


def _metrics_id_column(rows: list[dict]) -> str | None:
    if not rows:
        return None
    keys = list(rows[0].keys())
    for preferred in ("key", "variant", "label", "series"):
        if preferred in keys:
            return preferred
    return keys[0] if keys else None


def classify_metrics_id(metrics_id: str) -> tuple[str, str] | None:
    """Return (kind, reason) if this metrics id is not a new candidate, else None."""
    mid = metrics_id.strip()
    if mid.startswith("BASE_"):
        return (
            "baseline",
            "现役工具基线（e2/kell/mom 等），不是新候选",
        )
    if mid.startswith("CTRL_"):
        return (
            "control",
            "同暴露或安慰剂对照，不是候选规则",
        )
    lowered = mid.lower()
    if (
        mid in {"BH", "SPY"}
        or mid.startswith("BH_")
        or "_BH_" in mid
        or mid.endswith("_BH")
        or lowered.startswith("bh_")
        or lowered in {"bh", "spy"}
    ):
        return (
            "benchmark",
            "买入持有或市场基准，不是新候选",
        )
    if mid in {"V51-R6", "V51-R8", "run8", "run6b", "run8_official_train_window"}:
        return (
            "incumbent",
            "现役稳健线对照（run8 / run6b），已记在 robust_incumbent",
        )
    if mid == "B0_T3e2":
        return (
            "baseline",
            "billbrooklyn 叠加前的 T3 基线，不是新候选",
        )
    if mid == "V0 现行" or mid.startswith("V0 "):
        return (
            "incumbent",
            "出场复查的现行对照 V0，不计入试错；现役已记在 robust_incumbent",
        )
    return None


def _metrics_id_logged(metrics_id: str, variant_names: set[str]) -> str | None:
    """Return the covering variant_name if this metrics id is already logged."""
    mid = metrics_id.strip()
    if mid in variant_names:
        return mid
    for name in variant_names:
        if name.endswith("_" + mid) and mid:
            return name
    # M150（2026-12-06）：路径比较类 tip（如 tip_1123）的对照臂 tip_NNNN_lump/dcaNN/dipNN 写在 metrics.csv，
    # 总账按预登记只记父行 tip_NNNN 一行 diagnostic；父行已记就视为已覆盖，不当成「漏记候选」。
    pm = re.fullmatch(r"(tip_\d+)_(?:lump|dca\d+|dip\d+)", mid)
    if pm and pm.group(1) in variant_names:
        return pm.group(1)
    match = re.fullmatch(r"(?:SPY|QQQ)_(A1b|A1|A2|A3)_(?:cash0|tbill)", mid)
    if match:
        cand = f"robust_{match.group(1)}"
        if cand in variant_names:
            return cand
    return None


def audit_metrics_csv(path: Path, variant_names: set[str]) -> dict:
    rows = list(_read_csv(path))
    column = _metrics_id_column(rows)
    unique_ids = []
    seen = set()
    if column:
        for row in rows:
            mid = str(row.get(column) or "").strip()
            if mid and mid not in seen:
                seen.add(mid)
                unique_ids.append(mid)
    logged = []
    unlogged = []
    non_candidate = []
    mapped = []
    for mid in unique_ids:
        cover = _metrics_id_logged(mid, variant_names)
        if cover:
            entry = {"id": mid, "logged_as": cover}
            if cover == mid:
                logged.append(entry)
            else:
                mapped.append(entry)
            continue
        classified = classify_metrics_id(mid)
        if classified:
            kind, reason = classified
            non_candidate.append({"id": mid, "kind": kind, "reason": reason})
            continue
        unlogged.append(mid)
    return {
        "path": str(path),
        "id_column": column,
        "n_rows": len(rows),
        "n_unique_ids": len(unique_ids),
        "logged": logged,
        "mapped": mapped,
        "non_candidate": non_candidate,
        "unlogged": unlogged,
    }


def _read_csv(path: Path) -> list[dict]:
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def _study_id_for_dir(results_dir: Path, study_dir: Path) -> str:
    try:
        return str(study_dir.relative_to(results_dir))
    except ValueError:
        return study_dir.name


def _format_gap_report(gaps: list[str]) -> str:
    body = "\n".join(f"  - {item}" for item in gaps)
    return f"reconcile failed with {len(gaps)} gap(s):\n{body}"


def reconcile_workspace(
    ledger_path: Path | str | None = None,
    repo_root: Path | str | None = None,
    *,
    summary_path: Path | str | None = None,
    verify: bool = True,
) -> dict:
    """Cross-check the ledger against constitutions, PREREG dirs, and candidates.

    Any gap raises LedgerError. The returned dict always has ok=True and
    missing=0 when the function returns normally.
    """
    repo_root = Path(repo_root) if repo_root is not None else DEFAULT_REPO_ROOT
    ledger_path = Path(ledger_path) if ledger_path is not None else (Path(repo_root) / "governance" / "trial_ledger.jsonl")
    summary_path = (
        Path(summary_path)
        if summary_path is not None
        else (Path(ledger_path).with_name("trial_ledger_summary.json"))
    )
    gaps: list[str] = []

    if verify:
        chain = verify_chain(ledger_path)
    else:
        chain = {"ok": True, "n_rows": None, "tip_hash": None}
    rows = load_ledger(ledger_path)
    if verify:
        chain_n = int(chain["n_rows"])
        if chain_n != len(rows):
            gaps.append(f"verify_chain n_rows={chain_n} != load_ledger n_rows={len(rows)}")

    const_dir = repo_root / "constitution"
    results_dir = repo_root / "results"
    candidates_path = repo_root / "robust_candidates" / "candidates.json"

    # ----- Check 1: momentum constitution catalog -----
    mom_path = find_latest_constitution(const_dir, MOM_CONSTITUTION_NAME_RE)
    mom_catalog = parse_momentum_constitution_catalog(mom_path)
    missing_t = _catalog_coverage(rows, mom_catalog["active_tools"], "adopted")
    missing_c = _catalog_coverage(rows, mom_catalog["standby_tools"], "standby")
    missing_o = _catalog_coverage(rows, mom_catalog["observation_ids"], "observation")
    if missing_t:
        gaps.append(f"momentum constitution {mom_path.name} missing adopted T*: {missing_t}")
    if missing_c:
        gaps.append(f"momentum constitution {mom_path.name} missing standby C*: {missing_c}")
    if missing_o:
        gaps.append(f"momentum constitution {mom_path.name} missing observation O*: {missing_o}")

    # ----- Check 1b / robust constitution readability + reserved hook -----
    robust_path = find_latest_constitution(const_dir, ROBUST_CONSTITUTION_NAME_RE)
    robust_catalog = parse_robust_constitution_catalog(robust_path)
    if robust_catalog["structured_catalog"]:
        missing_rt = _catalog_coverage(rows, robust_catalog["active_tools"], "adopted")
        missing_rc = _catalog_coverage(rows, robust_catalog["standby_tools"], "standby")
        missing_ro = _catalog_coverage(rows, robust_catalog["observation_ids"], "observation")
        if missing_rt:
            gaps.append(f"robust constitution {robust_path.name} missing adopted tools: {missing_rt}")
        if missing_rc:
            gaps.append(f"robust constitution {robust_path.name} missing standby tools: {missing_rc}")
        if missing_ro:
            gaps.append(f"robust constitution {robust_path.name} missing observation ids: {missing_ro}")

    missing_incumbents = [
        token for token in ("run8", "run6b") if not _incumbent_adopted(rows, token)
    ]
    if missing_incumbents:
        gaps.append(
            f"robust incumbents missing adopted ledger rows: {missing_incumbents}"
        )

    # ----- Check 2: PREREG directories + metrics*.csv -----
    prereg_dirs = iter_prereg_dirs(results_dir)
    prereg_report = []
    rows_by_study: dict[str, list[dict]] = {}
    for row in rows:
        rows_by_study.setdefault(row.get("study_id") or "", []).append(row)

    for study_dir in prereg_dirs:
        study_id = _study_id_for_dir(results_dir, study_dir)
        prereg_md = study_dir / "PREREG.md"
        prereg_sha = study_dir / "PREREG.sha256"
        try:
            verified = verify_prereg(prereg_md, prereg_sha)
            sha = verified["sha256"]
        except LedgerError as exc:
            gaps.append(f"PREREG verify failed for {study_id}: {exc}")
            sha = None
            verified = None
        study_rows = rows_by_study.get(study_id, []) or rows_by_study.get(
            STUDY_ID_ALIASES.get(study_id, "\0"), []
        )
        if not study_rows:
            gaps.append(
                f"PREREG directory {study_id} has no ledger rows with this study_id"
            )
        elif sha is not None:
            matching = [
                row for row in study_rows if (row.get("prereg_sha256") or "").lower() == sha
            ]
            if not matching:
                ledger_shas = sorted({(row.get("prereg_sha256") or "") for row in study_rows})
                gaps.append(
                    f"PREREG directory {study_id} is in the ledger but prereg_sha256 "
                    f"does not match {sha}; ledger has {ledger_shas}"
                )
        variant_names = {row["variant_name"] for row in study_rows} | {
            row["trial_id"] for row in study_rows  # metrics 的 key 列也可以直接写 trial_id（evolve_cycle 旧格式）
        }
        metrics_files = sorted(study_dir.glob("metrics*.csv"))
        metrics_audits = [
            audit_metrics_csv(path, variant_names) for path in metrics_files
        ]
        for audit in metrics_audits:
            if audit["unlogged"]:
                gaps.append(
                    f"{study_id} file {Path(audit['path']).name} has unlogged "
                    f"non-baseline metrics rows: {audit['unlogged']}"
                )
        prereg_report.append(
            {
                "study_id": study_id,
                "prereg_ok": verified is not None,
                "n_ledger_rows": len(study_rows),
                "metrics": metrics_audits,
            }
        )

    # ----- Check 2b: every evolve_run* / robust_* / crisis_hedge* directory -----
    robust_dirs = iter_robust_result_dirs(results_dir)
    robust_dir_report = []
    whitelisted = []
    for study_dir in robust_dirs:
        study_id = _study_id_for_dir(results_dir, study_dir)
        if study_id in ROBUST_RESULT_DIR_WHITELIST:
            whitelisted.append(
                {"study_id": study_id, "reason": ROBUST_RESULT_DIR_WHITELIST[study_id]}
            )
            robust_dir_report.append(
                {
                    "study_id": study_id,
                    "whitelisted": True,
                    "reason": ROBUST_RESULT_DIR_WHITELIST[study_id],
                }
            )
            continue
        study_rows = rows_by_study.get(study_id, [])
        if not study_rows:
            gaps.append(
                f"robust/evolve directory {study_id} has no ledger rows "
                f"(not in ROBUST_RESULT_DIR_WHITELIST)"
            )
        variant_names = {row["variant_name"] for row in study_rows}
        metrics_files = sorted(study_dir.glob("metrics*.csv"))
        metrics_audits = [
            audit_metrics_csv(path, variant_names) for path in metrics_files
        ]
        for audit in metrics_audits:
            if audit["unlogged"]:
                gaps.append(
                    f"{study_id} file {Path(audit['path']).name} has unlogged "
                    f"non-baseline metrics rows: {audit['unlogged']}"
                )
        # PREREG inside these dirs is already covered by the PREREG loop;
        # still record whether one exists.
        robust_dir_report.append(
            {
                "study_id": study_id,
                "whitelisted": False,
                "n_ledger_rows": len(study_rows),
                "has_prereg": (study_dir / "PREREG.sha256").is_file(),
                "metrics": metrics_audits,
            }
        )

    # ----- Check 3 / candidates.json closed loop -----
    # and Check 4 candidate-count fields: hold tips.lock so in-flight tip_store
    # writes cannot tear the read, and so a lagging summary can be rebuilt
    # from the same snapshot. Ledger tip_hash / n_rows mismatches are still
    # hard failures (not auto-healed).
    cand_report = None
    with acquire_tips_lock(repo_root):
        if candidates_path.is_file() or (repo_root / "robust_candidates").exists():
            cand_report = load_robust_candidates(candidates_path)
            _cand_by_id = {str(c.get("id")): c for c in cand_report["candidates"]}
            missing_tested = [
                cid
                for cid in cand_report["tested_ids"]
                if not _candidate_id_in_ledger(cid, rows, _cand_by_id.get(cid))
            ]
            if missing_tested:
                gaps.append(
                    "candidates.json tested ids missing from the ledger: "
                    f"{missing_tested}"
                )

        # ----- Check 4: summary consistency -----
        summary_report = {"path": str(summary_path), "present": summary_path.is_file()}
        if not summary_path.is_file():
            gaps.append(f"trial_ledger_summary.json not found: {summary_path}")
            summary = None
            summary_tip = None
            summary_n = None
        else:
            summary = json.loads(summary_path.read_text(encoding="utf-8"))
            tip = rows[-1]["entry_hash"] if rows else GENESIS
            n_rows = len(rows)
            summary_tip = summary.get("tip_hash")
            summary_n = summary.get("n_rows_total")
            ledger_ok = summary_tip == tip and summary_n == n_rows
            if summary_tip != tip:
                gaps.append(
                    f"summary tip_hash {summary_tip} != ledger tip {tip}"
                )
            if summary_n != n_rows:
                gaps.append(
                    f"summary n_rows_total {summary_n} != ledger n_rows {n_rows}"
                )
            if cand_report is not None:
                def _cand_mismatch(summ):
                    msgs = []
                    recorded = (
                        summ.get("robust_candidates_status")
                        or (summ.get("robust_candidates") or {}).get("status_counts")
                    )
                    if recorded != cand_report["status_counts"]:
                        msgs.append(
                            "summary robust_candidates_status "
                            f"{recorded} != candidates.json {cand_report['status_counts']}"
                        )
                    pending = (summ.get("robust_candidates") or {}).get("pending_count")
                    if pending is not None and pending != cand_report["pending_count"]:
                        msgs.append(
                            f"summary pending_count {pending} != candidates.json "
                            f"{cand_report['pending_count']}"
                        )
                    return msgs

                cand_gaps = _cand_mismatch(summary)
                # Stale candidate snapshot only (ledger hashes already match):
                # regenerate with the official summarizer under the same lock,
                # then re-compare. Do not auto-heal a tampered tip_hash.
                if cand_gaps and ledger_ok:
                    prev_dsr = summary.get("dsr_threshold_guard")
                    summarize(
                        ledger_path,
                        out_path=summary_path,
                        write=True,
                        dsr_check=False,
                        repo_root=repo_root,
                    )
                    summary = json.loads(summary_path.read_text(encoding="utf-8"))
                    if prev_dsr is not None and "dsr_threshold_guard" not in summary:
                        summary["dsr_threshold_guard"] = prev_dsr
                        summary_path.write_text(
                            json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
                            encoding="utf-8",
                        )
                    cand_gaps = _cand_mismatch(summary)
                gaps.extend(cand_gaps)
            summary_report.update(
                {
                    "tip_hash": summary_tip,
                    "n_rows_total": summary_n,
                    "robust_candidates_status": (
                        summary.get("robust_candidates_status")
                        if summary is not None
                        else None
                    ),
                }
            )

    n_metrics_files = 0
    n_metrics_ids = 0
    for block in prereg_report:
        n_metrics_files += len(block.get("metrics") or [])
        for audit in block.get("metrics") or []:
            n_metrics_ids += int(audit.get("n_unique_ids") or 0)
    # robust dirs may overlap PREREG dirs; count unique paths
    seen_metrics = set()
    for block in list(prereg_report) + list(robust_dir_report):
        for audit in block.get("metrics") or []:
            seen_metrics.add(audit["path"])
    n_metrics_files = len(seen_metrics)

    report = {
        "ok": True,
        "missing": 0,
        "ledger_path": str(ledger_path),
        "repo_root": str(repo_root),
        "chain": {
            "ok": bool(chain.get("ok")),
            "n_rows": chain.get("n_rows", len(rows)),
            "tip_hash": chain.get("tip_hash") or (rows[-1]["entry_hash"] if rows else GENESIS),
        },
        "momentum_constitution": {
            **mom_catalog,
            "missing_adopted": missing_t,
            "missing_standby": missing_c,
            "missing_observation": missing_o,
        },
        "robust_constitution": robust_catalog,
        "robust_incumbents": {
            "required": ["run8", "run6b"],
            "missing": missing_incumbents,
        },
        "prereg": {
            "n_directories": len(prereg_dirs),
            "directories": prereg_report,
        },
        "robust_result_dirs": {
            "n_directories": len(robust_dirs),
            "n_whitelisted": len(whitelisted),
            "whitelisted": whitelisted,
            "directories": robust_dir_report,
        },
        "metrics_csv": {
            "n_files": n_metrics_files,
        },
        "robust_candidates": (
            None
            if cand_report is None
            else {k: v for k, v in cand_report.items() if k != "candidates"}
        ),
        "summary": summary_report,
    }
    # closeout-fix 2026-11-30（M004 重犯：组合测试 21:10 写 4 行、verify --reconcile 通过，却没写候补线判定，到 22:30 夜检才发现）：
    # reconcile 当场列出缺候补线判定的行（只提示、不改通过与否；夜检 check_houbu_coverage 仍按 exit 1 判失败）。
    try:
        import importlib.util as _ilu
        _hp = Path(repo_root) / "governance" / "check_houbu_coverage.py"
        if _hp.is_file() and _is_default_ledger(Path(ledger_path)):
            _spec = _ilu.spec_from_file_location("_houbu_cov", _hp); _m = _ilu.module_from_spec(_spec); _spec.loader.exec_module(_m)
            _hr = _m.run()
            _miss = _hr.get("missing_trial_ids") or _hr.get("missing_ids") or []
            report["houbu_missing"] = int(_hr.get("missing") or 0)
            if report["houbu_missing"]:
                print("WARN reconcile: %d 行缺候补线判定（governance/houbu_verdicts.jsonl，M004）：%s" % (report["houbu_missing"], _miss[:8]), file=sys.stderr)
    except Exception as _exc:  # 提示失败不影响对账
        print("WARN reconcile: 候补线判定核对没跑成：%s" % _exc, file=sys.stderr)
    if gaps:
        raise LedgerError(_format_gap_report(gaps))
    return report


def summarize(
    path: Path | str | None = None,
    *,
    out_path: Path | str | None = None,
    n_obs: int | float = N_OBS_VALIDATION_6Y,
    target_prob: float = 0.95,
    sr_std: Optional[float] = None,
    write: bool = True,
    dsr_check: bool = True,
    dsr_history: Path | str | None = None,
    repo_root: Path | str | None = None,
) -> dict:
    """Aggregate the ledger and (by default) write trial_ledger_summary.json.

    With ``dsr_check`` (default) the C66 threshold-jump guard runs and its
    result is stored under ``dsr_threshold_guard``; history is recorded only
    when ``write`` is true and no explicit ``sr_std`` override is used.
    """
    path = Path(path) if path is not None else DEFAULT_LEDGER
    out_path = Path(out_path) if out_path is not None else DEFAULT_SUMMARY
    verify_chain(path)
    rows = load_ledger(path)

    def pack(subset: list[dict], n_for_hurdle: Optional[int] = None) -> dict:
        n = len(subset)
        n_search = sum(int(r["search_units"]) if r.get("search_units") is not None else 1 for r in subset)
        n_prereg = sum(1 for r in subset if r["prereg_status"] == "preregistered")
        verdicts = _count_by(subset, "verdict")
        # Multiplicity N for DSR is the number of independently judged units,
        # i.e. sum(search_units). Formal rows have search_units=1.
        n_hurdle = int(n_for_hurdle if n_for_hurdle is not None else n_search)
        n_hurdle = max(n_hurdle, 1)
        empirics = empirical_sr_std(subset)
        if sr_std is None:
            used_std = float(empirics["sr_std_used"])
            std_source = empirics["sr_std_source"]
        else:
            used_std = float(sr_std)
            if used_std < 0:
                raise LedgerError("sr_std must be >= 0")
            std_source = "override"
        win_6y = _hurdle_window(n_hurdle, N_OBS_VALIDATION_6Y, used_std, target_prob)
        win_21y = _hurdle_window(n_hurdle, N_OBS_FULL_SAMPLE_21Y, used_std, target_prob)
        return {
            "n_rows": n,
            "n_search_units": n_search,
            "n_preregistered_rows": n_prereg,
            "prereg_coverage": (n_prereg / n) if n else None,
            "verdicts": {key: verdicts.get(key, 0) for key in VERDICT_ORDER},
            "dsr_hurdle": {
                "n_trials_used": n_hurdle,
                "periods_per_year": PERIODS_PER_YEAR,
                "target_prob": target_prob,
                "sr_std_source": std_source,
                "train_sharpe_std": (
                    None if empirics["train_sharpe_std"] is None
                    else round(empirics["train_sharpe_std"], 6)
                ),
                "val_sharpe_std": (
                    None if empirics["val_sharpe_std"] is None
                    else round(empirics["val_sharpe_std"], 6)
                ),
                "sr_std_used": round(used_std, 6),
                "excluded_suspect_sharpes": empirics["excluded_suspect"],
                "train_sharpe_n": empirics["train_sharpe_n"],
                "val_sharpe_n": empirics["val_sharpe_n"],
                "validation_6y": win_6y,
                "full_sample_21y": win_21y,
                "note": (
                    "Hurdle is an annualized Sharpe. DSR uses daily conversion "
                    f"with {PERIODS_PER_YEAR} periods/year. "
                    "sr_std_used defaults to the empirical cross-trial sample std "
                    "max(train_sharpe, val_sharpe); fallback 0.30 if fewer than two "
                    "valid Sharpes; an explicit sr_std argument overrides the default. "
                    "validation_6y uses n_obs=1510 trading days; full_sample_21y uses "
                    "n_obs=5292. E[max SR] depends only on N and sr_std, so it is "
                    "identical in both windows."
                ),
            },
        }

    # Strategy trials that consume a "look" at the data (everything except
    # purely documentary diagnostic rows with search_units=0).
    by_line = {line: [r for r in rows if r["line"] == line] for line in ("robust", "momentum", "portfolio")}
    summary = {
        "generated_at": _now_iso(),
        "ledger_path": str(path),
        "tip_hash": rows[-1]["entry_hash"] if rows else GENESIS,
        "n_rows_total": len(rows),
        "n_search_units_total": sum(int(r["search_units"]) if r.get("search_units") is not None else 1 for r in rows),
        "prereg_status_counts": _count_by(rows, "prereg_status"),
        "verdict_counts": _count_by(rows, "verdict"),
        "holdout_status_counts": _count_by(rows, "holdout_status"),
        "all_lines": pack(rows),
        "by_line": {line: pack(subset) for line, subset in by_line.items()},
        "momentum_constitution_mapping": momentum_constitution_mapping(rows),
        "robust_candidates": None,
        "robust_candidates_status": None,
        "gaps": {
            "unlogged_evolve_run9_value": (
                "results/evolve_run9_value has no iterations.csv / analysis.json "
                "n_programs_with_code; program count is unlogged_pre_prereg and is "
                "NOT invented here. That run also viewed the 2021+ holdout once "
                "(consumed_historical_record_unexpanded)."
            ),
            "holdout_2021_plus": (
                "Several pre-2026-11-18 research streams viewed the 2021+ holdout. "
                "Those looks are flagged consumed_historical_record_unexpanded; "
                "this ledger does not copy or re-run any 2021+ performance numbers."
            ),
            "early_momentum_grids_not_reitemized": (
                "results/momentum_phase1, momentum_phase1b, "
                "momentum_pyramid_theme_2026-11-18, "
                "champion_pattern_study_2026-11-18, momentum_regime_step1/2/3, "
                "champion_regime_review_2026-11-22, "
                "momentum_amendment_review_2026-11-22, and "
                "momentum_rule_tips_2026-11-22 were audited against the ledger. "
                "They are the source factories for T1–T6, standby C2/C5a/C5b, "
                "observation O1–O22+O24, and section-8 leftovers already logged "
                "under momentum_constitution_s8_legacy / formal studies. Individual "
                "method×regime grid cells were NOT re-ingested as extra trials, "
                "to avoid double-counting search_units with the constitution "
                "catalog and s8 leftovers. Catalog rows use official "
                "pre-2021 train/validation metrics from those CSVs where a "
                "row maps unambiguously; otherwise numeric fields stay null."
            ),
        },
    }
    root = Path(repo_root) if repo_root is not None else DEFAULT_REPO_ROOT
    candidates_file = root / "robust_candidates" / "candidates.json"
    if candidates_file.is_file():
        cand = load_robust_candidates(candidates_file)
        summary["robust_candidates"] = {
            "source": str(candidates_file),
            "n_total": cand["n_total"],
            "pending_count": cand["pending_count"],
            "status_counts": cand["status_counts"],
            "n_tested_requiring_ledger": len(cand["tested_ids"]),
        }
        summary["robust_candidates_status"] = cand["status_counts"]

    if dsr_check and sr_std is None:
        summary["dsr_threshold_guard"] = check_dsr_thresholds(
            summary,
            rows,
            dsr_history if dsr_history is not None else default_dsr_history_path(path),
            record=write,
        )

    if write:
        out_path.write_text(
            json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    return summary


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Trial ledger and DSR utilities")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_verify = sub.add_parser("verify", help="verify JSONL hash chain")
    p_verify.add_argument("--path", default=str(DEFAULT_LEDGER))
    p_verify.add_argument(
        "--reconcile",
        action="store_true",
        help="also run reconcile_workspace (constitutions, PREREG, candidates)",
    )
    p_verify.add_argument("--root", default=str(DEFAULT_REPO_ROOT))
    p_verify.add_argument("--dsr-history", default=None,
                          help="C66 threshold log (default: dsr_threshold_history.jsonl next to the ledger)")
    p_verify.add_argument("--no-dsr-check", action="store_true",
                          help="skip the C66 DSR threshold jump guard (not recommended)")

    p_sum = sub.add_parser("summary", help="write trial_ledger_summary.json")
    p_sum.add_argument("--path", default=str(DEFAULT_LEDGER))
    p_sum.add_argument("--out", default=str(DEFAULT_SUMMARY))
    p_sum.add_argument("--n-obs", type=float, default=N_OBS_VALIDATION_6Y,
                       help="unused for the two standard DSR windows; kept for compatibility")
    p_sum.add_argument("--target", type=float, default=0.95)
    p_sum.add_argument("--sr-std", type=float, default=None,
                       help="override empirical cross-trial Sharpe std")
    p_sum.add_argument("--dsr-history", default=None)

    p_dc = sub.add_parser("dsr-check", help="C66: compare DSR thresholds with the last record")
    p_dc.add_argument("--path", default=str(DEFAULT_LEDGER))
    p_dc.add_argument("--dsr-history", default=None)
    p_dc.add_argument("--no-record", action="store_true", help="report only, do not append history")

    p_ack = sub.add_parser("dsr-ack", help="C66: acknowledge a real DSR threshold change for the current ledger tip")
    p_ack.add_argument("--path", default=str(DEFAULT_LEDGER))
    p_ack.add_argument("--dsr-history", default=None)
    p_ack.add_argument("--reason", required=True)

    p_hurdle = sub.add_parser("hurdle", help="print DSR and the required Sharpe")
    p_hurdle.add_argument("--n-trials", type=int, required=False)
    p_hurdle.add_argument("--n-obs", type=float, default=None,
                          help="optional extra window; 6y (1510) and 21y (5292) are always reported")
    p_hurdle.add_argument("--sr", type=float, default=None, help="annualized Sharpe to evaluate")
    p_hurdle.add_argument("--sr-std", type=float, default=None,
                          help="override; default is the empirical std from --path/--line")
    p_hurdle.add_argument("--target", type=float, default=0.95)
    p_hurdle.add_argument("--path", default=str(DEFAULT_LEDGER),
                          help="ledger used for empirical sr_std and default n_trials")
    p_hurdle.add_argument("--line", choices=("all", "robust", "momentum", "portfolio"),
                          default="all", help="ledger group for empirical sr_std / default N")

    p_pre = sub.add_parser("check-prereg", help="verify PREREG.md sha256 lock")
    p_pre.add_argument("prereg", help="path to PREREG.md")
    p_pre.add_argument("--sha", default=None, help="path to expected sha256 file")

    p_rec = sub.add_parser(
        "reconcile",
        help="cross-check constitutions, PREREG dirs, candidates, and summary",
    )
    p_rec.add_argument("--path", default=str(DEFAULT_LEDGER))
    p_rec.add_argument("--root", default=str(DEFAULT_REPO_ROOT))
    p_rec.add_argument("--summary", default=str(DEFAULT_SUMMARY))
    p_rec.add_argument(
        "--skip-verify",
        action="store_true",
        help="do not run verify_chain first (not recommended)",
    )
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        if args.cmd == "verify":
            result = verify_chain(args.path)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            if getattr(args, "reconcile", False):
                rec = reconcile_workspace(
                    args.path,
                    getattr(args, "root", DEFAULT_REPO_ROOT),
                    verify=False,
                )
                print(json.dumps(rec, ensure_ascii=False, indent=2))
            if not getattr(args, "no_dsr_check", False):
                guard = summarize(
                    args.path, write=False, dsr_check=False,
                )
                rows = load_ledger(args.path)
                hist = args.dsr_history or default_dsr_history_path(args.path)
                res = check_dsr_thresholds(guard, rows, hist, record=True)
                print(json.dumps({"dsr_threshold_guard": res}, ensure_ascii=False, indent=2))
                if not res["ok"]:
                    print("ERROR: DSR threshold guard failed (C66): status=%s uncorrected_suspect_rows=%d" % (res["status"], len(res["uncorrected_suspect_rows"])), file=sys.stderr)
                    return DSR_JUMP_EXIT_CODE
            return 0
        if args.cmd == "summary":
            result = summarize(
                args.path,
                out_path=args.out,
                n_obs=args.n_obs,
                target_prob=args.target,
                sr_std=args.sr_std,
                dsr_history=args.dsr_history,
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
            guard = result.get("dsr_threshold_guard")
            if guard is not None and not guard["ok"]:
                print("ERROR: DSR threshold guard failed (C66): status=%s uncorrected_suspect_rows=%d" % (guard["status"], len(guard["uncorrected_suspect_rows"])), file=sys.stderr)
                return DSR_JUMP_EXIT_CODE
            return 0
        if args.cmd in ("dsr-check", "dsr-ack"):
            summ = summarize(args.path, write=False, dsr_check=False)
            rows = load_ledger(args.path)
            hist = args.dsr_history or default_dsr_history_path(args.path)
            if args.cmd == "dsr-ack":
                rec = ack_dsr_change(summ, rows, hist, args.reason)
                print(json.dumps(rec, ensure_ascii=False, indent=2))
                return 0
            res = check_dsr_thresholds(summ, rows, hist, record=not args.no_record)
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0 if res["ok"] else DSR_JUMP_EXIT_CODE
        if args.cmd == "hurdle":
            line_key = getattr(args, "line", "all")
            used_std = args.sr_std
            std_source = "override" if args.sr_std is not None else None
            empirics = None
            n_trials = args.n_trials
            win_6y = win_21y = None
            if Path(args.path).exists():
                summary = summarize(
                    args.path,
                    write=False,
                    target_prob=args.target,
                    sr_std=args.sr_std,
                    dsr_check=False,
                )
                pack = (
                    summary["all_lines"]
                    if line_key == "all"
                    else summary["by_line"][line_key]
                )
                hurdle = pack["dsr_hurdle"]
                if n_trials is None:
                    n_trials = int(hurdle["n_trials_used"])
                if used_std is None:
                    used_std = float(hurdle["sr_std_used"])
                    std_source = hurdle["sr_std_source"]
                empirics = {
                    "train_sharpe_std": hurdle["train_sharpe_std"],
                    "val_sharpe_std": hurdle["val_sharpe_std"],
                    "train_sharpe_n": hurdle["train_sharpe_n"],
                    "val_sharpe_n": hurdle["val_sharpe_n"],
                }
                # Reuse precomputed windows when N and sr_std match the ledger group.
                if args.n_trials is None:
                    win_6y = hurdle["validation_6y"]
                    win_21y = hurdle["full_sample_21y"]
            else:
                if n_trials is None:
                    n_trials = 1
                if used_std is None:
                    used_std = SR_STD_FALLBACK
                    std_source = "fallback_0.30"
            if win_6y is None:
                win_6y = _hurdle_window(n_trials, N_OBS_VALIDATION_6Y, used_std, args.target)
                win_21y = _hurdle_window(n_trials, N_OBS_FULL_SAMPLE_21Y, used_std, args.target)
            payload = {
                "n_trials": n_trials,
                "line": line_key,
                "target_prob": args.target,
                "sr_std_source": std_source,
                "sr_std_used": used_std,
                "validation_6y": win_6y,
                "full_sample_21y": win_21y,
            }
            if empirics is not None:
                payload.update(empirics)
            if args.n_obs is not None:
                payload["custom"] = _hurdle_window(n_trials, args.n_obs, used_std, args.target)
            if args.sr is not None:
                payload["sr_annualized"] = args.sr
                payload["dsr_validation_6y"] = deflated_sharpe_ratio(
                    args.sr, n_trials, N_OBS_VALIDATION_6Y,
                    sr_std=used_std, periods_per_year=PERIODS_PER_YEAR,
                )
                payload["dsr_full_sample_21y"] = deflated_sharpe_ratio(
                    args.sr, n_trials, N_OBS_FULL_SAMPLE_21Y,
                    sr_std=used_std, periods_per_year=PERIODS_PER_YEAR,
                )
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            return 0
        if args.cmd == "check-prereg":
            result = verify_prereg(args.prereg, args.sha)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if args.cmd == "reconcile":
            result = reconcile_workspace(
                args.path,
                args.root,
                summary_path=args.summary,
                verify=not args.skip_verify,
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
    except LedgerError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 2


ROBUST_MDD_VETO_DEFAULT = {"train": 0.45, "validation": 0.35}


def robust_mdd_veto_thresholds() -> dict:
    """交易宪法 YAML hard_vetoes.train_max_drawdown / validation_max_drawdown（读最新《交易宪法 vX.Y.md》；读不到用默认 0.45 / 0.35）。"""
    try:
        import yaml
        cdir = GOVERNANCE_DIR.parent / "constitution"
        fs = [q for q in cdir.glob("交易宪法 v*.md") if re.search(r"v\d+\.\d+\.md$", q.name)]
        latest = max(fs, key=lambda q: tuple(int(x) for x in re.search(r"v(\d+)\.(\d+)\.md$", q.name).groups()))
        y = yaml.safe_load(re.search(r"```yaml\n(.*?)```", latest.read_text(encoding="utf-8"), re.S).group(1))
        hv = y["hard_vetoes"]
        return {"train": float(hv["train_max_drawdown"]["threshold"]), "validation": float(hv["validation_max_drawdown"]["threshold"])}
    except Exception:  # noqa: BLE001
        return dict(ROBUST_MDD_VETO_DEFAULT)


SITUATIONAL_KEEP_MARK = "情境工具保留"
FULLTIME_VERDICTS = ("adopted", "standby")


def regime_qualified_ids(sit_path: Optional[Path] = None) -> set:
    """governance/situational_tools.jsonl 里 status=regime_qualified 的 trial_id / supersedes_trial_id（情境合格 = 情境工具保留）。"""
    sit_path = sit_path or (GOVERNANCE_DIR / "situational_tools.jsonl")
    out = set()
    try:
        for ln in Path(sit_path).read_text(encoding="utf-8").splitlines():
            if not ln.strip():
                continue
            r = json.loads(ln)
            if r.get("status") == "regime_qualified":
                out.update(x for x in (r.get("trial_id"), r.get("supersedes_trial_id")) if x)
    except FileNotFoundError:
        pass
    return out


def _base_trial_id(tid: str) -> str:
    return re.sub(r"::CORR[^:]*$", "", str(tid or ""))


def robust_hard_veto_problems(raw: Mapping[str, Any], thr: Optional[dict] = None, rq_ids: Optional[set] = None) -> list:
    """交易宪法 R21（v5.9 YAML hard_vetoes；2026-12-01 01:10 接线，01:29 按用户 t686u 改口径）：
    稳健线研究行训练段最大回撤深于 −45% 或已用（验证）段深于 −35% → 只否决「全时段使用」：
      · verdict 不能是 adopted / standby（全时段上线）；
      · 情境测试合格（situational_tools.jsonl 有 regime_qualified，或 notes 写「情境工具保留」）→ 记 observation + 「情境工具保留」，不许写 rejected；
      · 没有情境合格 → rejected / diagnostic 照旧（§7.6 情境评估另行排队）。
    另：任何稳健线行（不论回撤），只要情境合格就不许写 rejected（t686u：能在某种情境盈利的一律保留）。"""
    if raw.get("line") != "robust":
        return []
    thr = thr or robust_mdd_veto_thresholds()
    rq_ids = regime_qualified_ids() if rq_ids is None else rq_ids
    verdict = raw.get("verdict"); notes = str(raw.get("notes") or "")
    rq = _base_trial_id(raw.get("trial_id")) in rq_ids or str(raw.get("trial_id")) in rq_ids or SITUATIONAL_KEEP_MARK in notes
    out = []
    if rq and verdict == "rejected":
        out.append(f"情境合格工具写了 rejected（t686u：能在某种情境盈利的必须记「{SITUATIONAL_KEEP_MARK}」，不许否决 / 淘汰）")
    over = []
    for key, seg, lim in (("train_mdd", "训练段", thr["train"]), ("val_mdd", "已用（验证）段", thr["validation"])):
        try:
            v = None if raw.get(key) in (None, "") else float(raw.get(key))
        except (TypeError, ValueError):
            v = None
        if v is not None and v < -lim - 1e-12:
            over.append(f"{seg}最大回撤 {v:.1%} 深于 −{lim:.0%}")
    if not over or verdict in ("rejected", "diagnostic"):
        return out
    if verdict in FULLTIME_VERDICTS:
        out.append("；".join(over) + f"（硬否决全时段使用），verdict={verdict} 不能写全时段上线；情境合格写 observation +「{SITUATIONAL_KEEP_MARK}」，否则写 rejected")
    elif not (rq and SITUATIONAL_KEEP_MARK in notes):
        out.append("；".join(over) + f"（硬否决全时段使用），verdict={verdict}：情境合格的 notes 须写「{SITUATIONAL_KEEP_MARK}」+ 合格格子 + 使用条件，"
                   "且 situational_tools.jsonl 有 regime_qualified；没有情境合格才写 rejected")
    return out


def _check_robust_hard_vetoes(raw: Mapping[str, Any], path: Path) -> None:
    sit = Path(path).parent / "situational_tools.jsonl"
    probs = robust_hard_veto_problems(raw, rq_ids=regime_qualified_ids(sit if sit.exists() else None))
    if probs:
        raise LedgerError("refusing write: " + "；".join(probs) + "（交易宪法 R21 回撤硬否决只否决全时段使用，t686u）")


if __name__ == "__main__":
    sys.exit(main())
