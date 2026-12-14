"""P1 auto code repair: health-check -> (fail) -> LLM fixes with the error text -> re-check, max 3 rounds.

No returns are computed at any point (only health.check runs). Every round is logged to logs/repair_log.jsonl.
Repair rounds are NOT trials (no performance observed); the repaired program, if it then goes on to a
backtest, is counted once like any other backtested program.

Two ways to use it
  * repair_loop(code, fix_fn, ...) — generic; fix_fn(code, feedback) -> new code. Used by tests with a mock.
  * openevolve_hook(...) — called from OpenEvolve's worker (process_parallel.py hook, active only when
    RSI_GUARD_REPAIR=1) so the REPAIRED code is what OpenEvolve stores and evaluates (provenance stays honest).
"""
from __future__ import annotations

import os
import re
import tempfile
from typing import Callable, Optional

from . import common as C
from . import health

MAX_ROUNDS = int(os.environ.get("GUARD_REPAIR_MAX_ROUNDS", "3"))

REPAIR_PROMPT = """The strategy program below failed the PRE-BACKTEST HEALTH CHECK (no backtest was run, no returns were computed).

{feedback}

Return the COMPLETE corrected Python program in a single ```python fenced block. Keep the same idea, the same
interface (STRATEGY_META, PARAMS, generate_signals(data, params)) and keep the EVOLVE-BLOCK-START/END markers.
Rules: only numpy/pandas/math imports; no file access; row t may use only data up to the close of bar t
(no shift(-1), no centered windows, no full-sample normalisation); never reference 2021+ dates.

```python
{code}
```"""


def extract_code(text: str) -> Optional[str]:
    m = re.findall(r"```(?:python)?\s*\n(.*?)```", text or "", flags=re.S)
    if m:
        return max(m, key=len).strip() + "\n"
    return None


def _check_code(code: str, data_provider=None, tag: str = "") -> health.HealthReport:
    with tempfile.NamedTemporaryFile("w", suffix=".py", prefix="guard_repair_", delete=False, encoding="utf-8") as fh:
        fh.write(code)
        path = fh.name
    try:
        return health.check(path, data_provider=data_provider, log=False)
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def repair_loop(code: str, fix_fn: Callable[[str, str], Optional[str]], max_rounds: int = MAX_ROUNDS,
                data_provider=None, context: Optional[dict] = None):
    """Returns (final_code, report, log). final_code is the last attempted code (passing or not)."""
    log = []
    rep = _check_code(code, data_provider)
    log.append({"round": 0, "ok": rep.ok, "stage": rep.stage, "errors": rep.errors[:5],
                "code_sha256": C.sha256_text(code)})
    rounds = 0
    while not rep.ok and rounds < max_rounds:
        rounds += 1
        try:
            new = fix_fn(code, rep.as_feedback())
        except Exception as e:  # LLM failure: stop repairing, keep last code
            log.append({"round": rounds, "ok": False, "stage": "llm_error", "errors": [f"{type(e).__name__}: {e}"]})
            break
        if not new or new == code:
            log.append({"round": rounds, "ok": False, "stage": "no_change", "errors": ["repair returned no new code"]})
            break
        code = new
        rep = _check_code(code, data_provider)
        log.append({"round": rounds, "ok": rep.ok, "stage": rep.stage, "errors": rep.errors[:5],
                    "code_sha256": C.sha256_text(code)})
    C.append_jsonl("repair_log.jsonl", {"context": context or {}, "rounds_used": rounds, "final_ok": rep.ok,
                                        "final_stage": rep.stage, "log": log, "counted_as_trial": False,
                                        "performance_computed": False})
    return code, rep, log


def openevolve_hook(child_code: str, parent_code: str, generate: Callable[[str], str],
                    enforce: Optional[Callable[[str, str], str]] = None, context: Optional[dict] = None) -> str:
    """generate(prompt_text) -> LLM response text. enforce(parent, child) re-applies EVOLVE-BLOCK limits."""
    def fix(code: str, fb: str) -> Optional[str]:
        out = extract_code(generate(REPAIR_PROMPT.format(feedback=fb, code=code)))
        if out and enforce is not None:
            out = enforce(parent_code, out)
        return out
    final, rep, _ = repair_loop(child_code, fix, context=context)
    return final
