"""统一闸门。族批 run.py 第 1897–2043 行（§7.6 情境格 P1–P5、A1–A4、4a、回撤只否决全时段、判定路由）
逐行同口径；回撤阈值读最新《交易宪法》YAML（governance/ledger.py robust_mdd_veto_thresholds，单一来源）。"""
from __future__ import annotations
import math
import sys
from .data import ROOT, context
from .metrics import seg, mdd_r

sys.path.insert(0, str(ROOT / "governance"))


def mdd_thresholds() -> dict:
    try:
        import ledger as LG  # noqa: E402
        return LG.robust_mdd_veto_thresholds()
    except Exception:  # noqa: BLE001
        return {"train": 0.45, "validation": 0.35}


def pos(v):
    return v is not None and v > 0


def cell(r5, r10, mask, base, segs):
    c = context(); idx, rf = c["idx"], c["rf"]
    out = {}
    for s, (a, b) in segs.items():
        x5 = seg(r5, a, b)
        if len(x5) == 0:
            out[s] = dict(days=0); continue
        on = mask.reindex(idx).fillna(False).astype(bool).shift(1).fillna(False).reindex(x5.index)

        def on_ret(rr):
            y = rr.reindex(x5.index)[on].dropna()
            return None if y.empty else float((1 + y).prod() - 1)

        def on_mdd(rr):
            return mdd_r(rr.reindex(x5.index).where(on, 0).fillna(0))
        out[s] = dict(days=int(on.sum()), on=on_ret(r5), on_stress=on_ret(r10), tb=on_ret(rf), base=on_ret(base),
                      mdd=on_mdd(r5), base_mdd=on_mdd(base))
    return out


def judge(c, nbs):
    tr, va = c["train"], c["val"]
    p1 = tr.get("days", 0) >= 250 and va.get("days", 0) >= 100
    p1lo = tr.get("days", 0) >= 125 and va.get("days", 0) >= 50
    p2 = pos(tr.get("on")) and pos(tr.get("on_stress")) and pos(va.get("on")) and pos(va.get("on_stress"))
    p3 = all(d.get("on") is not None and d.get("tb") is not None and d["on"] > d["tb"] for d in (tr, va))

    def p4s(d):
        if d.get("on") is None or d.get("base") is None:
            return False
        if d["on"] > d["base"]:
            return True
        return (d.get("mdd") is not None and d.get("base_mdd") is not None and d["mdd"] > d["base_mdd"]
                and d["on"] >= 0.5 * d["base"] and d.get("tb") is not None and d["on"] > d["tb"])
    p4 = p4s(tr) and p4s(va)
    p5 = bool(nbs) and all(nb["train"].get("days", 0) >= 125 and nb["val"].get("days", 0) >= 50
                           and pos(nb["train"].get("on")) and pos(nb["val"].get("on")) for nb in nbs)
    flags = dict(P1=p1, P2=p2, P3=p3, P4=p4, P5=p5)
    if p1 and p2 and p3 and p4 and p5:
        return "regime_qualified", flags
    if p2 and p3 and p1lo:
        return "pending_regime_eval", flags
    return "regime_failed", flags


def profit_cells(cells):
    return [sn for sn, c in cells.items() if c["train"].get("days", 0) >= 250 and c["val"].get("days", 0) >= 100
            and pos(c["train"].get("on")) and pos(c["train"].get("on_stress")) and pos(c["val"].get("on")) and pos(c["val"].get("on_stress"))]


def route_of(judged, cells):
    q = [k for k, v in judged.items() if v["tier"] == "regime_qualified"]
    p = [k for k, v in judged.items() if v["tier"] == "pending_regime_eval"]
    if q:
        return "regime_qualified", q, p, False
    if p:
        return "pending_regime_eval", q, p, False
    if any(c["train"].get("days", 0) >= 125 for c in cells.values()):
        return "regime_failed", q, p, False
    return "pending_regime_eval", q, p, True


def fulltime_fails(main, line, segs):
    fails = []
    for s in segs:
        if not pos(main["official"][s]["cagr"]):
            fails.append(f"A1 {s} 正式档 CAGR≤0")
        if not pos(main["stress"][s]["cagr"]):
            fails.append(f"A1 {s} 严苛档 CAGR≤0")
        cc = main["official"]["ctrl"][s]["ctrl_cagr"]
        if cc is not None and not ((main["official"][s]["cagr"] or -1) > cc):
            fails.append(f"A2 {s} 未高于同等平均仓位对照")
        rd = (main["official"].get("rand") or {}).get(s) or {}
        if rd.get("pct") is not None and rd["pct"] < 0.5:
            fails.append(f"A3 {s} 随机分位 {rd['pct']:.3f}<0.50")
    if line == "robust":
        v = main["official"]["v6"]
        if not (isinstance(v, dict) and (v.get("score") or 0) >= 0.30 and v.get("passed_gates")):
            fails.append(f"A4 v6 score={v.get('score') if isinstance(v, dict) else None} gates={v.get('passed_gates') if isinstance(v, dict) else None}")
        for s in segs:
            if not main["official"]["floor4a"][s]["ok"]:
                fails.append(f"4a {s} 变差")
    return fails


def _finite(v) -> bool:
    try:
        return v is not None and math.isfinite(float(v))
    except (TypeError, ValueError):
        return False


def evidence_missing(main, segs, n_neighbors) -> list:
    """自动上线硬闸用：A2 / A3 缺输入时 fulltime_fails 会跳过（与族批一致），这里单列出来，缺一项就不准自动上线。"""
    miss = []
    for s in segs:
        if not _finite(main["official"]["ctrl"][s].get("ctrl_cagr")):
            miss.append(f"A2 {s} 无同等平均仓位对照（缺或非有限数）")
        rd = (main["official"].get("rand") or {}).get(s) or {}
        if not _finite(rd.get("pct")):
            miss.append(f"A3 {s} 无随机分位（缺或非有限数）")
        if not _finite(main["official"][s].get("cagr")) or not _finite(main["stress"][s].get("cagr")):
            miss.append(f"A1 {s} CAGR 缺或非有限数")
    if n_neighbors < 1:
        miss.append("无邻居变体（neighbors_stable 为空集真）")
    return miss


def mdd_veto_fulltime(main) -> bool:
    thr = mdd_thresholds()
    trm, vam = main["official"]["train"]["mdd"], main["official"]["val"]["mdd"]
    return bool((trm is not None and trm < -thr["train"] - 1e-12) or (vam is not None and vam < -thr["validation"] - 1e-12))


def verdict(whole_pass, neighbors_stable, route, pc, proxy=False):
    if whole_pass and neighbors_stable:
        v, rb_, path = "observation", None, "整段过门+邻居稳定"
    elif route == "regime_qualified" or pc:
        v, rb_, path = "observation", None, "情境工具保留"
    elif whole_pass:
        v, rb_, path = "rejected", "param_unstable", "整段过门但邻居不稳"
    else:
        rb_ = "absolute_loss_own_regime" if route == "regime_failed" else "pending_regime_eval"
        v, path = "rejected", "整段不合格；" + route
    if v == "rejected" and (pc or route == "regime_qualified"):
        v, rb_, path = "observation", None, "情境工具保留"
    if proxy and v == "rejected":
        v, rb_, path = "observation", None, "代理入场，原文入场数据缺，待补数据重测（PREREG §5 代理入场限制，不是淘汰）"
    return v, rb_, path


def sens_overfit(main, variants, nbn, segs, n_param_changes=None, holdout=None) -> list:
    """C246 ③④ / 清理 E 第 3、10 条：参数敏感 + 过拟合闸门（只测模式：只出旗标和 sens_gate，不改 verdict；
    阈值等 c246-param-sens-gate-12-11 回测结果出来、过反方检查后再接进 verdict）。
    旗标：邻居任一段 CAGR 不到主参数的一半（主参数为正时）；参数改动次数 >5；留出段 CAGR 不到验证段一半或为负。"""
    flags = []
    for vn in nbn:
        for s in segs:
            m = main["official"][s].get("cagr"); n = variants[vn]["official"][s].get("cagr")
            if _finite(m) and _finite(n) and float(m) > 0 and float(n) < 0.5 * float(m):
                flags.append(f"SENS {vn} {s} 邻居 CAGR {float(n):.4f} < 主参数一半 {0.5 * float(m):.4f}")
    if n_param_changes is not None and int(n_param_changes) > 5:
        flags.append(f"OVERFIT 参数改动 {int(n_param_changes)} 次 > 5")
    if holdout is not None:
        hv, vv = holdout.get("cagr"), main["official"].get("val", {}).get("cagr")
        if not _finite(hv):
            flags.append("OVERFIT 留出段结果缺")
        elif float(hv) < 0 or (_finite(vv) and float(vv) > 0 and float(hv) < 0.5 * float(vv)):
            flags.append(f"OVERFIT 留出段 CAGR {float(hv):.4f} 明显差于验证段")
    return flags


# ------------------------------------------------------------------ C45（总纲 v1.27 §14 第 13、14 步；你 2026-12-06 t859u「同意」）
BOOT_N = 1000            # 有放回重采样次数（预登记）
BOOT_SEED = 20261206     # 预登记种子（族批 PREREG 可另写；不写就用这个）
BOOT_MULT = 1.5          # 第 95 百分位回撤深于实现路径回撤的 1.5 倍 → 不得全时段使用
SEG_GATE_KEY = {"train": "train", "val": "validation"}   # 宪法全时段回撤门：训练 −45% / 已用段 −35%（ledger.robust_mdd_veto_thresholds）


def _mdd_arr(x):
    import numpy as np
    eq = np.cumprod(1.0 + np.asarray(x, dtype=float))
    return float((eq / np.maximum.accumulate(eq) - 1.0).min()) if len(eq) else 0.0


def block_bootstrap_mdd(r, segs, n=BOOT_N, seed=BOOT_SEED, freq="M") -> dict:
    """C45 第 14 步：按自然月（freq='Q' 为季，只作对照）切区块，有放回重采样 n 次，报实现路径回撤、重采样回撤中位数和第 95 百分位。
    只用 data_cutoff 之前的收益（r 本身已截到 2020-12-31，segs 只到 2020）。"""
    import numpy as np
    thr = mdd_thresholds(); out = {}
    rng = np.random.default_rng(seed)
    for s, (a, b) in segs.items():
        x = seg(r, a, b)
        if len(x) < 40:
            out[s] = dict(n_days=len(x), insufficient=True); continue
        per = x.index.to_period(freq)
        blocks = [x[per == p].to_numpy() for p in per.unique()]
        k = len(blocks)
        sims = np.empty(n)
        for i in range(n):
            pick = rng.integers(0, k, size=k)
            sims[i] = _mdd_arr(np.concatenate([blocks[j] for j in pick]))
        real = _mdd_r = mdd_r(x)
        p95 = float(np.percentile(sims, 5))          # 回撤是负数：第 95 百分位（更深的那头）= 第 5 百分位数值
        med = float(np.median(sims))
        gate = -thr[SEG_GATE_KEY[s]]
        fail_mult = real is not None and real < 0 and p95 < BOOT_MULT * real - 1e-12
        fail_gate = p95 < gate - 1e-12
        out[s] = dict(n_days=len(x), n_blocks=k, freq=freq, n=n, seed=seed, realized_mdd=real, boot_median=med, boot_p95=p95,
                      gate=gate, fail_mult=bool(fail_mult), fail_gate=bool(fail_gate))
    return out


def bootstrap_fails(r, segs, seed=BOOT_SEED) -> tuple:
    """返回 (全时段否决理由列表, 月块明细, 季块对照)。季块只作对照、不单独否决。"""
    m = block_bootstrap_mdd(r, segs, seed=seed, freq="M")
    q = block_bootstrap_mdd(r, segs, seed=seed, freq="Q")
    fails = []
    for s, v in m.items():
        if v.get("insufficient"):
            continue
        if v["fail_mult"]:
            fails.append(f"C45 {s} 月块重采样第 95 百分位回撤 {v['boot_p95']:.1%} 深于实现路径 {v['realized_mdd']:.1%} 的 {BOOT_MULT} 倍")
        if v["fail_gate"]:
            fails.append(f"C45 {s} 月块重采样第 95 百分位回撤 {v['boot_p95']:.1%} 触及宪法全时段回撤门 {v['gate']:.0%}")
    return fails, m, q


def streak_consistency(main_r, nb_rs: dict, segs) -> list:
    """C45 第 13 步「连亏一致性」：在每段定位主规则最长回撤区间（峰到谷），看邻居在同一区间的回撤。
    旗标（只出旗标，阈值由 C246 校准后再接进判定）：邻居在主规则最长回撤区间里跌得比主规则深 1.5 倍以上
    （主规则躲过了邻居都踩的坑 = 参数巧合）。
    v1.28（你 2026-12-06 t872u / t872s5356）：不是单列门槛，已并入 C246（c246-param-sens-gate-12-11）；校准前只出旗标，不拦、不淘汰。"""
    import numpy as np
    flags = []
    for s, (a, b) in segs.items():
        x = seg(main_r, a, b)
        if len(x) < 40:
            continue
        eq = (1 + x).cumprod(); dd = eq / eq.cummax() - 1
        t1 = dd.idxmin(); t0 = eq.loc[:t1].idxmax()
        md = float(dd.min())
        for vn, nr in nb_rs.items():
            y = nr.loc[t0:t1].dropna()
            if len(y) < 2 or md >= 0:
                continue
            ny = float(((1 + y).cumprod() / (1 + y).cumprod().cummax() - 1).min())
            if ny < 1.5 * md:
                flags.append(f"STREAK {vn} {s} 在主规则最长回撤区间 {t0.date()}→{t1.date()} 回撤 {ny:.1%}，深于主规则 {md:.1%} 的 1.5 倍")
    return flags


def concentration_flags(r, segs, top1_max=0.30, top5_max=0.5) -> list:
    """Bridgewater 帖第 11 条：利润是不是同一个事件换了马甲。每段：最大单日占总收益、最好 5 天占总收益（只出旗标）。"""
    flags = []
    for s, (a, b) in segs.items():
        x = seg(r, a, b)
        tot = float(x.sum())
        if len(x) < 40 or tot <= 0:
            continue
        top = x.sort_values(ascending=False)
        s1, s5 = float(top.iloc[0]) / tot, float(top.iloc[:5].sum()) / tot
        if s1 > top1_max or s5 > top5_max:
            flags.append(f"CONC {s} 最大单日占 {s1:.0%}、最好 5 天占 {s5:.0%}（>{top1_max:.0%} / >{top5_max:.0%}）")
    return flags
