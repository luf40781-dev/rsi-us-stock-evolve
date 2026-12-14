"""OpenEvolve evaluator wrapper: P1 health check -> P2 train-only dedup -> base evaluator (unchanged).

Use:  EVALUATOR=evolve/guards/guarded_evaluator.py tools/run_one_evolve.sh <out> <cfg>
      (or tools/run_one_evolve_guarded.sh, which also sets GUARD_RUN_LABEL and RSI_GUARD_REPAIR=1)
Base evaluator: GUARD_BASE_EVALUATOR (default evolve/evaluator_c36.py since C36 2026-12-05, fallback engine/evaluator.py; engine/evaluator_value.py for the value island).
The base evaluator file is imported, never edited.

Trial accounting written to logs/backtest_log.jsonl: one line per program that reached the base evaluator
(counted_as_trial=True). Health failures (logs/health_log.jsonl) and duplicate rejections (logs/dedup_log.jsonl)
are never backtested and are NOT counted; see trial_count.py.
Every result also carries artifact `related_cards` (P3 retrieval) so the next prompt sees relevant past failures
(OpenEvolve config prompt.include_artifacts must be true).
"""
from __future__ import annotations

import importlib.util
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.environ.get("RSI_ROOT", os.path.dirname(os.path.dirname(_HERE)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from evolve.guards import cards as CARDS  # noqa: E402
from evolve.guards import common as C  # noqa: E402
from evolve.guards import dedup as DEDUP  # noqa: E402
from evolve.guards import health as HEALTH  # noqa: E402

try:
    from openevolve.evaluation_result import EvaluationResult
except Exception:  # outside OpenEvolve
    EvaluationResult = None

_BASE = None
_GUARD_CACHE = {}


def base():
    global _BASE
    if _BASE is None:
        path = os.environ.get("GUARD_BASE_EVALUATOR", os.path.join(_ROOT, "evolve", "evaluator_c36.py"))  # C36 2026-12-05；后备 engine/evaluator.py
        if not os.path.isabs(path):
            path = os.path.join(_ROOT, path)
        spec = importlib.util.spec_from_file_location("guard_base_evaluator", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _BASE = mod
    return _BASE


def _result(metrics: dict, artifacts: dict):
    return EvaluationResult(metrics=metrics, artifacts=artifacts) if EvaluationResult else {**metrics, "_artifacts": artifacts}


def _split(res):
    if EvaluationResult is not None and isinstance(res, EvaluationResult):
        return dict(res.metrics), dict(res.artifacts or {})
    if isinstance(res, dict):
        res = dict(res)
        art = res.pop("_artifacts", {}) or {}
        return res, art
    return {"combined_score": 0.0}, {"error": f"unexpected base result {type(res).__name__}"}


def _cards_artifact(program_path: str) -> str:
    try:
        src = C.read_source(program_path)
        return CARDS.format_for_prompt(CARDS.related_cards(src, k=4))
    except Exception as e:
        return f"(card retrieval unavailable: {e})"


def guards(program_path: str):
    """Run P1 then P2 once per code hash. Returns (passed, metrics_if_rejected, artifacts)."""
    sha = C.sha256_text(C.read_source(program_path))
    if sha in _GUARD_CACHE:
        return _GUARD_CACHE[sha]
    rep = HEALTH.check(program_path)
    if not rep.ok:
        out = (False, {"combined_score": 0.0, "passed_constitution": 0.0, "guard_rejected": 1.0,
                       "guard_health_fail": 1.0},
               {"guard": rep.as_feedback(), "guard_stage": rep.stage})
    else:
        try:
            dd = DEDUP.check(program_path)
        except Exception as e:  # dedup must not silently pass a program that it could not screen
            out = (False, {"combined_score": 0.0, "passed_constitution": 0.0, "guard_rejected": 1.0,
                           "guard_health_fail": 1.0},
                   {"guard": f"dedup screen could not run: {type(e).__name__}: {e}", "guard_stage": "dedup_error"})
        else:
            if dd["duplicate"]:
                out = (False, {"combined_score": 0.0, "passed_constitution": 0.0, "guard_rejected": 1.0,
                               "guard_duplicate": 1.0, "guard_max_similarity": float(dd["best_score"])},
                       {"guard": DEDUP.feedback(dd), "guard_stage": "dedup"})
            else:
                out = (True, {"guard_max_similarity": float(dd["best_score"])},
                       {"guard": f"health ok; max train-period similarity {dd['best_score']:.2f} to {dd['best_ref']}"})
    _GUARD_CACHE[sha] = out
    return out


def _run(stage: str, program_path: str):
    ok, m, art = guards(program_path)
    art = dict(art)
    art["related_cards"] = _cards_artifact(program_path)
    if not ok:
        return _result(m, art)
    fn = getattr(base(), stage)
    res = fn(program_path)
    bm, ba = _split(res)
    bm.update({k: v for k, v in m.items()})
    ba.update(art)
    C.append_jsonl("backtest_log.jsonl", {"program": program_path, "stage": stage,
                                          "code_sha256": C.sha256_text(C.read_source(program_path)),
                                          "counted_as_trial": True,
                                          "combined_score": bm.get("combined_score")})
    return _result(bm, ba)


def evaluate_stage1(program_path: str):
    return _run("evaluate_stage1", program_path)


def evaluate_stage2(program_path: str):
    return _run("evaluate_stage2", program_path)


def evaluate(program_path: str):
    return _run("evaluate", program_path)
