"""Trial counting for a guarded OpenEvolve run (feeds the ledger's search_units).

search_units = number of DISTINCT programs (code sha256) that reached the base evaluator (backtest_log.jsonl)
for the run label. Health failures, repair rounds and duplicate rejections are listed but NOT counted, because
no performance was computed for them. Conservative alternative (old practice): count every program with code.
"""
from __future__ import annotations

import io
import json
import os
import sys

from . import common as C


def _rows(name: str, label: str):
    p = os.path.join(C.LOG_DIR, name)
    if not os.path.exists(p):
        return []
    with io.open(p, encoding="utf-8") as fh:
        return [r for r in (json.loads(l) for l in fh if l.strip()) if r.get("run_label") == label]


def count(label: str) -> dict:
    bt = {r["code_sha256"] for r in _rows("backtest_log.jsonl", label)}
    hf = {r["code_sha256"] for r in _rows("health_log.jsonl", label) if not r.get("ok")}
    dup = {r["code_sha256"] for r in _rows("dedup_log.jsonl", label) if r.get("duplicate")}
    rep = _rows("repair_log.jsonl", label)
    return {"run_label": label, "search_units_backtested": len(bt), "health_failed_not_counted": len(hf - bt),
            "duplicates_not_counted": len(dup - bt), "repair_sessions": len(rep),
            "repair_rounds_total": sum(r.get("rounds_used", 0) for r in rep)}


if __name__ == "__main__":
    print(json.dumps(count(sys.argv[1] if len(sys.argv) > 1 else "default"), indent=1))
