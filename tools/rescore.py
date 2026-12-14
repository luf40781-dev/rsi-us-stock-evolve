"""Rescore programs under scoring v1 and v2 (same constitution v3 hard vetoes). Validation only, no holdout.
Usage: python tools/rescore.py out.json label=path [label=path ...]"""
import json, os, sys
import yaml
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "engine"))
import evaluator as ev  # noqa

def use(version):
    sc = yaml.safe_load(open(os.path.join(ev.ENGINE_DIR, f"scoring_{version}.yaml")))
    ev.SCORING, ev.W, ev.CAPS, ev.SPYF = sc, sc["weights"], sc["caps"], sc.get("spy_factor")

def rescore(items):
    rows = []
    for label, path in items:
        r = {"label": label, "path": path}
        for v in ("v1", "v2"):
            use(v)
            rep = ev.score(path)
            r[f"score_{v}"] = rep["combined_score"]
            if v == "v2":
                va, tr, sf = rep["validation"], rep["train"], rep.get("spy_factor", {})
                r.update({"passed": rep["passed_constitution"], "vetoes": rep["vetoes"], "train_mdd": tr["max_drawdown"],
                          "val_cagr": va["cagr"], "val_mdd": va["max_drawdown"], "val_sharpe": va["sharpe"],
                          "val_trades": va["trades"], "spy_cagr": va.get("spy_cagr"), "excess_raw": sf.get("excess_raw"),
                          "excess_vm": sf.get("excess_volmatched"), "spy_vm_cagr": sf.get("spy_volmatched_cagr"),
                          "k_vol": sf.get("k_vol"), "spy_factor": sf.get("spy_factor"),
                          "raw_quality": rep.get("raw_quality_before_spy_factor"), "rolling": rep.get("rolling"),
                          "components": rep.get("score_components")})
        rows.append(r)
    use("v2")
    return rows

if __name__ == "__main__":
    out = sys.argv[1]
    items = [a.rsplit("=", 1) for a in sys.argv[2:]]
    rows = rescore(items)
    json.dump(rows, open(out, "w"), ensure_ascii=False, indent=1, default=str)
    for r in rows:
        print(f"{r['label']:34s} v1 {r['score_v1']:.3f} v2 {r['score_v2']:.3f} pass {r['passed']!s:5s} trMDD {r['train_mdd']:.1%} "
              f"val {r['val_cagr']:.1%}/{r['val_mdd']:.1%} Sh {r['val_sharpe']:.2f} n {r['val_trades']} exRaw {r['excess_raw']:+.1%} "
              f"F {r['spy_factor']:.2f} roll+ {r['rolling']['pct_positive']:.0%} beat {r['rolling']['pct_beat_spy']:.0%} worst {r['rolling']['worst_window']:+.1%}")
