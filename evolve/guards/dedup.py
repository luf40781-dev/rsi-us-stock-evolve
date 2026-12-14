"""P2 train-only similarity de-dup. No backtest, no prices-to-returns, no validation data, no 2021+.

A candidate's daily exposure book on the TRAIN period (1995-01-01 .. 2014-12-31) is compared with a cached
library of reference strategies (active tools, reserve library, rejected rules). If
max(Pearson on exposures, Jaccard on held cells) >= THRESHOLD (0.8) against any reference, the candidate is
rejected as a duplicate before any backtest. Trial accounting: NOT counted (no performance was observed);
logged in logs/dedup_log.jsonl.

Special cases
  * candidate code identical (sha256) to a reference -> it IS that reference (e.g. the run's seed): not a duplicate,
    passes through (marked is_reference=True).
  * GUARD_DEDUP_EXCLUDE="ref_id1,ref_id2" excludes references from the screen (documented escape hatch for a run
    that deliberately evolves a live champion; must be named in that run's PREREG).
"""
from __future__ import annotations

import glob
import json
import os
from typing import Dict, List, Optional

import pandas as pd

from . import common as C
from .positions import exposure_matrix, similarity, score

THRESHOLD = float(os.environ.get("GUARD_DEDUP_THRESHOLD", "0.8"))
MANIFEST = os.path.join(C.CACHE_DIR, "manifest.json")


def reference_specs(root: str = C.ROOT) -> List[dict]:
    """Which code is in the reference library, and in which category."""
    j = lambda *p: os.path.join(root, *p)  # noqa: E731
    specs = []
    for f in ("run8_champion_9b8d0d90.py", "run6b_best_eb0ad26f.py"):
        specs.append({"category": "active", "path": j("tools", "paper", "strategies", f)})
    reserve = sorted(glob.glob(j("evolve", "*seed*.py"))) + [j("evolve", "initial_program.py")]
    reserve += sorted(f for f in glob.glob(j("engine", "strategies_value", "*.py")) if not os.path.basename(f).startswith("_"))
    specs += [{"category": "reserve", "path": f} for f in reserve if os.path.exists(f)]
    rejected = sorted(glob.glob(j("engine", "strategies", "tip_*.py")))
    rejected += sorted(glob.glob(j("engine", "strategies_bookmark", "tip_*.py")))
    rejected += sorted(glob.glob(j("runs", "evolve_run*", "best", "best_program.py")))
    specs += [{"category": "rejected", "path": f} for f in rejected]
    for s in specs:
        rel = os.path.relpath(s["path"], root)
        s["ref_id"] = rel.replace(os.sep, "__").replace(".py", "")
    return specs


NOT_COVERED = [
    {"what": "momentum live tools T1-T6 (tools/paper_momentum/, frozen)",
     "why": "different interface and Sharadar stock universe that OpenEvolve candidates cannot trade; frozen dir"},
    {"what": "momentum standby C2/C5a/C5b and engine/strategies_momentum/*",
     "why": "SP500_CURRENT / Sharadar universes are not on the evolution whitelist; candidates cannot hold them"},
    {"what": "robust_candidates/candidates.json ideas and results/*/study.py ad-hoc studies",
     "why": "text ideas or non-standard scripts without the generate_signals(data, params) interface"},
]


def _load_manifest() -> dict:
    if os.path.exists(MANIFEST):
        with open(MANIFEST, encoding="utf-8") as fh:
            return json.load(fh)
    return {"threshold": THRESHOLD, "refs": {}}


def _save_manifest(m: dict) -> None:
    os.makedirs(C.CACHE_DIR, exist_ok=True)
    m["not_covered"] = NOT_COVERED
    m["updated_at"] = C.now_iso()
    with open(MANIFEST, "w", encoding="utf-8") as fh:
        json.dump(m, fh, ensure_ascii=False, indent=1)


def train_exposure(mod, data_provider=None) -> pd.DataFrame:
    meta = getattr(mod, "STRATEGY_META", {}) or {}
    d = (data_provider or C.train_data_for)(meta.get("universe"))
    d = C.cut(d, C.TRAIN_END)
    C.assert_train_only(d)
    sig = C.run_signals(mod, d)
    cal = d["SPY"].index if "SPY" in d else next(iter(d.values())).index
    return exposure_matrix(sig, cal, meta.get("max_hold_days"), C.TRAIN_START, C.TRAIN_END)


def refresh_cache(specs: Optional[List[dict]] = None, data_provider=None, force: bool = False) -> dict:
    """Build/refresh the reference exposure cache. Failures are recorded as not covered (with reason)."""
    m = _load_manifest()
    specs = specs if specs is not None else reference_specs()
    os.makedirs(C.CACHE_DIR, exist_ok=True)
    for s in specs:
        rid = s["ref_id"]
        try:
            src = C.read_source(s["path"])
        except Exception as e:
            m["refs"][rid] = {**s, "status": "failed", "reason": f"unreadable: {e}"}
            continue
        sha = C.sha256_text(src)
        old = m["refs"].get(rid)
        pkl = os.path.join(C.CACHE_DIR, f"{rid}.pkl")
        if not force and old and old.get("code_sha256") == sha and old.get("status") == "ok" and os.path.exists(pkl):
            continue
        try:
            mod = C.load_module(s["path"])
            ex = train_exposure(mod, data_provider)
            if ex.shape[1] == 0 or float(ex.to_numpy().sum()) == 0.0:
                raise ValueError("no exposure on the train period")
            ex.astype("float32").to_pickle(pkl)
            m["refs"][rid] = {**s, "status": "ok", "code_sha256": sha, "universe": mod.STRATEGY_META.get("universe"),
                              "n_days": int(len(ex)), "n_tickers": int(ex.shape[1]),
                              "first": str(ex.index.min().date()), "last": str(ex.index.max().date())}
        except Exception as e:
            m["refs"][rid] = {**s, "status": "failed", "code_sha256": sha, "reason": f"{type(e).__name__}: {e}"[:300]}
    # A file whose code is byte-identical to an active tool (e.g. runs/evolve_run8/best == run8 champion) is an
    # alias of that active tool: label it active so feedback names the real category.
    active_sha = {v.get("code_sha256"): k for k, v in m["refs"].items() if v.get("category") == "active"}
    for k, v in m["refs"].items():
        if v.get("category") != "active" and v.get("code_sha256") in active_sha:
            v["category"], v["alias_of"] = "active", active_sha[v["code_sha256"]]
    _save_manifest(m)
    return m


def check(program_path: str, data_provider=None, log: bool = True, manifest: Optional[dict] = None) -> dict:
    src = C.read_source(program_path)
    sha = C.sha256_text(src)
    m = manifest or _load_manifest()
    excl = {x.strip() for x in os.environ.get("GUARD_DEDUP_EXCLUDE", "").split(",") if x.strip()}
    refs = {k: v for k, v in m.get("refs", {}).items() if v.get("status") == "ok" and k not in excl}
    out = {"program": program_path, "code_sha256": sha, "threshold": THRESHOLD, "duplicate": False,
           "is_reference": False, "best_ref": None, "best_score": 0.0, "top": [], "n_refs": len(refs),
           "counted_as_trial": False, "performance_computed": False, "excluded": sorted(excl)}
    same = [k for k, v in refs.items() if v.get("code_sha256") == sha]
    if same:
        out.update(is_reference=True, best_ref=same[0], note="candidate code is identical to a reference (seed); passes")
    else:
        mod = C.load_module(program_path)
        cand = train_exposure(mod, data_provider)
        sims = []
        for rid, info in refs.items():
            pkl = os.path.join(C.CACHE_DIR, f"{rid}.pkl")
            if not os.path.exists(pkl):
                continue
            sim = similarity(cand, pd.read_pickle(pkl))
            sims.append({"ref_id": rid, "category": info.get("category"), "score": round(score(sim), 4),
                         **{k: (round(v, 4) if isinstance(v, float) else v) for k, v in sim.items()}})
        sims.sort(key=lambda r: -r["score"])
        out["top"] = sims[:5]
        if sims:
            out["best_ref"], out["best_score"] = sims[0]["ref_id"], sims[0]["score"]
            out["duplicate"] = sims[0]["score"] >= THRESHOLD
    if log:
        C.append_jsonl("dedup_log.jsonl", {k: v for k, v in out.items()})
    return out


def feedback(res: dict) -> str:
    if not res.get("duplicate"):
        return "dedup passed"
    t = res["top"][0]
    return (f"DUPLICATE (rejected before backtest, no returns computed): on the 1995-2014 train period your daily "
            f"positions overlap {t['ref_id']} ({t['category']}) with similarity {t['score']:.2f} "
            f"(pearson={t.get('pearson')}, jaccard={t.get('jaccard')}) >= {res['threshold']}. "
            f"Change the idea materially (different entry logic, instruments or holding behaviour), not just parameters.")


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["refresh", "check", "status"])
    ap.add_argument("path", nargs="?")
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args()
    if a.cmd == "refresh":
        mm = refresh_cache(force=a.force)
        ok = sum(1 for v in mm["refs"].values() if v["status"] == "ok")
        print(json.dumps({"ok": ok, "failed": {k: v.get("reason") for k, v in mm["refs"].items() if v["status"] != "ok"}},
                         ensure_ascii=False, indent=1))
    elif a.cmd == "check":
        print(json.dumps(check(a.path), ensure_ascii=False, indent=1))
    else:
        mm = _load_manifest()
        print(json.dumps({k: v["status"] for k, v in mm.get("refs", {}).items()}, indent=1))
