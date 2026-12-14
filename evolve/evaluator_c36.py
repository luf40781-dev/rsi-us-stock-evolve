"""OpenEvolve 评估器（C36 统一测评引擎版，2026-12-05）。NOT evolvable.

打分全部交给 tools/eval_engine（与回测员族批同一把尺子：同数据、同成本 5/10bp + 现金 T 券、
同指标 Scoring v6 绝对盈利优先、同 §7.6 情境格 S1–S13、同闸门 A1–A4 / 4a / 回撤只否决全时段 / 宪法完整性否决）。
combined_score = Scoring v6 分，但只有过了与回测员同一道全时段闸门（A1–A4、4a、回撤上限）才给原分；
没过 → 压到 0.30 以下并按没过的条数留梯度；宪法完整性否决 → 0。

旧评估器原样保留作后备：engine/evaluator.py（交易宪法 v4 + scoring v4/v5，ETF 1bp、现金 0）。
切回后备：GUARD_BASE_EVALUATOR=engine/evaluator.py（或 EVALUATOR=engine/evaluator.py）。
本文件出错时自动退回旧评估器打分，并在 artifacts 里写明 fallback=legacy。
stage1 沿用旧评估器的快速体检（能导入、2010–2014 有交易、单点偷看检查）。"""
from __future__ import annotations
import os
import sys
import traceback

_ROOT = os.environ.get("RSI_ROOT", os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for p in (_ROOT, os.path.join(_ROOT, "tools"), os.path.join(_ROOT, "engine")):
    if p not in sys.path:
        sys.path.insert(0, p)

import evaluator as _legacy  # noqa: E402  engine/evaluator.py（后备，不改）
from eval_engine import api as _api, VERSION as _VER  # noqa: E402

try:
    from openevolve.evaluation_result import EvaluationResult
except Exception:  # outside OpenEvolve
    EvaluationResult = None


def _wrap(metrics, artifacts):
    return EvaluationResult(metrics=metrics, artifacts=artifacts) if EvaluationResult else {**metrics, "_artifacts": artifacts}


def _metrics(row: dict) -> dict:
    o = row["variants"]["main"]["official"]; s = row["variants"]["main"]["stress"]
    v6 = o["v6"] or {}
    f = lambda x: float(x) if x is not None else 0.0  # noqa: E731
    return {
        "combined_score": float(row["combined_score"]),
        "passed_constitution": 0.0 if row["integrity_vetoes"] else 1.0,
        "v6_score": f(v6.get("score")), "v6_quality": f(v6.get("quality")),
        "whole_pass": 1.0 if row["whole_pass"] else 0.0,
        "mdd_veto_fulltime": 1.0 if row["mdd_veto_fulltime"] else 0.0,
        "train_cagr": f(o["train"]["cagr"]), "val_cagr": f(o["val"]["cagr"]),
        "train_cagr_stress": f(s["train"]["cagr"]), "val_cagr_stress": f(s["val"]["cagr"]),
        "train_max_drawdown": abs(f(o["train"]["mdd"])), "val_max_drawdown": abs(f(o["val"]["mdd"])),
        "roll12_neg_share_val": f((o["val"]["r12"] or {}).get("neg")),
        "n_profit_cells": float(len(row["profit_cells"])), "n_regime_qualified": float(len(row["qualified"])),
        "n_trades": float(row.get("n_trades") or 0),
    }


def _feedback(row: dict) -> str:
    o = row["variants"]["main"]["official"]
    lines = [f"[{_VER}] 打分 = Scoring v6（绝对盈利优先）：{row['combined_score']:.4f}；判定 {row['verdict']}（{row['verdict_path']}）"]
    if row["integrity_vetoes"]:
        lines.append("宪法完整性否决（分数 0）：" + "；".join(row["integrity_vetoes"]))
    if row["mdd_veto_fulltime"]:
        lines.append(f"回撤超宪法上限（训练 {row['train_mdd']:.1%} / 已用段 {row['val_mdd']:.1%}）：不能全时段用，分数压到 0.30 以下")
    if row["whole_fails"]:
        lines.append("全时段闸门没过：" + "；".join(row["whole_fails"][:6]))
    lines.append(f"赚钱的行情格：{', '.join(row['profit_cells']) or '无'}；情境合格：{', '.join(row['qualified']) or '无'}")
    lines.append(f"训练段 CAGR {o['train']['cagr']:.2%}，已用段（2015–2020，不是样本外）CAGR {o['val']['cagr']:.2%}")
    return "\n".join(lines)


def evaluate_stage1(program_path: str):
    return _legacy.evaluate_stage1(program_path)


def evaluate_stage2(program_path: str):
    try:
        row = _api.score_program(program_path)
        return _wrap(_metrics(row), {"engine": _VER, "feedback": _feedback(row), "vetoes": "\n".join(row["integrity_vetoes"])})
    except Exception as e:  # noqa: BLE001
        res = _legacy.evaluate_stage2(program_path)
        tb = traceback.format_exc()[-1500:]
        if EvaluationResult is not None and isinstance(res, EvaluationResult):
            art = dict(res.artifacts or {}); art.update(fallback="legacy engine/evaluator.py", engine_error=f"{type(e).__name__}: {e}", engine_tb=tb)
            return EvaluationResult(metrics=res.metrics, artifacts=art)
        if isinstance(res, dict):
            res["_fallback"] = "legacy engine/evaluator.py"; res["_engine_error"] = f"{type(e).__name__}: {e}"
        return res


def evaluate(program_path: str):
    return evaluate_stage2(program_path)
