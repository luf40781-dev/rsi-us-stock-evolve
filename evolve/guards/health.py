"""P1 pre-backtest health check (static + dynamic). Never computes returns or any performance metric.

Checks, in order (stop at the first failing stage so the LLM gets a short, specific error):
  static  : AST/regex scan — forbidden imports, file/exec calls, 2021+ date literals, LOCKED/holdout paths.
  load    : module imports and defines STRATEGY_META / PARAMS / generate_signals.
  run     : generate_signals runs without error on a small TRAIN slice (2009-2014) inside a no-file-IO sandbox.
  schema  : dict {ticker: DataFrame}; index ⊆ input dates, sorted, unique; 'entry' (and 'exit' if given) boolean-like;
            weight in [0,1]; stop_dist >= 0; no NaN on entry rows' weight/stop_dist; no +-inf anywhere.
  trades  : at least MIN_ENTRIES position openings on the slice (counted from signals, no prices used).
  lookahead: for K random train dates d, signals computed on data cut at d must equal the full-slice signals
            for every row <= d (entry/exit/weight/stop_dist/add).
Result: HealthReport(ok, stage, errors, details). Logged to logs/health_log.jsonl. Not a trial.
"""
from __future__ import annotations

import ast
import random
import re
import traceback
from dataclasses import dataclass, field
from typing import Dict, List, Optional

import numpy as np
import pandas as pd

from . import common as C

MIN_ENTRIES = 2
N_LOOKAHEAD_DATES = 10
MAX_ERRORS = 5

ALLOWED_IMPORTS = {"numpy", "pandas", "math", "statistics", "collections", "itertools", "functools", "typing",
                   "dataclasses", "__future__", "copy", "bisect", "heapq", "operator", "enum"}
# Whitelisted project modules a strategy may import (pure, causal, no file access). Exact module paths only.
ALLOWED_PROJECT_MODULES = {"evolve.factors.alpha158"}
ALLOWED_PROJECT_FROM = {"evolve.factors": {"alpha158"}}
FORBIDDEN_CALLS = {"open", "exec", "eval", "compile", "__import__", "globals", "locals", "vars", "setattr",
                   "delattr", "input", "breakpoint"}
FORBIDDEN_ATTRS = {"read_csv", "read_parquet", "read_pickle", "read_excel", "read_json", "read_hdf", "read_feather",
                   "read_table", "read_sql", "read_fwf", "read_html", "read_xml", "to_csv", "to_parquet", "to_pickle",
                   "loadtxt", "fromfile", "load_universe", "load_v4_pool", "load_value_universe", "load_panel",
                   "urlopen", "system", "popen"}
FORBIDDEN_TOKENS = ["LOCKED", "holdout", "HOLDOUT", "DATA_END", "SPLITS", "2021plus", "edgar_13f", "trial_ledger",
                    "observation_forward", "shadow_momentum", "/workspace", "constitution_v",
                    "backtester", "yfinance", "subprocess", "importlib"]
YEAR_RE = re.compile(r"(?<![0-9A-Za-z])(20(?:2[1-9]|[3-9][0-9]))(?![0-9])")


@dataclass
class HealthReport:
    ok: bool
    stage: str
    errors: List[str] = field(default_factory=list)
    details: Dict = field(default_factory=dict)

    def as_feedback(self) -> str:
        if self.ok:
            return "health check passed"
        lines = [f"PRE-BACKTEST HEALTH CHECK FAILED at stage '{self.stage}'. Fix these and keep the interface:"]
        lines += [f"- {e}" for e in self.errors[:MAX_ERRORS]]
        return "\n".join(lines)


# ------------------------------------------------------------------ static
def static_scan(src: str) -> List[str]:
    errs: List[str] = []
    try:
        tree = ast.parse(src)
    except SyntaxError as e:
        return [f"syntax error line {e.lineno}: {e.msg}"]
    # docstrings (bare string statements) are documentation, not data access: skip them for the year rule
    doc_ids = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant)
               and isinstance(n.value.value, str)}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name in ALLOWED_PROJECT_MODULES:
                    continue
                if a.name.split(".")[0] not in ALLOWED_IMPORTS:
                    errs.append(f"import of '{a.name}' is not allowed (allowed: numpy, pandas, math, ..., "
                                f"evolve.factors.alpha158)")
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if node.level:
                errs.append("relative imports are not allowed")
            elif mod in ALLOWED_PROJECT_MODULES:
                pass
            elif mod in ALLOWED_PROJECT_FROM:
                bad = [a.name for a in node.names if a.name not in ALLOWED_PROJECT_FROM[mod]]
                if bad:
                    errs.append(f"'from {mod} import {', '.join(bad)}' is not allowed (only alpha158)")
            elif mod.split(".")[0] not in ALLOWED_IMPORTS:
                errs.append(f"'from {mod} import ...' is not allowed")
        elif isinstance(node, ast.Call):
            f = node.func
            if isinstance(f, ast.Name) and f.id in FORBIDDEN_CALLS:
                errs.append(f"call to {f.id}() is forbidden (line {node.lineno})")
            if isinstance(f, ast.Attribute) and f.attr in FORBIDDEN_ATTRS:
                errs.append(f"call to .{f.attr}() is forbidden — strategies may only use the data dict (line {node.lineno})")
        elif isinstance(node, ast.Constant) and id(node) not in doc_ids:
            v = node.value
            if isinstance(v, str):
                m = YEAR_RE.search(v)
                if m:
                    errs.append(f"string literal mentions year {m.group(1)} (line {node.lineno}); 2021+ is locked")
            elif isinstance(v, int) and not isinstance(v, bool) and 2021 <= v <= 2099:
                errs.append(f"integer literal {v} looks like a 2021+ year (line {node.lineno}); 2021+ is locked")
    for tok in FORBIDDEN_TOKENS:
        if tok in src:
            errs.append(f"forbidden token '{tok}' in source (locked data / engine internals)")
    return list(dict.fromkeys(errs))


# ------------------------------------------------------------------ dynamic helpers
_BOOL_COLS = ("entry", "exit", "add")
_NUM_COLS = ("weight", "stop_dist", "add_weight")


def _as_bool(s: pd.Series) -> pd.Series:
    return s.astype("boolean").fillna(False).astype(bool)


def schema_errors(sig, d: Dict[str, pd.DataFrame]) -> List[str]:
    errs: List[str] = []
    if not isinstance(sig, dict) or not sig:
        return ["generate_signals must return a non-empty dict {ticker: DataFrame}"]
    for t, s in sig.items():
        if not isinstance(s, pd.DataFrame):
            errs.append(f"{t}: value must be a pandas DataFrame, got {type(s).__name__}")
            continue
        if t not in d:
            errs.append(f"{t}: ticker not present in the data dict")
            continue
        if "entry" not in s.columns:
            errs.append(f"{t}: missing 'entry' column")
            continue
        idx = s.index
        if not isinstance(idx, pd.DatetimeIndex):
            errs.append(f"{t}: index must be a DatetimeIndex")
            continue
        if not idx.is_monotonic_increasing or idx.has_duplicates:
            errs.append(f"{t}: index must be sorted and unique")
        extra = idx.difference(d[t].index)
        if len(extra):
            errs.append(f"{t}: {len(extra)} signal dates not in the price index (first {extra[0].date()})")
        for c in _BOOL_COLS:
            if c in s.columns:
                try:
                    _as_bool(s[c])
                except Exception:
                    errs.append(f"{t}.{c}: must be boolean-like")
        for c in _NUM_COLS:
            if c in s.columns:
                x = pd.to_numeric(s[c], errors="coerce").astype(float)
                if np.isinf(x.to_numpy()).any():
                    errs.append(f"{t}.{c}: contains +-inf")
                if c == "weight" and ((x < 0) | (x > 1)).any():
                    errs.append(f"{t}.weight: values must be within [0, 1]")
                if c == "stop_dist" and (x < 0).any():
                    errs.append(f"{t}.stop_dist: must be >= 0 (price distance)")
                if c in ("weight", "stop_dist"):
                    try:
                        ent = _as_bool(s["entry"])
                        if x[ent].isna().any():
                            errs.append(f"{t}.{c}: NaN on rows where entry is True")
                    except Exception:
                        pass
        if len(errs) >= MAX_ERRORS:
            break
    return errs


def count_entries(sig: dict, max_hold: Optional[int] = None) -> int:
    """Number of position openings implied by entry/exit flags (state machine; no prices)."""
    n = 0
    for s in sig.values():
        e = _as_bool(s["entry"]).to_numpy()
        x = _as_bool(s["exit"]).to_numpy() if "exit" in s.columns else np.zeros(len(e), bool)
        held, age = False, 0
        for i in range(len(e)):
            if held:
                age += 1
                if x[i] or (max_hold is not None and age >= max_hold):
                    held = False
                    continue
            elif e[i]:
                held, age = True, 0
                n += 1
    return n


def lookahead_errors(mod, d: Dict[str, pd.DataFrame], full_sig: dict, dates: List[pd.Timestamp]) -> List[str]:
    probs: List[str] = []
    for dt in dates:
        trunc = C.cut(d, str(dt.date()))
        try:
            ts = C.run_signals(mod, trunc)
        except Exception as e:
            probs.append(f"generate_signals fails on data cut at {dt.date()}: {type(e).__name__}: {e}")
            continue
        for t, f in full_sig.items():
            f = f.loc[:dt]
            if not len(f):
                continue
            s = ts.get(t)
            if s is None:
                if _as_bool(f["entry"]).any():
                    probs.append(f"{t}: signals vanish when data is cut at {dt.date()} (look-ahead)")
                continue
            for c in [c for c in ("entry", "exit", "weight", "stop_dist", "add") if c in f.columns or c in s.columns]:
                a = (s[c] if c in s.columns else pd.Series(np.nan, index=s.index)).reindex(f.index)
                b = f[c] if c in f.columns else pd.Series(np.nan, index=f.index)
                if c in _BOOL_COLS:
                    a, b = _as_bool(a).astype(float).to_numpy(), _as_bool(b).astype(float).to_numpy()
                else:
                    a = pd.to_numeric(a, errors="coerce").astype(float).to_numpy()
                    b = pd.to_numeric(b, errors="coerce").astype(float).to_numpy()
                same = np.isclose(a, b, rtol=1e-9, atol=1e-12, equal_nan=True)
                if not same.all():
                    bad = f.index[~same][0]
                    probs.append(f"look-ahead: {t}.{c} at {bad.date()} changes when data is cut at {dt.date()} "
                                 f"(row t may only use data up to the close of t; no shift(-1), no full-sample stats)")
                    break
            if len(probs) >= 3:
                return probs
    return probs


def pick_lookahead_dates(index: pd.DatetimeIndex, seed_text: str, k: int = N_LOOKAHEAD_DATES) -> List[pd.Timestamp]:
    """K reproducible pseudo-random dates inside the slice (excluding the first 2 years and last 30 bars)."""
    if len(index) < 600:
        return list(index[len(index) // 2: len(index) // 2 + 1])
    pool = index[504:-30]
    rng = random.Random(int(C.sha256_text(seed_text)[:12], 16))
    return sorted(rng.sample(list(pool), k=min(k, len(pool))))


# ------------------------------------------------------------------ main entry
def check(program_path: str, data_provider=None, log: bool = True) -> HealthReport:
    src = C.read_source(program_path)
    code_hash = C.sha256_text(src)
    rep = _check(src, program_path, data_provider)
    rep.details["code_sha256"] = code_hash
    if log:
        C.append_jsonl("health_log.jsonl", {"program": program_path, "code_sha256": code_hash, "ok": rep.ok,
                                            "stage": rep.stage, "errors": rep.errors[:MAX_ERRORS],
                                            "counted_as_trial": False, "performance_computed": False})
    return rep


def _check(src: str, program_path: str, data_provider) -> HealthReport:
    errs = static_scan(src)
    if errs:
        return HealthReport(False, "static", errs)
    try:
        mod = C.load_module(program_path)
    except Exception as e:
        return HealthReport(False, "load", [f"{type(e).__name__}: {e}"])
    meta = getattr(mod, "STRATEGY_META", {}) or {}
    try:
        full = (data_provider or C.train_data_for)(meta.get("universe"))
        d = C.cut(full, C.HEALTH_SLICE[1], C.HEALTH_SLICE[0])
        C.assert_train_only(d)
    except Exception as e:
        return HealthReport(False, "data", [f"cannot load train data for universe {meta.get('universe')!r}: {e}"])
    try:
        sig = C.run_signals(mod, d)
    except C.GuardIOError as e:
        return HealthReport(False, "run", [str(e)])
    except Exception as e:
        tb = traceback.format_exc().strip().splitlines()[-3:]
        return HealthReport(False, "run", [f"generate_signals raised {type(e).__name__}: {e}"] + tb)
    errs = schema_errors(sig, d)
    if errs:
        return HealthReport(False, "schema", errs)
    n_ent = count_entries(sig, meta.get("max_hold_days"))
    if n_ent < MIN_ENTRIES:
        return HealthReport(False, "trades", [f"only {n_ent} position openings on the 2009-2014 train slice "
                                              f"(need >= {MIN_ENTRIES}); the rules almost never fire"],
                            {"entries": n_ent})
    spy_idx = d["SPY"].index if "SPY" in d else next(iter(d.values())).index
    dates = pick_lookahead_dates(spy_idx, src)
    errs = lookahead_errors(mod, d, sig, dates)
    if errs:
        return HealthReport(False, "lookahead", errs, {"dates": [str(x.date()) for x in dates]})
    return HealthReport(True, "passed", [], {"entries": n_ent, "lookahead_dates": [str(x.date()) for x in dates],
                                             "tickers": len(sig)})
