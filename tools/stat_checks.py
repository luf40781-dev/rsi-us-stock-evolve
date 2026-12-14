#!/usr/bin/env python3
"""回测统计检验（P1 + P4 证据闸；2026-12-02 用户 t744u 批准；总纲 v1.18 §17.1、§17.4）。

输入：一份日收益序列 CSV（列 date,ret；date 必须 ≤ 2020-12-31，碰 2021+ 直接拒绝——总纲铁律二）。
输出：stat_checks.json（放在结果目录里，和 REPORT.md 同级）：
  bootstrap  块自助法夏普 95% 区间（块长 10 天，2000 次，固定种子）
  permutation 符号翻转置换检验 p 值（2000 次，固定种子，单边：夏普 ≥ 观察值）
  walk_forward 把序列按时间切成 4 个相连切片，各算夏普，记正的个数
  evidence   证据是否足够（P4）：至少 504 个交易日、覆盖至少 3 个日历年；
             采用（adopted）另要求：自助区间下限 > 0、置换 p ≤ 0.10、4 个切片里至少 3 个为正
             候补（standby）只要求前两条样本量条件
所有数字都能由同目录的 returns 文件重算（固定种子，结果必须逐位一致）——ledger 写入闸会重算核对（P5 同一思路）。
不改交易、不改仓位。只读收益文件，写 stat_checks.json。

用法：
  python3 tools/stat_checks.py run --returns results/<目录>/returns.csv [--out results/<目录>/stat_checks.json]
  python3 tools/stat_checks.py verify --dir results/<目录> [--verdict adopted|standby]
  python3 tools/stat_checks.py --self-test
"""
from __future__ import annotations
import argparse, csv, hashlib, json, math, sys, tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
VERSION = "stat_checks/1"
CUTOFF = "2020-12-31"
N_BOOT, N_PERM, BLOCK, K_SLICES, SEED = 2000, 2000, 10, 4, 20261202
MIN_OBS, MIN_YEARS = 504, 3
ADOPT_MIN_PERM_P, ADOPT_MIN_POS_SLICES = 0.10, 3
ANN = math.sqrt(252)


class StatError(ValueError):
    pass


def _rng(seed):
    import numpy as np
    return np.random.default_rng(seed)


def sharpe(x) -> float:
    import numpy as np
    x = np.asarray(x, dtype=float)
    sd = x.std(ddof=1) if len(x) > 1 else 0.0
    return float(x.mean() / sd * ANN) if sd > 1e-15 else 0.0


def load_returns(path: Path):
    dates, rets = [], []
    with open(path, encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            if "date" not in r or "ret" not in r:
                raise StatError("returns 文件必须有 date,ret 两列")
            dates.append(str(r["date"])[:10]); rets.append(float(r["ret"]))
    if dates and max(dates) > CUTOFF:
        raise StatError("returns 里有 %s，晚于 %s：2021+ 永久封存（总纲铁律二），拒绝" % (max(dates), CUTOFF))
    return dates, rets


def bootstrap_sharpe_ci(rets, n=N_BOOT, block=BLOCK, seed=SEED):
    import numpy as np
    x = np.asarray(rets, dtype=float); T = len(x)
    if T < 2 * block:
        return {"sharpe": sharpe(x), "ci_lo": None, "ci_hi": None, "n_boot": 0, "block": block}
    rng = _rng(seed); nb = int(math.ceil(T / block)); out = np.empty(n)
    for i in range(n):
        st = rng.integers(0, T - block + 1, nb)
        s = np.concatenate([x[a:a + block] for a in st])[:T]
        out[i] = sharpe(s)
    lo, hi = np.percentile(out, [2.5, 97.5])
    return {"sharpe": round(sharpe(x), 6), "ci_lo": round(float(lo), 6), "ci_hi": round(float(hi), 6), "n_boot": n, "block": block}


def permutation_test(rets, n=N_PERM, seed=SEED + 1):
    import numpy as np
    x = np.asarray(rets, dtype=float)
    obs = sharpe(x); rng = _rng(seed); ge = 0
    for _ in range(n):
        sg = rng.choice([-1.0, 1.0], size=len(x))
        if sharpe(x * sg) >= obs:
            ge += 1
    return {"p": round((ge + 1) / (n + 1), 6), "n_perm": n, "observed_sharpe": round(obs, 6)}


def walk_forward_slices(rets, k=K_SLICES):
    import numpy as np
    x = np.asarray(rets, dtype=float); parts = np.array_split(x, k)
    sh = [round(sharpe(p), 6) for p in parts]
    return {"k": k, "slice_sharpes": sh, "positive": int(sum(1 for s in sh if s > 0)), "slice_lengths": [len(p) for p in parts]}


def evidence_verdict(dates, bs, perm, wf):
    """P4：返回 {'sufficient_standby':bool,'sufficient_adopt':bool,'reasons':[...]}。证据不足 ≠ 淘汰：只是不许采用/推荐，条目留在观察。"""
    reasons = []
    years = sorted({d[:4] for d in dates})
    n = len(dates)
    base = True
    if n < MIN_OBS:
        reasons.append("样本只有 %d 个交易日（< %d）" % (n, MIN_OBS)); base = False
    if len(years) < MIN_YEARS:
        reasons.append("只覆盖 %d 个日历年（< %d）" % (len(years), MIN_YEARS)); base = False
    adopt = base
    if bs.get("ci_lo") is None or bs["ci_lo"] <= 0:
        reasons.append("自助法夏普 95%% 区间下限 %s 不大于 0" % bs.get("ci_lo")); adopt = False
    if perm["p"] > ADOPT_MIN_PERM_P:
        reasons.append("置换检验 p=%s > %s" % (perm["p"], ADOPT_MIN_PERM_P)); adopt = False
    if wf["positive"] < ADOPT_MIN_POS_SLICES:
        reasons.append("前向切片只有 %d/%d 为正（< %d）" % (wf["positive"], wf["k"], ADOPT_MIN_POS_SLICES)); adopt = False
    return {"sufficient_standby": base, "sufficient_adopt": adopt, "reasons": reasons,
            "n_obs": n, "years": len(years), "rule": "总纲 v1.18 §17.4"}


def compute(returns_path: Path) -> dict:
    dates, rets = load_returns(returns_path)
    bs = bootstrap_sharpe_ci(rets); pm = permutation_test(rets); wf = walk_forward_slices(rets)
    return {"version": VERSION, "returns_file": returns_path.name,
            "returns_sha256": hashlib.sha256(returns_path.read_bytes()).hexdigest(),
            "bootstrap": bs, "permutation": pm, "walk_forward": wf, "evidence": evidence_verdict(dates, bs, pm, wf)}


def verify_dir(d: Path, verdict: str) -> list[str]:
    """ledger 写入闸 / 夜检用：返回问题清单，空 = 通过。重算必须逐位一致。"""
    f = d / "stat_checks.json"
    if not f.is_file():
        return ["%s 没有 stat_checks.json（总纲 v1.18 §17.1：采用/候补必带自助区间、置换、前向切片）" % d]
    try:
        j = json.loads(f.read_text(encoding="utf-8"))
        rp = d / j["returns_file"]
        if hashlib.sha256(rp.read_bytes()).hexdigest() != j["returns_sha256"]:
            return ["stat_checks.json 的 returns 哈希对不上（收益文件被改过）"]
        again = compute(rp)
    except (OSError, KeyError, ValueError) as e:
        return ["stat_checks.json 不能核对：%s" % e]
    for key in ("bootstrap", "permutation", "walk_forward", "evidence"):
        if again[key] != j.get(key):
            return ["stat_checks.json 的 %s 与现场重算不一致（P5：数字必须能从源文件重算）" % key]
    ev = j["evidence"]
    if verdict == "adopted" and not ev["sufficient_adopt"]:
        return ["证据不足，不许采用（P4）：" + "；".join(ev["reasons"])]
    if verdict == "standby" and not ev["sufficient_standby"]:
        return ["证据不足，不许列候补（P4）：" + "；".join(ev["reasons"])]
    return []


def self_test() -> int:
    import numpy as np
    with tempfile.TemporaryDirectory() as t:
        t = Path(t)
        def mk(name, mu, n=1512, start="2015-01-01"):
            rng = np.random.default_rng(7); r = rng.normal(mu, 0.01, n)
            import datetime as dt
            d0 = dt.date.fromisoformat(start); ds = []; k = 0
            while len(ds) < n:
                day = d0 + dt.timedelta(k); k += 1
                if day.weekday() < 5: ds.append(day.isoformat())
            p = t / name; p.mkdir()
            with open(p / "returns.csv", "w", newline="") as fh:
                w = csv.writer(fh); w.writerow(["date", "ret"]); [w.writerow([a, b]) for a, b in zip(ds, r)]
            return p
        good = mk("good", 0.0015); (good / "stat_checks.json").write_text(json.dumps(compute(good / "returns.csv")))
        assert verify_dir(good, "adopted") == [], verify_dir(good, "adopted")
        noise = mk("noise", 0.0); (noise / "stat_checks.json").write_text(json.dumps(compute(noise / "returns.csv")))
        r = verify_dir(noise, "adopted"); assert r and "证据不足" in r[0], r
        short = mk("short", 0.002, n=300); (short / "stat_checks.json").write_text(json.dumps(compute(short / "returns.csv")))
        assert verify_dir(short, "standby") and "证据不足" in verify_dir(short, "standby")[0]
        j = json.loads((good / "stat_checks.json").read_text()); j["permutation"]["p"] = 0.0001
        (good / "stat_checks.json").write_text(json.dumps(j)); assert "重算不一致" in verify_dir(good, "adopted")[0]
        assert "没有 stat_checks.json" in verify_dir(t, "adopted")[0]
        post = mk("post", 0.001, start="2019-06-01")
        try: compute(post / "returns.csv"); raise AssertionError("2021+ 应拒绝")
        except StatError: pass
    print("SELF-TEST OK stat_checks：好序列过采用闸；噪声序列证据不足；短样本不许列候补；改数被重算抓到；缺文件被拒；碰 2021+ 被拒")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(); ap.add_argument("cmd", nargs="?", choices=["run", "verify"]); ap.add_argument("--returns")
    ap.add_argument("--out"); ap.add_argument("--dir"); ap.add_argument("--verdict", default="adopted"); ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args(argv)
    if a.self_test: return self_test()
    if a.cmd == "run":
        rp = Path(a.returns); j = compute(rp)
        out = Path(a.out) if a.out else rp.parent / "stat_checks.json"
        out.write_text(json.dumps(j, ensure_ascii=False, indent=1), encoding="utf-8"); print("wrote", out, j["evidence"]); return 0
    if a.cmd == "verify":
        p = verify_dir(Path(a.dir), a.verdict); print("PASS" if not p else "FAIL: " + "；".join(p)); return 1 if p else 0
    ap.print_help(); return 2


if __name__ == "__main__":
    sys.exit(main())
