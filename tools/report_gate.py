#!/usr/bin/env python3
"""汇报员统一出口闸门（七模块草图结论 3 / t866u：每日盈亏汇报散在 ib 等例程里，没有一个统一把关）。
任何要发给你的盈亏 / 净值 / 交易汇报，发出前都过这一道（例程提示词里调用；夜检跑自测 + 抽查当天 pnl 表）：
  ① 第一行是链条状态（results/paper/chain_status/<日期>.json 的 first_line；交易日缺文件 = 先跑 tools/paper/chain_status.py）；
  ② 有统一盈亏表（表头含「| 线 | 当前净值 |」和「11/30 起赚/亏」「开始以来赚/亏」，t736u / C78）；
  ③ 没有裸写「未知」（t785u：先查日志和账本）；
  ④ 3 个以上 $ 金额必须有 Markdown 表格（M101，复用 tools/check_ib_evening_report.py 的规矩）。
用法：python3 tools/report_gate.py --draft 文件 [--date YYYY-MM-DD]   |  python3 tools/report_gate.py --self-test  |  python3 tools/report_gate.py --nightly
退出码 0 通过；1 不合规（不得发出）。只读。"""
from __future__ import annotations
import argparse, datetime as dt, json, re, sys
from pathlib import Path
R = Path(__file__).resolve().parent.parent


def problems(text: str, date: str, root: Path = R) -> list[str]:
    out = []
    cs = root / f"results/paper/chain_status/{date}.json"
    first = next((l.strip() for l in text.splitlines() if l.strip()), "")
    if cs.exists():
        fl = json.loads(cs.read_text(encoding="utf-8")).get("first_line", "")
        if fl and fl not in first:
            out.append(f"第一行不是链条状态（应为：{fl}）")
    elif dt.date.fromisoformat(date).weekday() < 5:
        out.append(f"没有 {cs.relative_to(root)}：先跑 python3 tools/paper/chain_status.py --date {date}")
    if "$" in text or "净值" in text:
        if "| 线 | 当前净值 |" not in text:
            out.append("缺统一盈亏表（表头「| 线 | 当前净值 | …」）")
        else:
            for col in ("11/30 起赚/亏", "开始以来赚/亏"):
                if col not in text:
                    out.append(f"统一盈亏表缺列「{col}」")
    if re.search(r"(?<!「)未知(?!」)", text) and "已查" not in text:   # 引号里的「未知」是规矩说明，不算
        out.append("出现「未知」：先查日志和账本（t785u），查不到要写明查了哪里（含「已查」）")
    if len(re.findall(r"\$\s?[\d,]+", text)) >= 3 and not re.search(r"^\|.*\|\s*$", text, re.M):
        out.append("3 个以上金额却没有 Markdown 表格（M101）")
    return out


def self_test():
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        r = Path(d); (r / "results/paper/chain_status").mkdir(parents=True)
        (r / "results/paper/chain_status/2026-12-04.json").write_text(json.dumps({"first_line": "链条完整：x"}), encoding="utf-8")
        good = "链条完整：x\n\n| 线 | 当前净值 | 最近交易日赚/亏 | 11/30 起赚/亏 | 开始以来赚/亏 |\n|---|---|---|---|---|\n| 动量线 | $1 | $2 | $3 | $4 |\n"
        assert not problems(good, "2026-12-04", r), problems(good, "2026-12-04", r)
        assert problems("今天赚了 $1、$2、$3，原因未知", "2026-12-04", r)
        assert any("链条" in p or "chain_status" in p for p in problems(good, "2026-12-03", r))
    print("SELF-TEST OK report_gate")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("--draft"); ap.add_argument("--date"); ap.add_argument("--self-test", action="store_true"); ap.add_argument("--nightly", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        self_test(); sys.exit(0)
    if a.nightly:   # 夜检：抽查统一盈亏表底稿本身合规（它是所有汇报的表格来源）
        t = (R / "results/paper/pnl_table_latest.md").read_text(encoding="utf-8")
        p = [x for x in problems(t, dt.date.today().isoformat()) if "第一行" not in x and "chain_status" not in x]
        print(("FAIL 汇报出口闸门（统一盈亏表底稿）：" + "；".join(p)) if p else "OK 汇报出口闸门：统一盈亏表底稿合规；各例程发出前调用 tools/report_gate.py --draft")
        sys.exit(1 if p else 0)
    d = a.date or dt.date.today().isoformat()
    p = problems(Path(a.draft).read_text(encoding="utf-8"), d)
    if p:
        print("FAIL 汇报出口闸门：" + "；".join(p)); sys.exit(1)
    print("OK 汇报出口闸门")
