#!/usr/bin/env python3
"""自测：第 0 环行情判断只记录版（C103 / t714s3931）。合成数据，临时目录，不联网、不碰真实日志。"""
from __future__ import annotations
import datetime as dt, gzip, json, math, re, sys, tempfile, unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import detect_regime as R  # noqa: E402


def write_series(p: Path, start: dt.date, vals, gz=False, head="Date,Open,High,Low,Close,Volume"):
    p.parent.mkdir(parents=True, exist_ok=True)
    cal = json.loads(R.CAL.read_text(encoding="utf-8"))
    d = start; rows = [head]
    for v in vals:
        while not R.is_trading_day(d, cal):
            d += dt.timedelta(days=1)
        rows.append(f"{d.isoformat()},{v},{v},{v},{v},1" if head.startswith("Date,Open") else f"{d.isoformat()},{v}")
        d += dt.timedelta(days=1)
    txt = "\n".join(rows) + "\n"
    if gz:
        with gzip.open(p, "wt") as fh:
            fh.write(txt)
    else:
        p.write_text(txt, encoding="utf-8")
    return d  # 下一个日历日


class T(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory(); r = Path(self.td.name)
        self.saved = (R.OUT, R.CACHE, R.PAPER_DATA, R.PRF)
        R.OUT, R.CACHE, R.PAPER_DATA, R.PRF = r / "out", r / "cache", r / "paper", r / "prf.jsonl"
        self.cal = json.loads(R.CAL.read_text(encoding="utf-8"))

    def tearDown(self):
        R.OUT, R.CACHE, R.PAPER_DATA, R.PRF = self.saved; self.td.cleanup()

    def build(self, spy_vals, vix_vals=None, dgs=None, start=dt.date(2025, 1, 2)):
        nxt = write_series(R.PAPER_DATA / "SPY.csv.gz", start, spy_vals, gz=True)
        if vix_vals is not None:
            write_series(R.CACHE / "VIXCLS.csv", start, vix_vals, head="observation_date,VIXCLS")
        if dgs is not None:
            write_series(R.CACHE / "DGS10.csv", start, dgs, head="observation_date,DGS10")
        d = nxt
        while not R.is_trading_day(d, self.cal):
            d += dt.timedelta(days=1)
        return d  # 标签日 = 最后一根收盘之后的下一个交易日

    def label(self, day):
        self.assertEqual(R.cmd_label(day, False, True), 0)
        return json.loads((R.OUT / f"{day.isoformat()}.json").read_text(encoding="utf-8"))

    def test_missing_vix_rates_are_unknown(self):
        day = self.build([100 + i * 0.1 for i in range(300)])
        rec = self.label(day)
        self.assertEqual(rec["official"]["dims"]["vix_level"], "未知")
        self.assertEqual(rec["official"]["dims"]["rates"], "未知")
        self.assertIn("vix_level", rec["official"]["unknown_dims"])
        self.assertEqual(rec["official"]["dims"]["trend"], "S1")
        self.assertTrue(rec["record_only"]); self.assertFalse(rec["touches_orders"])

    def test_stale_spy_falls_back_to_U0(self):
        day = self.build([100 + i * 0.1 for i in range(300)])
        later = R.next_trading_day(R.next_trading_day(day, self.cal), self.cal)
        rec = self.label(later)
        self.assertTrue(rec["official"]["primary"].startswith("U0"))
        self.assertIn("U0", rec["official"]["cells"])

    def test_whipsaw_confirm_and_hysteresis(self):
        base = [100 + i * 0.05 for i in range(299)]
        # 第一天：在线上 → 起步 S1
        day = self.build(base + [base[-1]])
        self.assertEqual(self.label(day)["official"]["dims"]["trend"], "S1")
        # 之后每天收在 200 日线下方一点点（幅度 < 1% 缓冲带）：要连续 3 天才切
        vals = base + [base[-1]]
        m200 = sum(vals[-200:]) / 200
        got = []
        for k in range(3):
            vals = vals + [m200 * 0.997]
            day = self.build(vals)
            got.append(self.label(day)["official"]["dims"]["trend"])
        self.assertEqual(got, ["S1", "S1", "S2"])
        sw = [json.loads(l) for l in (R.OUT / "switches.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertTrue(any(s["dim"] == "trend" and s["to"] == "S2" for s in sw))
        # 迟滞：收回线上但没超过 +1% → 不离开 S2
        m200 = sum(vals[-200:]) / 200
        vals = vals + [m200 * 1.004]
        day = self.build(vals)
        rec = self.label(day)
        self.assertEqual(rec["raw"]["dims"]["trend"], "S1")
        self.assertEqual(rec["official"]["dims"]["trend"], "S2")

    def test_big_drop_switches_immediately_and_crash(self):
        base = [100 + i * 0.05 for i in range(299)]
        day = self.build(base + [base[-1]])
        self.label(day)
        # 连续暴跌：一天跌破 200 日线超过 1% → 立即 S2；回撤 ≤ −10% 且波动 ≥ 25% → 快速崩盘立即生效
        vals = base + [base[-1]]
        for k in range(8):
            vals.append(vals[-1] * 0.96)
        day = self.build(vals)
        # 中间几天不跑也行：状态从上次 after 接
        rec = self.label(day)
        self.assertEqual(rec["official"]["dims"]["trend"], "S2")
        self.assertEqual(rec["official"]["dims"]["crash"], "S_CRASH")
        self.assertTrue(rec["official"]["primary"].startswith(("S_CRASH", "U0")))

    def test_intraday_never_changes_official(self):
        day = self.build([100 + i * 0.1 for i in range(300)], vix_vals=[15.0] * 300)
        rec = self.label(day)
        before = rec["official"]["label"]
        R.cmd_intraday(day, rec["values"]["spy_close"] * 0.95, 25.0, False)
        rec2 = json.loads((R.OUT / f"{day.isoformat()}.json").read_text(encoding="utf-8"))
        self.assertEqual(rec2["official"]["label"], before)
        self.assertEqual(len(rec2["intraday"]), 1)
        self.assertTrue(rec2["intraday"][0]["hits"])
        self.assertTrue((R.OUT / "alarms.jsonl").is_file())

    def test_intraday_vix_prev_only_when_official_unknown(self):
        """C114：正式 VIX 前收未知时，只有显式给了 --vix-prev 才算 VIX 较前收；否则记未知，不猜数。"""
        day = self.build([100 + i * 0.1 for i in range(300)], vix_vals=None)
        rec = self.label(day)
        self.assertFalse(isinstance(rec["values"].get("vix"), (int, float)))
        R.cmd_intraday(day, rec["values"]["spy_close"], 26.0, False)           # 没有基准
        R.cmd_intraday(day, rec["values"]["spy_close"], 20.0, False, vix_prev=19.0, quote_source="IB 只读快照")   # +5.3%，不触发
        R.cmd_intraday(day, rec["values"]["spy_close"], 26.0, False, vix_prev=19.26, quote_source="IB 只读快照")  # +35%
        e = json.loads((R.OUT / f"{day.isoformat()}.json").read_text(encoding="utf-8"))["intraday"]
        self.assertEqual(e[0]["hits"], []); self.assertTrue(any("vix_jump" in x for x in e[0]["unknown_triggers"]))
        self.assertEqual(e[1]["hits"], []); self.assertNotIn("unknown_triggers", e[1])
        self.assertEqual(len(e[2]["hits"]), 1); self.assertIn("IB 只读快照", e[2]["hits"][0])
        self.assertEqual(e[2]["vix_prev_close"], 19.26); self.assertEqual(e[2]["quote_source"], "IB 只读快照")
        self.assertEqual(json.loads((R.OUT / f"{day.isoformat()}.json").read_text(encoding="utf-8"))["official"]["label"], rec["official"]["label"])

    def test_intraday_no_prices_is_unknown(self):
        day = self.build([100 + i * 0.1 for i in range(300)], vix_vals=[15.0] * 300)
        self.label(day)
        R.cmd_intraday(day, None, None, False)
        e = json.loads((R.OUT / f"{day.isoformat()}.json").read_text(encoding="utf-8"))["intraday"][0]
        self.assertEqual(e["hits"], []); self.assertEqual(len(e["unknown_triggers"]), 2)

    def test_rerun_same_day_is_idempotent(self):
        base = [100 + i * 0.05 for i in range(299)]
        day = self.build(base + [base[-1]]); self.label(day)
        vals = base + [base[-1]]; m200 = sum(vals[-200:]) / 200
        vals.append(m200 * 0.997); day = self.build(vals)
        a = self.label(day)["anti_whipsaw"]["pending"]
        b = self.label(day)["anti_whipsaw"]["pending"]
        self.assertEqual(a, b)
        self.assertEqual(a["trend"]["n"], 1)

    def test_events_and_coverage(self):
        self.assertEqual(R.events_for(dt.date(2026, 12, 4), self.cal)["NFP"], True)
        self.assertEqual(R.events_for(dt.date(2026, 12, 9), self.cal)["FOMC"], True)
        self.assertEqual(R.events_for(dt.date(2026, 12, 10), self.cal)["CPI"], True)
        self.assertEqual(R.events_for(dt.date(2028, 6, 1), self.cal)["coverage"], "未知")

    def test_no_order_or_paper_code_imports(self):
        src = (HERE / "detect_regime.py").read_text(encoding="utf-8")
        bad = [l for l in src.splitlines() if re.match(r"\s*(from|import)\s+(tools\.)?(ib|paper|paper_momentum|ib_insync|ibapi)\b", l)]
        self.assertEqual(bad, [])
        for w in ("placeOrder", "ib_bridge", "mom_config.json"):
            self.assertNotIn(w, src)

    def test_grid_cells_are_finite_and_defined(self):
        g = json.loads(R.GRID.read_text(encoding="utf-8"))
        codes = [c["code"] for c in g["cells"]]
        self.assertEqual(len(codes), len(set(codes)))
        self.assertLessEqual(len(codes), g["cap_total_cells"])
        for c in ("S_RANGE", "S_CRASH", "U0"):
            self.assertIn(c, codes)


    # ---------------- regime-yahoo-1209：Yahoo 备用源 ----------------
    @staticmethod
    def _yahoo_payload(days_closes, reg_end_ts):
        ts = [int(dt.datetime.combine(d, dt.time(9, 30), R.NY).timestamp()) for d, _ in days_closes]
        closes = [c for _, c in days_closes]
        return {"chart": {"result": [{
            "meta": {"currentTradingPeriod": {"regular": {"end": reg_end_ts}}},
            "timestamp": ts,
            "indicators": {"quote": [{"close": [c * 1.01 for c in closes]}], "adjclose": [{"adjclose": closes}]},
        }]}}

    def test_yahoo_drops_unfinished_today_bar_and_uses_adjclose(self):
        days = [(dt.date(2026, 12, 7), 721.14), (dt.date(2026, 12, 8), 724.36), (dt.date(2026, 12, 9), 720.27)]
        reg_end = int(dt.datetime(2026, 12, 9, 16, 0, tzinfo=R.NY).timestamp())
        payload = json.dumps(self._yahoo_payload(days, reg_end)).encode()

        class FakeResp:
            def __init__(self, b): self.b = b
            def read(self): return self.b
            def __enter__(self): return self
            def __exit__(self, *a): return False
        saved = R.urllib.request.urlopen
        R.urllib.request.urlopen = lambda *a, **k: FakeResp(payload)
        try:
            mid = R._yahoo_daily_rows("SPY", dt.datetime(2026, 12, 9, 15, 0, tzinfo=R.NY))
            after = R._yahoo_daily_rows("SPY", dt.datetime(2026, 12, 9, 16, 30, tzinfo=R.NY))
        finally:
            R.urllib.request.urlopen = saved
        self.assertEqual([d for d, _ in mid], [dt.date(2026, 12, 7), dt.date(2026, 12, 8)])
        self.assertAlmostEqual(mid[-1][1], 724.36)          # adjclose，不是未复权 close
        self.assertEqual(after[-1][0], dt.date(2026, 12, 9))

    def test_load_inputs_prefers_fresher_cache_for_qqq_iwm(self):
        start = dt.date(2025, 1, 2)
        write_series(R.PAPER_DATA / "QQQ.csv.gz", start, [100.0] * 300, gz=True)
        write_series(R.CACHE / "QQQ.csv", start, [100.0] * 301)
        write_series(R.PAPER_DATA / "IWM.csv.gz", start, [50.0] * 301, gz=True)
        write_series(R.CACHE / "IWM.csv", start, [50.0] * 300)
        inp = R.load_inputs(dt.date(2026, 12, 31))
        self.assertTrue(inp["QQQ"]["source"].endswith("cache/QQQ.csv"))
        self.assertTrue(inp["IWM"]["source"].endswith("paper/IWM.csv.gz"))

    def test_refresh_uses_yahoo_only_when_stooq_fails(self):
        calls = []
        saved_url, saved_y = R.urllib.request.urlopen, R.refresh_yahoo_backup

        def fake_url(url, *a, **k):
            u = url.full_url if hasattr(url, "full_url") else url
            if "stooq" in u:
                calls.append("stooq")
                raise OSError("stooq down")
            raise OSError("offline in test")
        R.urllib.request.urlopen = fake_url
        R.refresh_yahoo_backup = lambda got: calls.append("yahoo")
        try:
            got = R.refresh()
        finally:
            R.urllib.request.urlopen, R.refresh_yahoo_backup = saved_url, saved_y
        self.assertIn("stooq 失败", got["SPY"])
        self.assertEqual(calls, ["stooq", "yahoo"])


# ---------------- C265：标普 500 宽度 → D1 → 动量环境 ----------------
class TC265(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory(); r = Path(self.td.name)
        self.saved = (R.BREADTH_PRICES, R.BREADTH_UNIVERSE, R.OUT)
        R.BREADTH_PRICES, R.BREADTH_UNIVERSE = r / "prices.pkl", r / "uni.json"

    def tearDown(self):
        R.BREADTH_PRICES, R.BREADTH_UNIVERSE, R.OUT = self.saved; self.td.cleanup()

    def _mk(self, n_above, n_below, n_short=0, last="2026-12-09"):
        import pandas as pd
        idx = pd.bdate_range(end=last, periods=260)
        data, mem = {}, []
        for i in range(n_above):
            data[f"UP{i}"] = [10 + 0.1 * k for k in range(len(idx))]; mem.append(f"UP{i}")
        for i in range(n_below):
            data[f"DN{i}"] = [100 - 0.1 * k for k in range(len(idx))]; mem.append(f"DN{i}")
        for i in range(n_short):
            v = [float("nan")] * (len(idx) - 20) + [50.0] * 20
            data[f"SH{i}"] = v; mem.append(f"SH{i}")
        pd.to_pickle({"Adj Close": pd.DataFrame(data, index=idx)}, R.BREADTH_PRICES)
        R.BREADTH_UNIVERSE.write_text(json.dumps({"sp500_members_for_breadth": mem}), encoding="utf-8")

    def test_breadth_counts_above_200dma(self):
        self._mk(150, 100, 3)
        b = R.breadth_asof(dt.date(2026, 12, 9))
        self.assertTrue(b["ok"]); self.assertEqual((b["above"], b["eligible"], b["members"]), (150, 250, 253))
        self.assertEqual(b["missing"], ["SH0", "SH1", "SH2"])

    def test_breadth_missing_day_is_not_ok(self):
        self._mk(150, 100)
        b = R.breadth_asof(dt.date(2026, 12, 10))
        self.assertFalse(b["ok"]); self.assertIn("没有 2026-12-10", b["note"])

    def test_d1_logic(self):
        self._mk(150, 100)
        b = R.breadth_asof(dt.date(2026, 12, 9))
        self.assertEqual(R.d1_from_breadth(False, b)[0], False)        # SPY 在 200 日线下 → D1 关
        self.assertEqual(R.d1_from_breadth(True, b)[0], True)          # 宽度 60% → D1 开
        self._mk(100, 150)
        b2 = R.breadth_asof(dt.date(2026, 12, 9))
        self.assertEqual(R.d1_from_breadth(True, b2)[0], False)        # 宽度 40% → D1 关
        self.assertIsNone(R.d1_from_breadth(True, {"ok": False})[0])

    def test_short_history_members_not_counted_like_engine(self):
        # 101 上 / 99 下 / 4 不可统计（没有 200 日历史）：与动量线程序同口径，分母只算可统计的 200 → 50.5% → D1 开
        self._mk(101, 99, 4)
        b = R.breadth_asof(dt.date(2026, 12, 9))
        self.assertEqual(b["eligible"], 200)
        self.assertIs(R.d1_from_breadth(True, b)[0], True)

    def test_momentum_env_names(self):
        base = {"dims": {}, "values": {"G11": True}}
        self.assertTrue(R.momentum_env({}, {"values": {"G11": True, "D1": True}}).startswith("MOM_STRONG "))
        self.assertTrue(R.momentum_env({}, {"values": {"G11": True, "D1": False}}).startswith("MOM_STRONG_NARROW"))
        self.assertTrue(R.momentum_env({}, base).startswith("MOM_G11_BREADTH_UNKNOWN"))
        self.assertTrue(R.momentum_env({}, {"values": {"G11": False}}).startswith("MOM_WEAK"))

    def test_out_dir_does_not_touch_official(self):
        r = Path(self.td.name)
        R.OUT = r / "official"; R.OUT.mkdir()
        (R.OUT / "state.json").write_text('{"x": 1}', encoding="utf-8")
        before = (R.OUT / "state.json").read_bytes()
        rc = R.main(["label", "--date", "2026-12-10", "--out-dir", str(r / "recompute")])
        self.assertEqual(rc, 0)
        self.assertTrue((r / "recompute" / "2026-12-10.json").is_file())
        self.assertFalse((R.OUT / "2026-12-10.json").exists())
        self.assertEqual((R.OUT / "state.json").read_bytes(), before)
        self.assertFalse((R.OUT / "switches.jsonl").exists())
        self.assertEqual(R.main(["label", "--date", "2026-12-10", "--out-dir", str(R.OUT)]), 2)


if __name__ == "__main__":
    unittest.main(verbosity=1)
