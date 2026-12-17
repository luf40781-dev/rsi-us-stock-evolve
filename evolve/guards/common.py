"""Shared helpers for the pre-backtest guards (P1 health, P2 dedup, P3 cards).

Hard rules enforced here:
  * Guards only ever see data up to TRAIN_END (2014-12-31). Every frame handed to candidate code is
    truncated before the candidate runs, and `assert_train_only` re-checks it.
  * Guards never call the backtester and never compute returns / Sharpe / drawdown.
  * Candidate modules are loaded without writing __pycache__ (sys.dont_write_bytecode) so reading
    frozen reference strategies never touches their directories.
"""
from __future__ import annotations

import builtins
import contextlib
import hashlib
import importlib.util
import io
import json
import os
import sys
import uuid
from datetime import datetime
from typing import Dict

import pandas as pd

ROOT = os.environ.get("RSI_ROOT", os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
ENGINE_DIR = os.path.join(ROOT, "engine")
GUARD_DIR = os.path.dirname(os.path.abspath(__file__))
LOG_DIR = os.environ.get("GUARD_LOG_DIR", os.path.join(GUARD_DIR, "logs"))
CACHE_DIR = os.environ.get("GUARD_CACHE_DIR", os.path.join(GUARD_DIR, "signal_cache"))

TRAIN_START = "1995-01-01"          # constitution v4/v5 splits.train
TRAIN_END = "2014-12-31"
HEALTH_SLICE = ("2009-01-01", "2014-12-31")   # small train slice for the dynamic run (value panel starts 2009-06)
LOCKED_FROM = pd.Timestamp("2021-01-01")

if ENGINE_DIR not in sys.path:
    sys.path.insert(0, ENGINE_DIR)
if ROOT not in sys.path:   # so whitelisted project modules (evolve.factors.alpha158) import inside strategies
    sys.path.insert(0, ROOT)


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def read_source(path: str) -> str:
    with io.open(path, encoding="utf-8") as fh:
        return fh.read()


def append_jsonl(name: str, record: dict) -> None:
    os.makedirs(LOG_DIR, exist_ok=True)
    rec = {"ts": now_iso(), "run_label": os.environ.get("GUARD_RUN_LABEL", "default"), **record}
    with io.open(os.path.join(LOG_DIR, name), "a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")


def load_module(path: str):
    """Import a strategy file by path without writing bytecode next to it."""
    old = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        name = f"guarded_{uuid.uuid4().hex[:8]}"
        spec = importlib.util.spec_from_file_location(name, path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    finally:
        sys.dont_write_bytecode = old
    for attr in ("STRATEGY_META", "PARAMS", "generate_signals"):
        if not hasattr(mod, attr):
            raise ValueError(f"strategy module missing required attribute {attr}")
    return mod


def cut(d: Dict[str, pd.DataFrame], end: str, start: str | None = None) -> Dict[str, pd.DataFrame]:
    out = {}
    for k, v in d.items():
        x = v.loc[start:end] if start else v.loc[:end]
        if len(x):
            out[k] = x.copy()
    return out


def assert_train_only(d: Dict[str, pd.DataFrame]) -> None:
    for k, v in d.items():
        if len(v) and pd.Timestamp(v.index.max()) > pd.Timestamp(TRAIN_END):
            raise RuntimeError(f"guard data leak: {k} reaches {v.index.max()} (> {TRAIN_END})")


# ------------------------------------------------------------------ data (train only)
_DATA: Dict[str, Dict[str, pd.DataFrame]] = {}


def train_data_for(universe) -> Dict[str, pd.DataFrame]:
    """Train-period data (<= 2014-12-31) for a strategy universe, via the engine's own loaders.

    ETF/basket universes: data.load_v4_pool(..., end=TRAIN_END). SP500_PIT: evaluator_value's loader,
    truncated to TRAIN_END before anything else sees it. Rows after TRAIN_END never leave this function.
    """
    key = json.dumps(universe, sort_keys=True)
    if key in _DATA:
        return _DATA[key]
    import data as datamod  # engine/data.py
    if universe == "SP500_PIT":
        import evaluator_value as evv  # engine/evaluator_value.py (unchanged, import only)
        d = cut(evv.load_value_universe(), TRAIN_END)
    else:
        if universe == "SP500_CURRENT":
            raise ValueError("SP500_CURRENT is not on the evolution whitelist (survivorship); guards refuse it")
        tickers = datamod.expand_universe(universe)
        want = list(dict.fromkeys(list(tickers) + ["SPY"]))
        d = datamod.load_v4_pool(want, end=TRAIN_END)
        from evaluator import _clean  # engine/evaluator.py helper (import only)
        d = {k: _clean(v) for k, v in d.items()}
    assert_train_only(d)
    _DATA[key] = d
    return d


# ------------------------------------------------------------------ runtime sandbox
class GuardIOError(RuntimeError):
    pass


@contextlib.contextmanager
def no_file_io():
    """While candidate code runs: any attempt to open/read a file raises GuardIOError."""
    import numpy as np
    import pickle

    def _deny(*a, **k):
        raise GuardIOError(f"file access is forbidden inside generate_signals (args={a[:1]})")

    patches = [(builtins, "open"), (io, "open"), (pickle, "load"), (np, "load"), (np, "loadtxt"), (np, "fromfile")]
    for fn in ("read_csv", "read_parquet", "read_pickle", "read_excel", "read_json", "read_hdf",
               "read_feather", "read_table", "read_sql", "read_fwf", "read_html", "read_xml"):
        if hasattr(pd, fn):
            patches.append((pd, fn))
    saved = [(obj, name, getattr(obj, name)) for obj, name in patches]
    try:
        for obj, name, _ in saved:
            setattr(obj, name, _deny)
        yield
    finally:
        for obj, name, orig in saved:
            setattr(obj, name, orig)


def run_signals(mod, d: Dict[str, pd.DataFrame], params=None) -> dict:
    """Call generate_signals on a defensive copy, inside the no-file-IO sandbox."""
    assert_train_only(d)
    with no_file_io():
        return mod.generate_signals({k: v.copy() for k, v in d.items()}, dict(params or mod.PARAMS))
