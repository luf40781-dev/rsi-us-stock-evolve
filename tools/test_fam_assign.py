#!/usr/bin/env python3
"""ROA-141 / 总纲 v1.16 §16.1/16.10 回归：fam_assign 分族与选批（只读，不写任何文件）。exit 0 = OK"""
import sys, json
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import fam_assign as f
mk = lambda name, entry, data="Sharadar/ETF 日线": {"id": "t", "name": name, "rule": {"entry": entry}, "data": data}
assert f.classify(mk("Inverse-volatility risk parity across SPY / bonds / gold", "w ∝ 1/σ")) == "F06_alloc"
assert f.classify(mk("Connors RSI(2) oversold", "RSI(2) < 10 buy")) == "F14_mr"
assert f.classify(mk("ORB", "opening range", data="美股分钟线（12/14 决定是否购买）")) == "F03_minute"
assert f.classify(mk("内外盘", "外盘", data="需带买卖方向的逐笔或 NBBO+成交")) == "F01_tick"
res, fid, msg = f.pick({"jobs": []}, mk("ORB", "x", data="美股分钟线"), create=False)
assert res is None and "c24" in msg
j = {"id": "fam-x", "brief": "本批额度 1.0 BE", "members": [f"t{i}" for i in range(12)], "member_families": {f"t{i}": "F06_alloc" for i in range(12)}}
assert not f.fits(j, "F06_alloc"), "1 BE 批已满（12 条 = 1.0 BE）不应再装"
j2 = dict(j, brief="本批额度 2.0 BE")
assert f.fits(j2, "F06_alloc")
print("FAM-ASSIGN TEST OK (7 例)")

# --- C125 / M103: RSI filter alone must not beat breakout/new-high/Donchian ---
desk = mk(
    "Desk Signal: EMA 8/21/50/200 aligned, close breaks 20-bar high, volume ≥1.5× 20-bar average, RSI(14)>50 → BUY; opposite → SELL; no signal when ATR(14) is in the top 10% of the last 100 bars",
    "ORIGINAL: 趋势 8、21、50、200 四条 EMA 组成的均线带，四条多头排列时填绿色，空头排列时填红色。信号：收盘价突破 20 根 K 线最高点、成交量是 20 根均量的 1.5 倍、RSI(14) 在 50 以上时，标一个 BUY；条件完全相反时标 SELL。",
)
assert f.classify_legacy(desk) == "F14_mr", "旧逻辑必须把 Desk Signal 误判成 F14（本测试在旧代码上失败）"
assert f.classify(desk) == "F16_breakout", "带 RSI 过滤的 20 根突破应进 F16_breakout"
hvc = mk(
    "Volume-confirmed momentum breakout: new 50-day closing high on ≥1.4× the 50-day average volume with RSI(14) ≥ 50",
    "Close = new 50-day closing high AND volume ≥ 1.4 × 50-day average AND RSI(14) ≥ 50 → buy at the close.",
)
assert f.classify_legacy(hvc) == "F14_mr"
assert f.classify(hvc) == "F16_breakout"
don = mk("20-bar Donchian breakout with RSI(14)>50 filter", "Buy on a close above the 20-bar Donchian high if RSI(14)>50.")
assert f.classify_legacy(don) == "F14_mr"
assert f.classify(don) == "F16_breakout"
# 真超卖回归即使提到突破，仍走 F14
ovr = mk("Connors RSI(2) oversold after a failed breakout", "RSI(2) < 10 oversold buy; skip if the failed breakout is still running.")
assert f.classify(ovr) == "F14_mr"
# 原有无突破的 RSI 超卖用例仍为 F14（上面第 2 条已覆盖）

# 52 周回撤 + RSI 过滤是回调（F15），不能因为「52 周」被抬去 F16
pb = mk(
    "质量回调：200 日线上、10–25% 的 52 周回撤，波动缩放 RSI 处于最低 20 分位",
    "须收盘在 SMA(200) 之上。52 周最高点回撤位于 10% 到 25% 之间。RSI(14) 经 20 日波动缩放后处于最低 20 分位。同时满足则次日开盘买入。",
)
assert f.classify_legacy(pb) == "F14_mr", "旧逻辑把这条误判成 F14"
assert f.classify(pb) == "F15_pullback", "RSI 只是过滤时，回调/52 周回撤应进 F15 而不是 F16 或 F14"


# RSI 本身是入场（上穿 30），即使还有 200 EMA 趋势过滤，仍留在 F14，不改判 F17
cross = mk("RSI(14) 上穿 30 且价 > 200 EMA", "RSI(14) 上穿 30 且收盘价在 200 EMA 之上则买入")
assert f.classify(cross) == "F14_mr"
div = mk("Daily RSI(14) divergence reversal on QQQ", "3-bar swing: lower price low + higher RSI(14) low → buy QQQ")
assert f.classify(div) == "F14_mr"

print("FAM-ASSIGN TEST OK (C125/M103 RSI-filter vs breakout)")

# C125 / M103 活数据：待测条目若新逻辑判为 F15/F16，不得仍挂在 F14_mr 族标签上
from pathlib import Path as _P
import json as _json
_root = _P(__file__).resolve().parents[1]
_cands = _json.loads((_root / "robust_candidates/candidates.json").read_text(encoding="utf-8"))["candidates"]
_dj = _json.loads((_root / "governance/dated_jobs.json").read_text(encoding="utf-8"))
_mf = {}
for _j in _dj.get("jobs") or []:
    for _tid, _fid in (_j.get("member_families") or {}).items():
        if _tid in (_j.get("members") or []):
            _mf[_tid] = (_j["id"], _fid)
_bad = []
for _c in _cands:
    if str(_c.get("status") or "").strip() != "待测":
        continue
    _new = f.classify(_c)
    if _new not in ("F15_pullback", "F16_breakout"):
        continue
    if f.classify_legacy(_c) != "F14_mr":
        continue
    _job, _fid = _mf.get(_c["id"], (None, None))
    if _fid == "F14_mr":
        _bad.append(f"{_c['id']} classify={_new} but member_families={_job}:F14_mr")
assert not _bad, "C125 回归失败：RSI 过滤的突破/回调仍挂 F14_mr：\n" + "\n".join(_bad)
print("FAM-ASSIGN LIVE OK (C125/M103：待测 F15/F16 不再误挂 F14)")


# --- C157 / M111: trust a clear family field; keywords alone mis-tagged these 4 ---
_logs = _root / "runs" / "x40_2026-12-03_logs"
_m111_cases = (
    ("tip_1174", "F16_breakout", "F12_exit"),
    ("tip_1180", "F07_seasonal", "F13_sizing"),
    ("tip_1181", "F17_momentum", "F12_exit"),
    ("tip_1183", "F04_earnings", "F11_meta"),
)
for _tid, _old, _new in _m111_cases:
    _rec = _json.loads((_logs / f"fam_tip_{_tid[4:]}.json").read_text(encoding="utf-8"))
    assert f.classify_keywords(_rec) == _old, f"{_tid} 旧关键词路径应是 {_old}，实际 {f.classify_keywords(_rec)}"
    assert f.classify(_rec) == _new, f"{_tid} 新 classify 应是 {_new}，实际 {f.classify(_rec)}"
    assert f.map_family_field(_rec.get("family")) == _new, f"{_tid} family 字段映射失败: {_rec.get('family')!r}"

# 官名、已写 Fxx 代码采信；名称里的 Breakout 不得抢走
_official = dict(desk)  # M103 Desk Signal 文本，空 family 时关键词走 F16
_blank = dict(desk, family="")
assert f.classify(_blank) == "F16_breakout"
_official["family"] = "离场/止损（只改出场）"
assert f.map_family_field(_official["family"]) == "F12_exit"
assert f.classify(_official) == "F12_exit"
# Fxx 代码采信（用后缀不会触发关键词的 F09_vol；F13_sizing 的 sizing 本身就会被关键词命中）
_code = dict(desk, family="F09_vol")
assert f.classify_keywords(_code) == "F16_breakout"
assert f.map_family_field("F09_vol") == "F09_vol"
assert f.classify(_code) == "F09_vol"

# 多义 family（突破+出场）不含糊采信，回退关键词
_amb = mk("Breakout exits: trailing stop at 2R", "Momentum toolkit breakout entries unchanged.")
_amb["family"] = "突破出场过滤"
assert f.map_family_field(_amb["family"]) is None
assert f.classify(_amb) == f.classify_keywords(_amb) == "F16_breakout"

# 对照说明里的「止损」不得把仓位条抢到出场族
_contrast = mk("Fixed fractional position sizing", "risk 1% / stop distance")
_contrast["family"] = "固定分数仓位族（对照 tip_778 突破止损用 3–4 倍 ATR，不合并）"
assert f.map_family_field(_contrast["family"]) == "F13_sizing"
assert f.classify(_contrast) == "F13_sizing"

# 空 family 仍走关键词（M103 用例已覆盖；再确认今日名称在无 family 时仍是旧结果）
_nofam = _json.loads((_logs / "fam_tip_1174.json").read_text(encoding="utf-8"))
_nofam = dict(_nofam, family="")
assert f.map_family_field(_nofam["family"]) is None
assert f.classify(_nofam) == "F16_breakout"

print("FAM-ASSIGN TEST OK (C157/M111 family-field override)")

# --- C239 / M128: new_job fills earliest empty days first, not after the last pending fam ---
from datetime import datetime as _dt, date as _date
from zoneinfo import ZoneInfo as _ZI
_TZ = _ZI("America/Toronto")
_real_now = f.now

def _tmpl():
    return {
        "id": "fam-12-10-13", "due_date": "2026-12-10", "not_before": "13:00", "status": "pending",
        "brief": "族批 2026-12-10 13:00 多伦多。按族合并：由 tools/fam_assign.py 按新入库条目追加。本批额度 0.875 BE。同族成员共用一份 PREREG。",
        "members": ["tip_a"], "member_families": {"tip_a": "F09_vol"},
        "evidence": "results/fam_2026-12-10-13/",
    }

def _sit(jid, day, nb, est):
    return {"id": jid, "due_date": day, "not_before": nb, "status": "pending", "est_be": est, "brief": "sit"}

try:
    f.now = lambda: _dt(2026, 12, 5, 17, 0, tzinfo=_TZ)
    # 12/10、12/19 已有族批；12/11 19:00 剩 0.5 BE；若仍从最后一个已排日跳，会开到 12/19 之后
    early = [dict(_tmpl(), id=f"fam-12-0{d}-10", due_date=f"2026-12-0{d}", not_before="10:00",
                  brief=f"族批 2026-12-0{d} 10:00 多伦多。本批额度 2.0 BE。", members=["tip_a"], member_families={"tip_a": "F09_vol"})
             for d in range(5, 10)]
    doc = {"jobs": early + [
        _tmpl(),
        dict(_tmpl(), id="fam-12-19-10", due_date="2026-12-19", not_before="10:00", brief="族批 2026-12-19 10:00 多伦多。本批额度 0.5 BE。", members=[], member_families={}),
        _sit("sit-12-11-10", "2026-12-11", "10:00", 1.75),
        _sit("sit-12-11-13", "2026-12-11", "13:00", 1.95),
        _sit("sit-12-11-16", "2026-12-11", "16:00", 1.95),
        _sit("sit-12-11-19", "2026-12-11", "19:00", 1.50),
    ]}
    j = f.new_job(doc, "F09_vol")
    assert j["id"] == "fam-12-11-19", f"应先填 12/11 空日，实际 {j['id']}"
    assert j["due_date"] == "2026-12-11" and j["not_before"] == "19:00"
    assert "0.5" in (j.get("brief") or "") or "0.50" in (j.get("brief") or "")
    print("FAM-ASSIGN TEST OK (C239/M128：new_job 先填最早空日 fam-12-11-19，不跳到 12/19 后)")

    # 空日剩余 0.4 BE（>= 1 条开销 0.3125，< 0.5）也应开批
    doc2 = {"jobs": early + [
        _tmpl(),
        _sit("sit-12-11-10", "2026-12-11", "10:00", 1.6),  # room 0.4
    ]}
    j2 = f.new_job(doc2, "F16_breakout")
    assert j2["id"] == "fam-12-11-10", f"0.4 BE 空日应开批，实际 {j2['id']}"
    print("FAM-ASSIGN TEST OK (C239/M128：空日 0.4 BE 可开 1 条批)")

    # 0.2 BE 不够 1 条，应跳到下一天有空位的时段
    doc3 = {"jobs": early + [
        _tmpl(),
        _sit("sit-12-11-10", "2026-12-11", "10:00", 1.8),
        _sit("sit-12-11-13", "2026-12-11", "13:00", 1.8),
        _sit("sit-12-11-16", "2026-12-11", "16:00", 1.8),
        _sit("sit-12-11-19", "2026-12-11", "19:00", 1.8),
        _sit("sit-12-12-10", "2026-12-12", "10:00", 1.5),  # room 0.5
    ]}
    j3 = f.new_job(doc3, "F16_breakout")
    assert j3["id"] == "fam-12-12-10", f"12/11 各时段只剩 0.2，应开 12/12 10:00，实际 {j3['id']}"
    print("FAM-ASSIGN TEST OK (C239/M128：空日不足 0.3125 则顺延下一天)")

    # 已取代且成员为空的同 id 批应收回，而不是因 id 被占而跳过
    reused = dict(_tmpl(), id="fam-12-11-19", due_date="2026-12-11", not_before="19:00",
                  status="superseded", members=[], member_families={},
                  superseded_by="fam-12-19-10", superseded_note="测试：新开即超额",
                  brief="族批 2026-12-11 19:00 多伦多。本批额度 0.5 BE。")
    doc4 = {"jobs": early + [
        _tmpl(),
        reused,
        _sit("sit-12-11-10", "2026-12-11", "10:00", 1.75),
        _sit("sit-12-11-13", "2026-12-11", "13:00", 1.95),
        _sit("sit-12-11-16", "2026-12-11", "16:00", 1.95),
        _sit("sit-12-11-19", "2026-12-11", "19:00", 1.50),
    ]}
    j4 = f.new_job(doc4, "F09_vol")
    assert j4 is reused, "应收回同一条 superseded 空批，而不是新建另一对象"
    assert j4["status"] == "pending" and j4["id"] == "fam-12-11-19"
    assert "superseded_by" not in j4
    print("FAM-ASSIGN TEST OK (C239/M128：收回已取代的空批 fam-12-11-19)")
finally:
    f.now = _real_now
