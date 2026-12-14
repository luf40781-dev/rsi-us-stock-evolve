#!/usr/bin/env python3
"""统一测评引擎夜检（C36，2026-12-05）。只读，不跑大回测。
  E1 复现对账文件在、且全过：族批 3 个 tip 逐项 0 差（repro/compare_fam19.json），
     进化冠军 run8/run6b 旧口径 v6 分与 11/27 重打分完全一致（repro/compare_evolve.json，容差 1e-9）
  E2 进化启动脚本和护栏评估器的默认评估器 = evolve/evaluator_c36.py（旧评估器只作后备）
  E3 evolve/evaluator_c36.py 确实调用 eval_engine；旧评估器 engine/evaluator.py 仍在（后备）
  E4 引擎的 S1–S13 都在 tools/regime/grid_v1.json 里；与 detect_regime.py 逐日交叉核对 0 差（repro/regime_crosscheck.json）
  E5 族批对账接口 fam_adapter.stamp 和 check_robust_study_gates.py R36 都在
用法：python3 tools/eval_engine/check_eval_engine.py [--self-test]"""
from __future__ import annotations
import json, re, sys, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REPRO = ROOT / "results/c36_engine_2026-12-05/repro"


def problems(root: Path = ROOT, repro: Path = REPRO) -> list:
    out = []
    try:
        f = json.loads((repro / "compare_fam19.json").read_text(encoding="utf-8"))
        bad = {t: v["n_diffs"] for t, v in f["tips"].items() if v["n_diffs"] != 0}
        if len(f["tips"]) < 3 or bad:
            out.append(f"E1 族批复现不一致或不足 3 个 tip：{bad or len(f['tips'])}")
        c = f["context"]
        if not (c["idx_equal"] and c["r_spy_maxdiff"] < 1e-12 and c["rf_maxdiff"] < 1e-12 and not any(c["sit_mask_mismatch_days"].values())):
            out.append(f"E1 共用输入（日历 / SPY / T 券 / 行情格）和族批不一致：{c}")
    except Exception as e:  # noqa: BLE001
        out.append(f"E1 读不了 compare_fam19.json：{e}")
    try:
        g = json.loads((repro / "compare_evolve.json").read_text(encoding="utf-8"))
        for k in ("run8", "run6b"):
            v = g[k]
            if abs(v["engine_legacy_costs"]["v6"] - v["old_saved"]["v6"]) > 1e-9:
                out.append(f"E1 {k} 旧口径 v6 复现不一致：{v['engine_legacy_costs']['v6']} vs {v['old_saved']['v6']}")
            if abs(v["legacy_recomputed_v4"] - v["old_saved"]["v4"]) > 1e-9:
                out.append(f"E1 {k} 旧评估器 v4 重算不一致：{v['legacy_recomputed_v4']} vs {v['old_saved']['v4']}")
    except Exception as e:  # noqa: BLE001
        out.append(f"E1 读不了 compare_evolve.json：{e}")
    for p, pat in (("tools/run_one_evolve_guarded.sh", r"GUARD_BASE_EVALUATOR:-\$\{EVALUATOR:-evolve/evaluator_c36\.py\}"),
                   ("tools/run_one_evolve.sh", r"\$\{EVALUATOR:-evolve/evaluator_c36\.py\}"),
                   ("evolve/guards/guarded_evaluator.py", r'"evolve", "evaluator_c36\.py"')):
        t = (root / p).read_text(encoding="utf-8") if (root / p).is_file() else ""
        if not re.search(pat, t):
            out.append(f"E2 {p} 的默认评估器不是 evolve/evaluator_c36.py")
    ev = root / "evolve/evaluator_c36.py"
    if not ev.is_file() or "from eval_engine import api" not in ev.read_text(encoding="utf-8"):
        out.append("E3 evolve/evaluator_c36.py 不存在或没调用 eval_engine")
    if not (root / "engine/evaluator.py").is_file():
        out.append("E3 旧评估器 engine/evaluator.py（后备）不见了")
    try:
        codes = [c["code"] for c in json.loads((root / "tools/regime/grid_v1.json").read_text(encoding="utf-8"))["cells"]]
        miss = [f"S{i}" for i in range(1, 14) if f"S{i}" not in codes]
        if miss:
            out.append(f"E4 grid_v1.json 缺标准格 {miss}")
        x = json.loads((repro / "regime_crosscheck.json").read_text(encoding="utf-8"))
        if x["n"] < 100 or x["agree"] != x["n"]:
            out.append(f"E4 行情格与 detect_regime 交叉核对不一致：{x['agree']}/{x['n']}")
    except Exception as e:  # noqa: BLE001
        out.append(f"E4 {e}")
    fa = root / "tools/eval_engine/fam_adapter.py"
    if not fa.is_file() or "def stamp" not in fa.read_text(encoding="utf-8"):
        out.append("E5 tools/eval_engine/fam_adapter.py stamp 不在")
    g36 = root / "tools/check_robust_study_gates.py"
    if not g36.is_file() or "R36" not in g36.read_text(encoding="utf-8"):
        out.append("E5 check_robust_study_gates.py 没有 R36（统一引擎戳）")
    return out


def self_test() -> int:
    td = Path(tempfile.mkdtemp())
    (td / "repro").mkdir()
    p = problems(td, td / "repro")
    assert any(x.startswith("E1") for x in p) and any(x.startswith("E2") for x in p) and any(x.startswith("E3") for x in p), p
    assert any(x.startswith("E5") for x in p), p
    print("SELF-TEST OK check_eval_engine：空目录下 E1 缺复现、E2 默认评估器不对、E3 缺新评估器、E5 缺接口都报警")
    return 0


def main(argv=None) -> int:
    a = sys.argv[1:] if argv is None else argv
    if "--self-test" in a:
        return self_test()
    p = problems()
    if p:
        print(f"FAIL 统一测评引擎（C36）：{len(p)} 条"); [print("  " + x) for x in p]
        return 1
    print("OK 统一测评引擎（C36）：族批 3 个 tip 逐项 0 差、run8/run6b 旧口径 v6 完全复现、进化默认评估器 = evolve/evaluator_c36.py（后备 engine/evaluator.py）、"
          "S1–S13 与 detect_regime 交叉核对一致、R36 已接")
    return 0


if __name__ == "__main__":
    sys.exit(main())
