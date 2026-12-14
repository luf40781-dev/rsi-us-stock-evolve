"""Gen-vs-gen comparison under the SAME scoring (v2). run1: archive rescored (some codes missing); run2: native v2 scores.
Usage: python tools/compare_runs.py results/evolve_run1/iterations_rescored_v2.csv results/evolve_run2/iterations.csv out_dir"""
import json, os, sys
import pandas as pd
import matplotlib; matplotlib.use("Agg")
import matplotlib.pyplot as plt
r1p, r2p, out = sys.argv[1:4]
r1 = pd.read_csv(r1p); s1 = pd.read_csv(r1p.replace(".csv", "_seeds.csv"))
r2 = pd.read_csv(r2p)
seed1 = {}  # island -> v2 score of seed (same seeds as run2)
for isl in (0, 1):
    pid = set(r1[r1.island == isl].parent) & set(s1.id)
    seed1[isl] = float(s1[s1.id.isin(pid)].score_v2.iloc[0])
r1["score"] = r1.score_v2
r1["passed"] = r1.passed_constitution          # pass/fail does not depend on scoring
r2["score"] = r2.combined_score
r2["passed"] = r2.passed_constitution
def best_curve(df, isl, seed):
    d = df[df.island == isl].sort_values("iteration")
    cur, curve = seed, {0: seed}
    for _, r in d.iterrows():
        if pd.notna(r.score): cur = max(cur, r.score)
        curve[int(r.iteration)] = cur
    return curve
res = {}
for name, df in (("run1", r1), ("run2", r2)):
    res[name] = {}
    for isl in (0, 1):
        c = best_curve(df, isl, seed1[isl])
        d = df[df.island == isl]
        fp = d[d.passed == 1].iteration.min()
        res[name][isl] = {"first_pass_iter": None if pd.isna(fp) else int(fp), "curve": c,
                          "best_at": {k: max(v for i, v in c.items() if i <= k) for k in (10, 20, 30)}}
    allc = {}
    for k in (10, 20, 30):
        allc[k] = max(res[name][0]["best_at"][k], res[name][1]["best_at"][k])
    res[name]["overall_best_at"] = allc
    res[name]["children_passed"] = int((df.passed == 1).sum())
    res[name]["children_scored"] = int(df.score.notna().sum())
    res[name]["mean_child_score"] = float(df.score.mean())
    fp_all = df[df.passed == 1].iteration.min()
    res[name]["first_pass_iter_overall"] = None if pd.isna(fp_all) else int(fp_all)
res["run1_missing_code_iterations"] = list(r1[r1.score.isna()].iteration)
json.dump(res, open(os.path.join(out, "comparison_run1_vs_run2.json"), "w"), indent=1, default=str)
fig, axes = plt.subplots(1, 2, figsize=(13, 4.8), sharey=True)
for isl, ax in zip((0, 1), axes):
    for name, df, ls in (("run1 (no lessons, old prompt)", r1, "--"), ("run2 (lessons + fixed prompt)", r2, "-")):
        key = "run1" if name.startswith("run1") else "run2"
        c = res[key][isl]["curve"]
        ax.step(list(c.keys()), list(c.values()), where="post", ls=ls, lw=2, label=f"{name} best so far")
        d = df[df.island == isl]
        ax.scatter(d.iteration, d.score, s=18, alpha=0.5)
    ax.axhline(0.30, color="gray", ls=":", lw=1)
    ax.set_title(f"island {isl} ({'mean reversion' if isl == 0 else 'trend'}) — all scores = scoring v2")
    ax.set_xlabel("iteration"); ax.grid(alpha=0.3); ax.legend(fontsize=8)
axes[0].set_ylabel("combined_score (scoring v2, validation 2015-2020)")
fig.suptitle("Generation comparison: run 1 vs run 2 (same seeds, model, iterations, evaluator; run-1 archive rescored, 6 run-1 programs not archived)", fontsize=9)
fig.tight_layout(); fig.savefig(os.path.join(out, "run1_vs_run2.png"), dpi=130)
print(json.dumps({k: (v if k.startswith("run1_missing") else {kk: vv for kk, vv in v.items() if kk not in (0, 1)} | {f"isl{i}": {"first_pass": v[i]["first_pass_iter"], "best_at": v[i]["best_at"]} for i in (0, 1)}) for k, v in res.items()}, indent=1, default=str))
