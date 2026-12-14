#!/usr/bin/env python3
"""证据等级栏核对（peer-compare 第 6 点，t545u，2026-11-28）。读 results/project_map/current/inventory.csv。

规则：总图里「规则」格和「后台守护层」格的每个条目必须有证据等级（写了 / 建好了 / 在运行 / 已有证据证明有效；不需守护 / 已废止 = —）；
等级用词只能是这四个；「已有证据证明有效」必须能在 governance/evidence_proofs.json 找到登记且证据文件真实存在；
别的格子的条目不得有等级（保持只增不改）。
命令：python3 tools/check_evidence_levels.py
"""
import csv, json, sys
from pathlib import Path
REPO = Path(__file__).resolve().parent.parent
INV = REPO / "results/project_map/current/inventory.csv"
PROOFS = REPO / "governance/evidence_proofs.json"
OK = {"写了", "建好了", "在运行", "已有证据证明有效", "—"}


def check(inv=INV, proofs=PROOFS, root=REPO):
    with open(inv, encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    if not rows or "evidence_level" not in rows[0]:
        return ["inventory.csv 没有 evidence_level 列（总图还没按新版重建）"], {}
    pr = json.loads(Path(proofs).read_text(encoding="utf-8"))["proofs"]
    problems, cnt = [], {}
    for r in rows:
        lv = r["evidence_level"]
        in_scope = r["layer"] in ("规则", "后台守护层")
        if in_scope and lv not in OK:
            problems.append("%s 缺证据等级或用词不对：%r" % (r["id"], lv))
        if not in_scope and lv:
            problems.append("%s 不在规则 / 后台守护层，不该有证据等级" % r["id"])
        if lv == "已有证据证明有效":
            blob = " ".join([r["id"], r["name"], r["source_file"], r["guard"]])
            hit = [p for p in pr if p["match"] in blob and (root / p["evidence_path"]).exists()]
            if not hit:
                problems.append("%s 标了「已有证据证明有效」但找不到登记的证据文件" % r["id"])
        if in_scope:
            cnt[lv] = cnt.get(lv, 0) + 1
    return problems, cnt


def main():
    pr, cnt = check()
    print("证据等级栏：%s；问题 %d" % (" ".join("%s=%d" % kv for kv in sorted(cnt.items())) or "无", len(pr)))
    for p in pr[:20]:
        print("  " + p)
    return 1 if pr else 0


if __name__ == "__main__":
    sys.exit(main())
