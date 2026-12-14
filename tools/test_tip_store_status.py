#!/usr/bin/env python3
"""M024 / M015 自测：tip_store 拒绝总账不认的状态；写入日志能抓住绕过 tip_store 的直写。
用临时目录，不碰真实 candidates.json。词表必须从 ledger.py 导入，不得在 tip_store 里另写一份。"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(REPO / "governance"))
import tip_store as ts  # noqa: E402
import check_tip_store_writes as chk  # noqa: E402
import ledger as L  # noqa: E402


def setup(tmp: Path):
    (tmp / "robust_candidates").mkdir()
    (tmp / "seeds").mkdir()
    (tmp / "x_collection").mkdir()
    (tmp / "locks").mkdir()
    (tmp / "governance").mkdir()
    (tmp / "robust_candidates" / "candidates.json").write_text(
        json.dumps({"updated_at": "t", "families": {}, "candidates": [
            {"id": "tip_1", "status": "待测", "name": "a"}
        ]}, ensure_ascii=False, indent=1) + "\n",
        encoding="utf-8",
    )
    (tmp / "seeds" / "all_tips.json").write_text(
        json.dumps({"updated_at": "t", "counts": {}, "techniques": [
            {"id": "tip_1", "channel": "A", "vetting": {"verdict": "keep"}}
        ]}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    (tmp / "x_collection" / "pending_daily_observation.md").write_text("# obs\n", encoding="utf-8")
    return ts.TipStore(root=tmp, lock_path=tmp / "locks" / "tips.lock")


def test_vocab_is_imported_not_copied():
    src = (HERE / "tip_store.py").read_text(encoding="utf-8")
    assert "CANDIDATE_ALLOWED_STATUSES" in src
    assert "importlib.util" in src
    # 不得在 tip_store 里再维护一份词表
    assert "CANDIDATE_PRETEST_STATUSES = " not in src
    assert "CANDIDATE_TESTED_STATUSES = " not in src
    assert ts.allowed_candidate_statuses() == L.CANDIDATE_ALLOWED_STATUSES


def test_add_rejects_illegal_accepts_legal():
    tmp = Path(tempfile.mkdtemp())
    with setup(tmp) as store:
        try:
            store.add_candidates([{"id": "tip_2", "status": "待议（SH1 第七类预警，阈值需用户批）"}])
            raise AssertionError("should have rejected")
        except ts.TipStoreError as e:
            assert "待议" in str(e)
        store.add_candidates([{"id": "tip_2", "status": "待测", "note": "SH1 第七类阈值草案，12/11 C78 交批"}])
        store.add_candidates([{"id": "tip_3", "status": "不适用"}])
        store.commit()
    data = json.loads((tmp / "robust_candidates" / "candidates.json").read_text())
    assert {c["id"] for c in data["candidates"]} >= {"tip_1", "tip_2", "tip_3"}


def test_set_status_rejects_and_accepts():
    tmp = Path(tempfile.mkdtemp())
    with setup(tmp) as store:
        try:
            store.set_candidate_status("tip_1", "观察（基础设施，不是策略）")
            raise AssertionError("should have rejected")
        except ts.TipStoreError:
            pass
        store.set_candidate_status("tip_1", "不适用", note="基础设施，不是策略")
        store.commit()
    data = json.loads((tmp / "robust_candidates" / "candidates.json").read_text())
    assert data["candidates"][0]["status"] == "不适用"
    assert "基础设施" in data["candidates"][0]["note"]


def test_commit_rejects_in_memory_mutation():
    tmp = Path(tempfile.mkdtemp())
    with setup(tmp) as store:
        store.cand["candidates"][0]["status"] = "待议（多写了几个字）"
        store._dirty = True
        try:
            store.commit()
            raise AssertionError("should have rejected")
        except ts.TipStoreError as e:
            assert "待议" in str(e)


def test_write_log_catches_bypass():
    tmp = Path(tempfile.mkdtemp())
    with setup(tmp) as store:
        store.add_candidates([{"id": "tip_9", "status": "待测"}])
        store.commit()
    r = chk.check(tmp)
    assert r["ok"], r
    # 绕过 tip_store 直写
    p = tmp / "robust_candidates" / "candidates.json"
    data = json.loads(p.read_text())
    data["candidates"].append({"id": "tip_10", "status": "待测"})
    p.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    r = chk.check(tmp)
    assert not r["ok"], r
    assert any("对不上" in x or "绕过" in x for x in r["problems"])


def test_illegal_status_on_disk_is_caught():
    tmp = Path(tempfile.mkdtemp())
    with setup(tmp) as store:
        store.commit()  # not dirty, no log yet — first write a legal change
        store.set_candidate_status("tip_1", "待测")
        store.commit()
    p = tmp / "robust_candidates" / "candidates.json"
    data = json.loads(p.read_text())
    data["candidates"][0]["status"] = "待议（SH1）"
    p.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    # also the sha won't match, but illegal status should be reported
    r = chk.check(tmp)
    assert not r["ok"]
    assert any("不认的状态" in x for x in r["problems"])


def test_missing_log_fails():
    tmp = Path(tempfile.mkdtemp())
    setup(tmp)  # files exist, no log, don't even need the context
    r = chk.check(tmp)
    assert not r["ok"]
    assert any("写入日志" in x for x in r["problems"])


def test_commit_requires_high_ids_in_candidates():
    """M001：all_tips id>=640 必须同时出现在 candidates，否则 commit 拒绝。"""
    with tempfile.TemporaryDirectory() as d:
        store = setup(Path(d))
        with store:
            store.add_techniques([{"id": "tip_700", "channel": "A", "vetting": {"verdict": "reject"}}])
            try:
                store.commit()
                raise AssertionError("should have refused")
            except ts.TipStoreError as e:
                assert "missing from candidates" in str(e), e
            store.add_candidates([{"id": "tip_700", "status": "审核淘汰", "name": "x"}])
            store.commit()
        ids = {c["id"] for c in json.loads((Path(d)/"robust_candidates/candidates.json").read_text())["candidates"]}
        assert "tip_700" in ids


def test_insert_observation_requires_tip_in_heading():
    """M014：想法条目标题必须带 tip_NNN。"""
    with tempfile.TemporaryDirectory() as d:
        store = setup(Path(d))
        with store:
            try:
                store.insert_observation("## 2026-11-28 用户转帖 Foo\n- 一段正文\n")
                raise AssertionError("should have refused")
            except ts.TipStoreError as e:
                assert "tip_NNN" in str(e), e
            ok = store.insert_observation("## [tip_700] 2026-11-28 用户转帖 Foo\n- 一段正文\n")
            assert ok
            store.add_techniques([{"id": "tip_700", "channel": "A"}])
            store.add_candidates([{"id": "tip_700", "status": "待测", "name": "x"}])
            store.commit()
        assert "[tip_700]" in (Path(d)/"x_collection/pending_daily_observation.md").read_text()


def main():
    test_vocab_is_imported_not_copied()
    test_add_rejects_illegal_accepts_legal()
    test_set_status_rejects_and_accepts()
    test_commit_rejects_in_memory_mutation()
    test_write_log_catches_bypass()
    test_illegal_status_on_disk_is_caught()
    test_missing_log_fails()
    test_commit_requires_high_ids_in_candidates()
    test_insert_observation_requires_tip_in_heading()
    print("PASS test_tip_store_status: 9 组（原 7 + M001 高号必须成对 + M014 观察项标题须有编号）")


if __name__ == "__main__":
    main()
