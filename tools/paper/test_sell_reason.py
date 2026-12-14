#!/usr/bin/env python3
"""自检：卖出原因必须从日志/虚拟盘出场规则取到，禁止静默写成「未知」（M118 / C179）。

运行：python3 tools/paper/test_sell_reason.py
不连 IB，不下单。
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tools" / "paper"))
sys.path.insert(0, str(REPO / "tools" / "paper_momentum"))
import sell_reason as sr  # noqa: E402
import pnl_table as pt  # noqa: E402


FOUR = ["SN", "VRSN", "LYV", "ITT"]
REASON_MARK = "数据末日"


class ParseRefTests(unittest.TestCase):
    def test_parse_t3_ref(self):
        p = sr.parse_mom_ref("rsi-mom-t3-20261202-ITT-SELL")
        self.assertEqual(p["tool"], "T3")
        self.assertEqual(p["signal_date"], "2026-12-02")
        self.assertEqual(p["ticker"], "ITT")
        self.assertEqual(p["side"], "SELL")


class Live20261203Tests(unittest.TestCase):
    def test_four_momentum_sells(self):
        for tk in FOUR:
            rec = sr.lookup({
                "ticker": tk,
                "tool": "T3",
                "order_ref": f"rsi-mom-t3-20261202-{tk}-SELL",
                "trade_date": "2026-12-03",
                "sleeve": "momentum",
            }, compute=True)
            self.assertTrue(rec["ok"], rec)
            self.assertIn(REASON_MARK, rec["reason"])
            self.assertIn("T3", rec["reason"])
            self.assertNotIn("未知", rec["reason"])
            self.assertNotIn("未从日志取到", rec["reason"])
            # 这四笔当天收盘远高于 SMA200，不得误报成跌破均线
            self.assertNotIn("收盘跌破SMA200", rec["reason"].split("不满足")[0])

    def test_pnl_table_has_reason_column(self):
        daily = pt.load_daily()
        if "2026-12-03" not in daily:
            self.skipTest("no 12/03 daily_summary")
        data = pt.build("2026-12-03")
        tickers = [s["ticker"] for s in data["sells"]]
        self.assertEqual(set(tickers), set(FOUR))
        for s in data["sells"]:
            self.assertTrue(s.get("reason_ok"), s)
            self.assertIn(REASON_MARK, s["reason"])
            self.assertNotIn("未知", s["reason"])
        md = pt.render_md(data)
        self.assertIn("| 卖出原因 |", md)
        self.assertNotIn("未从日志取到", md)
        self.assertFalse(any(
            line.split("|")[-2].strip() == "未知"
            for line in md.splitlines()
            if line.startswith("|") and "合计" not in line and "卖出原因" not in line and "---" not in line
            and "今日卖出" not in line
        ))
        self.assertEqual(pt.check_consistency("2026-12-03"), [])


class StopRefTests(unittest.TestCase):
    """2026-12-08 roa263：GTC 保护止损 cOID 要解析成「T<N> GTC 保护止损（按 IB 成本 ×比例）」。"""
    def test_stop_refs(self):
        for tk, tool, ref, pct in [
            ("SLS", "T2", "rsi-mom-t2-stop-SLS-162-20261204162041", "×0.93"),
            ("BBY", "T1", "rsi-mom-t1-stop-BBY-18-20261207162853", "×0.95"),
        ]:
            rec = sr.lookup({"ticker": tk, "tool": tool, "order_ref": ref, "trade_date": "2026-12-08"}, compute=False)
            self.assertTrue(rec["ok"], rec["reason"])
            self.assertTrue(rec["reason"].startswith(f"{tool} GTC 保护止损（按 IB 成本 {pct}"), rec["reason"])


class DraftGuardTests(unittest.TestCase):
    def test_footnote_is_rejected(self):
        text = (
            "## 今日卖出逐笔\n\n"
            "| 代码 | 股数 | 买价→卖价 | 盈亏$ | % | 卖出原因 |\n"
            "|---|---|---|---|---|---|\n"
            "| SN | 15 | $240.47→$251.12 | +$158.72 | +4.43% | 未知 |\n"
            "\n（卖出原因的规则名称本次未从日志取到，请知悉是「未知」。）\n"
        )
        probs = sr.check_text(text)
        self.assertTrue(probs, "应当拦住未知卖出原因")
        self.assertTrue(any("未知" in p or "未从日志" in p for p in probs))

    def test_holdings_unknown_stop_is_not_sell_reason(self):
        text = (
            "## 今日卖出逐笔\n\n"
            "| 代码 | 股数 | 买价→卖价 | 盈亏$ | % | 卖出原因 |\n"
            "|---|---|---|---|---|---|\n"
            "| SN | 15 | $240.47→$251.12 | +$158.72 | +4.43% | T3·e2：直播端误把信号日当数据末日（t≥lastv） |\n"
            "| 合计 | 1 笔 | — | +$158.72 | — | — |\n\n"
            "| 线 | 股票 | 股数 | 止损价 | 明早计划 |\n"
            "|---|---|---:|---|---|\n"
            "| run8 | DIA | 14 | 未知 | 持有 |\n"
        )
        self.assertEqual(sr.check_text(text), [])

    def test_missing_reason_column_is_rejected(self):
        text = Path(REPO / "results/paper/presend/2026-12-03_evening.md").read_text(encoding="utf-8")
        probs = sr.check_text(text)
        self.assertTrue(any("卖出原因" in p for p in probs), probs)

    def test_missing_ticker_fails_loud(self):
        rec = sr.lookup({
            "ticker": "NOTAREALTICKERXYZ",
            "tool": "T3",
            "order_ref": "rsi-mom-t3-20261202-NOTAREALTICKERXYZ-SELL",
            "trade_date": "2026-12-03",
            "sleeve": "momentum",
        }, compute=True)
        self.assertFalse(rec["ok"])
        self.assertIn("取不到", rec["reason"])
        self.assertNotEqual(rec["reason"].strip(), "未知")
        with self.assertRaises(RuntimeError) as ctx:
            sr.lookup_required({
                "ticker": "NOTAREALTICKERXYZ",
                "order_ref": "rsi-mom-t3-20261202-NOTAREALTICKERXYZ-SELL",
                "trade_date": "2026-12-03",
            })
        self.assertIn("禁止写成「未知」", str(ctx.exception))
        self.assertIn("已查", str(ctx.exception))


if __name__ == "__main__":
    r = unittest.main(verbosity=2, exit=False)
    sys.exit(0 if r.result.wasSuccessful() else 1)
