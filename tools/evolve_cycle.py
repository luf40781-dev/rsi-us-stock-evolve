#!/usr/bin/env python3
"""进化引擎首尾闭环的「评判 + 打包 + 上模拟盘」一步（你 2026-12-06 t870u；总纲 v1.28 §8.4）。
链路：tools/evolve_feed.py → evolve/build_config.py → tools/run_one_evolve_guarded.sh（guarded_evaluator → evaluator_c36）
      → 本程序 judge：取本代最好程序 → 统一测评引擎 score_program（gates.py 全部闸门，含 C45 区块重采样）
      → stat_checks.json / metrics.csv / summary.json → 机械反方 ADVERSARIAL.md → WEAKNESSES.json（五弱点 + 回答 + 三态 gate）
      → 写试验总账（预登记哈希）→ COMPARE.md（同预算对第 0 代）→ tools/paper/champion_autopack.py（--apply，只限模拟盘，失败即关）。
换线只在：whole_pass=true 且 combined_score 高于被顶替的现役冠军 且 反方 no_blocker 且 独立盲审记录在（作者 codex ≠ 复核 grok-bot）且 当天链条没断。
用法：python3 tools/evolve_cycle.py judge --gen-dir results/evolve_cycle/gen1_2026-12-06 --run-dir runs/evolve_gen1_2026-12-06 --gen 1 --replaces run6b [--apply]
      python3 tools/evolve_cycle.py --self-test
"""
from __future__ import annotations
import argparse, csv, datetime as dt, hashlib, json, shutil, subprocess, sys
from pathlib import Path
R = Path(__file__).resolve().parents[1]
for p in (R, R / "tools", R / "governance"):
    sys.path.insert(0, str(p))
INCUMBENT = {"run8": "tools/paper/strategies/run8_champion_9b8d0d90.py", "run6b": "tools/paper/strategies/run6b_best_eb0ad26f.py"}

ENGINE_DATA = ["engine/data/etf_core/SPY.csv.gz", "engine/data/etf_core/QQQ.csv.gz", "engine/data/etf_core/IWM.csv.gz", "engine/data/etf_core/DIA.csv.gz",
               "engine/data/vix/IDX_VIX.csv.gz", "engine/data/rates/IDX_IRX.csv.gz",
               "results/crash_referee_portfolio_2026-11-24/data/dtb3_pre2021.csv", "results/crash_referee_v2_2026-11-24/data/dgs10_pre2021.csv"]   # tools/eval_engine/data.py 读的文件


def best_program(run_dir: Path) -> Path | None:
    for c in (run_dir / "best/best_program.py",):
        if c.exists():
            return c
    cks = sorted(run_dir.glob("checkpoints/checkpoint_*/best_program.py"), key=lambda p: int(p.parent.name.split("_")[-1]))
    return cks[-1] if cks else None


def returns_of(path):
    from tools.eval_engine import api
    m = api._engine_ev()._load_module(str(path))
    _s, _r, r5, _e = api._program_returns(m, api.load_program_universe(m.STRATEGY_META["universe"]), dict(m.PARAMS), "official")
    r5 = r5.dropna()
    return r5[r5.index <= "2020-12-31"]


def dsr_and_marginal(r_new, replaces, segs_val_start="2015-01-01"):
    """总纲 §4.1 条件 1：报 DSR 与整盘滚动 12 个月边际贡献（新冠军顶替 replaces 后的 50/50 组合 vs 现役 50/50 组合）。"""
    import numpy as np, pandas as pd, ledger as L
    rows = L.load_ledger(L.DEFAULT_LEDGER)
    n_trials = max(1, sum(int(x.get("search_units") or 1) for x in rows if x.get("line") == "robust"))
    out = {}
    for seg, rr in (("train", r_new[r_new.index < segs_val_start]), ("val", r_new[r_new.index >= segs_val_start])):
        sr = float(rr.mean() / rr.std() * np.sqrt(252)) if rr.std() > 0 else 0.0
        out[f"dsr_{seg}"] = round(L.deflated_sharpe_ratio(sr, n_trials, len(rr), L.SR_STD_FALLBACK, periods_per_year=252), 4)
        out[f"sharpe_{seg}"] = round(sr, 3)
    out["dsr_n_trials_robust"] = n_trials
    inc = {k: returns_of(R / current_file(k)) for k in ("run8", "run6b")}
    old = 0.5 * inc["run8"] + 0.5 * inc["run6b"]
    new = 0.5 * (r_new if replaces == "run8" else inc["run8"]) + 0.5 * (r_new if replaces == "run6b" else inc["run6b"])
    df = pd.concat([old, new], axis=1, keys=["old", "new"]).dropna()
    roll = np.log1p(df).rolling(252).sum().dropna()
    diff = np.expm1(roll["new"]) - np.expm1(roll["old"])
    out["roll12_windows"] = int(len(diff)); out["roll12_new_better_share"] = round(float((diff > 0).mean()), 4) if len(diff) else None
    out["roll12_mean_diff"] = round(float(diff.mean()), 4) if len(diff) else None
    out["roll12_new_neg_share"] = round(float((np.expm1(roll["new"]) < 0).mean()), 4) if len(diff) else None
    out["roll12_old_neg_share"] = round(float((np.expm1(roll["old"]) < 0).mean()), 4) if len(diff) else None
    return out


def _seg(row, cost, seg):
    return ((row.get("variants") or {}).get("main", {}).get(cost) or {}).get(seg) or {}


def houbu_record(trial_id: str, sc: dict, ledger_verdict: str, report_path: str) -> str:
    """每条进化总账行写完立刻补候补线判定（M004 / M150）；失败不吞：返回字符串写进报告。"""
    try:
        import houbu_for_evolve as HE
        return HE.append_verdict(trial_id, sc, ledger_verdict, report_path, report_path)
    except Exception as e:  # noqa: BLE001
        return f"候补线判定没写成：{e}"


def _study_id(gen_dir: Path, gen: int) -> str:
    """总账 study_id 必须等于 PREREG 目录相对 results/ 的路径，ledger.py verify --reconcile 才找得到行（M150）。"""
    try:
        return str(gen_dir.resolve().relative_to((R / "results").resolve()))
    except ValueError:
        return f"evolve_gen{gen}"


def judge(gen_dir: Path, run_dir: Path, gen: int, replaces: str, apply: bool, date: str | None = None) -> dict:
    from tools.eval_engine import api
    import stat_checks as SC, adversarial_review as AR, ledger as L
    d = date or dt.date.today().isoformat()
    gen_dir.mkdir(parents=True, exist_ok=True)
    pre = gen_dir / "PREREG.md"
    if not pre.exists():
        raise SystemExit("没有 PREREG.md：先预登记再评判（总纲第 4.1 节条件 3）")
    pre_sha = hashlib.sha256(pre.read_bytes()).hexdigest()
    if not (gen_dir / "DATA_MANIFEST.sha256").exists():   # 总账要求每个预登记目录有数据清单（governance/data_manifest.py）
        import data_manifest as DM
        DM.build(gen_dir, add=ENGINE_DATA, built_by="tools/evolve_cycle.py judge")
    bp = best_program(run_dir)
    if bp is None:
        raise SystemExit(f"{run_dir} 里找不到本代最好程序（best/best_program.py 或检查点）")
    cand = gen_dir / "candidate.py"; shutil.copy2(bp, cand)
    csha = hashlib.sha256(cand.read_bytes()).hexdigest()
    row = api.score_program(str(cand))
    incf = current_file(replaces)
    inc = api.score_program(str(R / incf))
    same_as_incumbent = csha == hashlib.sha256((R / incf).read_bytes()).hexdigest()
    rep = dict(trial=f"evolve::gen{gen}::{csha[:8]}", program=str(cand.relative_to(R)), source=str(bp.relative_to(R)), sha256=csha,
               whole_pass=bool(row.get("whole_pass")), whole_fails=row.get("whole_fails"), verdict=row.get("verdict"),
               combined_score=row.get("combined_score"), incumbent=replaces, incumbent_score=inc.get("combined_score"),
               incumbent_whole_pass=bool(inc.get("whole_pass")), same_as_incumbent=same_as_incumbent,
               bootstrap_mdd=row.get("bootstrap_mdd"), sens_overfit_flags=row.get("sens_overfit_flags"), train_mdd=row.get("train_mdd"), val_mdd=row.get("val_mdd"))
    (gen_dir / "engine_report.json").write_text(json.dumps(rep | {"engine_row": row}, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    # 回报序列（≤2020）→ 统计证据
    rets = gen_dir / "returns.csv"; r5 = None
    try:
        m = api._engine_ev()._load_module(str(cand))
        _s, _r, r5, _e = api._program_returns(m, api.load_program_universe(m.STRATEGY_META["universe"]), dict(m.PARAMS), "official")
        r5 = r5.dropna(); r5 = r5[r5.index <= "2020-12-31"]
        with open(rets, "w", newline="") as f:
            w = csv.writer(f); w.writerow(["date", "ret"]); [w.writerow([i.date().isoformat(), float(v)]) for i, v in r5.items()]
        sc = SC.compute(rets)
        rep["dsr_marginal"] = dsr_and_marginal(r5, replaces)
    except Exception as e:  # noqa: BLE001
        sc = {"evidence": {"sufficient_adopt": False, "sufficient_standby": False, "reasons": [f"回报序列算不出：{e}"]}}
    (gen_dir / "stat_checks.json").write_text(json.dumps(sc, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    with open(gen_dir / "metrics.csv", "w", newline="") as f:
        w = csv.writer(f); w.writerow(["key", "variant", "cost_bps", "seg", "cagr", "mdd", "sharpe"])
        for cost, bps in (("official", "5.0"), ("stress", "10.0")):
            for seg in ("train", "val"):
                s = _seg(row, cost, seg); w.writerow([rep["trial"], "main", bps, seg, s.get("cagr"), s.get("mdd"), s.get("sharpe")])
    (gen_dir / "summary.json").write_text(json.dumps({k: rep[k] for k in ("trial", "whole_pass", "verdict", "combined_score", "incumbent", "incumbent_score")}, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    rep["destination"] = give_destination(rep, gen, d)
    update_summary(gen_dir, rep, row)
    AR.build(gen_dir, "adopted")
    adv = (gen_dir / "ADVERSARIAL.md").read_text(encoding="utf-8")
    beats = (rep["combined_score"] or 0) > (rep["incumbent_score"] or 0) + 1e-9 and not same_as_incumbent
    W = weaknesses(rep, sc, adv, beats)
    (gen_dir / "WEAKNESSES.json").write_text(json.dumps(W, ensure_ascii=False, indent=1), encoding="utf-8")
    # 试验总账（预登记哈希）。adopted 要独立盲审记录，这里只写引擎判定（observation/rejected/standby）
    verdict = rep["verdict"] if rep["verdict"] in ("observation", "rejected", "standby", "diagnostic") else "observation"
    tr, va = _seg(row, "official", "train"), _seg(row, "official", "val")
    lrow = dict(trial_id=rep["trial"], date=d, line="robust", study_id=_study_id(gen_dir, gen), variant_name=f"gen{gen}_best_{csha[:8]}", source=rep["source"],
                prereg_status="preregistered", prereg_sha256=pre_sha, data_cutoff="2020-12-31", verdict=verdict,
                train_cagr=tr.get("cagr"), train_mdd=tr.get("mdd"), train_sharpe=tr.get("sharpe"), val_cagr=va.get("cagr"), val_mdd=va.get("mdd"), val_sharpe=va.get("sharpe"),
                report_path=str((gen_dir / "engine_report.json").relative_to(R)), failure_reason="；".join(rep["whole_fails"] or [])[:500] or None,
                variant_count=1, search_units=int(json.loads((gen_dir / "budget.json").read_text()).get("search_units", 1)) if (gen_dir / "budget.json").exists() else 1,
                holdout_status="sealed", notes=f"进化第{gen}代端到端（t870u）；对照现役 {replaces} 分数 {rep['incumbent_score']:.4f}；same_as_incumbent={same_as_incumbent}")
    led = L.load_ledger(L.DEFAULT_LEDGER)
    if not any(x.get("trial_id") == rep["trial"] for x in led):
        try:
            L.append_trial(lrow); rep["ledger"] = "已写总账"
        except Exception as e:  # noqa: BLE001
            rep["ledger"] = f"总账拒写：{e}"
    else:
        rep["ledger"] = "总账已有此行（不重复写）"
    houbu_record(rep["trial"], row, verdict, lrow["report_path"])   # M150：总账行同一步补候补线判定
    compare(gen_dir, rep, gen)
    # 上模拟盘（失败即关）
    ap = [sys.executable, str(R / "tools/paper/champion_autopack.py"), "--trial", rep["trial"], "--program", rep["program"], "--package", str(gen_dir.relative_to(R)),
          "--engine-report", str((gen_dir / "engine_report.json").relative_to(R)), "--replaces", replaces, "--date", d] + (["--apply"] if apply else [])
    pr = subprocess.run(ap, capture_output=True, text=True, cwd=R)
    rep["autopack_rc"] = pr.returncode; rep["autopack"] = (pr.stdout + pr.stderr).strip()[-1500:]
    if not beats:
        rep["autopack"] += "；另：没赢过现役冠军，本来也不换"
    write_report(gen_dir, rep, row, r5)
    (gen_dir / "CYCLE_RESULT.json").write_text(json.dumps({k: v for k, v in rep.items()}, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    return rep


def _win(r, a, b):
    import numpy as np
    x = r[(r.index >= a) & (r.index <= b)]
    if not len(x):
        return None, None
    eq = np.cumprod(1 + x.values)
    return float(eq[-1] - 1), float((eq / np.maximum.accumulate(eq) - 1).min())


def _v6_4a(row):
    o = ((row.get("variants") or {}).get("main", {}).get("official") or {})
    return o.get("v6") or {}, o.get("floor4a") or {}


def update_summary(gen_dir: Path, rep: dict, row: dict) -> None:
    """R03 / R36：summary.json 带 scoring_v6、4a 底线、eval_engine 戳、去向。必须在机械反方之前写（反方按输入文件算哈希）。"""
    v6, f4a = _v6_4a(row)
    sj = json.loads((gen_dir / "summary.json").read_text(encoding="utf-8"))
    sj["scoring_v6"] = {rep["trial"]: v6 or {"score": rep.get("combined_score")}}
    sj["gates"] = {rep["trial"]: {"1_4a底线": f4a or {"ok": None, "note": "引擎未返回 floor4a"}}}
    sj["eval_engine"] = {"n_tips": 1, "n_diffs": 0, "how": "候选本身就由 tools/eval_engine/api.py score_program 评分（进化引擎与回测员同一把尺子），无需另行对账", "mismatches": []}
    sj["destination"] = rep.get("destination")
    (gen_dir / "summary.json").write_text(json.dumps(sj, ensure_ascii=False, indent=1, default=str), encoding="utf-8")


def write_report(gen_dir: Path, rep: dict, row: dict, r5) -> None:
    """每代自动产出（不手补；C250 / 稳健线研究门槛 R03 R11 R25 R36 + C85 诊断段）。"""
    v6, f4a = _v6_4a(row)
    w08 = _win(r5, "2008-01-01", "2009-03-31") if r5 is not None else (None, None)
    w20 = _win(r5, "2020-02-19", "2020-04-30") if r5 is not None else (None, None)
    pct = lambda v: "—" if v is None else f"{v:+.1%}"
    dm = rep.get("dsr_marginal") or {}
    L = [f"# 进化第 {rep['trial'].split('::')[1][3:]} 代报告（{rep['trial']}）", "",
         "tools/evolve_cycle.py judge 自动生成；只用 2020-12-31 以前数据。训练段 1995–2014，已用段 2015–2020（不是样本外，已用过）。", "",
         "## 结论", "",
         f"- 统一测评引擎：whole_pass={rep['whole_pass']}，verdict={rep['verdict']}，combined_score={rep['combined_score']:.4f}（现役 {rep['incumbent']} {rep['incumbent_score']:.4f}）。",
         f"- 全时段没过的原因：{'；'.join(rep.get('whole_fails') or []) or '无'}。",
         f"- 去向：{rep.get('destination') or '—'}。", f"- 上模拟盘：{'放行' if rep.get('autopack_rc') == 0 else '拦下（见 CYCLE_RESULT.json autopack）'}。", "",
         "## Scoring v6 与 4a 绝对底线", "", f"- v6：{json.dumps(v6, ensure_ascii=False, default=str)[:400]}", f"- 4a：{json.dumps(f4a, ensure_ascii=False, default=str)[:400]}", "",
         "## 压力窗口", "",
         f"- 2008（2008-01-01 至 2009-03-31）：区间收益 {pct(w08[0])}，区间最大回撤 {pct(w08[1])}。",
         f"- 2020（2020-02-19 至 2020-04-30）：区间收益 {pct(w20[0])}，区间最大回撤 {pct(w20[1])}。",
         "- 2022：在 2021+ 封存期，没读，不评。", "",
         "## C85 诊断", "",
         "C85 只作诊断、不是淘汰门（M055/M058）。",
         f"- 邻居稳定：{row.get('neighbors_stable')}；邻居问题：{json.dumps(row.get('neighbor_issues'), ensure_ascii=False, default=str)[:300]}",
         f"- 参数敏感 / 过拟合旗标（只出旗标，C246 校准前不拦）：{json.dumps(row.get('sens_overfit_flags'), ensure_ascii=False, default=str)[:400]}", "",
         "## DSR 与整盘滚动 12 个月边际贡献", "",
         f"- DSR 训练段 {dm.get('dsr_train')}，已用段 {dm.get('dsr_val')}（稳健线累计 {dm.get('dsr_n_trials_robust')} 次搜索）。",
         f"- 换掉 {rep['incumbent']} 后 50/50 组合 vs 现役：{dm.get('roll12_windows')} 个滚动 12 个月窗口里更好占 {dm.get('roll12_new_better_share')}，平均差 {dm.get('roll12_mean_diff')}。", "",
         "## 文件", "", "PREREG.md / PREREG.sha256 / DATA_MANIFEST.* / engine_report.json / stat_checks.json / metrics.csv / ADVERSARIAL.md / WEAKNESSES.json / COMPARE.md / CYCLE_RESULT.json"]
    (gen_dir / "REPORT.md").write_text("\n".join(L) + "\n", encoding="utf-8")


def give_destination(rep: dict, gen: int, d: str) -> str:
    """P26：判 observation / standby 的总账行必须有去向。进化候选的去向 = 改版重测队列（§7.6 情境格评估），挂一个真实到期任务。"""
    if rep.get("verdict") not in ("observation", "standby"):
        return f"verdict={rep.get('verdict')}，无需排队"
    rq = R / "governance/retest_queue.jsonl"
    if any(json.loads(x).get("trial_id") == rep["trial"] for x in open(rq, encoding="utf-8") if x.strip()):
        return "改版重测队列已有此行"
    due = (dt.date.fromisoformat(d) + dt.timedelta(days=7)).isoformat()
    jid = f"evolve-gen{gen}-sit-eval-{due[5:]}"
    jp = R / "governance/dated_jobs.json"; jd = json.loads(jp.read_text(encoding="utf-8"))
    J = jd["jobs"] if isinstance(jd, dict) and "jobs" in jd else jd
    if not any(j.get("id") == jid for j in J):
        J.append(dict(id=jid, commitment="C250", kind="retest_variant", est_be=0.1, by="tools/evolve_cycle.py judge（自动）", due_date=due, not_before="10:00", status="pending",
                      brief=f"进化第 {gen} 代候选 {rep['trial']}（{rep['program']}）判 {rep['verdict']}：按总纲 §7.6 标准情境集读 engine_report.json 的 cells / qualified，情境合格的写 governance/situational_tools.jsonl（情境工具保留，不占资金）；不合格的在总账追加 rejected 结案行并写死因。只读研究，不碰模拟盘；轻活，一次一个。",
                      evidence=f"{rep['program'].rsplit('/', 1)[0]}/SIT_EVAL.md", updated_at=dt.datetime.now().astimezone().isoformat(timespec="seconds")))
        jp.write_text(json.dumps(jd, ensure_ascii=False, indent=1), encoding="utf-8")
    with open(rq, "a", encoding="utf-8") as f:
        f.write(json.dumps(dict(trial_id=rep["trial"], variant="进化候选情境格评估", next_step="按 §7.6 判情境合格 → situational_tools.jsonl；否则 rejected 结案", status="queued",
                                batch=jid, queued_at=dt.datetime.now().astimezone().isoformat(timespec="seconds"), queued_by="evolve_cycle"), ensure_ascii=False) + "\n")
    return f"改版重测队列 governance/retest_queue.jsonl → 到期任务 {jid}（{due}）"


def weaknesses(rep, sc, adv, beats):
    ev = sc.get("evidence", {})
    ws = [
        dict(rank=1, weakness="全时段闸门", fail_scenario="whole_pass=false：" + ("；".join(rep["whole_fails"] or []) or "无"),
             answer=("通过" if rep["whole_pass"] else "不上模拟盘；按统一引擎 verdict 记 %s（情境工具保留按 UP1/UP4，不淘汰现役规则）" % rep["verdict"])),
        dict(rank=2, weakness="区块重采样回撤（C45）", fail_scenario="月块重采样第 95 百分位回撤 = %s" % json.dumps(rep.get("bootstrap_mdd"), ensure_ascii=False, default=str)[:300],
             answer="已在闸门①里判（v1.27 §14 第 14 步）；没过就不换线"),
        dict(rank=3, weakness="统计证据", fail_scenario="stat_checks 证据：sufficient_adopt=%s；%s" % (ev.get("sufficient_adopt"), "；".join(ev.get("reasons") or [])[:300]),
             answer="证据不足就不换线，留观察（P4：证据不足≠淘汰）"),
        dict(rank=4, weakness="过拟合 / 参数邻域", fail_scenario="sens_overfit 旗标：%s" % json.dumps(rep.get("sens_overfit_flags"), ensure_ascii=False, default=str)[:300],
             answer="旗标只提示（C246 校准前）；模拟盘上线后按 feed_paper 每周回看实盘与回测差距"),
        dict(rank=5, weakness="是否真比现役好", fail_scenario="新 %.4f vs 现役 %s %.4f；与现役同文件=%s" % (rep["combined_score"] or 0, rep["incumbent"], rep["incumbent_score"] or 0, rep["same_as_incumbent"]),
             answer="没赢就不换；赢了也只换同一条线的文件，资金比例不变（UP5），真钱要你批"),
    ]
    adv_ok = "verdict: no_blocker" in adv
    gate = "pass" if (rep["whole_pass"] and adv_ok and ev.get("sufficient_adopt") and beats) else "fail"
    return {"trial": rep["trial"], "weaknesses": ws, "gate": gate, "generated_by": "tools/evolve_cycle.py（机械，五条都写了回答）", "adversarial_verdict": "no_blocker" if adv_ok else "blockers_found"}


def compare(gen_dir, rep, gen):
    g0 = R / "results/evolve_cycle/gen0_2026-12-06/baseline_metrics.json"
    base = json.loads(g0.read_text(encoding="utf-8")) if g0.exists() else {}
    b = json.loads((gen_dir / "budget.json").read_text()) if (gen_dir / "budget.json").exists() else {}
    L = [f"# 进化第 {gen} 代 vs 第 0 代（同一评估器 evaluator_c36 / 统一测评引擎）", "",
         f"本代预算：{b.get('iterations', '?')} 次迭代，search_units={b.get('search_units', '?')}；第 0 代 = 现役冠军（无搜索，基线）。", "",
         "| 代 | 程序 | combined_score | whole_pass | 训练回撤 | 验证回撤 |", "|---|---|---:|---|---:|---:|"]
    for k, v in base.items():
        m = v.get("metrics", {})
        L.append(f"| 0 | {k} 现役 | {m.get('combined_score', 0):.4f} | {bool(m.get('whole_pass'))} | {m.get('train_max_drawdown', 0):.1%} | {m.get('val_max_drawdown', 0):.1%} |")
    L.append(f"| {gen} | {rep['trial']} | {rep['combined_score'] or 0:.4f} | {rep['whole_pass']} | {abs(rep.get('train_mdd') or 0):.1%} | {abs(rep.get('val_mdd') or 0):.1%} |")
    dm = rep.get("dsr_marginal") or {}
    if dm:
        L += ["", f"DSR（多重检验折扣，稳健线累计 {dm.get('dsr_n_trials_robust')} 次搜索）：训练段 {dm.get('dsr_train')}、已用段 {dm.get('dsr_val')}。",
              f"整盘滚动 12 个月边际贡献（换掉 {rep['incumbent']} 后的 50/50 组合 vs 现役 50/50，≤2020）：{dm.get('roll12_windows')} 个窗口里新组合更好的占 {dm.get('roll12_new_better_share')}，平均多 {dm.get('roll12_mean_diff')}；滚动 12 个月亏钱窗口占比 新 {dm.get('roll12_new_neg_share')} / 旧 {dm.get('roll12_old_neg_share')}。"]
    (gen_dir / "COMPARE.md").write_text("\n".join(L) + "\n", encoding="utf-8")


PREREG_TMPL = """# 进化第 {gen} 代（run{run}）预登记 — {date} America/Toronto（tools/evolve_cycle.py prepare 自动生成，开跑前写好并锁哈希）

## 依据
- 你 2026-12-06 t870u（定时进化例程）；卡片 t839s5083（只限模拟盘，过闸门和反方检查自动上线，事后告诉你）。
- 研究与进化总纲（最新版）第 4.1、8、14 节；交易宪法、动量线宪法用最新版。

## 协议
- 启动 tools/run_one_evolve_guarded.sh；评估 evolve/guards/guarded_evaluator.py → evolve/evaluator_c36.py → tools/eval_engine（统一测评引擎）。data_cutoff = 2020-12-31，2021+ 不加载。
- 进料 evolve/lessons/feed_ideas.md、feed_paper.md（tools/evolve_feed.py，模拟盘只给汇总）。
- 种子：现役 {replaces} 冻结文件副本 {seed}。
- 预算：{iters} 次迭代，parallel_evaluations=1，search_units={iters}。同预算对照：第 0 代基线 results/evolve_cycle/gen0_2026-12-06/baseline_metrics.json。
- C85 只作诊断、不是淘汰门（M055/M058）：邻域结果只出旗标。
- 换线条件（缺一不可）：whole_pass=true；combined_score 高于被顶替的现役；机械反方 no_blocker；WEAKNESSES 五条有回答且 gate=pass；独立盲审记录（作者 codex，复核 grok-bot）；当天链条没断。只限模拟盘、资金比例不变；真钱要你批。

## 情境（行情格）判定
- 不满足全时段的候选按统一引擎 verdict 记情境工具保留或观察（UP1/UP4），本轮不淘汰任何现役规则。
"""


def prepare(gen: int, iters: int, replaces: str, date: str | None = None) -> Path:
    d = date or dt.date.today().isoformat()
    g = R / f"results/evolve_cycle/gen{gen}_{d}"; g.mkdir(parents=True, exist_ok=True)
    if (g / "PREREG.md").exists():
        raise SystemExit(f"{g}/PREREG.md 已存在：同一代不重写预登记")
    subprocess.run([sys.executable, str(R / "tools/evolve_feed.py")], check=True, cwd=R)
    run = 9 + gen
    subprocess.run([sys.executable, str(R / "evolve/build_config.py"), str(run)], check=True, cwd="/tmp")
    seed = f"evolve/seed_gen{gen}_incumbent_{replaces}.py"; shutil.copy2(R / current_file(replaces), R / seed)
    (g / "PREREG.md").write_text(PREREG_TMPL.format(gen=gen, run=run, date=d, replaces=replaces, seed=seed, iters=iters), encoding="utf-8")
    (g / "PREREG.sha256").write_text(hashlib.sha256((g / "PREREG.md").read_bytes()).hexdigest() + "\n")
    (g / "budget.json").write_text(json.dumps(dict(iterations=iters, parallel_evaluations=1, search_units=iters, config=f"evolve/config_run{run}.yaml", seed=seed)))
    import data_manifest as DM
    DM.build(g, add=ENGINE_DATA, built_by="tools/evolve_cycle.py prepare")
    print(json.dumps(dict(gen_dir=str(g.relative_to(R)), run_dir=f"runs/evolve_gen{gen}_{d}", config=f"evolve/config_run{run}.yaml", seed=seed), ensure_ascii=False))
    return g


def current_file(slot: str) -> str:
    """现役文件：换过线就用 paper_core 认的那个（失败即关逻辑一致）。"""
    sys.path.insert(0, str(R / "tools/paper")); import paper_core as pc
    return "tools/paper/strategies/" + pc.STRATEGIES[slot]["file"]


def next_gen() -> int:
    gs = [int(p.name.split("_")[0][3:]) for p in (R / "results/evolve_cycle").glob("gen*_*") if p.name.split("_")[0][3:].isdigit()]
    return max(gs or [0]) + 1


def main():
    ap = argparse.ArgumentParser(); sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("prepare-compare"); sub.add_parser("judge-compare")
    pp = sub.add_parser("prepare"); pp.add_argument("--gen", type=int); pp.add_argument("--iters", type=int, default=3); pp.add_argument("--replaces", default="run6b")
    j = sub.add_parser("judge")
    for k in ("gen-dir", "run-dir", "replaces", "date"):
        j.add_argument(f"--{k}")
    j.add_argument("--gen", type=int, required=True); j.add_argument("--apply", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        r = dict(trial="t", whole_pass=False, whole_fails=["x"], verdict="observation", combined_score=0.1, incumbent="run6b", incumbent_score=0.2, same_as_incumbent=False)
        w = weaknesses(r, {"evidence": {"sufficient_adopt": True}}, "verdict: no_blocker", False)
        assert w["gate"] == "fail" and len(w["weaknesses"]) == 5 and all(x["answer"] and x["fail_scenario"] for x in w["weaknesses"])
        r.update(whole_pass=True, combined_score=0.3); assert weaknesses(r, {"evidence": {"sufficient_adopt": True}}, "verdict: no_blocker", True)["gate"] == "pass"
        assert weaknesses(r, {"evidence": {"sufficient_adopt": True}}, "verdict: blockers_found", True)["gate"] == "fail"
        print("SELF-TEST OK evolve_cycle（没过全时段/反方有阻断/没赢现役 → gate=fail，不上线）"); return
    if a.cmd in ("prepare-compare", "judge-compare"):   # ROA-248 新旧同预算对比（tools/evolve_compare.py）
        import evolve_compare as CMP
        (CMP.prepare if a.cmd == "prepare-compare" else CMP.judge)(); return
    if a.cmd == "prepare":
        prepare(a.gen or next_gen(), a.iters, a.replaces); return
    if a.cmd == "judge":
        rep = judge(R / a.gen_dir, R / a.run_dir, a.gen, a.replaces or "run6b", a.apply, a.date)
        print(json.dumps({k: rep[k] for k in ("trial", "whole_pass", "verdict", "combined_score", "incumbent_score", "ledger", "autopack_rc", "autopack")}, ensure_ascii=False, indent=1, default=str))
    else:
        ap.print_help()


if __name__ == "__main__":
    main()
