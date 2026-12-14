#!/usr/bin/env python3
import sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_unadj_price_filter as c

class T(unittest.TestCase):
    def w(self, txt):
        d = Path(tempfile.mkdtemp()); p = d / "x.py"; p.write_text(txt, encoding="utf-8"); return p
    def test_bad_close_filter(self):
        self.assertTrue(c.scan_file(self.w('ds.dataset("stocks.parquet")\nMIN_UNADJ = 10.0\nprior = close.shift(1) >= MIN_UNADJ\n')))
    def test_good_closeunadj(self):
        self.assertEqual(c.scan_file(self.w('ds.dataset("stocks.parquet")\nMIN_UNADJ = 10.0\nprior = df.closeunadj.shift(1) >= MIN_UNADJ\n')), [])
    def test_bad_panel(self):
        self.assertTrue(c.scan_file(self.w('from stockbee_lib import PANEL_DIR\nbars = read(PANEL_DIR / "bars.parquet")\n# stockbee\n')))
    def test_no_price_filter(self):
        self.assertEqual(c.scan_file(self.w('ds.dataset("stocks.parquet")\nx = 1\n')), [])
    def test_archived_frozen_and_changed(self):
        # C174：留档旧脚本 mtime 被恢复改成新日期 → 内容没变放行；内容改了 → 报警；缺 M045_NOTE.md → 报警
        import hashlib, os, time
        r = Path(tempfile.mkdtemp()); d = r / "results/old_x"; d.mkdir(parents=True); (r / "tools").mkdir()
        f = d / "run.py"; body = b"from stockbee_lib import PANEL_DIR  # stockbee panel_pre2021\n"; f.write_bytes(body)
        (d / "M045_NOTE.md").write_text("note", encoding="utf-8")
        os.utime(f, (time.time(), time.time()))
        old = dict(c.ARCHIVED_ORIGINALS)
        try:
            c.ARCHIVED_ORIGINALS.clear(); c.ARCHIVED_ORIGINALS["results/old_x/run.py"] = hashlib.sha256(body).hexdigest()
            self.assertEqual(c.main([], repo=r), 0)
            f.write_bytes(body + b"x = 1\n")
            self.assertEqual(c.main([], repo=r), 1)
            f.write_bytes(body); (d / "M045_NOTE.md").unlink()
            self.assertEqual(c.main([], repo=r), 1)
            c.ARCHIVED_ORIGINALS.clear()
            (d / "M045_NOTE.md").write_text("note", encoding="utf-8")
            self.assertEqual(c.main([], repo=r), 1)   # 不在留档单的新 mtime 脚本照旧报
        finally:
            c.ARCHIVED_ORIGINALS.clear(); c.ARCHIVED_ORIGINALS.update(old)
    def test_prereg_text_generator_not_flagged(self):
        # C207：族批 _mkprereg.py 只把「stocks.parquet / 未复权收盘≥$5」写进 PREREG 文字，不读数据 → 不算
        self.assertEqual(c.scan_file(self.w('T = """个股：Sharadar SEP stocks.parquet；未复权收盘≥$5"""\nopen("PREREG.md","w").write(T)\n')), [])
    def test_dollar_volume_closeunadj_times_adjusted_volume(self):
        # C207：closeunadj × 拆股调整 volume = 成交额 × 日后拆股倍数（前视）
        for bad in ('_dv20 = (CU * Vw).rolling(20).mean()\n',
                    'DV50 = pd.DataFrame(CU.to_numpy().astype(np.float32) * Vn).rolling(50).mean()\n',
                    'df["dv"] = df["closeunadj"] * df["volume"]\n',
                    'dv = cu_w * vol_w\n'):
            self.assertTrue(c.scan_file(self.w(bad)), bad)
        for good in ('dv = (cl_w * vol_w)\nx = cu_w >= 5.0\n', 'df["dv"] = df["close"] * df["volume"]\n', 'ok = (CU > 1) & (dv20 > 2e7)\n'):
            self.assertEqual(c.scan_file(self.w(good)), [], good)
    def test_repo_now(self):
        self.assertEqual(c.main([]), 0)

if __name__ == "__main__":
    unittest.main()
