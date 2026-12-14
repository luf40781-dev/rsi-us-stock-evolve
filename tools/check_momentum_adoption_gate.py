#!/usr/bin/env python3
"""动量线采纳闸（动量线宪法 v2.48 第 0 节目标 M012 + 第 10 节第 5 步采纳标准 M040；t680u 2026-12-01 接线）。只读，报警退出码 1。

第 10 节第 5 步（提前写死）：
  夏普路线：训练段夏普增量 ≥ +0.03，验证段夏普下降不超过 0.05，验证段回撤不破 50%；
  多赚钱路线：训练段年化增量 ≥ +1 个百分点，验证段年化不降，两段夏普都不降超过 0.05，验证段回撤不破 50%。
  要放进第 4 节，还必须「放进整套组合里也过关」（组合行同样按上面两条路线判）。
第 0 节目标「先看多赚钱、再看回撤，夏普防止只是多加风险」= 同一套两条路线（多赚钱路线优先列出）。

夜检：正式总账里 line=momentum、verdict=adopted、日期 ≥ 2026-12-01 的新行，report_path 所在目录必须有
  adoption_checks.csv（列 cand,d_train_cagr,d_valid_cagr,d_train_sharpe,d_valid_sharpe,valid_mdd）和
  combined_checks.csv（同样的列，至少一行组合）；本程序按上面规则重算，有一行（单工具或组合）不过、或文件/列缺 → 报警。
用法：python3 tools/check_momentum_adoption_gate.py [--self-test] [--dir 结果目录（单独判一个目录）]
"""
from __future__ import annotations
import argparse, csv, json, sys, tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
LEDGER = REPO / "governance" / "trial_ledger.jsonl"
EFFECTIVE = "2026-12-01"
COLS = ("d_train_cagr", "d_valid_cagr", "d_train_sharpe", "d_valid_sharpe", "valid_mdd")


def judge(r: dict) -> tuple[bool, str]:
    try:
        tc, vc, ts, vs, mdd = (float(r[k]) for k in COLS)
    except (KeyError, TypeError, ValueError) as e:
        return False, f"缺列或不是数字：{e}"
    if mdd <= -0.5:
        return False, f"验证段回撤 {mdd:.1%} 破 50% 红线"
    profit = tc >= 0.01 and vc >= 0 and ts >= -0.05 and vs >= -0.05
    sharpe = ts >= 0.03 and vs >= -0.05
    if profit:
        return True, "多赚钱路线过"
    if sharpe:
        return True, "夏普路线过"
    return False, (f"两条路线都不过（训练年化 {tc:+.2%}、验证年化 {vc:+.2%}、训练夏普 {ts:+.3f}、验证夏普 {vs:+.3f}）")


def judge_dir(d: Path) -> list[str]:
    probs = []
    for name, need_rows in (("adoption_checks.csv", 1), ("combined_checks.csv", 1)):
        f = d / name
        if not f.exists():
            probs.append(f"{d.name} 缺 {name}（第 10 节第 5 步{'组合也过关' if 'combined' in name else ''}）"); continue
        rows = list(csv.DictReader(f.open(encoding="utf-8")))
        if len(rows) < need_rows:
            probs.append(f"{d.name}/{name} 没有数据行"); continue
        ok_any = False
        for r in rows:
            ok, why = judge(r)
            ok_any |= ok
            if not ok and str(r.get("adopt", "")).strip().lower() == "true":
                probs.append(f"{d.name}/{name}「{r.get('cand') or r.get('form')}」标了 adopt=True，但重算 {why}")
        if not ok_any:
            probs.append(f"{d.name}/{name} 没有任何一行过采纳标准，却在总账标 adopted")
    return probs


def scan() -> tuple[list[str], int, int]:
    probs, n_new, n_old = [], 0, 0
    for line in LEDGER.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        r = json.loads(line)
        if r.get("line") != "momentum" or r.get("verdict") != "adopted":
            continue
        if str(r.get("date", "")) < EFFECTIVE:
            n_old += 1; continue
        n_new += 1
        rp = str(r.get("report_path") or "")
        if not rp:
            probs.append(f"{r.get('trial_id')}：adopted 但没有 report_path"); continue
        probs += [f"{r.get('trial_id')}：{p}" for p in judge_dir((REPO / rp).parent)]
    return probs, n_new, n_old


def self_test() -> int:
    real = REPO / "results/v21_merge_tests_2026-11-22/adoption_checks.csv"
    rows = {r["cand"]: r for r in csv.DictReader(real.open(encoding="utf-8"))}
    b2 = dict(rows["b2 T2 block-new, idle->IWM in C1"], valid_mdd="-0.4166")   # T6 真样本（验证段回撤取 README）
    c4 = dict(rows["T1 + C4 (VIX>=28.5 exit)"], valid_mdd="-0.229")
    assert judge(b2)[0], judge(b2)
    assert not judge(c4)[0], judge(c4)
    ts = dict(d_train_cagr="-0.05", d_valid_cagr="-0.03", d_train_sharpe="-0.2", d_valid_sharpe="-0.1", valid_mdd="-0.3")  # 8.19 海龟汤式绝对亏损
    assert not judge(ts)[0]
    assert not judge(dict(b2, valid_mdd="-0.55"))[0]
    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        hdr = "cand,d_train_cagr,d_valid_cagr,d_train_sharpe,d_valid_sharpe,valid_mdd,adopt\n"
        (d / "adoption_checks.csv").write_text(hdr + "x,0.0156,0.05,0.049,0.131,-0.4166,True\n", encoding="utf-8")
        assert any("combined_checks.csv" in p for p in judge_dir(d))
        (d / "combined_checks.csv").write_text(hdr + "v2.1,0.0045,0.0124,0.035,0.062,-0.279,True\n", encoding="utf-8")
        assert judge_dir(d) == [], judge_dir(d)
        (d / "combined_checks.csv").write_text(hdr + "v2.1,-0.004,0.012,-0.004,0.048,-0.29,True\n", encoding="utf-8")
        assert judge_dir(d), "组合不过却标 adopt 必须报警"
    print("self-test OK（T6 真样本判过、C4 判不过、海龟汤式亏损判不过、破 50% 判不过；缺组合行 / 组合不过却标采纳都报警）")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--dir")
    a = ap.parse_args(argv)
    if a.self_test:
        return self_test()
    if a.dir:
        p = judge_dir(Path(a.dir))
        print("ADOPTION-GATE " + ("FAIL\n  " + "\n  ".join(p) if p else "OK"))
        return 1 if p else 0
    probs, n_new, n_old = scan()
    if probs:
        print(f"ADOPTION-GATE FAIL 12/01 起动量线 adopted 新行 {n_new}，问题 {len(probs)}")
        for p in probs:
            print("  " + p)
        return 1
    print(f"ADOPTION-GATE OK 12/01 起动量线 adopted 新行 {n_new} 行都过第 10 节第 5 步（含组合行）；12/01 前旧行 {n_old} 行不追溯")
    return 0


if __name__ == "__main__":
    sys.exit(main())
