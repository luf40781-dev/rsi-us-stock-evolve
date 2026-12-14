#!/usr/bin/env python3
"""每日 +$300 目标与结转（t907u）程序的测试。先写测试、后写实现（TDD）。

运行：python3 tools/paper/test_daily_target.py
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path.insert(0, str(HERE))

import daily_target as dtl  # noqa: E402

# 已发出的改正报告里的实际赚亏（三线合计当天净值变动）
KNOWN = {"2026-12-08": 433.18, "2026-12-09": -332.47, "2026-12-10": -1991.60}


class TestCarryRule(unittest.TestCase):
    def rows(self, actuals):
        return dtl.compute_rows(actuals)

    def test_known_values_reproduced_exactly(self):
        rows = self.rows(KNOWN)
        got = [(r["date"], r["target"], r["actual"], r["day_gap"], r["cum_gap"]) for r in rows]
        self.assertEqual(got, [
            ("2026-12-08", 300.00, 433.18, 133.18, 133.18),
            ("2026-12-09", 300.00, -332.47, -632.47, -632.47),
            ("2026-12-10", 932.47, -1991.60, -2924.07, -3556.54),
        ])

    def test_next_day_target_1211(self):
        rows = self.rows(KNOWN)
        self.assertEqual(dtl.next_target(rows), 3856.54)
        self.assertEqual(dtl.next_trading_day_after(rows[-1]["date"]), "2026-12-11")

    def test_surplus_not_credited_and_shortfall_carries(self):
        # 两天都超出：下一天目标仍是 300（超出不累计、不抵扣）
        rows = self.rows({"2026-12-08": 500.0, "2026-12-09": 400.0})
        self.assertEqual(dtl.next_target(rows), 300.0)
        # 缺口之后一天刚好达标：缺口清零，下一天目标回到 300
        rows = self.rows({"2026-12-08": 100.0, "2026-12-09": 500.0})
        self.assertEqual(rows[0]["cum_gap"], -200.0)
        self.assertEqual(rows[1]["target"], 500.0)
        self.assertEqual(rows[1]["day_gap"], 0.0)
        self.assertEqual(rows[1]["cum_gap"], 0.0)
        self.assertEqual(dtl.next_target(rows), 300.0)
        # 缺口之后一天超出：超出部分不留到以后
        rows = self.rows({"2026-12-08": 100.0, "2026-12-09": 650.0, "2026-12-10": 0.0})
        self.assertEqual(rows[1]["cum_gap"], 150.0)
        self.assertEqual(rows[2]["target"], 300.0)
        self.assertEqual(rows[2]["cum_gap"], -300.0)

    def test_weekend_and_holiday_skipped(self):
        self.assertEqual(dtl.next_trading_day_after("2026-12-11"), "2026-12-14")  # 周末
        self.assertEqual(dtl.next_trading_day_after("2026-12-24"), "2026-12-28")  # 12/25 圣诞休市 + 周末
        rows = self.rows({"2026-12-11": 0.0, "2026-12-12": 0.0, "2026-12-13": 0.0, "2026-12-14": 0.0})
        self.assertEqual([r["date"] for r in rows], ["2026-12-11", "2026-12-14"])


class TestRealData(unittest.TestCase):
    def test_repo_ledger_matches_known_values(self):
        # 2026-12-10 21:01 起：12/08、12/09 用官方 daily_summary（非暂估）；12/10 官方仍暂估时用改正文件 −1,991.60
        led = dtl.build_ledger(asof="2026-12-10")
        rows = {r["date"]: r for r in led["rows"]}
        self.assertEqual(rows["2026-12-08"]["actual"], 394.70)
        self.assertEqual(rows["2026-12-09"]["actual"], -270.07)
        self.assertEqual(led["next_trading_day"], "2026-12-11")
        if rows["2026-12-10"]["source"] == "改正文件":
            self.assertEqual(rows["2026-12-10"]["actual"], -1991.60)
            self.assertEqual(rows["2026-12-10"]["target"], 870.07)
            self.assertEqual(rows["2026-12-10"]["cum_gap"], -3431.74)
            self.assertEqual(led["next_target"], 3731.74)
        else:
            self.assertFalse(rows["2026-12-10"]["provisional"])

    def test_markdown_has_fixed_columns(self):
        md = dtl.render_md(dtl.build_ledger(asof="2026-12-10"))
        self.assertIn("| 日期 | 当天目标 | 实际赚亏 | 当天差额 | 累计差额 |", md)
        self.assertIn("| 12/08 | +$300.00 | +$394.70 | +$94.70 | +$94.70 |", md)
        self.assertIn("| 12/09 | +$300.00 | −$270.07 | −$570.07 | −$570.07 |", md)

    def test_cli_next_target(self):
        led = dtl.build_ledger(asof="2026-12-10")
        p = subprocess.run([sys.executable, str(HERE / "daily_target.py"), "--next-target", "--asof", "2026-12-10"],
                           cwd=REPO, capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(f"{led['next_target']:.2f}", p.stdout)

    def test_write_and_check(self):
        led = dtl.build_ledger(asof="2026-12-10")
        with tempfile.TemporaryDirectory() as td:
            p = subprocess.run([sys.executable, str(HERE / "daily_target.py"), "--write", "--asof", "2026-12-10",
                                "--out-dir", td], cwd=REPO, capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stderr)
            j = json.loads((Path(td) / "daily_target_ledger.json").read_text(encoding="utf-8"))
            self.assertEqual(j["next_target"], led["next_target"])
            self.assertTrue((Path(td) / "daily_target_ledger.md").is_file())


class TestPnlTableWiring(unittest.TestCase):
    def test_pnl_table_render_contains_daily_target_section(self):
        sys.path.insert(0, str(HERE))
        import pnl_table  # noqa: E402
        md = pnl_table.render_md(pnl_table.build("2026-12-10"))
        self.assertIn("每天 +$300 目标（t907u）", md)
        self.assertIn("| 日期 | 当天目标 | 实际赚亏 | 当天差额 | 累计差额 |", md)


# 2026-12-10 21:01 决定：官方 daily_summary 数字更准；官方行不是暂估时一律用官方，改正文件只用于仍是暂估的行。
class TestOfficialBeatsCorrection(unittest.TestCase):
    OFFICIAL = {"2026-12-08": 394.70, "2026-12-09": -270.07}

    def test_official_rows_not_provisional_use_official(self):
        led = dtl.build_ledger(asof="2026-12-10")
        rows = {r["date"]: r for r in led["rows"]}
        self.assertEqual(rows["2026-12-08"]["actual"], 394.70)
        self.assertEqual(rows["2026-12-09"]["actual"], -270.07)
        self.assertEqual(rows["2026-12-08"]["day_gap"], 94.70)
        self.assertEqual(rows["2026-12-08"]["cum_gap"], 94.70)
        self.assertEqual(rows["2026-12-09"]["day_gap"], -570.07)
        self.assertEqual(rows["2026-12-09"]["cum_gap"], -570.07)
        for d in self.OFFICIAL:
            self.assertFalse(rows[d]["provisional"], d)
            self.assertEqual(rows[d]["source"], "daily_summary.csv", d)

    def test_1210_still_from_correction_while_provisional(self):
        led = dtl.build_ledger(asof="2026-12-10")
        rows = {r["date"]: r for r in led["rows"]}
        r = rows["2026-12-10"]
        if r["source"] == "改正文件":          # 12/10 官方行仍是暂估
            self.assertEqual(r["actual"], -1991.60)
            self.assertEqual(r["target"], 870.07)
            self.assertEqual(r["day_gap"], -2861.67)
            self.assertEqual(r["cum_gap"], -3431.74)
            self.assertEqual(led["next_target"], 3731.74)
            self.assertTrue(r["provisional"])   # 改正值来自报告，官方行仍是暂估 → 目标本身仍标暂估
        else:                                    # 12/10 已定稿：用官方，不用改正
            self.assertEqual(r["source"], "daily_summary.csv")
            self.assertFalse(r["provisional"])

    def test_correction_ignored_when_official_final(self):
        # 改正文件里留着 12/08、12/09 的旧值也没关系：官方行不是暂估 → 忽略
        corr = dtl.load_corrections()
        self.assertIn("2026-12-08", corr)
        actuals, meta = dtl.collect_actuals("2026-12-10")
        self.assertEqual(actuals["2026-12-08"], 394.70)
        self.assertEqual(meta["2026-12-08"]["source"], "daily_summary.csv")


if __name__ == "__main__":
    unittest.main(verbosity=2)
