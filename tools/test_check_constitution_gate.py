"""t955u 宪法准入硬闸测试：python3 -m pytest -q tools/test_check_constitution_gate.py
只在临时目录里造坏例，不改真宪法、真效果表、真候选池。"""
from __future__ import annotations
import json, shutil, subprocess, sys, tempfile
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools")); sys.path.insert(0, str(REPO / "tools" / "constitution_version"))
import check_constitution_gate as G  # noqa: E402
import check_constitution_in_effect as CE  # noqa: E402

BAD_LINE = "9999. **tip_9999**（主规则；只在 S1 用；待组合测试，不占资金）"


def real_ctx():
    return G.Ctx()


def copy_repo_bits(td: Path) -> Path:
    """把两部最新宪法、效果表、候选池复制到临时仓库。"""
    (td / "constitution").mkdir(); (td / "governance").mkdir()
    for doc in G.DOCS:
        p = CE.latest(doc); shutil.copy(p, td / "constitution" / p.name)
    shutil.copy(REPO / "governance/constitution_effect_map.json", td / "governance/constitution_effect_map.json")
    shutil.copytree(REPO / G.POOL_DIR_REL, td / G.POOL_DIR_REL)
    return td


def insert_into_situational(text: str, line: str) -> str:
    out, done = [], False
    for l in text.split("\n"):
        out.append(l)
        if not done and l.startswith("## 情境工具（"):
            out += ["", line]; done = True
    assert done
    return "\n".join(out)


# ---------------------------------------------------------------- 1. 现行两部宪法通过
def test_current_constitutions_pass_gate():
    bad, stats = G.check_all(real_ctx())
    assert bad == [], bad[:10]
    for doc in G.DOCS:
        assert stats[doc]["rules"] == stats[doc]["A"], stats


def test_cli_nightly_exit_zero():
    r = subprocess.run([sys.executable, str(REPO / "tools/check_constitution_gate.py")], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout[-2000:]


# ---------------------------------------------------------------- 2. 插入 B 条款 / 待组合测试 / 未接下单代码 → 拒绝
@pytest.mark.parametrize("line", [
    BAD_LINE,
    "9998. **W99_X**（只在 S2 用；未接下单代码，先放着）",
    "9997. **W98_Y**（只在 S3 用；已登记，暂不分配资金）",
])
def test_draft_with_untested_rule_is_blocked(tmp_path, line):
    for doc in G.DOCS:
        text = insert_into_situational(CE.latest(doc).read_text(encoding="utf-8"), line)
        bad, _ = G.check_draft(doc, text, real_ctx())
        assert any(x.startswith("G3") for x in bad), (doc, bad[:3])
        f = tmp_path / f"{doc}.md"; f.write_text(text, encoding="utf-8")
        r = subprocess.run([sys.executable, str(REPO / "tools/check_constitution_gate.py"), "--file", str(f), "--doc", doc], capture_output=True, text=True)
        assert r.returncode != 0 and "G3" in r.stdout, r.stdout[-800:]


def test_nightly_blocks_inserted_rule_in_latest_file():
    with tempfile.TemporaryDirectory() as d:
        td = copy_repo_bits(Path(d))
        p = CE.latest("交易宪法", td / "constitution")
        p.write_text(insert_into_situational(p.read_text(encoding="utf-8"), BAD_LINE), encoding="utf-8")
        bad, _ = G.check_all(G.Ctx(repo=td), td / "constitution")
        assert any(x.startswith("G3 交易宪法") for x in bad), bad[:5]


def test_unmapped_new_clause_without_marker_fails_nightly_but_only_warns_in_draft():
    line = "9996. **登记：** 新条款必须先登效果表 A 再写。"
    text = insert_into_situational(CE.latest("交易宪法").read_text(encoding="utf-8"), line)
    bad, warn = G.check_draft("交易宪法", text, real_ctx())
    assert bad == [] and any(x.startswith("G2") for x in warn)
    with tempfile.TemporaryDirectory() as d:
        td = copy_repo_bits(Path(d)); p = CE.latest("交易宪法", td / "constitution"); p.write_text(text, encoding="utf-8")
        bad, _ = G.check_all(G.Ctx(repo=td), td / "constitution")
        assert any(x.startswith("G2 交易宪法") for x in bad), bad[:5]


def test_effect_map_with_B_status_is_blocked():
    with tempfile.TemporaryDirectory() as d:
        td = copy_repo_bits(Path(d))
        mp = json.loads((td / "governance/constitution_effect_map.json").read_text(encoding="utf-8"))
        rid = next(iter(mp["docs"]["动量线宪法"]["rules"]))
        mp["docs"]["动量线宪法"]["rules"][rid]["status"] = "B"
        (td / "governance/constitution_effect_map.json").write_text(json.dumps(mp, ensure_ascii=False), encoding="utf-8")
        bad, _ = G.check_all(G.Ctx(repo=td), td / "constitution")
        assert any(x.startswith(f"G1 动量线宪法 {rid}") for x in bad), bad[:5]
        bad2, _ = G.check_draft("动量线宪法", CE.latest("动量线宪法").read_text(encoding="utf-8"), G.Ctx(repo=td))
        assert any(x.startswith("G1") for x in bad2)


def test_readding_pool_text_is_blocked_unless_promoted():
    ctx = real_ctx()
    doc = "交易宪法"
    rid, r = next((k, v) for k, v in ctx.pool_rules(doc).items() if v["units"][0].startswith("情境工具"))
    line = next(iter(r["units_text"].values()))["line"]
    # 去掉字样也拦（G4：原文哈希相同才拦，所以只测原文）
    text = insert_into_situational(CE.latest(doc).read_text(encoding="utf-8"), line)
    bad, _ = G.check_draft(doc, text, ctx)
    assert any(x.startswith(("G3", "G4")) for x in bad), bad[:3]
    # 只有 G4 视角：放行表里放行字样后，仍因候选池原文被拦
    h = r["units"][0].rsplit("@", 1)[1]
    ctx.allow.setdefault("docs", {}).setdefault(doc, {})[h] = {"rule": "R01", "why": "test", "approved_by": "t955u"}
    bad, _ = G.check_draft(doc, text, ctx)
    assert any(x.startswith("G4") for x in bad), bad[:3]
    # promoted 三证据齐 → 不再 G4
    ctx.pool["docs"][doc]["rules"][rid]["promoted"] = {"combo_test": "tools/check_constitution_gate.py", "code": "tools/check_constitution_gate.py:1",
                                                       "adversarial": "tools/check_constitution_gate.py"}
    bad, _ = G.check_draft(doc, text, ctx)
    assert not any(x.startswith("G4") for x in bad), bad[:3]


# ---------------------------------------------------------------- 3. 对账 old = kept + pool（差额 0）
def test_reconciliation_exact():
    pool = real_ctx().pool
    tot = {"old": 0, "kept": 0, "moved": 0}
    for doc in G.DOCS:
        rec = pool["docs"][doc]["reconciliation"]
        assert rec["old_rules"] == rec["kept_rules"] + rec["moved_rules"] and rec["diff"] == 0
        assert rec["old_units"] == rec["kept_units"] + rec["moved_units"]
        assert len(pool["docs"][doc]["rules"]) == rec["moved_rules"]
        assert set(rec["old_rule_ids"]) == set(rec["kept_rule_ids"]) | set(pool["docs"][doc]["rules"])
        assert not set(rec["kept_rule_ids"]) & set(pool["docs"][doc]["rules"])
        tot["old"] += rec["old_rules"]; tot["kept"] += rec["kept_rules"]; tot["moved"] += rec["moved_rules"]
    assert tot["moved"] == 1721, tot  # 用户 t955u 点名的 1,721 条
    assert tot["old"] == tot["kept"] + tot["moved"]


def test_pool_text_is_byte_identical_to_source_lines():
    pool = real_ctx().pool
    for doc in G.DOCS:
        d = pool["docs"][doc]; src = (REPO / d["source_file"]).read_bytes()
        import hashlib
        assert hashlib.sha256(src).hexdigest() == d["source_sha256"]
        lines = src.decode("utf-8").split("\n")
        md = set((REPO / G.POOL_DIR_REL / d["pool_md"]).read_text(encoding="utf-8").split("\n"))
        for rid, r in d["rules"].items():
            for u, ut in r["units_text"].items():
                assert lines[ut["line_no"] - 1] == ut["line"], (doc, rid, u)
                assert ut["line"] in md, (doc, rid, u)
                assert CE._h(CE._norm(ut["line"])) == u.rsplit("@", 1)[1], (doc, rid, u)


def test_reconciliation_detects_lost_rule():
    with tempfile.TemporaryDirectory() as d:
        td = copy_repo_bits(Path(d))
        pj = td / G.POOL_DIR_REL / "candidate_pool.json"; pool = json.loads(pj.read_text(encoding="utf-8"))
        rid = next(iter(pool["docs"]["交易宪法"]["rules"])); del pool["docs"]["交易宪法"]["rules"][rid]
        pj.write_text(json.dumps(pool, ensure_ascii=False), encoding="utf-8")
        bad, _ = G.check_all(G.Ctx(repo=td), td / "constitution")
        assert any("G5 交易宪法" in x and "丢了" in x for x in bad), bad[:5]


def test_allowlist_requires_approval_id():
    ctx = real_ctx()
    ctx.allow["docs"]["交易宪法"]["deadbeef"] = {"rule": "R01", "why": "x", "approved_by": ""}
    assert any("deadbeef" in x for x in G.allowlist_problems(ctx))


# ---------------------------------------------------------------- 4. alloc.py commit 提交前硬闸（退出码 8）
def test_alloc_commit_refuses_untested_rule():
    import alloc
    with tempfile.TemporaryDirectory() as d:
        cd = Path(d) / "constitution"; cd.mkdir()
        (cd / "交易宪法 v1.0.md").write_text("# 交易宪法 v1.0\n\n## 绝对盈利目标\n1. 每个时期必须绝对盈利。\n", encoding="utf-8")
        now = datetime(2026, 12, 11, 12, 0, tzinfo=ZoneInfo("America/Toronto"))
        o = alloc.reserve(cd, "交易宪法", "t955u-test", now=now)
        src = Path(d) / "draft.md"
        src.write_text("# 交易宪法 v1.1\n\n## 绝对盈利目标\n1. 每个时期必须绝对盈利。\n\n## 情境工具（新增）\n1. **W77_T**：只在 S1 用；待组合测试，不占资金。\n", encoding="utf-8")
        with pytest.raises(alloc.AllocError) as e:
            alloc.commit(cd, Path(o["path"]), src, "t955u-test", now=now)
        assert e.value.code == alloc.CONSTITUTION_GATE_EXIT == 8, str(e.value)
        assert Path(o["path"]).stat().st_size == 0  # 占位文件保留、没写进去
