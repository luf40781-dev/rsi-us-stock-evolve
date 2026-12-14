#!/usr/bin/env python3
"""tests for tools/paper/pnl_table.py（C149 / C213）。

运行：python3 tools/paper/test_pnl_table.py
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tools" / "paper"))
import pnl_table as pt  # noqa: E402
sys.path.insert(0, str(REPO / "tools"))
import presend_check as pc  # noqa: E402


class FormulaTests(unittest.TestCase):
    def test_contribution_identity_1202(self):
        self.assertEqual(pt.contribution(85219.63, 50142.78, 34780.0), 296.85)
        self.assertEqual(pt.contribution(30243.87, 49424.09, -19250.0), 69.78)
        self.assertEqual(pt.contribution(34170.99, 49615.24, -15530.0), 85.75)
        self.assertEqual(round(69.78 + 85.75 + 296.85, 2), 452.38)
        self.assertEqual(round(149634.49 - 149182.11, 2), 452.38)

    def test_money_and_status(self):
        self.assertEqual(pt.money_pnl(-384.57), "−$384.57")
        self.assertEqual(pt.money_pnl(452.38), "+$452.38")
        self.assertEqual(pt.money(85219.63), "$85,219.63")
        self.assertEqual(pt.pct(-0.004493), "−0.45%")
        self.assertEqual(pt.status_mark(-384.57, 439.63), "⚠")
        self.assertEqual(pt.status_mark(10, 10), "✅")
        self.assertEqual(pt.md_date_short("2026-12-01"), "12/01")


class Live20261202Tests(unittest.TestCase):
    """12/02 官方已对账数字（C215 更新夹具）。

    C149 当晚（results/c149_pnl_table_2026-12-02/pnl_table_latest.json，
    generated 2026-12-02 22:58；说明见同目录 REPORT.md:13,20,21,34）
    run8/run6b 还是暂估：沿用 12/01 收盘 30,243.87 / 34,170.99，today=0，
    合计净值 149,634.49、11/30 起 +452.38。之后官方 ib_recon 写入 12/02 收盘
    （run8 30,288.37 / +44.50，run6b 34,166.24 / −4.75），合计 149,674.24、
    11/30 起 +492.13。这组官方数字在 C212 回补 12/04 之前就已经在
    results/c212_ib_recon_2026-12-04/backup/daily_summary.csv 的 12/02 行里，
    与当前 results/paper/daily_summary.csv 一致；不是 C212 改写了 12/02，
    也不是公式算错。夹具按官方已对账行更新。旧暂估合计 149,634.49 / +452.38
    不再当作现行答案（仍禁止更早的错数 423.66）。
    """

    @classmethod
    def setUpClass(cls):
        daily = pt.load_daily()
        if "2026-12-02" not in daily:
            raise unittest.SkipTest("daily_summary.csv 没有 2026-12-02")
        cls.data = pt.build("2026-12-02")

    def test_only_one_10d_number(self):
        g = self.data["goal"]
        # 来源：results/paper/daily_summary.csv 2026-12-02 total.nav=149674.24
        # 较起点 = 149674.24 − 149182.11 = 492.13
        self.assertEqual(g["pnl_vs_start"], 492.13)
        self.assertEqual(g["total_nav"], 149674.24)
        self.assertEqual(g["start_nav"], 149182.11)
        self.assertEqual(g["gap_to_1000"], 507.87)
        self.assertEqual(g["day_n"], 3)
        # 旧的错误数不得再出现为「合计 10 天盈亏」
        self.assertNotEqual(g["pnl_vs_start"], 423.66)
        # C149 暂估合计，已被官方 12/02 对账取代
        self.assertNotEqual(g["pnl_vs_start"], 452.38)
        self.assertNotEqual(g["total_nav"], 149634.49)

    def test_sleeve_columns(self):
        m = self.data["sleeves"]["momentum"]
        self.assertEqual(m["nav"], 85219.63)
        self.assertEqual(m["today"], -384.57)
        self.assertEqual(m["since_goal"], 296.85)
        self.assertEqual(m["since_start"], 439.63)
        self.assertEqual(m["start_date"], "2026-11-23")
        self.assertFalse(m["provisional"])
        r8 = self.data["sleeves"]["run8"]
        r6 = self.data["sleeves"]["run6b"]
        # 官方 ib_recon：daily_summary.csv 2026-12-02 run8/run6b
        self.assertEqual(r8["nav"], 30288.37)
        self.assertEqual(r8["today"], 44.50)
        self.assertEqual(r8["since_goal"], 114.28)
        self.assertEqual(r8["since_start"], -461.63)
        self.assertFalse(r8["provisional"])
        self.assertEqual(r6["nav"], 34166.24)
        self.assertEqual(r6["today"], -4.75)
        self.assertEqual(r6["since_goal"], 81.00)
        self.assertEqual(r6["since_start"], -303.76)
        self.assertFalse(r6["provisional"])
        self.assertEqual(round(296.85 + 114.28 + 81.00, 2), 492.13)

    def test_sells(self):
        self.assertEqual(len(self.data["sells"]), 11)
        self.assertEqual(self.data["sells_sum"], -403.02)
        tickers = [s["ticker"] for s in self.data["sells"]]
        self.assertEqual(tickers[0], "SLS")
        self.assertEqual(tickers[-1], "TWST")

    def test_check_consistency(self):
        self.assertEqual(pt.check_consistency("2026-12-02"), [])

    def test_markdown_plain_and_c74(self):
        md = pt.render_md(self.data)
        self.assertIn("+$492.13", md)
        self.assertIn("$149,674.24", md)
        self.assertIn("−$384.57", md)
        self.assertIn("+$296.85", md)
        self.assertIn("+$439.63", md)
        self.assertIn("−$461.63", md)
        self.assertIn("−$403.02", md)
        self.assertNotIn("+$452.38", md)
        self.assertNotIn("−$506.13", md)
        self.assertIn("自 11/23", md)
        self.assertNotIn("比 SPY 亏得少", md)
        self.assertNotIn("423.66", md)

    def test_presend_check_can_cite_table(self):
        claims = pt.emit_claims(self.data)
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            # 把 json 放到临时目录，claims 的 source 改成相对路径
            (tmp / "pnl_table_latest.json").write_text(
                json.dumps(self.data, ensure_ascii=False), encoding="utf-8"
            )
            rel_claims = []
            for c in claims:
                cc = dict(c)
                cc["source"] = "pnl_table_latest.json"
                rel_claims.append(cc)
            draft = pt.render_md(self.data)
            probs = pc.check(draft, rel_claims, tmp)
            self.assertEqual(probs, [], probs)


class GoalCsvRecomputeTests(unittest.TestCase):
    def test_recompute_through_1202(self):
        daily = pt.load_daily()
        if "2026-12-02" not in daily:
            self.skipTest("no 12/02")
        rows = pt.goal_rows(daily, pt.load_baseline(), "2026-12-02")
        by = {r["date"]: r for r in rows}
        # 12/02 官方已对账：results/paper/daily_summary.csv 与
        # results/paper/goal_10d_2026-11-30.csv；11/30、12/01 与 C149 相同。
        self.assertEqual(by["2026-12-02"]["pnl_vs_start"], "492.13")
        self.assertEqual(by["2026-12-02"]["total_nav"], "149674.24")
        self.assertEqual(by["2026-12-02"]["run8"], "114.28")
        self.assertEqual(by["2026-12-02"]["run6b"], "81.00")
        self.assertEqual(by["2026-12-02"]["momentum"], "296.85")
        self.assertEqual(by["2026-12-01"]["pnl_vs_start"], "836.95")
        self.assertEqual(by["2026-12-01"]["total_nav"], "150019.06")
        self.assertEqual(by["2026-11-30"]["pnl_vs_start"], "18.48")
        self.assertEqual(by["2026-11-30"]["total_nav"], "149200.59")


class NonTradingDayFallbackTests(unittest.TestCase):
    """C213：非交易日沿用上一交易日收盘，不报错、不编造数字。"""

    @classmethod
    def setUpClass(cls):
        cls.daily = pt.load_daily()
        if "2026-12-04" not in cls.daily:
            raise unittest.SkipTest("daily_summary.csv 没有 2026-12-04")

    def test_md_date_weekday(self):
        self.assertEqual(pt.md_date_weekday("2026-12-04"), "12/04 周五")
        self.assertEqual(pt.md_date_weekday("2026-12-05"), "12/05 周六")
        self.assertEqual(pt.md_date_weekday("2026-12-06"), "12/06 周日")
        self.assertEqual(pt.md_date_weekday("2026-11-26"), "11/26 周四")

    def test_resolve_weekend_to_friday(self):
        self.assertEqual(pt.resolve_asof("2026-12-05", self.daily), "2026-12-04")
        self.assertEqual(pt.resolve_asof("2026-12-06", self.daily), "2026-12-04")
        self.assertEqual(pt.resolve_asof("2026-12-04", self.daily), "2026-12-04")

    def test_resolve_holiday_to_prior_close(self):
        if "2026-11-25" not in self.daily:
            self.skipTest("daily_summary.csv 没有 2026-11-25")
        self.assertFalse(pt.ds.is_trading_day(pt.dt.date.fromisoformat("2026-11-26")))
        self.assertEqual(pt.resolve_asof("2026-11-26", self.daily), "2026-11-25")

    def test_holiday_column_uses_prior_close_label(self):
        if "2026-11-25" not in self.daily:
            self.skipTest("daily_summary.csv 没有 2026-11-25")
        md = pt.render_md(pt.build("2026-11-26"))
        self.assertIn("今天休市，数据沿用 11/25 周三 收盘", md)
        self.assertIn("最近交易日（11/25 周三）赚/亏", md)
        self.assertNotIn("| 线 | 当前净值 | 今天赚/亏 |", md)

    def test_trading_day_missing_still_errors(self):
        with self.assertRaises(ValueError) as ctx:
            pt.resolve_asof("2026-12-30", self.daily)
        self.assertIn("没有 2026-12-30 的行", str(ctx.exception))

    def test_build_saturday_matches_friday_numbers(self):
        fri = pt.build("2026-12-04")
        sat = pt.build("2026-12-05")
        sun = pt.build("2026-12-06")
        self.assertTrue(sat["asof_fallback"])
        self.assertEqual(sat["requested_date"], "2026-12-05")
        self.assertEqual(sat["date"], "2026-12-04")
        self.assertFalse(fri["asof_fallback"])
        self.assertEqual(fri["date"], "2026-12-04")
        self.assertEqual(sun["date"], "2026-12-04")
        for sl in pt.SLEEVES:
            for k in ("nav", "today", "since_goal", "since_start"):
                self.assertEqual(sat["sleeves"][sl][k], fri["sleeves"][sl][k], f"{sl}.{k}")
                self.assertEqual(sun["sleeves"][sl][k], fri["sleeves"][sl][k], f"sun {sl}.{k}")
        # 与 C212 对账 / 周报沿用的 12/04 收盘一致（来源 daily_summary.csv）
        self.assertEqual(sat["goal"]["total_nav"], 148841.64)
        self.assertEqual(sat["goal"]["pnl_vs_start"], -340.47)
        self.assertEqual(sat["sleeves"]["momentum"]["nav"], 84942.83)
        self.assertEqual(sat["sleeves"]["momentum"]["today"], -74.15)
        self.assertEqual(sat["sleeves"]["momentum"]["since_goal"], 20.05)
        self.assertEqual(sat["sleeves"]["momentum"]["since_start"], 162.83)
        self.assertEqual(sat["sleeves"]["run8"]["nav"], 30002.07)
        self.assertEqual(sat["sleeves"]["run8"]["today"], -280.38)
        self.assertEqual(sat["sleeves"]["run8"]["since_goal"], -172.02)
        self.assertEqual(sat["sleeves"]["run8"]["since_start"], -747.93)
        self.assertEqual(sat["sleeves"]["run6b"]["nav"], 33896.74)
        self.assertEqual(sat["sleeves"]["run6b"]["today"], -277.50)
        self.assertEqual(sat["sleeves"]["run6b"]["since_goal"], -188.50)
        self.assertEqual(sat["sleeves"]["run6b"]["since_start"], -573.26)
        self.assertEqual(sat["sleeves"]["total"]["today"], -632.03)
        self.assertEqual(sat["sleeves"]["total"]["since_start"], -1158.36)
        md = pt.render_md(sat)
        self.assertIn("今天休市，数据沿用 12/04 周五 收盘", md)
        self.assertIn("最近交易日（12/04 周五）赚/亏", md)
        self.assertNotIn("| 线 | 当前净值 | 今天赚/亏 |", md)
        self.assertIn("统一盈亏表（2026-12-04）", md)
        self.assertIn("$148,841.64", md)
        cell_unknown = [ln for ln in md.splitlines() if ln.startswith("|") and "未知" in ln]
        self.assertEqual(cell_unknown, [])
        fri_md = pt.render_md(fri)
        self.assertIn("| 线 | 当前净值 | 今天赚/亏 |", fri_md)
        self.assertNotIn("今天休市", fri_md)
        self.assertNotIn("最近交易日（", fri_md)

    def test_check_and_main_saturday(self):
        self.assertEqual(pt.check_consistency("2026-12-05"), [])
        self.assertEqual(pt.main(["--date", "2026-12-05", "--check"]), 0)

    def test_goal_rows_through_saturday_stops_at_friday(self):
        rows = pt.goal_rows(self.daily, pt.load_baseline(), "2026-12-05")
        self.assertTrue(rows)
        self.assertEqual(rows[-1]["date"], "2026-12-04")
        self.assertEqual(rows[-1]["total_nav"], "148841.64")
        self.assertEqual(rows[-1]["pnl_vs_start"], "-340.47")


if __name__ == "__main__":
    r = unittest.main(verbosity=2, exit=False)
    sys.exit(0 if r.result.wasSuccessful() else 1)
