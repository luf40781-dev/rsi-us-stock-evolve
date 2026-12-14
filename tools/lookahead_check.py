#!/usr/bin/env python3
"""前视（未来函数）检查（P3；2026-12-02 用户 t744u 批准；总纲 v1.18 §17.2）。

静态部分：扫结果目录里的 *.py，命中下面任一写法就报问题，除非该行（或上一行）带 `# lookahead-ok: <理由>`：
  shift(-N)                   往未来取值
  .iloc[... + N]、[i+N]        下标往后取
  rolling(..., center=True)   居中窗口用到未来
  .shift(0)                   信号与成交同一根 K 线
  bfill / backfill / fillna(method='bfill')   用后面的数填前面
动态部分（库函数）：extra_delay_check(signal, ret) —— 信号不延迟与延迟 1 天各算一次夏普；
  不延迟的夏普明显高于延迟 1 天（高出 0.5 以上且超过 2 倍）→ 疑似前视，要求人工看。
接入点：tools/fam_assign.py precheck（族批开跑前检查本批目录和最近一批的模板脚本，模板命中只警告；本批目录命中则失败）；
        governance/ledger.py 写入闸（verdict 为 adopted/standby 的新行，目录日期 ≥ 2026-12-03，命中即拒写）。
不改交易、不改仓位。

用法：python3 tools/lookahead_check.py scan <目录> | python3 tools/lookahead_check.py --self-test
"""
from __future__ import annotations
import re, sys, tempfile
from pathlib import Path

PATTERNS = [
    ("shift(-N) 往未来取值", re.compile(r"\.shift\(\s*-\s*\d+")),
    ("下标往后取 [i+N]", re.compile(r"\.iloc\[[^\]:]*\w\s*\+\s*\d+\s*\]|\b\w+\[\s*[ijk]\s*\+\s*\d+\s*\]")),
    ("rolling(center=True)", re.compile(r"rolling\([^)]*center\s*=\s*True")),
    ("shift(0) 信号与成交同一根", re.compile(r"\.shift\(\s*0\s*\)")),
    ("bfill 用后面的数填前面", re.compile(r"\bbfill\b|\bbackfill\b|method\s*=\s*['\"](?:bfill|backfill)['\"]")),
]
OK_RE = re.compile(r"#\s*lookahead-ok:\s*\S+")


def scan_text(text: str, name: str = "?") -> list[str]:
    lines = text.splitlines(); out = []
    for i, ln in enumerate(lines):
        code = ln.split("#", 1)[0] if "lookahead-ok" not in ln else ln
        if "#" in ln and "lookahead-ok" not in ln:
            code = ln.split("#", 1)[0]
        for label, rx in PATTERNS:
            if rx.search(code):
                if OK_RE.search(ln) or (i > 0 and OK_RE.search(lines[i - 1])):
                    continue
                out.append("%s:%d %s：%s" % (name, i + 1, label, ln.strip()[:90]))
    return out


def scan_dir(d: Path) -> list[str]:
    out = []
    for f in sorted(Path(d).glob("*.py")):
        out += scan_text(f.read_text(encoding="utf-8", errors="ignore"), f.name)
    return out


def extra_delay_check(signal, ret) -> dict:
    """signal/ret 是等长序列；signal[t] 是 t 日收盘后得到的仓位。无延迟 = 当天收益用当天信号（前视）；正常 = 用前一天信号。"""
    import numpy as np
    s = np.asarray(signal, dtype=float); r = np.asarray(ret, dtype=float)
    def sh(x):
        sd = x.std(ddof=1)
        return float(x.mean() / sd * 252 ** 0.5) if sd > 1e-15 else 0.0
    same, lag1 = sh(s * r), sh(s[:-1] * r[1:])
    return {"sharpe_same_day": round(same, 4), "sharpe_lag1": round(lag1, 4),
            "suspect": bool(same - lag1 > 0.5 and same > 2 * max(lag1, 0.0))}


def self_test() -> int:
    bad = "x = a.shift(-1)\ny = b.rolling(5, center=True).mean()\nz = df.iloc[i + 1]\nq = c.shift(0)\nw = d.bfill()\n"
    assert len(scan_text(bad)) == 5, scan_text(bad)
    ok = "# lookahead-ok: 月末日历标记，不是价格信号\nme = m != m.shift(-1)\nu = m.shift(1)  # shift(-1) 只是注释\n"
    assert scan_text(ok) == [], scan_text(ok)
    assert len(scan_text("v = m.shift(-1)  # lookahead-ok:\n")) == 1, "理由不能为空"
    import numpy as np
    rng = np.random.default_rng(3); r = rng.normal(0, 0.01, 2000)
    leak = np.sign(r)                      # 看到当天收益再定仓位
    clean = np.sign(rng.normal(0, 1, 2000))
    assert extra_delay_check(leak, r)["suspect"] and not extra_delay_check(clean, r)["suspect"]
    with tempfile.TemporaryDirectory() as t:
        (Path(t) / "run.py").write_text(bad); assert len(scan_dir(Path(t))) == 5
    print("SELF-TEST OK lookahead_check：5 类写法全抓到；带理由的 lookahead-ok 放行、空理由不放行；二次延迟能分出泄漏信号和正常信号")
    return 0


if __name__ == "__main__":
    if "--self-test" in sys.argv: sys.exit(self_test())
    if len(sys.argv) >= 3 and sys.argv[1] == "scan":
        p = scan_dir(Path(sys.argv[2])); print("\n".join(p) if p else "PASS"); sys.exit(1 if p else 0)
    print(__doc__); sys.exit(2)
