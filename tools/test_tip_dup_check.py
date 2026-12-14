#!/usr/bin/env python3
"""tip_dup_check.py / TipStore 软查重 的离线自测（t571u）。全部用临时目录，不碰真实 tip 库。"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import tip_dup_check as tdc
import tip_store as ts


def write_mini(root: Path, techniques, candidates=None, obs="", sit_lines=None, constitutions=None):
    (root / "robust_candidates").mkdir(parents=True, exist_ok=True)
    (root / "seeds").mkdir(parents=True, exist_ok=True)
    (root / "x_collection").mkdir(parents=True, exist_ok=True)
    (root / "governance").mkdir(parents=True, exist_ok=True)
    (root / "constitution").mkdir(parents=True, exist_ok=True)
    (root / "locks").mkdir(parents=True, exist_ok=True)
    (root / "seeds" / "all_tips.json").write_text(
        json.dumps({"updated_at": "t", "counts": {}, "techniques": techniques}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8")
    (root / "robust_candidates" / "candidates.json").write_text(
        json.dumps({"updated_at": "t", "families": {}, "candidates": candidates or techniques}, ensure_ascii=False, indent=1) + "\n",
        encoding="utf-8")
    (root / "x_collection" / "pending_daily_observation.md").write_text(obs or "# obs\n", encoding="utf-8")
    sit = root / "governance" / "situational_tools.jsonl"
    sit.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in (sit_lines or [])) + ("\n" if sit_lines else ""), encoding="utf-8")
    for name, text in (constitutions or {}).items():
        (root / "constitution" / name).write_text(text, encoding="utf-8")
    return root


def main():
    # 1 分数：几乎相同的洗盘反转 > 无关的均线方法；点名 tip id 会加分但不瞎抬
    s_same = tdc.score_pair(
        "1ChartMaster：30 分钟洗盘反转只在周线关键位做",
        "放量急跌出低点后，第一根收阳 30 分钟 K 线的高点被突破即做多，止损放在洗盘低点下方，只在周线关键位附近做",
        "30 分钟洗盘反转：放量急跌后突破第一根阳线高点",
        "放量急跌洗盘后，突破第一根收阳 30 分钟 K 线高点做多，止损在洗盘低点下",
    )
    s_diff = tdc.score_pair(
        "1ChartMaster：30 分钟洗盘反转只在周线关键位做",
        "放量急跌出低点后，第一根收阳 30 分钟 K 线的高点被突破即做多，止损放在洗盘低点下方",
        "Connors RSI 2 均值回归：RSI(2) 低于 5 收盘次日开盘买，持有 3 天",
        "只在 SPY 上，RSI2 超卖后买，持有三天或收盘重新站上 10 日均线",
    )
    assert s_same > 0.45 and s_same > s_diff + 0.30, (s_same, s_diff)

    # 2 语料检索：能命中 all_tips、观察库、宪法章节、情境工具库
    root = Path(tempfile.mkdtemp())
    techs = [
        {"id": "tip_10", "name": "RSI2 超卖买入 SPY，持有 3 天", "summary_zh": "Connors RSI(2) 低于 5 买",
         "entry": "RSI(2)<5 次日开盘买", "exit": "持有 3 天", "collected_on": "2026-11-20", "note": ""},
        {"id": "tip_20", "name": "30 分钟洗盘反转：放量急跌后突破第一根阳线高点", "summary_zh": "洗盘低点下止损",
         "entry": "放量急跌出低点，突破第一根收阳 30 分钟 K 高点做多", "exit": "止损在洗盘低点下",
         "collected_on": "2026-11-28", "note": ""},
    ]
    obs = "# obs\n\n## 2026-11-28 作者：30 分钟洗盘反转（无统计）→ 分钟组\n规则同 tip_20。\n"
    sit = [{"tip": "tip_10", "family_rep": "RSI2 超卖", "starting_point": "Connors RSI(2) 低于 5 买入", "regime_tag": "震荡"}]
    constitutions = {"动量线宪法 v2.1.md": "# 动量线宪法 v2.1\n\n## O1 52 周新高再按 12-1 取前 5%\n已经测过，不采纳。\n"}
    write_mini(root, techs, obs=obs, sit_lines=sit, constitutions=constitutions)
    corpus = tdc.load_corpus(root)
    sources = {d.source for d in corpus}
    assert "all_tips.json" in sources and "pending_daily_observation.md" in sources, sources
    assert "动量线宪法" in sources and "situational_tools.jsonl" in sources, sources
    hits = tdc.search_idea("30 分钟洗盘反转 放量急跌 阳线高点", "止损在洗盘低点下", corpus=corpus, top=5)
    assert hits and hits[0]["id"] in {"tip_20"} and hits[0]["score"] >= 0.3, hits
    note = tdc.format_dup_check_note(hits)
    assert note.startswith("dup_check: top match tip_20 score="), note

    # 3 夜检：当天新 tip 高相似且无标注 → 进 flags；有 variant_of/dup_check → 不进；11/29 起才硬失败
    techs2 = [
        {"id": "tip_20", "name": "30 分钟洗盘反转：放量急跌后突破第一根阳线高点",
         "summary_zh": "放量急跌出低点，突破第一根收阳 30 分钟 K 高点做多，止损在洗盘低点下",
         "entry": "放量急跌出低点，突破第一根收阳 30 分钟 K 高点做多", "exit": "止损在洗盘低点下",
         "collected_on": "2026-11-28", "note": ""},
        {"id": "tip_21", "name": "30 分钟洗盘反转只在周线关键位附近做",
         "summary_zh": "同 tip_20 的洗盘反转，只是先看周线关键位再做。放量急跌后突破第一根收阳 30 分钟 K 高点做多，止损在洗盘低点下",
         "entry": "先看周线关键位，再按洗盘反转做多，突破第一根收阳 30 分钟 K 高点", "exit": "止损在洗盘低点下",
         "collected_on": "2026-11-29", "note": ""},
        {"id": "tip_22", "name": "30 分钟洗盘反转加量能过滤",
         "summary_zh": "同 tip_20 的洗盘反转，另加成交量过滤。放量急跌后突破第一根收阳 30 分钟 K 高点做多，止损在洗盘低点下",
         "entry": "放量急跌后突破第一根收阳 30 分钟 K 高点做多，要求洗盘量为 20 日均量 2 倍", "exit": "止损在洗盘低点下",
         "collected_on": "2026-11-29", "note": "dup_check: top match tip_20 score=0.80"},
    ]
    write_mini(root, techs2)
    flags = tdc.nightly_flags("2026-11-29", root=root, threshold=0.35)
    ids = {f["id"] for f in flags}
    assert "tip_21" in ids and "tip_22" not in ids, flags

    # 4 标注识别
    assert not tdc.has_dup_annotation({"note": "对照 tip_20，同族"})
    assert tdc.has_dup_annotation({"note": "dup_check: top match tip_20 score=0.80"})
    assert tdc.has_dup_annotation({"variant_of": "tip_20"})

    # 5 TipStore：标题完全相同拒绝；高相似只警告可写入；无标题不误拦
    tmp = Path(tempfile.mkdtemp())
    write_mini(tmp, [{"id": "tip_1", "name": "RSI2 超卖买入 SPY，持有 3 天", "summary_zh": "Connors",
                       "collected_on": "2026-11-01", "channel": "A", "vetting": {"verdict": "keep"}}],
               candidates=[{"id": "tip_1", "status": "待测", "name": "RSI2 超卖买入 SPY，持有 3 天"}])
    with ts.TipStore(root=tmp, lock_path=tmp / "locks" / "tips.lock") as store:
        try:
            store.add_candidates([{"id": "tip_2", "status": "待测", "name": "RSI2 超卖买入 SPY，持有 3 天"}])
            raise AssertionError("exact title should block")
        except ts.TipStoreError as e:
            assert "exact-title dup" in str(e) and "tip_1" in str(e)
        store.add_candidates([{"id": "tip_3", "status": "待测", "name": "完全无关的开盘区间突破",
                               "rule": {"entry": "开盘 30 分钟高点突破做多"}}])
        store.add_techniques([{"id": "tip_3", "name": "完全无关的开盘区间突破", "channel": "user",
                               "vetting": {"verdict": "keep"}}])
        store.commit()
    data = json.loads((tmp / "robust_candidates" / "candidates.json").read_text())
    assert {c["id"] for c in data["candidates"]} >= {"tip_1", "tip_3"}

    # 6 最新宪法版本挑选
    const = Path(tempfile.mkdtemp())
    (const / "动量线宪法 v2.9.md").write_text("x", encoding="utf-8")
    (const / "动量线宪法 v2.42.md").write_text("x", encoding="utf-8")
    (const / "动量线宪法 v2.10.md").write_text("x", encoding="utf-8")
    (const / "动量线宪法 v2.42.md.bak.old").write_text("x", encoding="utf-8")
    got = tdc.latest_constitution(const, "动量线宪法")
    assert got is not None and got.name == "动量线宪法 v2.42.md", got

    print("PASS test_tip_dup_check: 6 组（分数高低 / 语料检索与 dup_check 行 / 夜检标注豁免 / 标注识别 / TipStore 拦同标题 / 宪法版本挑选）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
