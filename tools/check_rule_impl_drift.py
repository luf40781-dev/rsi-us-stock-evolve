#!/usr/bin/env python3
"""实现代码改了，宪法原文要当天重核（t692u，2026-12-01；错误记录 M071 防线）。

根因：tools/check_constitution_in_effect.py 只查「每条宪法文字有代码」，不查「代码的行为还和文字一致」。
12/01 01:29 governance/ledger.py 的 R21 改了口径（回撤超线只否决全时段使用），宪法原文第 69 行没跟着改，夜检全绿。
做法：governance/constitution_text_stamps.json 给每条 A 规矩盖一个「文字核对章」：核对时间、核对人、说明，以及当时每个实现文件的 sha256。
夜检（只读）：A 规矩的实现文件（effect map 里 cites[].file，没有 cites 就取 cite 里的文件名）只要 sha256 和章上不一样，就报警——
  要当天打开宪法原文对照新代码重核，文字要改就出新版本（你批准），然后重盖章：
    python3 tools/check_rule_impl_drift.py --stamp 交易宪法 R21 --by <任务id> --note "<对照了什么、结论>"
另报：A 规矩没有章、章上的规矩已不是 A、章里写 needs_recheck=true。
不计入：tools/peer_guards_nightly.py（夜检登记表，不是规矩的实现；它被引用的行由生效守护的 must_contain 逐行核对）、results/ 下的报告（证据，不是代码）。
用法：python3 tools/check_rule_impl_drift.py [--self-test] [--stamp DOC RID --by X --note Y] [--baseline --by X --note Y]
"""
from __future__ import annotations
import argparse, datetime as dt, hashlib, json, re, sys, tempfile
from pathlib import Path
from zoneinfo import ZoneInfo

REPO = Path(__file__).resolve().parents[1]
MAP = REPO / "governance" / "constitution_effect_map.json"
STAMPS = REPO / "governance" / "constitution_text_stamps.json"
EXCLUDE = re.compile(r"^(tools/peer_guards_nightly\.py$|results/)")
TZ = ZoneInfo("America/Toronto")


def rule_files(r: dict) -> list:
    fs = [c.get("file") for c in r.get("cites") or [] if c.get("file")]
    if not fs:
        fs = re.findall(r"[\w./-]+\.(?:py|sh|json|yaml|md|csv)", r.get("cite") or "")
    return sorted({f for f in fs if not EXCLUDE.match(f)})


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else "MISSING"


def check(mp: dict, st: dict, repo: Path = REPO) -> list:
    al = []
    for doc, d in (mp.get("docs") or {}).items():
        sd = (st.get("docs") or {}).get(doc, {})
        for rid, r in (d.get("rules") or {}).items():
            if r.get("status") != "A":
                continue
            s = sd.get(rid)
            if not s:
                al.append(f"{doc} {rid}：A 规矩没有文字核对章（{STAMPS.name}）"); continue
            if s.get("needs_recheck"):
                al.append(f"{doc} {rid}：章上写着要重核（{s.get('note', '')[:60]}）")
            for f in rule_files(r):
                now = sha(repo / f); old = (s.get("files") or {}).get(f)
                if old is None:
                    al.append(f"{doc} {rid}：实现文件 {f} 是新引用的，章上没有——对照宪法原文重核后重盖章")
                elif now != old:
                    al.append(f"{doc} {rid}：实现文件 {f} 在 {s.get('checked_at')} 盖章之后改过——当天打开《{d.get('version', doc)}》这条原文对照新代码重核，文字要改就出新版本，然后 --stamp {doc} {rid}")
    return al


def stamp(mp: dict, st: dict, doc: str, rid: str, by: str, note: str, repo: Path = REPO, kind: str = "recheck") -> dict:
    r = mp["docs"][doc]["rules"][rid]
    st.setdefault("docs", {}).setdefault(doc, {})[rid] = {
        "checked_at": dt.datetime.now(TZ).isoformat(timespec="seconds"), "by": by, "kind": kind, "note": note,
        "constitution": mp["docs"][doc].get("version"), "files": {f: sha(repo / f) for f in rule_files(r)}}
    return st


def self_test() -> int:
    with tempfile.TemporaryDirectory() as d:
        r = Path(d); (r / "governance").mkdir(); (r / "governance/ledger.py").write_text("v1\n", encoding="utf-8")
        mp = {"docs": {"交易宪法": {"version": "交易宪法 v5.9.md", "rules": {"R21": {"status": "A", "cites": [{"file": "governance/ledger.py"}, {"file": "tools/peer_guards_nightly.py"}]},
                                                                              "R99": {"status": "A", "cite": "governance/ledger.py"}}}}}
        st = {}
        al = check(mp, st, r); assert len(al) == 2 and all("没有文字核对章" in x for x in al), al
        stamp(mp, st, "交易宪法", "R21", "t", "n", r); stamp(mp, st, "交易宪法", "R99", "t", "n", r)
        assert check(mp, st, r) == [], check(mp, st, r)
        (r / "governance/ledger.py").write_text("v2  # R21 改口径\n", encoding="utf-8")   # M071 坏例：代码改了、文字没重核
        al = check(mp, st, r); assert len(al) == 2 and all("改过" in x for x in al), al
        stamp(mp, st, "交易宪法", "R21", "t", "重核", r)
        al = check(mp, st, r); assert len(al) == 1 and "R99" in al[0], al
        st["docs"]["交易宪法"]["R99"]["needs_recheck"] = True; stamp(mp, st, "交易宪法", "R99", "t", "x", r)
        assert check(mp, st, r) == []
        mp["docs"]["交易宪法"]["rules"]["R21"]["cites"].append({"file": "tools/new.py"})
        assert any("新引用" in x for x in check(mp, st, r))
    print("SELF-TEST OK check_rule_impl_drift：没章报警 / 盖章放行 / 代码改了没重核报警（M071 坏例）/ 重盖章放行 / 新引用文件报警；peer_guards_nightly 不计")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--self-test", action="store_true"); ap.add_argument("--stamp", nargs=2, metavar=("DOC", "RID"))
    ap.add_argument("--baseline", action="store_true"); ap.add_argument("--by"); ap.add_argument("--note")
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    mp = json.loads(MAP.read_text(encoding="utf-8"))
    st = json.loads(STAMPS.read_text(encoding="utf-8")) if STAMPS.exists() else {"_note": __doc__.split("\n")[0]}
    if a.stamp or a.baseline:
        if not (a.by and a.note and len(a.note) >= 8):
            print("盖章要写 --by 和 --note（对照了什么、结论，至少 8 个字）"); return 2
        if a.stamp:
            stamp(mp, st, a.stamp[0], a.stamp[1], a.by, a.note)
        else:
            for doc, d in mp["docs"].items():
                for rid, r in d["rules"].items():
                    if r.get("status") == "A" and rid not in st.get("docs", {}).get(doc, {}):
                        stamp(mp, st, doc, rid, a.by, a.note, kind="baseline")
        STAMPS.write_text(json.dumps(st, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"); print("stamped"); return 0
    al = check(mp, st)
    if al:
        print(f"FAIL 实现代码改了要重核宪法原文（M071/t692u）：{len(al)} 条")
        for x in al[:60]:
            print("  " + x)
        return 1
    n = sum(len(v) for v in (st.get("docs") or {}).values())
    print(f"OK 实现代码改了要重核宪法原文（M071/t692u）：{n} 条 A 规矩的实现文件都和最近一次文字核对章一致")
    return 0


if __name__ == "__main__":
    sys.exit(main())
