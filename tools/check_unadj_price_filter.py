#!/usr/bin/env python3
"""M045 防线：Sharadar 价格门槛必须用真正未复权价 closeunadj。

背景（2026-11-30，turtle-soup-1130 发现）：results/stockbee_mb_2026-11-24/build_panel.py 把拆股调整后的 `close`
当成「未复权收盘」做 >=10 美元门槛（AAPL 1998-01-02 close=0.145、closeunadj=16.25），日后大幅拆股的股票被提前排除。
lance_rsv_2026-11-24 也复用了同样写法。

检查（对 results/**.py 与 tools/**.py 中 mtime >= CUTOFF 的新脚本；旧脚本按原样留档，不改）：
  1. 不许读取已知有偏的共用面板 results/stockbee_mb_2026-11-24/panel_pre2021（PANEL_DIR）。
  2. 若脚本读 Sharadar 个股（stocks.parquet）且出现价格门槛关键字（MIN_UNADJ / min_price / 未复权 / unadj / >= 10 美元类常量名），
     则必须出现字符串 closeunadj。
  3. C207（2026-12-04）：只有真正读数据的脚本才算「读 Sharadar 个股」——全文须有 dataset( / read_parquet( / read_table( / ParquetFile(
     调用；只把「stocks.parquet / 未复权」写进 PREREG 文字的生成器（族批 _mkprereg.py）不算（12/04 四批 _mkprereg.py 误报即此）。
  4. C207（2026-12-04）：反向错误也拦——Sharadar SEP 的 volume 是拆股调整后的股数，closeunadj × volume 会把成交额放大「日后拆股倍数」
     （AAPL 1998-01-02：closeunadj 16.25 × volume 7.18 亿 = 117 亿美元，真实约 1.04 亿；close 0.145 × 7.18 亿 才对），
     用它做成交额门槛 / 排名 = 用到未来拆股信息。成交额须用 close × volume（两者同为拆股调整口径）。
退出码 0 = 没重犯；1 = 重犯告警（列出文件）。自测：tools/test_check_unadj_price_filter.py
"""
import os, re, sys, datetime as dt
from pathlib import Path
REPO = Path(__file__).resolve().parent.parent
CUTOFF = dt.datetime(2026, 11, 30, 10, 0).timestamp()
SELF = {"tools/check_unadj_price_filter.py", "tools/test_check_unadj_price_filter.py", "results/m045_unadj_filter_2026-11-30/impact.py"}
BAD_PANEL = re.compile(r"panel_pre2021|PANEL_DIR")
READS_SEP = re.compile(r"stocks\.parquet")
PRICE_KW = re.compile(r"MIN_UNADJ|min_unadj|min_price|MIN_PRICE|未复权|unadj")
READ_CALL = re.compile(r"\b(?:dataset|read_parquet|read_table|ParquetFile)\s*\(")
# C207：closeunadj（或其宽表变量 CU / cu_w / CUn）× 拆股调整 volume（Vw / Vn / vol_w / ["volume"]）
DV_UNADJ = re.compile(
    r"(?:\[\s*[\"']closeunadj[\"']\s*\]|\bCU\w*|\bcu_w\b)"
    r"(?:\s*\.\s*to_numpy\([^)]*\))?(?:\s*\.\s*astype\([^)]*\))?"
    r"\s*\*\s*"
    r"(?:\w+\s*\[\s*[\"']volume[\"']\s*\]|\bV[wn]\w*|\bvol_w\b)")
# C174（2026-12-03 夜检）：只看 mtime 判「新/旧脚本」会被盒子整体恢复骗——12/03 约 11:47–11:53 盒子恢复把
# results/ 下 502/532 个 .py 的 mtime 改成当天，5 个按原样留档的旧有偏脚本被当成「新改的」报 M045 重犯（12/02 夜检还是 OK）。
# 改为：已按原样留档的旧脚本按内容 sha256 冻结（只在同目录有 M045_NOTE.md 时认）；内容一变（被人改过/复用）立刻报警，
# 不再依赖 mtime。哈希于 2026-12-03 22:5x 取自当前文件（恢复后内容，12/02 夜检时这些文件尚在 CUTOFF 之前、未被报）。
import hashlib
ARCHIVED_ORIGINALS = {
    "results/stockbee_ep_2026-11-24/run_ep.py": "5f20512f8980f7a5cd9b21281c289cac1e9c6f4d26a850f455c79c07b33717ca",
    "results/stockbee_mb_2026-11-24/run_mb.py": "b3c24a9915eb03e0f14916e16e46eadd08380bdd5757c5e99241aa708cffe5f7",
    "results/stockbee_mb_2026-11-24/stockbee_lib.py": "4680816a90af92d27dc14467e9bc76bae6dc827dfc955ca773885adb095edba3",
    "results/stockbee_mb_2026-11-24/build_panel.py": "5ca64e55cb4db67e71e2e7f3b98744533d2bcd1f2736363279b5ea5fb8ce96f3",
    "results/lance_rsv_2026-11-24/run_lance.py": "f7b0cb5b5f42c2a835f5bd63c69b6e9a2e436c84cfaa28d30628286d10a9a4a7",
    # C207（2026-12-04 夜检）：closeunadj × 拆股调整 volume 的成交额（第 4 条）。结果按原样留档，受影响条目见各目录 M045_NOTE.md，
    # 12/04 四个族批的受影响 tip 由 dated_jobs c207-dv-rerun-12-06 重跑；11/24 三个旧研究（总账已判 rejected）只标注。哈希取自 2026-12-04 当前文件。
    "results/fam_2026-12-04-10/run.py": "e5605aae341aac59a9e9290761f383dec3dfed2c2385533b22482df3fc802455",
    "results/fam_2026-12-04-10/_specs_b.py": "a8db4c974fec465bfa3c733ae4b9955c5bfb2d80cb96226dfbfb4cc58c999afa",
    "results/fam_2026-12-04-13/run.py": "e0f70deab20d0a5549d39fb36d81bc8e575a3257383119023b4a70e39133ab48",
    "results/fam_2026-12-04-13/_specs.py": "d372bffa4411c145c92df1dae44a81120eb973d8b3a86732a9f12cf9a295a903",
    "results/fam_2026-12-04-16/run.py": "444076231236e4c43b8bcf7486d19ae585f81b65502c0eb852a0b3d02932d0aa",
    "results/fam_2026-12-04-16/_specs.py": "24b01c6751ed12fd3e42b937e83fcf0c1b0d78a842d0e9ccb18ec58315b5d48e",
    "results/breakout_eod_followthrough_2026-11-24/run_breakout_eod.py": "aa1bd448c30c05b5097bbb13143daff514a58ef014077b2b8e0352d24fb963c8",
    "results/bull_pullback_eod_swing_2026-11-24/run_bull_pullback_eod.py": "d945f71c3b2a6e8db4db8f526ecf49cd0cd304f096d811e93f50c1475c55bbf3",
    "results/ict_sweep_fvg_daily_2026-11-24/run_ict_sweep_fvg.py": "d40f1c40bda1a8596aea4c40f14861bdbec53d2effd77a1d50d9e923577af61b",
}


def archived_status(repo: Path, rel: str):
    """返回 None（不在留档单）/ 'frozen'（内容与留档一致，按原样留档放行）/ 'changed'（留档旧脚本内容被改）。"""
    want = ARCHIVED_ORIGINALS.get(rel)
    if want is None:
        return None
    p = repo / rel
    if not (p.parent / "M045_NOTE.md").is_file():
        return "changed"
    try:
        got = hashlib.sha256(p.read_bytes()).hexdigest()
    except OSError:
        return "changed"
    return "frozen" if got == want else "changed"


def scan_file(path: Path) -> list[str]:
    try:
        txt = path.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return []
    probs = []
    if BAD_PANEL.search(txt) and "stockbee" in txt:
        probs.append("读取了已知有偏的 stockbee 共用面板 panel_pre2021（价格门槛用了拆股调整 close）")
    reads = bool(READS_SEP.search(txt) and READ_CALL.search(txt))
    if reads and PRICE_KW.search(txt) and "closeunadj" not in txt:
        probs.append("读 Sharadar 个股并有价格门槛关键字，但全文没有 closeunadj")
    for m in DV_UNADJ.finditer(txt):
        ln = txt.count("\n", 0, m.start()) + 1
        probs.append(f"第 {ln} 行用 closeunadj × 拆股调整 volume 算成交额（放大日后拆股倍数，前视）：{m.group(0)[:60]}；成交额应为 close × volume")
        break
    return probs


def main(argv=None, repo: Path = None) -> int:
    repo = repo or REPO
    roots = [repo / "results", repo / "tools"]
    bad = []
    for root in roots:
        for p in root.rglob("*.py"):
            rel = str(p.relative_to(repo))
            if rel in SELF or ".bak" in p.name:
                continue
            st = archived_status(repo, rel)
            if st == "frozen":
                continue          # 按原样留档的旧有偏脚本，内容没变：不论 mtime
            if st == "changed":
                bad.append(f"{rel}: 按原样留档的 M045 旧有偏脚本内容被改了（sha256 与留档不一致或缺 M045_NOTE.md）——不许复用/改写有偏面板脚本")
                continue
            try:
                if p.stat().st_mtime < CUTOFF:
                    continue
            except OSError:
                continue
            for msg in scan_file(p):
                bad.append(f"{rel}: {msg}")
    if bad:
        print("⚠ M045 重犯：")
        for b in bad:
            print("  -", b)
        return 1
    print("OK M045：2026-11-30 之后的新脚本没有用拆股调整 close 做未复权价格门槛，也没有读有偏面板，也没有用 closeunadj × 拆股调整 volume 算成交额（C207）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
