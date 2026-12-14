#!/usr/bin/env python3
"""M094 防线（x-40 2026-12-02）：分钟 / 逐笔数据的待测条目不得挂进日线族批 fam-*。

背景：tools/fam_assign.py classify() 只有在 tip json 里带 data 字段时才会识别 F03_minute / F01_tick；
x-40 每日 build.py 模板（11-30 起）调 fam_assign pick 时漏传 data，分钟条目会被当成日线族排进 fam-* 批。
本检查只读 robust_candidates/candidates.json：凡 status=待测、schedule.label 以 fam- 开头、
而 fam_assign.classify(条目) 判为 F03_minute 或 F01_tick 的 → 列出并 exit 1。
（F02_altdata 的关键词误判不在本检查范围，只按 --show-altdata 打印供人工看。）
用法：python3 tools/check_fam_data_routing.py [--self-test] [--show-altdata]
"""
import json, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import fam_assign as fa

def bad_rows(cands):
    out = []
    for c in cands:
        if c.get("status") != "待测": continue
        lab = str((c.get("schedule") or {}).get("label") or "")
        if not lab.startswith("fam-"): continue
        fam = fa.classify(c)
        if fam in ("F03_minute", "F01_tick"): out.append((c.get("id"), lab, fam))
    return out

def self_test():
    ok_minute = {"id": "t1", "status": "待测", "name": "ORB", "data": "分钟数据（C24）", "schedule": {"label": "c24-minute-group-12-14"}}
    bad_minute = {"id": "t2", "status": "待测", "name": "ORB", "data": "分钟数据（C24）", "schedule": {"label": "fam-12-06-13"}}
    daily = {"id": "t3", "status": "待测", "name": "SPY 200-day", "data": "本地 SPY 日线", "schedule": {"label": "fam-12-06-13"}}
    r = bad_rows([ok_minute, bad_minute, daily])
    assert [x[0] for x in r] == ["t2"], r
    print("SELF-TEST OK"); return 0

def main():
    if "--self-test" in sys.argv: return self_test()
    C = json.loads((ROOT / "robust_candidates/candidates.json").read_text(encoding="utf-8"))["candidates"]
    r = bad_rows(C)
    if "--show-altdata" in sys.argv:
        for c in C:
            lab = str((c.get("schedule") or {}).get("label") or "")
            if c.get("status") == "待测" and lab.startswith("fam-") and fa.classify(c) == "F02_altdata":
                print("altdata?", c.get("id"), lab, str(c.get("data"))[:60])
    if r:
        for x in r: print("BAD", *x)
        print(f"FAIL 分钟/逐笔条目挂进日线族批 {len(r)} 条"); return 1
    print("OK 分钟/逐笔待测条目没有挂进日线族批"); return 0

if __name__ == "__main__": sys.exit(main())
