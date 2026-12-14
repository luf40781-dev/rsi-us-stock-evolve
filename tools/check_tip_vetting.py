#!/usr/bin/env python3
"""tip 审核记录守护（C217 / 全流程审查 G14，2026-12-05 America/Toronto）。

规矩：seeds/all_tips.json 里每条 tip 都必须有审核记录，二选一：
  ① vetting（五项打分 + verdict，x-40 等通道写）；
  ② vetting_route（深扒 / 旧账 / YouTube 等通道逐帖审读写在 x_collection/pending_daily_observation.md，
     ref 指向该 tip 的审读条目 file:line，且该行含 tip 号）。
没有 vetting、也没有 vetting_route、观察记录里也找不到该 tip 的审读条目 → FAIL（进了候选库却无审核记录）。
有 vetting_route 但 ref 对不上（文件/行不存在或该行没有 tip 号）→ FAIL。
没有 vetting / vetting_route、但观察记录里有审读条目 → 只提示「未回填链接」，不算失败（下次 tip_store 提交时补）。

用法：python3 tools/check_tip_vetting.py [--backfill] [--repoint] | --self-test
  --repoint：M154（2026-12-07）经 tip_store 加锁，把行号漂移的 vetting_route.ref 重新指向审读条目当前行（tip_store.commit 也会自动做）。
  --backfill：经 tools/tip_store.py 加锁，给缺 vetting 的 tip 回填 vetting_route（只加字段，不改其他内容）。
"""
from __future__ import annotations
import json, re, sys, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OBS_REL = "x_collection/pending_daily_observation.md"


def _obs_index(lines):
    idx = {}
    for i, l in enumerate(lines, 1):
        for m in re.finditer(r"\btip_\d+\b", l):
            t = m.group(0)
            if l.startswith("## ") and (t not in idx or not idx[t][1]):
                idx[t] = (i, True)
            elif t not in idx:
                idx[t] = (i, False)
    return {k: v[0] for k, v in idx.items()}


def check(root: Path):
    tips = json.loads((root / "seeds/all_tips.json").read_text(encoding="utf-8"))["techniques"]
    obs = (root / OBS_REL).read_text(encoding="utf-8").split("\n")
    idx = _obs_index(obs)
    bad, unlinked = [], []
    for t in tips:
        tid = t.get("id")
        if t.get("vetting"):
            continue
        vr = t.get("vetting_route")
        if isinstance(vr, dict) and vr.get("ref"):
            f, _, ln = str(vr["ref"]).rpartition(":")
            try:
                line = (root / f).read_text(encoding="utf-8").split("\n")[int(ln) - 1]
            except Exception:
                bad.append(f"{tid}：vetting_route.ref {vr['ref']} 文件或行号不存在"); continue
            if not re.search(r"\b" + re.escape(tid) + r"\b", line):
                bad.append(f"{tid}：vetting_route.ref {vr['ref']} 这一行没有 {tid}")
            continue
        if tid in idx:
            unlinked.append(tid)
        else:
            bad.append(f"{tid}：没有 vetting、没有 vetting_route，{OBS_REL} 里也找不到它的审读条目")
    return bad, unlinked, len(tips), idx


def backfill(root: Path = ROOT):
    sys.path.insert(0, str(root / "tools"))
    from tip_store import TipStore
    with TipStore(root=root) as s:
        idx = _obs_index(s.obs.split("\n"))
        n = 0
        for t in s.tips.get("techniques") or []:
            if t.get("vetting") or t.get("vetting_route") or t.get("id") not in idx:
                continue
            t["vetting_route"] = {"kind": "channel_review_note", "ref": f"{OBS_REL}:{idx[t['id']]}",
                                  "channel": t.get("channel") or "（通道字段为空，见审读条目）",
                                  "note": "C217 2026-12-05 回填：该通道（博主深扒 / 旧账 / YouTube 等）逐帖审读写在观察记录（判断、查重、证据、去向），没有按 x-40 五项打分；审核记录以 ref 所指条目为准。"}
            n += 1
        if n:
            s._dirty = True
            s.commit()
    return n


def self_test():
    with tempfile.TemporaryDirectory() as d:
        r = Path(d); (r / "seeds").mkdir(); (r / "x_collection").mkdir()
        (r / OBS_REL).write_text("# obs\n## [tip_2] 审读\n- 判断：好\n", encoding="utf-8")
        tips = [{"id": "tip_1", "vetting": {"verdict": "keep"}},
                {"id": "tip_2"},
                {"id": "tip_3", "vetting_route": {"ref": f"{OBS_REL}:2"}}]
        (r / "seeds/all_tips.json").write_text(json.dumps({"techniques": tips}), encoding="utf-8")
        bad, unl, n, _ = check(r)
        errs = []
        if unl != ["tip_2"]: errs.append(f"未回填链接应只有 tip_2：{unl}")
        if not any("tip_3" in b for b in bad): errs.append("反例：ref 行里没有 tip_3 必须报")
        tips.append({"id": "tip_4"})
        (r / "seeds/all_tips.json").write_text(json.dumps({"techniques": tips}), encoding="utf-8")
        bad, _, _, _ = check(r)
        if not any("tip_4" in b for b in bad): errs.append("反例：完全没有审核记录的 tip_4 必须报")
        tips[0] = {"id": "tip_1", "vetting": {"verdict": "keep"}}; tips[2]["vetting_route"]["ref"] = f"{OBS_REL}:2"
        # M154 反例：在审读条目前插入一行后行号漂移，必须报；repoint 逻辑重指后放行
        (r / OBS_REL).write_text("# obs\n插入的一行\n## [tip_2] 审读\n- 判断：好\n", encoding="utf-8")
        tips[:] = [{"id": "tip_2", "vetting_route": {"ref": f"{OBS_REL}:2"}}]
        (r / "seeds/all_tips.json").write_text(json.dumps({"techniques": tips}), encoding="utf-8")
        bad, _, _, idx = check(r)
        if not any("tip_2" in b for b in bad): errs.append("反例：行号漂移必须报")
        tips[0]["vetting_route"]["ref"] = f"{OBS_REL}:{idx['tip_2']}"
        (r / "seeds/all_tips.json").write_text(json.dumps({"techniques": tips}), encoding="utf-8")
        bad, _, _, _ = check(r)
        if bad: errs.append(f"重指后应放行：{bad}")
        if errs:
            print("SELF-TEST FAIL"); [print("  " + e) for e in errs]; return 1
    print("SELF-TEST OK：有 vetting 放行；只有审读条目提示未回填；ref 对不上、完全无审核记录都报")
    return 0


def main(argv):
    if "--self-test" in argv:
        return self_test()
    if "--backfill" in argv:
        print(f"回填 vetting_route：{backfill()} 条")
    if "--repoint" in argv:
        sys.path.insert(0, str(ROOT / "tools"))
        from tip_store import TipStore
        with TipStore(root=ROOT) as s:
            fixed = s.repoint_vetting_routes()
            if fixed:
                s.commit()
        print(f"M154 重指 vetting_route 行号：{len(fixed)} 条" + (f"（{', '.join(fixed[:8])}…）" if fixed else ""))
    bad, unl, n, _ = check(ROOT)
    if bad:
        print(f"FAIL tip 审核记录：{n} 条 tip 里 {len(bad)} 条没有审核记录或链接对不上")
        for b in bad[:20]: print("  " + b)
        return 1
    print(f"OK tip 审核记录：{n} 条 tip 都有审核记录（vetting 或观察记录审读条目）；未回填链接 {len(unl)} 条" + (f"（{', '.join(unl[:8])}…）" if unl else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
