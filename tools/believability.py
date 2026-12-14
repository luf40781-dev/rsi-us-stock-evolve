#!/usr/bin/env python3
"""来源可信度打分（Bridgewater 帖第 12 条 / 用户 t859u 第 2 点「每周按最近 20 次真实结果给博主和工具打分」）。

博主：按 seeds/all_tips.json 的 author_handle，把该博主的 tip 在 governance/trial_ledger.jsonl 里最近有结论的
      最多 20 次结果（按 recorded_at 倒序；同一 tip 只取最新一条）记分：
        命中 = verdict 为 adopted / standby / observation（含「情境工具保留」）
        落空 = verdict 为 rejected
        其他（diagnostic / preregistered / 没结论）不计
      分数 = 命中数 / 计分数；计分不足 5 次标「样本不足」，不排序靠前也不降级（UP6：不因此降低收录标准，只影响排序）。
工具：情境工具只有在模拟盘真实启用过才有「真实结果」——启用回路至今 0 个启用（results/paper/regime_tool_effect.csv），
      所以工具分写「无模拟盘记录」，不编分数。
用途：只用来排入库与深扒的先后（排序），不是闸门、不删任何东西。每周六周快照读本文件（例程文字由主对话改）。
写：governance/source_believability.json、results/believability/<日期>.md
"""
from __future__ import annotations
import collections, csv, datetime as dt, json, re, sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
HIT = {"adopted", "standby", "observation"}
MISS = {"rejected"}


def score(root: Path = REPO) -> dict:
    tips = json.loads((root / "seeds/all_tips.json").read_text(encoding="utf-8"))["techniques"]
    author = {t["id"]: (t.get("author_handle") or "").strip().lstrip("@").lower() for t in tips}
    latest = {}
    for line in (root / "governance/trial_ledger.jsonl").read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        r = json.loads(line)
        v = str(r.get("verdict"))
        if v not in HIT | MISS:
            continue
        for tid in set(re.findall(r"tip_\d+", f"{r.get('trial_id','')} {r.get('variant_name','')}")):
            at = str(r.get("recorded_at") or r.get("date"))
            if tid not in latest or at > latest[tid][0]:
                latest[tid] = (at, v)
    by = collections.defaultdict(list)
    for tid, (at, v) in latest.items():
        a = author.get(tid)
        if a:
            by[a].append((at, tid, v))
    out = {}
    for a, xs in by.items():
        xs = sorted(xs, reverse=True)[:20]
        hits = sum(v in HIT for _, _, v in xs)
        out[a] = dict(n=len(xs), hits=hits, score=round(hits / len(xs), 3), small_sample=len(xs) < 5,
                      last=[f"{tid}:{v}" for _, tid, v in xs[:5]])
    eff = root / "results/paper/regime_tool_effect.csv"
    enabled_any = False
    if eff.exists():
        for row in csv.DictReader(open(eff, encoding="utf-8")):
            if str(row.get("enabled") or row.get("真正启用") or "0").strip() not in ("0", "", "0.0"):
                enabled_any = True
    return dict(generated_at=dt.datetime.now().strftime("%Y-%m-%d %H:%M America/Toronto"), bloggers=out,
                tools_note=("情境工具：模拟盘至今 0 个真实启用，没有真实结果可打分（不编分数）" if not enabled_any else "有启用记录，按启用后真实盈亏另算"))


def main():
    d = score()
    (REPO / "governance/source_believability.json").write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    rows = sorted(d["bloggers"].items(), key=lambda kv: (kv[1]["small_sample"], -kv[1]["score"], -kv[1]["n"]))
    L = [f"# 来源可信度（{d['generated_at']}）", "", "只用于排入库/深扒先后，不是闸门，不删任何东西。命中 = 回测结论为保留（含情境工具保留）。", "",
         "| 博主 | 计分次数（最近 ≤20） | 命中 | 分数 | 备注 |", "|---|---|---|---|---|"]
    for a, x in rows:
        L.append(f"| @{a} | {x['n']} | {x['hits']} | {x['score']:.2f} | {'样本不足（<5）' if x['small_sample'] else ''} |")
    L += ["", d["tools_note"]]
    p = REPO / f"results/believability/{dt.date.today().isoformat()}.md"
    p.write_text("\n".join(L) + "\n", encoding="utf-8")
    print(f"OK 来源可信度：{len(rows)} 个博主有计分，{sum(not x['small_sample'] for _, x in rows)} 个样本够 5 次；{p.relative_to(REPO)}")


if __name__ == "__main__":
    if "--self-test" in sys.argv:
        assert HIT.isdisjoint(MISS); print("SELF-TEST OK believability"); sys.exit(0)
    main()
