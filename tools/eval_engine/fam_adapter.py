"""回测员接线：族批 run.py 收尾时调用 stamp()，用统一引擎把每个 tip 重算一遍并逐项对账，
结果写进 summary.json["eval_engine"]；check_robust_study_gates.py R36 夜检要求 n_diffs == 0。

族批 run.py 末尾（写 summary.json 之前）加三行（模板见本文件 SNIPPET）：
    sys.path.insert(0, str(ROOT / "tools"))
    from eval_engine.fam_adapter import stamp
    out["eval_engine"] = stamp(results, RET, EXP, BASES, OWN, VARS, LINE, PROXY_TIPS)
族批自己的策略模拟（各 tip 的入场 / 出场 / 换仓）仍写在 run.py 里；评分、情境格、闸门、判定以引擎为准，
两边对不上就是 R36 报警。"""
from __future__ import annotations
import math
from . import VERSION
from . import api

SNIPPET = '''sys.path.insert(0, str(ROOT / "tools"))
from eval_engine.fam_adapter import stamp
out["eval_engine"] = stamp(results, RET, EXP, BASES, OWN, VARS, LINE, PROXY_TIPS)'''

KEYS = ("variants", "cells", "judged", "qualified", "pending", "route", "profit_cells", "whole_fails", "whole_pass",
        "neighbors_stable", "mdd_veto_fulltime", "verdict", "verdict_path", "reject_basis", "train_mdd", "val_mdd")


def compare(a, b, path, diffs, num, tol=1e-9):
    if isinstance(a, dict) and isinstance(b, dict):
        for k in set(a) & set(b):
            compare(a[k], b[k], f"{path}.{k}", diffs, num, tol)
    elif isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool) and not isinstance(b, bool):
        num[0] += 1
        if not (math.isnan(a) and math.isnan(b)) and abs(a - b) > tol * max(1, abs(b)):
            diffs.append((path, a, b))
    elif isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        if [str(x) for x in a] != [str(x) for x in b]:
            diffs.append((path, a, b))
    elif a != b and not (a is None and b is None):
        diffs.append((path, a, b))


def engine_row(tip, RET, EXP, BASES, OWN, VARS, LINE, proxy_tips, rand):
    vs = list(VARS[tip])
    nbn = [v for v in vs if v != "main" and not v.startswith("V_")]
    vV = [v for v in vs if v.startswith("V_")]
    g = lambda v: (RET[(tip, v, "official")], RET[(tip, v, "stress")], EXP[(tip, v, "official")])  # noqa: E731
    return api.evaluate_series(*g("main"), LINE[tip], base=BASES[tip], own=OWN[tip], neighbors={v: g(v) for v in nbn},
                               variants={v: g(v) for v in vV}, rand=rand, proxy=tip in proxy_tips)


def stamp(results, RET, EXP, BASES, OWN, VARS, LINE, PROXY_TIPS=()) -> dict:
    out = dict(engine=VERSION, n_tips=0, n_numeric=0, n_diffs=0, mismatches=[], per_tip={})
    for tip, o in results.items():
        try:
            row = engine_row(tip, RET, EXP, BASES, OWN, VARS, LINE, set(PROXY_TIPS), o["variants"]["main"]["official"].get("rand"))
        except Exception as e:  # noqa: BLE001
            out["mismatches"].append([tip, "engine_error", f"{type(e).__name__}: {e}"]); out["n_diffs"] += 1; continue
        diffs, num = [], [0]
        for k in KEYS:
            if k in o:
                compare(row.get(k), o[k], k, diffs, num)
        diffs = [d for d in diffs if not d[0].endswith(".note")]  # 说明文字不算
        out["n_tips"] += 1; out["n_numeric"] += num[0]; out["n_diffs"] += len(diffs)
        out["per_tip"][tip] = dict(numeric=num[0], diffs=len(diffs), verdict_engine=row["verdict"], verdict_batch=o.get("verdict"))
        out["mismatches"] += [[tip, p, str(a)[:80], str(b)[:80]] for p, a, b in diffs[:10]]
    out["mismatches"] = out["mismatches"][:40]
    return out
