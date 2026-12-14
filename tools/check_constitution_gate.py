#!/usr/bin/env python3
"""宪法准入硬闸（t955u，2026-12-11：「以后没做完组合测试、没接进下单代码的规则，一律不准写进宪法，全部留在候选池」）。

两部宪法（《交易宪法》《动量线宪法》）只准放效果表 governance/constitution_effect_map.json 里状态 A 的规则
（已接进模拟盘在跑的代码，逐行有代码位置）。没做完组合测试、没接进下单代码的规则一律放候选池
governance/candidate_pool/（candidate_pool.json 结构化全文 + <宪法>_候选池.md 原文）。

切分口径与 tools/check_constitution_in_effect.py extract() 完全相同（条款单元 = 小节简称#序号@文本哈希）。

夜检（全量，退出码 1 = 有违规）：
  G1 效果表里两部宪法每条规则状态都必须是 A；B / C（待组合测试、应接未接、接不上）→ 违规，须移进候选池。
  G2 最新宪法每个条款单元的文本哈希都必须属于效果表里某条 A 规则；对不上 → 违规（新条款没登 A，或条文改了没重核）。
  G3 条款单元带「待组合测试 / 不占资金 / 未接下单代码 …」字样 → 违规，除非该单元哈希登记在
     governance/candidate_pool/gate_allowlist.json（每条要写 rule、why、approved_by 消息编号；t955u 时只登记了原有 A 管理条款）。
  G4 条款单元与候选池里某条移出原文相同（哈希相同），而候选池该条没有 promoted（组合测试报告 / 代码位置 / 反方复核 三个路径都存在）→ 违规。
  G5 候选池对账：每部宪法 原规则数 = 保留 A 数 + 移入候选池数（差额 0）；原规则 id 集合 = 保留 ∪ 候选池、互不重叠；
     条款单元同样对账；候选池 md 逐行包含每条移出单元原文；候选池规则状态都不是 A（A 不该在池里）。
  G6 promoted 条目的三个证据路径必须都存在。

草稿模式（tools/constitution_version/alloc.py commit 提交前调用；--file X.md --doc 交易宪法）：
  对草稿跑 G1、G3、G4；G2 里对不上效果表的新单元只提示（提交后夜检 G2 + check_constitution_in_effect 会拦），
  带违规字样或与候选池原文相同的新单元直接拒绝。

只读；不改宪法、不改效果表、不碰下单 / 仓位 / 资金。
用法：
  python3 tools/check_constitution_gate.py                     # 夜检
  python3 tools/check_constitution_gate.py --json
  python3 tools/check_constitution_gate.py --file 草稿.md --doc 交易宪法
  python3 tools/check_constitution_gate.py --self-test
测试：python3 -m pytest -q tools/test_check_constitution_gate.py
"""
from __future__ import annotations
import argparse, json, re, sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))
import check_constitution_in_effect as CE  # noqa: E402

DOCS = ("交易宪法", "动量线宪法")
POOL_DIR_REL = "governance/candidate_pool"
# 没做完组合测试 / 没接进下单代码的标志字样（t955u）
MARKERS = re.compile(r"待组合测试|不占资金|未接下单代码|没接进下单代码|未接进下单代码|还没接下单|未接模拟盘|暂不分配资金|只登记，?不交易|待你批准后接")


def _h(key: str) -> str:
    return key.rsplit("@", 1)[-1]


def load_json(p: Path, default=None):
    if not p.is_file():
        return default
    return json.loads(p.read_text(encoding="utf-8"))


class Ctx:
    def __init__(self, repo: Path = REPO, map_path: Path | None = None, pool_dir: Path | None = None):
        self.repo = repo
        self.map = load_json(map_path or repo / "governance/constitution_effect_map.json", {}) or {}
        self.pool_dir = pool_dir or repo / POOL_DIR_REL
        self.pool = load_json(self.pool_dir / "candidate_pool.json", {}) or {}
        self.allow = load_json(self.pool_dir / "gate_allowlist.json", {}) or {}

    def rules(self, doc):
        return ((self.map.get("docs") or {}).get(doc) or {}).get("rules") or {}

    def a_hashes(self, doc) -> dict:
        out = {}
        for rid, r in self.rules(doc).items():
            if r.get("status") == "A":
                for u in r.get("units") or []:
                    out.setdefault(_h(u), rid)
        return out

    def pool_rules(self, doc) -> dict:
        return ((self.pool.get("docs") or {}).get(doc) or {}).get("rules") or {}

    def pool_hashes(self, doc) -> dict:
        out = {}
        for rid, r in self.pool_rules(doc).items():
            for u in r.get("units") or []:
                out.setdefault(_h(u), rid)
        return out

    def allowed(self, doc) -> dict:
        return ((self.allow.get("docs") or {}).get(doc) or {})


def promoted_ok(repo: Path, r: dict) -> tuple[bool, list]:
    p = r.get("promoted") or {}
    miss = [k for k in ("combo_test", "code", "adversarial") if not p.get(k) or not (repo / str(p[k]).split(":")[0]).exists()]
    return (bool(p) and not miss), miss


def g1_map_status(ctx: Ctx, doc: str) -> list[str]:
    out = []
    for rid, r in ctx.rules(doc).items():
        if r.get("status") != "A":
            out.append(f"G1 {doc} {rid}：效果表状态 {r.get('status')!r} 不是 A（没做完组合测试 / 没接进下单代码）——t955u：不准留在宪法，移进候选池 {POOL_DIR_REL}/")
    return out


def unit_problems(ctx: Ctx, doc: str, text: str, draft: bool) -> tuple[list[str], list[str]]:
    """返回 (违规, 提示)。"""
    bad, warn = [], []
    units = {k: v for k, v in CE.extract(doc, text).items() if not k.startswith("Y:")}
    ah, ph, allow = ctx.a_hashes(doc), ctx.pool_hashes(doc), ctx.allowed(doc)
    pr = ctx.pool_rules(doc)
    for k, t in units.items():
        h = _h(k)
        if MARKERS.search(t) and h not in allow:
            bad.append(f"G3 {doc} {k}：条款带「{MARKERS.search(t).group(0)}」字样（未完成组合测试 / 未接下单代码），t955u 不准写进宪法，改写进候选池：{t[:60]}")
            continue
        if h in ph and h not in ah:
            ok, miss = promoted_ok(ctx.repo, pr.get(ph[h], {}))
            if not ok:
                bad.append(f"G4 {doc} {k}：与候选池 {ph[h]} 的移出原文相同，但候选池该条没有完整 promoted（缺 {'、'.join(miss) or 'promoted'}），不准写回宪法：{t[:60]}")
                continue
        if h not in ah:
            msg = f"G2 {doc} {k}：条款没有对应的效果表 A 规则（新条款要先登 A 并逐行写代码位置，否则进候选池）：{t[:60]}"
            (warn if draft else bad).append(msg)
    return bad, warn


def g5_reconcile(ctx: Ctx, doc: str) -> list[str]:
    out = []
    d = (ctx.pool.get("docs") or {}).get(doc)
    if not d:
        return [f"G5 {doc}：候选池 {POOL_DIR_REL}/candidate_pool.json 里没有这部宪法的对账段"]
    rec = d.get("reconciliation") or {}
    old_ids = set(rec.get("old_rule_ids") or [])
    kept_ids = set(rec.get("kept_rule_ids") or [])
    pool_ids = set(ctx.pool_rules(doc))
    if len(old_ids) != rec.get("old_rules"):
        out.append(f"G5 {doc}：old_rule_ids {len(old_ids)} ≠ old_rules {rec.get('old_rules')}")
    if kept_ids & pool_ids:
        out.append(f"G5 {doc}：保留与候选池重叠：{sorted(kept_ids & pool_ids)[:5]}")
    if old_ids != kept_ids | pool_ids:
        lost = sorted(old_ids - kept_ids - pool_ids); extra = sorted((kept_ids | pool_ids) - old_ids)
        if lost:
            out.append(f"G5 {doc}：原规则没进宪法也没进候选池（丢了）：{lost[:8]}")
        if extra and not set(extra) <= set(rec.get("new_rule_ids") or []):
            out.append(f"G5 {doc}：出现原表没有、也没登记为新增的规则：{sorted(set(extra) - set(rec.get('new_rule_ids') or []))[:8]}")
    if rec.get("old_rules") != rec.get("kept_rules", -1) + rec.get("moved_rules", -1) or rec.get("moved_rules") != len(pool_ids):
        out.append(f"G5 {doc}：规则对账不平：原 {rec.get('old_rules')} ≠ 保留 {rec.get('kept_rules')} + 移入 {rec.get('moved_rules')}（候选池实有 {len(pool_ids)}）")
    if rec.get("old_units") != rec.get("kept_units", -1) + rec.get("moved_units", -1):
        out.append(f"G5 {doc}：条款单元对账不平：原 {rec.get('old_units')} ≠ 保留 {rec.get('kept_units')} + 移入 {rec.get('moved_units')}")
    md = ctx.pool_dir / str(d.get("pool_md") or f"{doc}_候选池.md")
    md_lines = set(md.read_text(encoding="utf-8").splitlines()) if md.is_file() else set()
    if not md_lines:
        out.append(f"G5 {doc}：候选池原文 {md} 不存在或为空")
    n_units = 0
    for rid, r in ctx.pool_rules(doc).items():
        if r.get("status") == "A":
            out.append(f"G5 {doc} {rid}：状态 A 的规则不该在候选池（A 留宪法）")
        ut = r.get("units_text") or {}
        for u in r.get("units") or []:
            n_units += 1
            line = (ut.get(u) or {}).get("line")
            if line is None:
                out.append(f"G5 {doc} {rid}：单元 {u} 没有原文"); continue
            if md_lines and line not in md_lines:
                out.append(f"G5 {doc} {rid}：单元 {u} 的原文不在候选池 md 里")
        if r.get("promoted"):
            ok, miss = promoted_ok(ctx.repo, r)
            if not ok:
                out.append(f"G6 {doc} {rid}：promoted 证据缺 {'、'.join(miss)}")
    if n_units != rec.get("moved_units"):
        out.append(f"G5 {doc}：候选池单元实数 {n_units} ≠ 对账 moved_units {rec.get('moved_units')}")
    return out


def allowlist_problems(ctx: Ctx) -> list[str]:
    out = []
    for doc, items in (ctx.allow.get("docs") or {}).items():
        for h, e in items.items():
            if not re.match(r"^t\d+u|^t\d+s\d+", str(e.get("approved_by") or "")) or not e.get("rule") or not e.get("why"):
                out.append(f"G3 {doc} 放行表 {h}：缺 rule / why / approved_by（用户消息编号），不认")
            elif ctx.rules(doc).get(e["rule"], {}).get("status") != "A":
                out.append(f"G3 {doc} 放行表 {h}：登记的规则 {e['rule']} 在效果表里不是 A")
    return out


def check_all(ctx: Ctx, const_dir: Path | None = None) -> tuple[list[str], dict]:
    const_dir = const_dir or ctx.repo / "constitution"
    bad, stats = [], {}
    bad += allowlist_problems(ctx)
    for doc in DOCS:
        p = CE.latest(doc, const_dir)
        bad += g1_map_status(ctx, doc)
        b, _ = unit_problems(ctx, doc, p.read_text(encoding="utf-8"), draft=False)
        bad += b
        bad += g5_reconcile(ctx, doc)
        rs = ctx.rules(doc)
        stats[doc] = {"file": p.name, "rules": len(rs), "A": sum(1 for r in rs.values() if r.get("status") == "A"),
                      "candidate_pool": len(ctx.pool_rules(doc))}
    return bad, stats


def check_draft(doc: str, text: str, ctx: Ctx | None = None) -> tuple[list[str], list[str]]:
    """草稿模式：alloc.py commit 提交前调用。返回 (违规, 提示)。"""
    ctx = ctx or Ctx()
    if doc not in DOCS:
        return [], []
    bad = g1_map_status(ctx, doc) + allowlist_problems(ctx)
    b, w = unit_problems(ctx, doc, text, draft=True)
    return bad + b, w


def self_test() -> int:
    import subprocess
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", str(Path(__file__).with_name("test_check_constitution_gate.py"))],
                       capture_output=True, text=True)
    print(r.stdout.strip()[-800:])
    if r.returncode:
        print(r.stderr.strip()[-800:]); print("SELF-TEST FAIL check_constitution_gate"); return 1
    print("SELF-TEST OK check_constitution_gate"); return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--file"); ap.add_argument("--doc", choices=list(DOCS)); ap.add_argument("--json", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args(argv)
    if a.self_test:
        return self_test()
    if a.file:
        if not a.doc:
            print("--file 需要 --doc", file=sys.stderr); return 2
        bad, warn = check_draft(a.doc, Path(a.file).read_text(encoding="utf-8"))
        for x in warn[:20]:
            print("  提示 " + x)
        if bad:
            print(f"FAIL 宪法准入硬闸（t955u，草稿 {a.file}）：{len(bad)} 条违规")
            for x in bad[:60]:
                print("  " + x)
            return 1
        print(f"OK 宪法准入硬闸（t955u，草稿 {a.file}）：没有未完成组合测试 / 未接下单代码的条款；提示 {len(warn)} 条")
        return 0
    bad, stats = check_all(Ctx())
    if a.json:
        print(json.dumps({"ok": not bad, "stats": stats, "violations": bad}, ensure_ascii=False, indent=1))
    else:
        for doc, s in stats.items():
            print(f"{doc}（{s['file']}）：效果表 {s['rules']} 条，A {s['A']}；候选池 {s['candidate_pool']} 条")
        if bad:
            print(f"FAIL 宪法准入硬闸（t955u）：{len(bad)} 条违规")
            for x in bad[:60]:
                print("  " + x)
        else:
            print("OK 宪法准入硬闸（t955u）：两部宪法只含效果表 A 规则；候选池对账差额 0")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
