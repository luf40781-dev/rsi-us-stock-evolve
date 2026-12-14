#!/usr/bin/env python3
"""对照你的长期核心原则查冲突（t693u，2026-12-01；错误记录 M071 防线 a）。

根因（M067–M071）：我核对时对着的是自己的清单和守护，不是你的原话。所以这里把你的原话做成一张表
（governance/user_core_principles.json + 人读版 governance/user_core_principles.md），
任何宪法 / 总账 / 门槛文字改动都要先过这张表：
  ① 原则表本身：每条都有原话出处，出处文件里真能找到原话（source_must_contain）；守护文件存在；md 与 json 条目一致；
  ② 冲突扫描：conflict 正则命中、而同一句里没有 allow 词 → 报警（例如无条件「一票否决」「超线只能写 rejected」与 UP1 情境保留冲突）；
     扫描范围：三部最新宪法（交易宪法 / 动量线宪法 / 研究与进化总纲）的现行文字（含 YAML 注释），
     以及门槛代码 governance/ledger.py、tools/check_robust_study_gates.py、tools/check_situational_keep.py、governance/dated_jobs.json；
     不扫：> 开头的版本说明、变更记录节、「说明（不是条款）」节、「移出正文的原文」节、```diff 示意块、「」/“” 里引用的原话（引用旧文字不是在立规矩）。
两处在跑：夜检（tools/peer_guards_nightly.py）；锁定前（tools/constitution_version/alloc.py commit，冲突就拒绝提交，退出码 6）。
只读，不改任何文件。
用法：python3 tools/check_user_principles.py [--file X.md] [--self-test]
"""
from __future__ import annotations
import argparse, json, re, sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PJSON = REPO / "governance" / "user_core_principles.json"
PMD = REPO / "governance" / "user_core_principles.md"
DOC_GLOBS = {"交易宪法": "交易宪法 v*.md", "动量线宪法": "动量线宪法 v*.md", "研究与进化总纲": "研究与进化总纲 v*.md"}
GATE_FILES = ["governance/ledger.py", "tools/check_robust_study_gates.py", "tools/check_situational_keep.py", "governance/dated_jobs.json"]
SKIP_SECTIONS = re.compile(r"^#{2,3} (变更记录|说明（不是条款|v5\.9 移出正文的原文|.*移出正文的原文)")
QUOTE = re.compile(r"「[^」]*」|“[^”]*”")
QUOTE_MD = re.compile(r"\"[^\"\n]{0,200}\"")


def load(p: Path = PJSON) -> dict:
    return json.loads(p.read_text(encoding="utf-8"))


def latest(doc: str) -> Path:
    fs = [p for p in (REPO / "constitution").glob(DOC_GLOBS[doc]) if re.search(r"v\d+\.\d+\.md$", p.name) and p.stat().st_size > 0]
    return max(fs, key=lambda p: tuple(int(x) for x in re.search(r"v(\d+)\.(\d+)", p.name).groups()))


def scan_lines(text: str, md: bool = True):
    """返回 (行号, 要扫的文字)。md=True 时跳过版本说明、变更记录等非现行文字。"""
    skip = False; block = None
    for i, line in enumerate(text.splitlines(), 1):
        if md:
            if line.startswith("```"):
                block = None if block is not None else (line[3:].strip() or "plain"); continue
            if block == "diff":
                continue
            if block == "yaml":
                if "#" in line:
                    yield i, line[line.index("#"):]
                continue
            if re.match(r"^#{2,3} ", line):
                skip = bool(SKIP_SECTIONS.match(line))
            if skip or line.startswith(">"):
                continue
        yield i, line


def conflicts(text: str, principles: list, md: bool = True, label: str = "") -> list:
    out = []
    for i, line in scan_lines(text, md):
        t = QUOTE.sub("", line)
        if md:
            t = QUOTE_MD.sub("", t)
        for sent in re.split(r"[。；;\n]", t):
            for p in principles:
                for rx in p.get("conflict", []):
                    m = re.search(rx, sent)
                    if m and not any(a in sent for a in p.get("allow", [])):
                        out.append(f"{label}:{i} 与 {p['id']}「{p['name'][:24]}」冲突（命中「{m.group(0)}」）：{sent.strip()[:80]}")
    return out


def table_problems(d: dict) -> list:
    out = []; ids = set()
    md = PMD.read_text(encoding="utf-8") if PMD.exists() else ""
    if not md:
        out.append("缺人读版 governance/user_core_principles.md")
    for p in d.get("principles", []):
        pid = p.get("id"); ids.add(pid)
        if not p.get("source"):
            out.append(f"{pid}：没写你的原话出处")
        for f in p.get("source_files", []):
            fp = REPO / f
            if not fp.is_file():
                out.append(f"{pid}：出处文件不存在 {f}"); continue
            txt = fp.read_text(encoding="utf-8", errors="ignore")
            for s in p.get("source_must_contain", []):
                if s not in txt and not any(s in (REPO / g).read_text(encoding="utf-8", errors="ignore") for g in p.get("source_files", []) if (REPO / g).is_file()):
                    out.append(f"{pid}：出处里找不到原话「{s}」")
        for g in p.get("guards", []):
            if not (REPO / g).exists():
                out.append(f"{pid}：守护文件不存在 {g}")
        for rx in p.get("conflict", []):
            try:
                re.compile(rx)
            except re.error as e:
                out.append(f"{pid}：conflict 正则写错 {rx}：{e}")
        if md and f"| {pid} |" not in md:
            out.append(f"{pid}：人读版 md 表里没有这一条")
    for m in re.findall(r"^\| (UP\d+) \|", md, re.M):
        if m not in ids:
            out.append(f"{m}：md 表里有、json 里没有")
    return sorted(set(out))


def candidate_problems(doc: str, text: str, d: dict | None = None) -> list:
    """alloc.py commit 提交前调用。"""
    d = d or load()
    return conflicts(text, d["principles"], True, f"{doc}（待提交稿）")


def check_all() -> list:
    d = load(); out = table_problems(d)
    for doc in DOC_GLOBS:
        p = latest(doc)
        out += conflicts(p.read_text(encoding="utf-8"), d["principles"], True, f"constitution/{p.name}")
    for g in GATE_FILES:
        fp = REPO / g
        if fp.is_file():
            out += conflicts(fp.read_text(encoding="utf-8", errors="ignore"), d["principles"], False, g)
    return out


def self_test() -> int:
    d = load(); P = d["principles"]
    bad59 = "## 绝对盈利目标（v5.5 新增）\n3. **研究打分用 Scoring v6**，采用要过门闩。本宪法的硬否决全部照旧，仍是一票否决。\n"
    assert conflicts(bad59, P), "v5.9 第 69 行原句应报警"
    good = "## 绝对盈利目标\n4. 回撤硬否决只拦全时段使用，情境内赚钱的一律保留。\n"
    assert not conflicts(good, P), conflicts(good, P)
    quoted = "## 变更记录\n| v5.10 | 删去「本宪法的硬否决全部照旧，仍是一票否决」 |\n## 证据等级\n1. 删去「仍是一票否决」一句。\n"
    assert not conflicts(quoted, P), conflicts(quoted, P)
    gate = 'msg = "训练段回撤超线只能写 rejected"\n'
    assert conflicts(gate, P, md=False), "门槛代码里「超线只能写 rejected」应报警"
    assert conflicts("## 证据等级\n1. 比 SPY 亏得少就算达标。\n", P), "UP2 应报警"
    assert not conflicts("## 证据等级\n1. 比 SPY 亏得少不算达标。\n", P)
    assert conflicts("## x\n1. 整段不合格就淘汰。\n", P), "UP4 应报警"
    assert not conflicts("## x\n1. 整段不合格 ≠ 淘汰，先做情境测试。\n", P)
    yaml_bad = "```yaml\n# 硬否决（任一触发 → 一票否决）\nhard_vetoes: {}\n```\n"
    assert conflicts(yaml_bad, P), "YAML 注释里的无条件一票否决应报警"
    assert not conflicts("```diff\n-# 一票否决\n```\n", P), "diff 示意块不扫"
    print("SELF-TEST OK check_user_principles：10 例（v5.9 原句 / 新句 / 引用旧句 / 门槛代码 / UP2 两例 / UP4 两例 / YAML 注释 / diff 块）")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(); ap.add_argument("--self-test", action="store_true"); ap.add_argument("--file"); ap.add_argument("--doc", default="交易宪法")
    a = ap.parse_args(argv)
    if a.self_test:
        return self_test()
    if a.file:
        probs = candidate_problems(a.doc, Path(a.file).read_text(encoding="utf-8"))
    else:
        probs = check_all()
    n = len(load()["principles"])
    if probs:
        print(f"FAIL 对照你的核心原则（M071/t693u）：{len(probs)} 条冲突或表格问题")
        for x in probs[:60]:
            print("  " + x)
        return 1
    print(f"OK 对照你的核心原则（M071/t693u）：{a.file} 没有冲突写法" if a.file else f"OK 对照你的核心原则（M071/t693u）：{n} 条原则出处都核到原话；三部最新宪法 + {len(GATE_FILES)} 个门槛文件没有冲突写法")
    return 0


if __name__ == "__main__":
    sys.exit(main())
