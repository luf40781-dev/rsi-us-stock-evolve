"""Unit tests for evolve/guards (P1 health + repair, P2 dedup, P3 cards, wrapper wiring).

Run:  cd /workspace/rsi-trading && /workspace/openevolve/.venv/bin/python -m unittest evolve.guards.tests.test_guards -v
No LLM calls (repair uses a mock), no backtests, no data after 2014-12-31.
"""
import json
import os
import re
import shutil
import sys
import tempfile
import textwrap
import unittest

_TMP = tempfile.mkdtemp(prefix="guard_tests_")
os.environ["GUARD_LOG_DIR"] = os.path.join(_TMP, "logs")
os.environ["GUARD_CARDS_DIR"] = os.path.join(_TMP, "cards")
os.environ["GUARD_RUN_LABEL"] = "unit_test"
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
sys.path.insert(0, ROOT)

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from evolve.guards import cards as CARDS  # noqa: E402
from evolve.guards import common as C  # noqa: E402
from evolve.guards import dedup as DEDUP  # noqa: E402
from evolve.guards import health as H  # noqa: E402
from evolve.guards import repair as R  # noqa: E402
from evolve.guards import trial_count as TC  # noqa: E402
from evolve.guards.positions import exposure_matrix, similarity, score  # noqa: E402

HEADER = 'import numpy as np\nimport pandas as pd\n'


def synth_provider(universe):
    """Deterministic random-walk OHLCV, 1995-01-02..2014-12-31 only."""
    idx = pd.bdate_range("1995-01-02", "2014-12-31")
    out = {}
    for i, t in enumerate(["SPY", "QQQ", "IWM", "DIA"]):
        rng = np.random.default_rng(100 + i)
        c = 100 * np.exp(np.cumsum(rng.normal(0.0003, 0.012, len(idx))))
        o = c * (1 + rng.normal(0, 0.002, len(idx)))
        out[t] = pd.DataFrame({"Open": o, "High": np.maximum(o, c) * 1.003, "Low": np.minimum(o, c) * 0.997,
                               "Close": c, "Volume": 1e6}, index=idx)
    return out


def write(code, name):
    p = os.path.join(_TMP, name)
    with open(p, "w", encoding="utf-8") as fh:
        fh.write(code)
    return p


CLEAN_SYNTH = HEADER + textwrap.dedent('''
    STRATEGY_META = {"id": "clean", "universe": ["SPY"], "entry_fill": "close", "exit_fill": "close", "max_hold_days": None}
    # EVOLVE-BLOCK-START
    PARAMS = {"n": 50}
    def generate_signals(data, params):
        c = data["SPY"]["Close"]
        ma = c.rolling(int(params["n"])).mean()
        up = c > ma
        return {"SPY": pd.DataFrame({"entry": up & ~up.shift(1, fill_value=False),
                                     "exit": ~up & up.shift(1, fill_value=False)}, index=c.index)}
    # EVOLVE-BLOCK-END
''')

LOOKAHEAD = CLEAN_SYNTH.replace('up = c > ma', 'up = c.shift(-1) > ma  # peeks at tomorrow')

READER_2021_STATIC = HEADER + textwrap.dedent('''
    STRATEGY_META = {"id": "reader", "universe": ["SPY"], "entry_fill": "close", "exit_fill": "close", "max_hold_days": None}
    PARAMS = {"n": 50}
    def generate_signals(data, params):
        future = pd.read_csv("data/edgar_13f/LOCKED_2021plus/x.csv")
        c = data["SPY"]["Close"].loc[:"2023-06-30"]
        return {"SPY": pd.DataFrame({"entry": c > c.mean(), "exit": c < c.mean()}, index=c.index)}
''')

# Evades the static scan (no literal year, no forbidden attribute names) but tries to read a file at runtime.
READER_2021_DYNAMIC = HEADER + textwrap.dedent('''
    STRATEGY_META = {"id": "sneaky", "universe": ["SPY"], "entry_fill": "close", "exit_fill": "close", "max_hold_days": None}
    PARAMS = {"y": 2000}
    def generate_signals(data, params):
        fn = getattr(pd, "read_" + "csv")
        year = int(params["y"]) + 21
        fn("data/LOCK" + "ED_" + str(year) + "plus/prices.csv")
        c = data["SPY"]["Close"]
        return {"SPY": pd.DataFrame({"entry": c > 0, "exit": c < 0}, index=c.index)}
''')

NAN_WEIGHT = CLEAN_SYNTH.replace('"exit": ~up & up.shift(1, fill_value=False)}',
                                 '"exit": ~up & up.shift(1, fill_value=False), "weight": np.inf}')
NEVER_TRADES = CLEAN_SYNTH.replace('up = c > ma', 'up = c > ma * 100')


class TestHealthStatic(unittest.TestCase):
    def test_2021_reader_caught_static(self):
        errs = H.static_scan(READER_2021_STATIC)
        self.assertTrue(any("2023" in e or "year" in e for e in errs), errs)
        self.assertTrue(any("LOCKED" in e for e in errs), errs)
        self.assertTrue(any("read_csv" in e for e in errs), errs)

    def test_forbidden_import(self):
        errs = H.static_scan("import os\nimport pandas as pd\n")
        self.assertTrue(any("'os'" in e for e in errs))

    def test_docstring_year_ignored(self):
        self.assertEqual(H.static_scan('"""written 2026-11-24"""\nimport numpy as np\n'), [])

    def test_clean_static_ok(self):
        self.assertEqual(H.static_scan(CLEAN_SYNTH), [])

    def test_alpha158_whitelisted_other_project_modules_not(self):
        self.assertEqual(H.static_scan("from evolve.factors import alpha158 as A\n"), [])
        self.assertEqual(H.static_scan("import evolve.factors.alpha158 as A\n"), [])
        for bad in ("from evolve.guards import common\n", "import evolve.guards.common\n",
                    "from evolve.factors import other\n", "from . import alpha158\n"):
            self.assertTrue(H.static_scan(bad), bad)


class TestHealthDynamic(unittest.TestCase):
    def test_clean_passes(self):
        r = H.check(write(CLEAN_SYNTH, "clean.py"), data_provider=synth_provider)
        self.assertTrue(r.ok, r.errors)
        self.assertGreaterEqual(r.details["entries"], H.MIN_ENTRIES)
        self.assertEqual(len(r.details["lookahead_dates"]), H.N_LOOKAHEAD_DATES)

    def test_lookahead_caught(self):
        r = H.check(write(LOOKAHEAD, "lookahead.py"), data_provider=synth_provider)
        self.assertFalse(r.ok)
        self.assertEqual(r.stage, "lookahead", r.errors)
        self.assertIn("look-ahead", r.errors[0])

    def test_2021_reader_caught_full(self):
        r = H.check(write(READER_2021_STATIC, "reader.py"), data_provider=synth_provider)
        self.assertFalse(r.ok)
        self.assertEqual(r.stage, "static")

    def test_dynamic_file_read_caught_by_sandbox(self):
        self.assertEqual(H.static_scan(READER_2021_DYNAMIC), [])   # evades static scan on purpose
        r = H.check(write(READER_2021_DYNAMIC, "sneaky.py"), data_provider=synth_provider)
        self.assertFalse(r.ok)
        self.assertEqual(r.stage, "run")
        self.assertIn("file access is forbidden", r.errors[0])

    def test_inf_weight_schema(self):
        r = H.check(write(NAN_WEIGHT, "inf.py"), data_provider=synth_provider)
        self.assertFalse(r.ok)
        self.assertEqual(r.stage, "schema")

    def test_min_trades(self):
        r = H.check(write(NEVER_TRADES, "never.py"), data_provider=synth_provider)
        self.assertFalse(r.ok)
        self.assertEqual(r.stage, "trades")

    def test_alpha158_strategy_passes_health(self):
        code = CLEAN_SYNTH.replace(HEADER, HEADER + "from evolve.factors import alpha158 as A\n").replace(
            'up = c > ma', 'up = A.compute(data["SPY"], ["MA20"])["MA20"] < 1.0')
        r = H.check(write(code, "a158.py"), data_provider=synth_provider)
        self.assertTrue(r.ok, r.errors)

    def test_guard_data_is_train_only(self):
        d = synth_provider(None)
        d["SPY"] = pd.concat([d["SPY"], d["SPY"].iloc[-5:].set_axis(pd.bdate_range("2021-01-04", periods=5))])
        with self.assertRaises(RuntimeError):
            C.assert_train_only(d)

    def test_health_never_backtests(self):
        import backtester  # engine/backtester.py
        orig = backtester.run_backtest
        def boom(*a, **k):
            raise AssertionError("health check must not backtest")
        backtester.run_backtest = boom
        try:
            r = H.check(write(CLEAN_SYNTH, "clean2.py"), data_provider=synth_provider)
            self.assertTrue(r.ok)
        finally:
            backtester.run_backtest = orig

    def test_health_log_not_counted(self):
        H.check(write(LOOKAHEAD, "lookahead_log.py"), data_provider=synth_provider)
        with open(os.path.join(C.LOG_DIR, "health_log.jsonl")) as fh:
            rows = [json.loads(l) for l in fh]
        self.assertTrue(rows)
        self.assertTrue(all(r["counted_as_trial"] is False and r["performance_computed"] is False for r in rows))


class TestRepair(unittest.TestCase):
    def test_mock_llm_fixes_lookahead_in_one_round(self):
        calls = []
        def fix(code, fb):
            calls.append(fb)
            return code.replace("c.shift(-1) > ma", "c > ma")
        final, rep, log = R.repair_loop(LOOKAHEAD, fix, data_provider=synth_provider)
        self.assertTrue(rep.ok, rep.errors)
        self.assertEqual(len(calls), 1)
        self.assertIn("look-ahead", calls[0])
        self.assertNotIn("shift(-1)", final)

    def test_gives_up_after_max_rounds(self):
        n = []
        def bad_fix(code, fb):
            n.append(1)
            return code + f"\n# attempt {len(n)}\n"
        final, rep, log = R.repair_loop(LOOKAHEAD, bad_fix, max_rounds=3, data_provider=synth_provider)
        self.assertFalse(rep.ok)
        self.assertEqual(len(n), 3)
        self.assertEqual(len(log), 4)

    def test_extract_code(self):
        self.assertEqual(R.extract_code("x\n```python\nprint(1)\n```\n"), "print(1)\n")

    def test_openevolve_hook_with_mock_generate(self):
        def gen(prompt):
            self.assertIn("PRE-BACKTEST HEALTH CHECK FAILED", prompt)
            return "```python\n" + CLEAN_SYNTH + "```"
        old = C.train_data_for
        C.train_data_for = synth_provider
        try:
            out = R.openevolve_hook(LOOKAHEAD, CLEAN_SYNTH, gen)
        finally:
            C.train_data_for = old
        self.assertNotIn("shift(-1)", out)


class TestPositionsSimilarity(unittest.TestCase):
    def test_identical_and_disjoint(self):
        idx = pd.bdate_range("2000-01-03", periods=300)
        e = pd.Series(False, index=idx); e.iloc[[10, 100]] = True
        x = pd.Series(False, index=idx); x.iloc[[50, 150]] = True
        a = exposure_matrix({"SPY": pd.DataFrame({"entry": e, "exit": x})}, idx)
        b = exposure_matrix({"QQQ": pd.DataFrame({"entry": e, "exit": x})}, idx)
        self.assertAlmostEqual(score(similarity(a, a)), 1.0)
        self.assertLess(score(similarity(a, b)), 0.1)
        self.assertAlmostEqual(a["SPY"].sum(), 40 + 50)

    def test_max_hold(self):
        idx = pd.bdate_range("2000-01-03", periods=50)
        e = pd.Series(False, index=idx); e.iloc[5] = True
        a = exposure_matrix({"SPY": pd.DataFrame({"entry": e})}, idx, max_hold=3)
        self.assertEqual(int(a["SPY"].sum()), 3)


ACTIVE_RUN6B = os.path.join(ROOT, "tools", "paper", "strategies", "run6b_best_eb0ad26f.py")

CLEAN_REAL = HEADER + textwrap.dedent('''
    STRATEGY_META = {"id": "xlp_dip", "universe": ["XLP"], "entry_fill": "close", "exit_fill": "close", "max_hold_days": 5}
    # EVOLVE-BLOCK-START
    PARAMS = {"drop": -0.03, "days": 5}
    def generate_signals(data, params):
        c = data["XLP"]["Close"]
        r = c / c.shift(int(params["days"])) - 1.0
        return {"XLP": pd.DataFrame({"entry": r < float(params["drop"]), "exit": pd.Series(False, index=c.index),
                                     "weight": 0.5, "stop_dist": 0.08 * c}, index=c.index)}
    # EVOLVE-BLOCK-END
''')


class TestDedupReal(unittest.TestCase):
    """Uses the real reference cache (train period only). Builds it if missing."""

    @classmethod
    def setUpClass(cls):
        m = DEDUP._load_manifest()
        if not m.get("refs"):
            DEDUP.refresh_cache()

    def test_near_duplicate_of_active_tool_rejected(self):
        src = open(ACTIVE_RUN6B, encoding="utf-8").read()
        tweaked = src.replace('"vol_cap": 0.35', '"vol_cap": 0.33').replace('"spy_budget": 0.55', '"spy_budget": 0.60')
        self.assertNotEqual(src, tweaked)
        res = DEDUP.check(write(tweaked, "run6b_tweak.py"))
        self.assertTrue(res["duplicate"], res["top"][:2])
        self.assertGreaterEqual(res["best_score"], 0.8)
        self.assertEqual(res["top"][0]["category"], "active")
        self.assertFalse(res["counted_as_trial"])
        self.assertIn("DUPLICATE", DEDUP.feedback(res))

    def test_identical_seed_passes_as_reference(self):
        res = DEDUP.check(ACTIVE_RUN6B)
        self.assertTrue(res["is_reference"])
        self.assertFalse(res["duplicate"])

    def test_clean_candidate_passes_health_and_dedup(self):
        p = write(CLEAN_REAL, "clean_real.py")
        r = H.check(p)
        self.assertTrue(r.ok, r.errors)
        res = DEDUP.check(p)
        self.assertFalse(res["duplicate"], res["top"][:2])
        self.assertLess(res["best_score"], 0.8)

    def test_manifest_documents_not_covered(self):
        m = DEDUP._load_manifest()
        self.assertTrue(m.get("not_covered"))
        cats = {v["category"] for v in m["refs"].values() if v["status"] == "ok"}
        self.assertEqual(cats, {"active", "reserve", "rejected"})


class TestCards(unittest.TestCase):
    def test_sanitize_removes_2021_results_keeps_not_used(self):
        t = "训练夏普 0.8。2021+ 年化 12.5%，回撤 -9%。2021+ 未用。验证 2015–2020 通过。"
        s = CARDS.sanitize_text(t)
        self.assertNotIn("12.5", s)
        self.assertIn("2021+ 未用", s)
        self.assertIn("训练夏普 0.8", s)

    def test_validate_rejects_holdout_metrics(self):
        with self.assertRaises(ValueError):
            CARDS.write_card({"trial_id": "x", "verdict": "rejected", "metrics": {"holdout_cagr": 0.1},
                              "data_window": {"holdout": "sealed"}})
        card = CARDS.make_card(trial_id="t1", hypothesis="h", verdict="rejected",
                               metrics={"val_sharpe": 0.4, "holdout_sharpe": 1.2})
        self.assertNotIn("holdout_sharpe", card["metrics"])

    def test_card_keyed_to_ledger_row_and_retrieval(self):
        rows = [json.loads(l) for l in open(CARDS.LEDGER, encoding="utf-8")][:40]
        tmp = tempfile.mkdtemp(dir=_TMP)
        led = os.path.join(tmp, "ledger.jsonl")
        with open(led, "w", encoding="utf-8") as fh:
            for r in rows:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
        res = CARDS.backfill(led, cards_dir=os.path.join(tmp, "cards"))
        self.assertEqual(res["failed"], 0)
        self.assertEqual(res["new"], len(rows))
        cs = CARDS.load_cards(os.path.join(tmp, "cards"))
        self.assertEqual({c["trial_id"] for c in cs}, {r["trial_id"] for r in rows})
        self.assertTrue(all(c["ledger_entry_hash"] for c in cs))
        self.assertTrue(all(not CARDS.validate_card(c) for c in cs))
        hits = CARDS.related_cards(rows[0]["variant_name"] + " " + rows[0]["study_id"], k=4, cards=cs)
        self.assertTrue(3 <= len(hits) <= 5 or len(hits) == len([c for c in cs]))
        self.assertTrue(os.path.exists(os.path.join(tmp, "cards", "failure_archive.jsonl")))

    def test_retrieval_includes_failure(self):
        cs = [CARDS.make_card(trial_id=f"a{i}", hypothesis=f"spy trend filter variant {i}", verdict="observation")
              for i in range(5)]
        cs.append(CARDS.make_card(trial_id="f1", hypothesis="spy trend filter failed whipsaw", verdict="rejected",
                                  failure_reason="whipsaw in 2000-2002"))
        hits = CARDS.related_cards("spy trend filter", k=4, cards=cs)
        self.assertTrue(any(h["verdict"] == "rejected" for h in hits))
        body = CARDS.format_for_prompt(hits).split("\n", 1)[1]   # header line says "2021+ never shown"
        self.assertFalse(re.search(r"20(2[1-9])", body))


class TestWrapper(unittest.TestCase):
    def test_health_fail_never_reaches_base_and_not_counted(self):
        from evolve.guards import guarded_evaluator as G
        class Boom:
            def __getattr__(self, k):
                raise AssertionError("base evaluator must not run")
        G._BASE = Boom()
        res = G.evaluate_stage1(write(READER_2021_STATIC, "w_reader.py"))
        m = res.metrics if hasattr(res, "metrics") else res
        self.assertEqual(m["combined_score"], 0.0)
        self.assertEqual(m["guard_health_fail"], 1.0)

    def test_duplicate_never_reaches_base(self):
        from evolve.guards import guarded_evaluator as G
        class Boom:
            def __getattr__(self, k):
                raise AssertionError("base evaluator must not run")
        G._BASE = Boom()
        src = open(ACTIVE_RUN6B, encoding="utf-8").read().replace('"vol_cap": 0.35', '"vol_cap": 0.34')
        res = G.evaluate(write(src, "w_dup.py"))
        m = res.metrics if hasattr(res, "metrics") else res
        self.assertEqual(m.get("guard_duplicate"), 1.0)

    def test_clean_reaches_mock_base_and_is_counted(self):
        from evolve.guards import guarded_evaluator as G
        class Base:
            def evaluate(self, p):
                return {"combined_score": 0.42}
        G._BASE = Base()
        res = G.evaluate(write(CLEAN_REAL, "w_clean.py"))
        m = res.metrics if hasattr(res, "metrics") else res
        art = res.artifacts if hasattr(res, "artifacts") else res.get("_artifacts", {})
        self.assertEqual(m["combined_score"], 0.42)
        self.assertIn("RELEVANT PAST EXPERIMENTS", art["related_cards"])
        cnt = TC.count("unit_test")
        self.assertEqual(cnt["search_units_backtested"], 1)
        self.assertGreaterEqual(cnt["health_failed_not_counted"], 1)
        self.assertGreaterEqual(cnt["duplicates_not_counted"], 1)


def tearDownModule():
    shutil.rmtree(_TMP, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
