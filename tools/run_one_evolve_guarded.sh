#!/usr/bin/env bash
# Guarded OpenEvolve run (P1 health + repair, P2 train-only dedup, P3 card retrieval). Same args as run_one_evolve.sh.
# Base evaluator (C36, 2026-12-05): default evolve/evaluator_c36.py (统一测评引擎 tools/eval_engine). Fallback: GUARD_BASE_EVALUATOR=engine/evaluator.py.
set -euo pipefail
ROOT="${RSI_ROOT:-$(cd "$(dirname "$0")/.." && pwd)}"
OUT="${1:?output dir}"
export GUARD_RUN_LABEL="${GUARD_RUN_LABEL:-$(basename "$OUT")}"
export RSI_ROOT="$ROOT"
export RSI_GUARD_REPAIR="${RSI_GUARD_REPAIR:-1}"
export GUARD_BASE_EVALUATOR="${GUARD_BASE_EVALUATOR:-${EVALUATOR:-evolve/evaluator_c36.py}}"
export EVALUATOR="evolve/guards/guarded_evaluator.py"
export PYTHONPATH="$ROOT${PYTHONPATH:+:$PYTHONPATH}"
cd "$ROOT"
"${PYTHON:-python3}" -m evolve.guards.dedup refresh >/dev/null
exec "$ROOT/tools/run_one_evolve.sh" "$@"
