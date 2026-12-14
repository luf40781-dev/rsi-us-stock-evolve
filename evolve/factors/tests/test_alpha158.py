"""Tests for evolve/factors/alpha158.py.

Run: cd /workspace/rsi-trading && /workspace/openevolve/.venv/bin/python -m unittest evolve.factors.tests.test_alpha158 -v
Synthetic data only (1995-2014); no file access by the library; no 2021+ data.
"""
import ast
import math
import os
import random
import sys
import unittest

import numpy as np
import pandas as pd

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
sys.path.insert(0, ROOT)
from evolve.factors import alpha158 as A  # noqa: E402

QLIB_LOADER = "/workspace/refs/qlib/qlib/contrib/data/loader.py"


def synth(n=1500, seed=7, start="2003-01-02"):
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range(start, periods=n)
    c = 50 * np.exp(np.cumsum(rng.normal(0.0002, 0.015, n)))
    o = c * (1 + rng.normal(0, 0.004, n))
    h = np.maximum(o, c) * (1 + rng.uniform(0, 0.01, n))
    l = np.minimum(o, c) * (1 - rng.uniform(0, 0.01, n))
    v = rng.integers(1e5, 5e6, n).astype(float)
    df = pd.DataFrame({"Open": o, "High": h, "Low": l, "Close": c, "Volume": v}, index=idx)
    assert df.index.max() < pd.Timestamp("2021-01-01")
    return df


# ---- literal re-implementations of Qlib operator semantics (window = rows max(0,i-d+1)..i) ----
def win(x, i, d):
    return x[max(0, i - d + 1): i + 1]


class QlibCythonOLS:
    """Pure-python transliteration of qlib/data/_libs/rolling.pyx Slope/Resi/Rsquare update()."""

    def __init__(self, window):
        self.w = window
        self.barv = [math.nan] * window
        self.na = window
        self.i_sum = self.x_sum = self.x2_sum = self.y_sum = self.y2_sum = self.xy_sum = 0.0

    def update(self, val):
        self.barv.append(val)
        self.xy_sum = self.xy_sum - self.y_sum
        self.x2_sum = self.x2_sum + self.i_sum - 2 * self.x_sum
        self.x_sum = self.x_sum - self.i_sum
        f = self.barv.pop(0)
        if not math.isnan(f):
            self.i_sum -= 1
            self.y_sum -= f
            self.y2_sum -= f * f
        else:
            self.na -= 1
        if math.isnan(val):
            self.na += 1
        else:
            self.i_sum += 1
            self.x_sum += self.w
            self.x2_sum += self.w * self.w
            self.y_sum += val
            self.y2_sum += val * val
            self.xy_sum += self.w * val
        N = self.w - self.na
        den = (N * self.x2_sum - self.x_sum * self.x_sum)
        slope = (N * self.xy_sum - self.x_sum * self.y_sum) / den if den else math.nan
        resi = math.nan
        if N and den:
            interp = self.y_sum / N - slope * self.x_sum / N
            resi = val - (slope * self.w + interp)
        dd = den * (N * self.y2_sum - self.y_sum * self.y_sum)
        rsq = ((N * self.xy_sum - self.x_sum * self.y_sum) / math.sqrt(dd)) ** 2 if dd > 0 else math.nan
        return slope, resi, rsq


def ref_rank_pct(w):
    last = w[-1]
    less = np.sum(w < last)
    eq = np.sum(w == last)
    return (less + (eq + 1) / 2.0) / len(w)


class TestTable(unittest.TestCase):
    def test_count_and_unique(self):
        self.assertEqual(len(A.FACTOR_NAMES), 158)
        self.assertEqual(len(set(A.FACTOR_NAMES)), 158)

    @unittest.skipUnless(os.path.exists(QLIB_LOADER), "qlib clone not present")
    def test_matches_qlib_source_exactly(self):
        """Exec Qlib's own get_feature_config (extracted from the clone) and compare names + expressions."""
        src = open(QLIB_LOADER, encoding="utf-8").read()
        tree = ast.parse(src)
        fn = None
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef) and node.name == "Alpha158DL":
                fn = [n for n in node.body if isinstance(n, ast.FunctionDef) and n.name == "get_feature_config"][0]
        fn.decorator_list = []
        ns = {}
        exec(compile(ast.Module(body=[fn], type_ignores=[]), "qlib_loader", "exec"), ns)
        conf = {"kbar": {}, "price": {"windows": [0], "feature": ["OPEN", "HIGH", "LOW", "VWAP"]}, "rolling": {}}
        fields, names = ns["get_feature_config"](conf)
        self.assertEqual(names, A.FACTOR_NAMES)
        mine = {r["name"]: r["expr"] for r in A.factor_table()}
        for n, f in zip(names, fields):
            self.assertEqual(mine[n].replace(" ", ""), f.replace(" ", ""), n)

    def test_label_is_not_a_feature(self):
        self.assertNotIn("LABEL0", A.FACTOR_NAMES)
        with self.assertRaises(KeyError):
            A.compute(synth(100), ["LABEL0"])
        with self.assertRaises(ValueError):
            A.ref(synth(50)["Close"], -1)


class TestSemantics(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.df = synth()
        cls.F = A.compute(cls.df)

    def test_kbar_price(self):
        d = self.df
        o, h, l, c = d.Open, d.High, d.Low, d.Close
        np.testing.assert_allclose(self.F.KMID, (c - o) / o)
        np.testing.assert_allclose(self.F.KUP2, (h - np.maximum(o, c)) / (h - l + 1e-12))
        np.testing.assert_allclose(self.F.KSFT, (2 * c - h - l) / o)
        np.testing.assert_allclose(self.F.VWAP0, ((h + l + c) / 3) / c)   # documented VWAP substitute
        np.testing.assert_allclose(self.F.HIGH0, h / c)

    def test_rolling_spot_checks(self):
        d = self.df
        c, h, l, v = (d[k].to_numpy() for k in ("Close", "High", "Low", "Volume"))
        rng = random.Random(3)
        rows = [0, 1, 4, 59] + rng.sample(range(60, len(d)), 25)
        for dd in A.WINDOWS:
            for i in rows:
                F = self.F.iloc[i]
                wc = win(c, i, dd)
                self.assertAlmostEqual(F[f"MA{dd}"], wc.mean() / c[i], places=10)
                if len(wc) > 1:
                    self.assertAlmostEqual(F[f"STD{dd}"], wc.std(ddof=1) / c[i], places=10)
                self.assertAlmostEqual(F[f"QTLU{dd}"], np.quantile(wc, 0.8) / c[i], places=10)
                self.assertAlmostEqual(F[f"MAX{dd}"], win(h, i, dd).max() / c[i], places=12)
                self.assertAlmostEqual(F[f"RANK{dd}"], ref_rank_pct(wc), places=12)
                self.assertAlmostEqual(F[f"IMAX{dd}"], (np.argmax(win(h, i, dd)) + 1) / dd, places=12)
                self.assertAlmostEqual(F[f"IMIN{dd}"], (np.argmin(win(l, i, dd)) + 1) / dd, places=12)
                mn, mx = win(l, i, dd).min(), win(h, i, dd).max()
                self.assertAlmostEqual(F[f"RSV{dd}"], (c[i] - mn) / (mx - mn + 1e-12), places=10)
                if i >= dd:
                    self.assertAlmostEqual(F[f"ROC{dd}"], c[i - dd] / c[i], places=12)
                    lv = np.log(win(v, i, dd) + 1)
                    self.assertAlmostEqual(F[f"CORR{dd}"], np.corrcoef(wc, lv)[0, 1], places=8)
                    up = np.array([c[k] > c[k - 1] for k in range(i - dd + 1, i + 1)], float)
                    self.assertAlmostEqual(F[f"CNTP{dd}"], up.mean(), places=12)
                    dc = np.diff(c[i - dd: i + 1])
                    self.assertAlmostEqual(F[f"SUMP{dd}"], np.clip(dc, 0, None).sum() / (np.abs(dc).sum() + 1e-12), places=10)
                    dv = np.diff(v[i - dd: i + 1])
                    self.assertAlmostEqual(F[f"VSUMD{dd}"], (np.clip(dv, 0, None).sum() - np.clip(-dv, 0, None).sum()) / (np.abs(dv).sum() + 1e-12), places=10)
                    x = np.abs(c[i - dd + 1: i + 1] / c[i - dd: i] - 1) * v[i - dd + 1: i + 1]
                    self.assertAlmostEqual(F[f"WVMA{dd}"], x.std(ddof=1) / (x.mean() + 1e-12), places=8)
                    self.assertAlmostEqual(F[f"VMA{dd}"], win(v, i, dd).mean() / (v[i] + 1e-12), places=10)

    def test_first_row_qlib_min_periods(self):
        # Qlib: min_periods=1 -> MA on row 0 = close/close = 1; CNTP row 0 = 0 (NaN comparison is False)
        self.assertAlmostEqual(self.F.MA5.iloc[0], 1.0)
        self.assertEqual(self.F.CNTP5.iloc[0], 0.0)
        self.assertTrue(np.isnan(self.F.STD5.iloc[0]))

    def test_ols_matches_qlib_cython_transliteration(self):
        c = self.df.Close.to_numpy().copy()
        c[200] = np.nan                        # Qlib skips NaN inside the window
        s = pd.Series(c, index=self.df.index)
        for dd in A.WINDOWS:
            q = QlibCythonOLS(dd)
            ref = np.array([q.update(x) for x in c])
            mine_b, mine_r, mine_q = A.slope(s, dd).to_numpy(), A.resi(s, dd).to_numpy(), A.rsquare(s, dd).to_numpy()
            for i in list(range(2, 70)) + list(range(195, 270)) + list(range(1000, 1050)):
                if np.isfinite(ref[i, 0]):
                    self.assertAlmostEqual(mine_b[i], ref[i, 0], delta=1e-6 * max(1, abs(ref[i, 0])), msg=(dd, i))
                if np.isfinite(ref[i, 1]):
                    self.assertAlmostEqual(mine_r[i], ref[i, 1], delta=1e-6 * max(1, abs(ref[i, 1])), msg=(dd, i))
                if np.isfinite(ref[i, 2]) and np.isfinite(mine_q[i]):
                    self.assertAlmostEqual(mine_q[i], ref[i, 2], delta=1e-6, msg=(dd, i))


class TestCausality(unittest.TestCase):
    def test_truncation_leaves_past_unchanged(self):
        df = synth(1600, seed=11)
        full = A.compute(df)
        rng = random.Random(5)
        for cut in sorted(rng.sample(range(80, len(df) - 1), 8)):
            tr = A.compute(df.iloc[: cut + 1])
            a, b = tr.to_numpy(), full.iloc[: cut + 1].to_numpy()
            same = np.isclose(a, b, rtol=1e-9, atol=1e-12, equal_nan=True)
            bad = np.argwhere(~same)
            self.assertEqual(len(bad), 0, f"cut {df.index[cut].date()}: {[full.columns[j] for _, j in bad[:5]]}")

    def test_no_forward_ops_in_source(self):
        src = open(A.__file__, encoding="utf-8").read()
        self.assertNotIn("shift(-", src)
        self.assertNotIn("center=True", src)
        code_only = src.replace(A.__doc__, "").replace(A.LABEL_EXPR, "")
        self.assertNotRegex(code_only, r"Ref\(\$\w+,\s*-\d")


class TestNoFileAccess(unittest.TestCase):
    def test_library_does_no_io_and_passes_static_rules(self):
        from evolve.guards import common as C
        from evolve.guards import health as H
        with C.no_file_io():
            A.compute(synth(300))
        src = open(A.__file__, encoding="utf-8").read()
        tree = ast.parse(src)
        calls = {n.func.attr for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
        self.assertFalse(calls & H.FORBIDDEN_ATTRS)
        names = {n.func.id for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
        self.assertFalse(names & H.FORBIDDEN_CALLS)


class TestGuardAllowlist(unittest.TestCase):
    def test_alpha158_import_whitelisted_others_not(self):
        from evolve.guards import health as H
        ok1 = "import numpy as np\nfrom evolve.factors import alpha158 as A\n"
        ok2 = "import evolve.factors.alpha158 as A\n"
        bad1 = "from evolve.guards import common\n"
        bad2 = "from evolve.factors import something_else\n"
        bad3 = "import evolve.guards.common\n"
        self.assertEqual(H.static_scan(ok1), [])
        self.assertEqual(H.static_scan(ok2), [])
        for b in (bad1, bad2, bad3):
            self.assertTrue(H.static_scan(b), b)


if __name__ == "__main__":
    unittest.main()
