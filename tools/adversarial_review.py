#!/usr/bin/env python3
"""反方复核（P6；2026-12-02 用户 t744u 批准；总纲 v1.18 §17.5）。

目的：族批结论、候补/采用、宪法新条款写入前，必须有一页「专找问题」的反方意见。
反方**只读结果文件**（metrics.csv、summary.json、stat_checks.json、PREREG.md、*.py），不读作者写的结论理由。
本工具是机械反方（第一道，必有）；采用前另有独立引擎盲审（governance/review_records.py，已有），两者叠加，不互相替代。

build <目录>   写 ADVERSARIAL.md，列红旗：
   1 验证段夏普 < 训练段夏普一半（metrics.csv，同一变体 5bp）
   2 10bp 成本下夏普比 5bp 掉 30% 以上
   3 前视扫描命中（tools/lookahead_check.py）
   4 stat_checks.json 缺失 / 证据不足
   5 PREREG.md 没有标题含「情境」的小节
   6 结果文件提到 2021 年及以后的日期当数据
   文件头：verdict: no_blocker | blockers_found ；inputs_sha256 = 各输入文件合并哈希（输入一变，旧复核作废）
verify <目录> [--verdict adopted|standby]  总账写入闸 / 夜检用：ADVERSARIAL.md 必须存在、哈希对得上；
   blockers_found 时必须有 `blockers_resolved: <证据路径>` 且文件存在，否则拒绝。
check-constitution   夜检：2026-12-03 起新写的宪法/总纲版本，变更记录里必须有「反方复核：<路径>」，路径存在且 verdict 行有效。

不改交易、不改仓位。用法：python3 tools/adversarial_review.py build|verify|check-constitution|--self-test
"""
from __future__ import annotations
import csv, hashlib, json, re, sys, tempfile, datetime as dt
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))
import lookahead_check as la  # noqa: E402

EFFECTIVE_CONST = "2026-12-03"
INPUTS = ("metrics.csv", "summary.json", "stat_checks.json", "PREREG.md")


def inputs_hash(d: Path) -> str:
    h = hashlib.sha256()
    for n in INPUTS:
        f = d / n
        h.update(n.encode()); h.update(f.read_bytes() if f.is_file() else b"-")
    for f in sorted(d.glob("*.py")):
        h.update(f.name.encode()); h.update(f.read_bytes())
    return h.hexdigest()


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def red_flags(d: Path, verdict: str = "adopted") -> list[str]:
    fl = []
    m = d / "metrics.csv"
    if m.is_file():
        rows = list(csv.DictReader(open(m, encoding="utf-8")))
        by = {}
        for r in rows:
            by.setdefault((r.get("key") or r.get("tip"), r.get("variant")), {}).setdefault(r.get("cost_bps"), {})[r.get("seg")] = _f(r.get("sharpe"))
        bad_seg, bad_cost = [], []
        for k, cs in by.items():
            c5 = cs.get("5.0") or cs.get("5")
            c10 = cs.get("10.0") or cs.get("10")
            if c5 and c5.get("train") and c5.get("val") is not None and c5["train"] > 0 and c5["val"] < 0.5 * c5["train"]:
                bad_seg.append("%s/%s" % k)
            if c5 and c10 and c5.get("val") and c10.get("val") is not None and c5["val"] > 0 and c10["val"] < 0.7 * c5["val"]:
                bad_cost.append("%s/%s" % k)
        if bad_seg:
            fl.append("验证段夏普不到训练段一半：%d 个变体（例 %s）" % (len(bad_seg), ", ".join(bad_seg[:3])))
        if bad_cost:
            fl.append("10bp 成本下验证段夏普比 5bp 掉 30%% 以上：%d 个变体（例 %s）" % (len(bad_cost), ", ".join(bad_cost[:3])))
    la_hits = la.scan_dir(d)
    if la_hits:
        fl.append("前视扫描命中 %d 处（需逐处写 lookahead-ok 理由或修）：%s" % (len(la_hits), la_hits[0]))
    sc = d / "stat_checks.json"
    if not sc.is_file():
        fl.append("没有 stat_checks.json")
    else:
        ev = json.loads(sc.read_text(encoding="utf-8")).get("evidence", {})
        if not ev.get("sufficient_adopt" if verdict == "adopted" else "sufficient_standby"):
            fl.append("统计证据不足以%s：" % ("采用" if verdict == "adopted" else "列候补") + "；".join(ev.get("reasons", [])))
    pre = d / "PREREG.md"
    if pre.is_file() and not re.search(r"^#{1,4} .*情境", pre.read_text(encoding="utf-8", errors="ignore"), re.M):
        fl.append("PREREG.md 没有标题含「情境」的小节")
    for n in ("summary.json", "metrics.csv"):
        f = d / n
        if f.is_file() and re.search(r"\b(202[1-9]-\d\d-\d\d)\b", f.read_text(encoding="utf-8", errors="ignore")):
            fl.append("%s 里出现 2021 年及以后的日期（核对是否把封存数据当结果）" % n)
    return fl


def build(d: Path, verdict: str = "adopted") -> Path:
    fl = red_flags(d, verdict)
    body = ["# 反方复核（机械反方，只读结果文件）", "",
            "reviewer: mechanical-adversary/1（不读作者结论理由）",
            "reviewed_at: %s" % dt.datetime.now().astimezone().isoformat(timespec="seconds"),
            "for_verdict: %s" % verdict, "inputs_sha256: %s" % inputs_hash(d),
            "blockers: %d" % len(fl),
            "verdict: %s" % ("blockers_found" if fl else "no_blocker"), ""]
    body += ["- " + x for x in fl] if fl else ["- 没发现红旗（这不等于没问题：采用前仍须独立引擎盲审）"]
    out = d / "ADVERSARIAL.md"
    out.write_text("\n".join(body) + "\n", encoding="utf-8")
    return out


def _parse(p: Path) -> dict:
    d = {}
    for ln in p.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^([a-z_0-9]+):\s*(.*)$", ln.strip())
        if m and m.group(1) not in d:
            d[m.group(1)] = m.group(2)
    return d


def verify_dir(d: Path, verdict: str = "adopted") -> list[str]:
    f = d / "ADVERSARIAL.md"
    if not f.is_file():
        return ["%s 没有 ADVERSARIAL.md（总纲 v1.18 §17.5：采用/候补前必须有反方复核）" % d]
    r = _parse(f)
    if r.get("verdict") not in ("no_blocker", "blockers_found"):
        return ["ADVERSARIAL.md 的 verdict 行无效"]
    if verdict == "adopted" and r.get("for_verdict", "adopted") != "adopted":
        return ["ADVERSARIAL.md 是按候补口径写的，采用要按采用口径重跑 build（--verdict adopted）"]
    if r.get("inputs_sha256") != inputs_hash(d):
        return ["ADVERSARIAL.md 之后结果文件又改过（inputs_sha256 对不上），请重跑 adversarial_review.py build"]
    if r["verdict"] == "blockers_found":
        ev = r.get("blockers_resolved", "").strip()
        if not ev or not ((REPO / ev).exists() or Path(ev).exists()):
            return ["反方发现阻断问题且没有 blockers_resolved 证据路径：" + f.read_text(encoding="utf-8").split("verdict:")[1][:300].replace("\n", " ")]
    return []


def _committed_days(root: Path) -> dict:
    """constitution/version_reservations.log 里每个版本文件最早的 committed 日期（YYYY-MM-DD）。"""
    log = root / "constitution" / "version_reservations.log"
    out = {}
    if not log.is_file():
        return out
    for line in log.read_text(encoding="utf-8", errors="ignore").splitlines():
        m = re.match(r"^(\d{4}-\d{2}-\d{2}) [\d:]+ \S+ \| committed \|.*\| path=(.+)$", line.strip())
        if m:
            name = Path(m.group(2).strip()).name
            out.setdefault(name, m.group(1))
    return out


def check_constitution(root: Path = REPO, today: str | None = None) -> list[str]:
    cdir = root / "constitution"; out = []
    pat = re.compile(r"^(交易宪法|动量线宪法|研究与进化总纲) v(\d+)\.(\d+)\.md$")
    best = {}
    for f in cdir.glob("*.md"):
        m = pat.match(f.name)
        if m and f.stat().st_size > 0:
            k = (int(m.group(2)), int(m.group(3)))
            if m.group(1) not in best or k > best[m.group(1)][0]:
                best[m.group(1)] = (k, f)
    committed = _committed_days(root)
    for doc, (k, f) in best.items():
        # C172（2026-12-03 夜检）：12/03 约 11:47–11:53 盒子恢复把 constitution/ 下文件 mtime 全改成当天，
        # 12/01 已提交的交易宪法 v5.13 被当成「12/03 起新写」误报。改为以 constitution/version_reservations.log
        # 的 committed 时间为准；日志里没有这一版时才退回 mtime（不放宽：没有提交记录的新文件照旧按 mtime 查）。
        day = committed.get(f.name) or dt.datetime.fromtimestamp(f.stat().st_mtime).date().isoformat()
        if day < EFFECTIVE_CONST:
            continue
        text = f.read_text(encoding="utf-8")
        m = re.search(r"反方复核[：:]\s*[`'\"「]*([^\s`'\"」]+\.md)", text)   # 2026-12-08 roa263：容忍路径外面包反引号/引号
        if not m:
            out.append("%s 是 %s 起新写的版本，变更记录里没有「反方复核：<路径>」（总纲 v1.18 §17.5）" % (f.name, EFFECTIVE_CONST)); continue
        p = root / m.group(1)
        if not p.is_file() or _parse(p).get("verdict") not in ("no_blocker", "blockers_found"):
            out.append("%s 的反方复核文件 %s 不存在或 verdict 无效" % (f.name, m.group(1))); continue
        if _parse(p)["verdict"] == "blockers_found" and not _parse(p).get("blockers_resolved"):
            out.append("%s 的反方复核发现阻断问题且没有 blockers_resolved" % f.name)
    return out


def self_test() -> int:
    with tempfile.TemporaryDirectory() as t:
        d = Path(t) / "fam_2026-12-04"; d.mkdir()
        (d / "PREREG.md").write_text("# 情境\nx\n"); (d / "run.py").write_text("a = b.shift(1)\n")
        with open(d / "metrics.csv", "w", newline="") as fh:
            w = csv.writer(fh); w.writerow("key tip variant cost_bps seg sharpe".split())
            for c, v in (("5.0", 0.4), ("10.0", 0.2)):
                w.writerow(["k", "k", "main", c, "train", 1.0]); w.writerow(["k", "k", "main", c, "val", v])
        build(d); r = _parse(d / "ADVERSARIAL.md")
        assert r["verdict"] == "blockers_found" and int(r["blockers"]) >= 3, r
        assert "blockers_resolved" in verify_dir(d)[0]
        (d / "run.py").write_text("a = b.shift(1)\nc = 2\n"); assert "又改过" in verify_dir(d)[0]
        assert "没有 ADVERSARIAL" in verify_dir(Path(t))[0]
        txt = (d / "run.py").read_text()
        # 无红旗路径：放一份证据足够的 stat_checks
        import stat_checks as sc, numpy as np
        d2 = Path(t) / "ok"; d2.mkdir(); (d2 / "PREREG.md").write_text("## 情境测试\n")
        import datetime as D
        ds, k = [], 0
        while len(ds) < 1512:
            day = D.date(2015, 1, 1) + D.timedelta(k); k += 1
            if day.weekday() < 5: ds.append(day.isoformat())
        r_ = np.random.default_rng(7).normal(0.0015, 0.01, 1512)
        with open(d2 / "returns.csv", "w", newline="") as fh:
            w = csv.writer(fh); w.writerow(["date", "ret"]); [w.writerow([a, b]) for a, b in zip(ds, r_)]
        (d2 / "stat_checks.json").write_text(json.dumps(sc.compute(d2 / "returns.csv")))
        build(d2); assert _parse(d2 / "ADVERSARIAL.md")["verdict"] == "no_blocker" and verify_dir(d2) == [], open(d2 / "ADVERSARIAL.md").read()
        # 宪法检查：2026-12-03 起新版本缺「反方复核」被抓
        root = Path(t) / "r"; (root / "constitution").mkdir(parents=True)
        fz = root / "constitution" / "研究与进化总纲 v9.9.md"; fz.write_text("变更记录\n")
        import os, time
        ts = time.mktime(D.datetime(2026, 12, 4, 10, 0).timetuple()); os.utime(fz, (ts, ts))
        assert check_constitution(root), "缺反方复核应被抓"
        (root / "r.md").write_text("verdict: no_blocker\n"); fz.write_text("变更记录\n反方复核：r.md\n"); os.utime(fz, (ts, ts))
        assert check_constitution(root) == []
        # C172：mtime 被恢复改成 12/04、但提交日志记 12/01 提交 → 不算新版本；日志记 12/04 提交 → 照查
        fz.write_text("变更记录\n"); os.utime(fz, (ts, ts))
        lg = root / "constitution" / "version_reservations.log"
        lg.write_text("2026-12-01 15:23:25 EST | committed | doc=研究与进化总纲 | version=v9.9 | writer=t | base=v9.8 | path=/x/constitution/研究与进化总纲 v9.9.md\n")
        assert check_constitution(root) == [], "12/01 提交的旧版不该因 mtime 被报"
        lg.write_text("2026-12-04 10:00:00 EST | committed | doc=研究与进化总纲 | version=v9.9 | writer=t | base=v9.8 | path=/x/constitution/研究与进化总纲 v9.9.md\n")
        os.utime(fz, (ts - 10 * 86400, ts - 10 * 86400))
        assert check_constitution(root), "12/04 提交的新版即使 mtime 旧也要查"
    print("SELF-TEST OK adversarial_review：红旗能列出；缺 blockers_resolved 拒绝；结果文件改动使旧复核作废；无红旗能通过；12-03 起新宪法版本缺反方复核被抓；以提交日志日期为准不受 mtime 影响（C172）")
    return 0


if __name__ == "__main__":
    a = sys.argv[1:]
    if "--self-test" in a: sys.exit(self_test())
    if a[:1] == ["build"]: print(build(Path(a[1]), a[a.index("--verdict") + 1] if "--verdict" in a else "adopted")); sys.exit(0)
    if a[:1] == ["verify"]:
        p = verify_dir(Path(a[1]), a[a.index("--verdict") + 1] if "--verdict" in a else "adopted"); print("PASS" if not p else "FAIL: " + "；".join(p)); sys.exit(1 if p else 0)
    if a[:1] == ["check-constitution"]:
        p = check_constitution(); print("PASS 宪法新版本反方复核" if not p else "FAIL: " + "；".join(p)); sys.exit(1 if p else 0)
    print(__doc__); sys.exit(2)
