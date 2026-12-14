#!/usr/bin/env python3
"""宪法正文只放可执行规矩（t682u，2026-12-01；错误记录 M069）。

两部宪法（最新《交易宪法》《动量线宪法》）正文里每一条条款单元（与 tools/check_constitution_in_effect.py 同一套切分：
现行条款小节里的每个编号项 / 列表项 / 表格行 / 独立段落；带缩进的子项并进上一条一起看），都必须写出一个可执行的动作。
报警：
  1. 说明 / 一次性更正文字进了正文：命中「现状、仅作参照、写错了、误写、更正、原写、本版只、本版没有、只是记账、C数字 事实、
     版本标签 / 文件标签、不再这样定位、原文保留、示意、不受影响」之类说明词，又没有硬性动作词（必须、须、不许、不得、禁止、一律、
     以…为准、只能、不准、报警、否决、先问）；
  2. 整条没有任何动作词（必须 / 不许 / 按 / 用 / 只 / 买 / 卖 / 记 / 报 …）。
不报：YAML 配置键（本身就是配置）；动量线工具的统一格式字段（来源 / 已做检验与结果 等，第 10 节第 7 步要求，动作在「硬规则」）；
以冒号结尾的引导句（动作在子项里，子项并入一起看）。
说明文字的去处：交易宪法放「说明（不是条款）」节或「变更记录」；动量线宪法放变更记录（第 8 节自 v2.60 起只留一行指针，C229 / U06，不再放说明文字）——这些小节本来就不算条款。
「锁定前」：tools/constitution_version/alloc.py commit 提交新版本前跑同一检查（交易宪法 / 动量线宪法），不过就拒绝提交。
用法：
  python3 tools/check_constitution_body_actions.py               # 夜检两部最新宪法
  python3 tools/check_constitution_body_actions.py --file X.md --doc 交易宪法   # 检查一份草稿
  python3 tools/check_constitution_body_actions.py --self-test
"""
from __future__ import annotations
import argparse, re, sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))
import check_constitution_in_effect as CE  # noqa: E402

DESC = re.compile(r"现状|仅作参照|写错了|误写|更正|原写|本版只|本版没有|只是记账|C\d+ ?事实|版本标签|文件标签|标签写错|不再这样定位|原文保留|示意|不受影响")
STRONG = re.compile(r"必须|须|不许|不得|禁止|一律|以[^。；]{0,24}为准|只能|不准|报警|否决|先问")
ACT = re.compile(r"必须|须|不许|不得|禁止|一律|为准|只能|只有|不准|报警|否决|照样适用|不做|不追|不动|不改|不读|不加|不借|允许|"
                 r"按|用|只|先|再|要|才|即|就|看|叫|算|记|挂|卖|买|报|写|跑|列|停|留|锁|减|加|进|出|换|查|测|定|"
                 r"条件|上限|下限|门槛|≤|≥|<|>|=")
TOOL_FIELD = re.compile(r"^(来源|已做检验与结果|适用行情与触发条件|失效情形与何时不用|硬规则)[：:（(]")


def units_full(doc: str, text: str) -> list:
    """与 CE.extract 同样切分，但返回 (key, 全文含子项)；不含 YAML。"""
    cfg = CE.DOCS[doc]; out = []; cur = None; n = 0; in_code = False; prev_table = False
    for line in text.splitlines():
        if line.startswith("```"):
            in_code = not in_code; continue
        if in_code:
            continue
        m = re.match(r"^(#{2,3}) (.*)", line)
        if m:
            title = m.group(2).strip()
            cur = title if any(re.match(p, title) for p in cfg["sections"]) else None
            n = 0; prev_table = False; continue
        if cur is None:
            continue
        is_item = bool(re.match(cfg.get("item_re", r"^(- |\d+\. )"), line))
        is_row = line.startswith("|") and not re.match(r"^\|\s*:?-", line)
        is_para = (cfg.get("paragraphs") and line.strip() and not line[0].isspace() and not is_item and not is_row
                   and not line.startswith((">", "|", "#", "<")) and not re.match(r"^\*\*[^*]+\*\*\s*$", line.strip()))
        if is_row and not prev_table:
            prev_table = True; continue
        prev_table = line.startswith("|")
        if is_item or is_row or is_para:
            n += 1; t = CE._norm(line)
            short = re.sub(r"\s", "", re.split(r"[（(]", cur)[0])[:10]
            out.append([f"{short}#{n}@{CE._h(t)}", t])
        elif out and line[:1].isspace() and line.strip():
            out[-1][1] += " " + CE._norm(line)
    return out


def problems(doc: str, text: str) -> list:
    out = []
    for key, t in units_full(doc, text):
        head = re.sub(r"\s", "", t)
        if TOOL_FIELD.match(head):
            continue
        d = DESC.search(t)
        if d and not STRONG.search(t):
            out.append(f"{doc} {key}：像说明 / 一次性更正（「{d.group(0)}」），没有硬性动作——移到「说明」节或变更记录：{t[:60]}")
        elif not ACT.search(t):
            out.append(f"{doc} {key}：没写可执行动作：{t[:60]}")
    return out


def self_test() -> int:
    ok = "## 绝对盈利目标\n1. **甲：** 必须按 X 卖出。\n2. 引导：\n   - 只买 SPY\n"
    assert problems("交易宪法", ok) == [], problems("交易宪法", ok)
    assert problems("交易宪法", ok + "3. **现状（C74 事实，仅作参照）：** 2000 年亏 10%。\n")
    assert problems("交易宪法", ok + "3. **YAML 版本标签更正。** v5.2 误写成 v5.1。\n")
    assert problems("交易宪法", "## 证据等级\n1. 天气晴朗。\n")
    assert problems("交易宪法", "## 更正说明\n1. **run8 文件标签写错了。** 日志一律按文件名认。\n") == []
    assert problems("交易宪法", "## 没改的（v5.2）\n1. 现状说明\n") == []  # 非条款小节不查
    print("SELF-TEST OK check_constitution_body_actions：6 例（可执行 / 现状说明 / 一次性更正 / 无动作 / 更正里带硬性动作 / 非条款节）")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--file"); ap.add_argument("--doc", choices=list(CE.DOCS))
    a = ap.parse_args(argv)
    if a.self_test:
        return self_test()
    targets = [(a.doc, Path(a.file))] if a.file else [(d, CE.latest(d)) for d in CE.DOCS]
    probs, n = [], 0
    for doc, p in targets:
        txt = p.read_text(encoding="utf-8"); n += len(units_full(doc, txt))
        probs += [f"（{p.name}）{x}" for x in problems(doc, txt)]
    if probs:
        print(f"FAIL 宪法正文只放可执行规矩（M069）：{len(probs)} 条")
        for x in probs:
            print("  " + x)
        return 1
    print(f"OK 宪法正文只放可执行规矩（M069）：{'、'.join(p.name for _, p in targets)} 共 {n} 条正文条款都写了可执行动作，无说明 / 一次性更正")
    return 0


if __name__ == "__main__":
    sys.exit(main())
