"""Signals -> daily target-exposure matrix (dates x tickers). Uses only entry/exit/weight flags and
max_hold_days; never prices, never returns. Stops are ignored (they need the price path), so this is an
approximation of the held book that is good enough for a similarity screen.
"""
from __future__ import annotations

from typing import Optional

import numpy as np
import pandas as pd


def _b(s: pd.Series) -> np.ndarray:
    return s.astype("boolean").fillna(False).astype(bool).to_numpy()


def exposure_matrix(sig: dict, calendar: pd.DatetimeIndex, max_hold: Optional[int] = None,
                    start: Optional[str] = None, end: Optional[str] = None) -> pd.DataFrame:
    cols = {}
    for t, s in sig.items():
        if not isinstance(s, pd.DataFrame) or "entry" not in s.columns or not len(s):
            continue
        s = s.reindex(calendar)
        e = _b(s["entry"])
        x = _b(s["exit"]) if "exit" in s.columns else np.zeros(len(e), bool)
        w = pd.to_numeric(s["weight"], errors="coerce").fillna(1.0).clip(0, 1).to_numpy() if "weight" in s.columns \
            else np.ones(len(e))
        out = np.zeros(len(e), dtype=float)
        held, age, cur = False, 0, 0.0
        for i in range(len(e)):
            if held:
                age += 1
                if x[i] or (max_hold is not None and age >= max_hold):
                    held, cur = False, 0.0
            elif e[i] and w[i] > 0:
                held, age, cur = True, 0, float(w[i])
            out[i] = cur
        if out.any():
            cols[t] = out
    m = pd.DataFrame(cols, index=calendar, dtype=float)
    if m.shape[1]:
        tot = m.sum(axis=1)
        scale = np.where(tot > 1.0, 1.0 / tot.replace(0, 1.0), 1.0)
        m = m.mul(scale, axis=0)
    if start or end:
        m = m.loc[start:end]
    return m


def similarity(a: pd.DataFrame, b: pd.DataFrame) -> dict:
    """Pearson on the flattened exposure book and Jaccard on held (date, ticker) cells, over common dates."""
    idx = a.index.intersection(b.index)
    cols = a.columns.union(b.columns)
    if len(idx) == 0:
        return {"pearson": None, "jaccard": None, "n_days": 0}
    A = a.reindex(index=idx, columns=cols).fillna(0.0).to_numpy().ravel()
    B = b.reindex(index=idx, columns=cols).fillna(0.0).to_numpy().ravel()
    ha, hb = A > 1e-9, B > 1e-9
    union = int((ha | hb).sum())
    jac = float((ha & hb).sum() / union) if union else None
    if A.std() > 0 and B.std() > 0:
        pear = float(np.corrcoef(A, B)[0, 1])
    else:
        pear = None
    return {"pearson": pear, "jaccard": jac, "n_days": int(len(idx))}


def score(sim: dict) -> float:
    vals = [v for v in (sim.get("pearson"), sim.get("jaccard")) if v is not None]
    return max(vals) if vals else 0.0
