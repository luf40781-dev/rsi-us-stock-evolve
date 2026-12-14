"""统一入口。
evaluate_series(): 族批 / 任何已有日收益序列 → 与族批 evaluate() 同结构的一行（指标、v6、4a、情境格、判定）。
score_program():   进化策略程序（STRATEGY_META/PARAMS/generate_signals）→ 用统一成本跑 engine/backtester，
                   再走 evaluate_series()，加宪法完整性否决，给出进化用 combined_score（= Scoring v6 分，C75）。"""
from __future__ import annotations
import sys
import numpy as np
import pandas as pd
from . import VERSION
from . import costs as C
from . import gates as G
from . import metrics as M
from . import regimes as RG
from .data import ROOT, context, segs_for, load_program_universe, CUT


def evaluate_series(r5: pd.Series, r10: pd.Series, expo: pd.Series, line: str, base: pd.Series | None = None,
                    own: pd.Series | None = None, neighbors: dict | None = None, rand: dict | None = None,
                    proxy: bool = False, variants: dict | None = None, constitution_pass: bool = True,
                    rand_n: int = 1000, n_param_changes: int | None = None, holdout: dict | None = None,
                    boot_seed: int | None = None, idea_id: str | None = None) -> dict:
    """r5/r10: 正式档 / 严苛档日收益（idx 日历，未开始为 NaN）；expo: 风险仓位；base: 情境格对照（稳健线默认 SPY）；
    neighbors: {名字: (r5, r10, expo)} 参数邻居（P5 / 邻居稳定）；variants: 其他要一起出指标的变体（同结构）；
    rand: {段: {pct, ...}} 族批自己算的随机对照；不给就用通用 ext 对照。"""
    ctx = context(); idx = ctx["idx"]
    segs = segs_for(line)
    base = ctx["r_spy"] if base is None else base
    allv = {"main": (r5, r10, expo)} | dict(neighbors or {}) | dict(variants or {})
    row = dict(engine=VERSION, line=line, variants={})
    for vn, (a5, a10, e) in allv.items():
        pk = {}
        for lab, r in (("official", a5), ("stress", a10)):
            ee = e.reindex(r.index).fillna(0).abs()
            pk[lab] = {s: M.block(r, a, b, ee) for s, (a, b) in segs.items()}
            pk[lab]["v6"] = M.v6_pack(r, ee, constitution_pass=constitution_pass)
            pk[lab]["floor4a"] = {s: M.floor3(r, ctx["r_spy"] if line == "robust" else base, a, b) for s, (a, b) in segs.items()}
            pk[lab]["stress"] = M.stress_pack(r)
            pk[lab]["ctrl"] = {s: dict(ctrl_cagr=M.ctrl_cagr(base, pk[lab][s]["expo"] or 0.0, a, b, r), ebar=pk[lab][s]["expo"] or 0.0)
                               for s, (a, b) in segs.items()}
        row["variants"][vn] = pk
    main = row["variants"]["main"]
    main["official"]["rand"] = rand if rand is not None else {
        s: M.ext_random_pct(r5, expo.abs(), a, b, n=rand_n) for s, (a, b) in segs.items()}
    sits = RG.masks()
    if own is not None:
        sits["O_own"] = own.reindex(idx).fillna(False)
    nbn = list((neighbors or {}).keys())
    cells, judged = {}, {}
    for sn, m in sits.items():
        c = G.cell(r5, r10, m, base, segs)
        nbs = [G.cell(neighbors[v][0], neighbors[v][1], m, base, segs) for v in nbn]
        tier, fl = G.judge(c, nbs)
        cells[sn] = c; judged[sn] = dict(tier=tier, flags=fl)
    route, q, p, insuff = G.route_of(judged, cells)
    row.update(cells=cells, judged=judged, qualified=q, pending=p, route=route)
    if insuff:
        row["sample_insufficient"] = True
    fails = G.fulltime_fails(main, line, segs)
    # C45 第 14 步（总纲 v1.27，你 2026-12-06 t859u 批）：月块有放回重采样 1000 次、预登记种子；只否决全时段使用（verdict 里情境盈利格仍记情境工具保留）
    bfails, bm, bq = G.bootstrap_fails(r5, segs, seed=boot_seed or G.BOOT_SEED)
    fails = fails + bfails
    row.update(bootstrap_mdd=dict(monthly=bm, quarterly_reference=bq, fails=bfails))
    nb_bad = [f"{vn} {s} CAGR≤0" for vn in nbn for s in segs if not G.pos(row["variants"][vn]["official"][s]["cagr"])]
    row.update(neighbors_stable=not nb_bad, neighbor_issues=nb_bad, whole_fails=fails, whole_pass=not fails,
               train_mdd=main["official"]["train"]["mdd"], val_mdd=main["official"]["val"]["mdd"],
               mdd_veto_fulltime=G.mdd_veto_fulltime(main),
               evidence_missing=G.evidence_missing(main, segs, len(nbn)))
    pc = G.profit_cells(cells)
    row["profit_cells"] = pc
    row["verdict"], row["reject_basis"], row["verdict_path"] = G.verdict(row["whole_pass"], row["neighbors_stable"], route, pc, proxy)
    # C246：参数敏感 / 过拟合闸门（只测模式，不改 verdict；没有邻居也算 verify_more）
    if n_param_changes is None and idea_id:
        try:
            sys.path.insert(0, str(ROOT / "tools")); import param_changes as PCH
            n_param_changes = PCH.count(idea_id)
        except Exception:  # noqa: BLE001
            pass
    so = G.sens_overfit(main, row["variants"], nbn, segs, n_param_changes, holdout)
    # C45 第 13 步连亏一致性 + 第 11 条利润集中度：只出旗标（你 2026-12-06 t872u：连亏一致性并入 C246，校准前不拦、不淘汰）；此处在 whole_pass（第 64 行）/ verdict（第 70 行）之后，只写 sens_overfit_flags / sens_gate，二者不被任何判定读取（总纲 v1.28 §14 第 13 步）。
    so = so + G.streak_consistency(r5, {v: neighbors[v][0] for v in nbn}, segs) + G.concentration_flags(r5, segs)
    row["sens_overfit_flags"] = so
    row["sens_gate"] = "verify_more" if (so or not nbn) else "pass"
    return row


# ------------------------------------------------------------------ 进化策略程序
def _engine_ev():
    sys.path.insert(0, str(ROOT / "engine"))
    import evaluator as ev  # noqa: E402
    return ev


def _program_returns(mod, d, params, level, legacy=False):
    ev = _engine_ev()
    from backtester import run_backtest  # noqa: E402
    sig = ev._signals(mod, d, params)
    res = run_backtest(d, sig, mod.STRATEGY_META, C.bt_config(level, legacy=legacy, max_loss=ev.MAX_LOSS), calendar=d["SPY"].index)
    idx = context()["idx"]
    r = res.equity.pct_change()
    expo = res.exposure.shift(1).fillna(0).clip(lower=0)  # 当天开盘时的风险仓位（与 C75 重打分同口径）
    if not legacy:
        rf = context()["rf"].reindex(r.index).fillna(0)
        r = r + (1 - expo.clip(upper=1)) * rf     # 统一成本模型：空仓现金按 T 券计息
    r = r.reindex(idx)
    first = res.equity.index[0]
    r.loc[r.index <= first] = np.nan
    r.loc[r.index == idx[idx.get_indexer([first], method="bfill")[0]]] = 0.0
    return sig, res, r, expo.reindex(idx).fillna(0)


def integrity_vetoes(path, mod, d, params, sig, res) -> list:
    """宪法完整性否决（一票否决、无梯度）：偷看未来、没有出场、浮亏加仓、单只个股超限、禁止代码 / 标的。"""
    ev = _engine_ev()
    meta = mod.STRATEGY_META; out = []
    has_exit = any(bool(np.nan_to_num(s["exit"].astype(float)).any()) for s in sig.values() if "exit" in s.columns) \
        or bool(meta.get("max_hold_days")) or any("stop_dist" in s.columns and s["stop_dist"].notna().any() for s in sig.values())
    if not has_exit:
        out.append("no_exit_rule")
    if res.violations.get("averaging_down_attempts", 0) > 0:
        out.append("averaging_down")
    cap = ev.CONST["hard_vetoes"]["single_stock_weight_cap"]["threshold"]
    if res.max_requested_stock_weight > cap + 1e-9:
        out.append("single_stock_weight_cap")
    la = ev.lookahead_check(mod, d, params, sig)
    if la:
        out.append("look_ahead: " + "; ".join(la))
    out += ev.evolution_guard(path)
    return out


def score_program(path: str, legacy_costs: bool = False, n_neighbors: int = 2, rand_n: int = 300, check_integrity: bool = True) -> dict:
    ev = _engine_ev()
    mod = ev._load_module(path); params = dict(mod.PARAMS)
    d = load_program_universe(mod.STRATEGY_META["universe"])
    assert max(v.index.max() for v in d.values()) <= CUT
    sig, res, r5, ex = _program_returns(mod, d, params, "official", legacy_costs)
    _, _, r10, _ = _program_returns(mod, d, params, "stress", legacy_costs)
    vet = integrity_vetoes(path, mod, d, params, sig, res) if check_integrity else []
    nbs = {}
    for k, f, p in list(ev._perturbations(params))[:n_neighbors]:
        _, _, a5, e5 = _program_returns(mod, d, p, "official", legacy_costs)
        _, _, a10, _ = _program_returns(mod, d, p, "stress", legacy_costs)
        nbs[f"{k}x{f}"] = (a5, a10, e5)
    row = evaluate_series(r5, r10, ex, "robust", neighbors=nbs, constitution_pass=not vet, rand_n=rand_n)
    v6 = row["variants"]["main"]["official"]["v6"]
    q = float(v6.get("quality") or 0.0)
    if vet:
        combined = 0.0
    elif row["mdd_veto_fulltime"]:
        thr = G.mdd_thresholds()
        tm, vm = abs(row["train_mdd"] or 0), abs(row["val_mdd"] or 0)
        clo = min(1.0, thr["train"] / tm if tm else 1.0) * min(1.0, thr["validation"] / vm if vm else 1.0)
        combined = min(0.2999, 0.30 * q * clo)
    elif not row["whole_pass"]:
        # 与回测员同一道全时段闸门（A1–A4、4a）：没过 → 压到 0.30 以下，按没过的条数留梯度（过闸的永远排在前面）
        combined = min(0.2999, 0.30 * q * max(0.0, 1.0 - len(row["whole_fails"]) / 11.0))
    else:
        combined = float(v6.get("score") or 0.0)
    row.update(program=str(path), name=mod.STRATEGY_META.get("name"), integrity_vetoes=vet, combined_score=combined,
               cost_mode="legacy_v4(ETF 1bp, 现金 0)" if legacy_costs else "unified(5/10bp, 现金 T 券)",
               n_trades=int(len(res.trades)))
    return row
