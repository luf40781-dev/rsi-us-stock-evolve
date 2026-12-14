#!/usr/bin/env python3
"""发前核对：消息里的 tip_NNN 是否与附近提到的作者一致（M025，2026-11-28）。

从一段要发出的文字里抽出 tip_NNN 和附近的作者名 / @handle，到 seeds/all_tips.json
与 robust_candidates/candidates.json 里查该 tip 的 author_handle 和 source_urls 作者。
某个 handle 离某条 tip 最近、却不是这条 tip 的来源作者时，退出码 1。
只出现 tip、附近没有作者名，不判失败（没法对作者）。引用了库里不存在的 tip_NNN 也失败。

用法（仓库根目录）：

  python3 tools/tip_cite_check.py --text "chinpan2512 的方法已收成 tip_827"
  python3 tools/tip_cite_check.py --file message.txt
  echo "..." | python3 tools/tip_cite_check.py

退出码：0 通过；1 作者不匹配或 tip 不存在；2 用法错误。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TIPS_PATH = ROOT / "seeds" / "all_tips.json"
CAND_PATH = ROOT / "robust_candidates" / "candidates.json"

TIP_RE = re.compile(r"\btip_(\d+)\b", re.I)
AT_RE = re.compile(r"@([A-Za-z0-9_]{1,30})\b")
URL_HANDLE_RE = re.compile(
    r"(?:https?://)?(?:www\.)?(?:x\.com|twitter\.com)/([A-Za-z0-9_]{1,30})(?:/|$)",
    re.I,
)
SKIP_URL_USERS = {
    "i", "intent", "share", "search", "home", "hashtag", "explore", "settings",
    "messages", "notifications", "compose", "privacy", "tos",
}
WINDOW = 240


def load_author_index(tips_path: Path | None = None, cand_path: Path | None = None) -> dict[str, set[str]]:
    """tip_id → 小写作者集合（handle + 来源 URL 上的账号 + 完整 author_handle 原文）。"""
    index: dict[str, set[str]] = {}

    def add(tid: str, *names: str) -> None:
        if not tid:
            return
        bucket = index.setdefault(tid, set())
        for raw in names:
            if not raw:
                continue
            s = str(raw).strip()
            if not s:
                continue
            bucket.add(s.lower())
            m = re.match(r"^@?([A-Za-z0-9_]{1,30})$", s)
            if m:
                bucket.add(m.group(1).lower())

    def ingest(rec: dict) -> None:
        tid = rec.get("id")
        if not tid:
            return
        add(tid, rec.get("author_handle") or "")
        for url in rec.get("source_urls") or []:
            for m in URL_HANDLE_RE.finditer(str(url)):
                user = m.group(1)
                if user.lower() not in SKIP_URL_USERS:
                    add(tid, user)

    tips_path = Path(tips_path) if tips_path else TIPS_PATH
    cand_path = Path(cand_path) if cand_path else CAND_PATH
    if tips_path.is_file():
        data = json.loads(tips_path.read_text(encoding="utf-8"))
        for rec in data.get("techniques") or []:
            ingest(rec)
    if cand_path.is_file():
        data = json.loads(cand_path.read_text(encoding="utf-8"))
        for rec in data.get("candidates") or []:
            ingest(rec)
    return index


def known_handles(index: dict[str, set[str]]) -> set[str]:
    """可用于在正文里抓「未加 @ 的账号」的、看起来像 handle 的名字。"""
    out: set[str] = set()
    for names in index.values():
        for n in names:
            if re.fullmatch(r"[a-za-z0-9_]{2,30}", n):
                out.add(n)
    return out


def find_handle_spans(text: str, known: set[str]) -> list[tuple[int, int, str]]:
    """返回 (start, end, handle_lower) 列表。@mention 优先；再补已知 handle 整词。"""
    spans: list[tuple[int, int, str]] = []
    seen_spans: set[tuple[int, int]] = set()
    for m in AT_RE.finditer(text):
        h = m.group(1).lower()
        spans.append((m.start(), m.end(), h))
        seen_spans.add((m.start(), m.end()))
    if known:
        # 长的先匹配，避免短 handle 切掉长的
        pat = r"\b(" + "|".join(re.escape(h) for h in sorted(known, key=len, reverse=True)) + r")\b"
        for m in re.finditer(pat, text, re.I):
            key = (m.start(), m.end())
            if key in seen_spans:
                continue
            spans.append((m.start(), m.end(), m.group(1).lower()))
            seen_spans.add(key)
    spans.sort(key=lambda x: x[0])
    return spans


def assign_handles_to_tips(
    text: str, index: dict[str, set[str]]
) -> tuple[list[dict], list[dict]]:
    """每个 handle 归到 240 字内最近的一条 tip。返回 (pairs, unmatched_tips)。"""
    tips = [(m.start(), m.end(), f"tip_{m.group(1)}") for m in TIP_RE.finditer(text)]
    handles = find_handle_spans(text, known_handles(index))
    assigned: dict[int, list[str]] = {i: [] for i in range(len(tips))}
    pairs: list[dict] = []

    for hs, he, handle in handles:
        hmid = (hs + he) / 2
        best_i = None
        best_dist = None
        for i, (ts, te, _tid) in enumerate(tips):
            tmid = (ts + te) / 2
            dist = abs(hmid - tmid)
            if dist > WINDOW:
                continue
            # 距离相同则优先「作者在前、编号在后」（「chinpan2512 的 tip_827」这种语序）
            handle_then_tip = ts >= he
            if best_dist is None or dist < best_dist or (
                dist == best_dist and handle_then_tip and not (tips[best_i][0] >= he)
            ):
                best_dist = dist
                best_i = i
        if best_i is None:
            continue
        assigned[best_i].append(handle)
        tid = tips[best_i][2]
        authors = index.get(tid) or set()
        ok = handle in authors
        pairs.append({
            "tip_id": tid,
            "handle": handle,
            "authors": sorted(authors),
            "ok": ok,
            "exists": tid in index,
        })

    unmatched = []
    for i, (_ts, _te, tid) in enumerate(tips):
        if assigned[i]:
            continue
        unmatched.append({"tip_id": tid, "exists": tid in index})
    return pairs, unmatched


def check_text(text: str, index: dict[str, set[str]] | None = None) -> dict:
    if index is None:
        index = load_author_index()
    text = text or ""
    pairs, unmatched = assign_handles_to_tips(text, index)
    problems: list[str] = []
    cited = [f"tip_{m.group(1)}" for m in TIP_RE.finditer(text)]
    for tid in cited:
        if tid not in index:
            problems.append(f"{tid} 不在技巧库里")
    for p in pairs:
        if not p["exists"]:
            # already recorded as missing tip
            continue
        if not p["ok"]:
            authors = "、".join(p["authors"]) or "（库里没有作者）"
            problems.append(
                f"{p['tip_id']} 附近写的是 {p['handle']}，库里这条的作者是 {authors}"
            )
    return {
        "ok": not problems,
        "problems": problems,
        "pairs": pairs,
        "unmatched_tips": unmatched,
        "cited": cited,
    }


def format_report(result: dict) -> str:
    if result["ok"]:
        n = len(result["cited"])
        checked = sum(1 for p in result["pairs"])
        return f"OK cited={n} author_checked={checked} unmatched_no_handle={len(result['unmatched_tips'])}"
    return "FAIL " + "；".join(result["problems"])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    src = ap.add_mutually_exclusive_group()
    src.add_argument("--text", help="要核对的一段文字")
    src.add_argument("--file", help="从文件读要核对的文字")
    ap.add_argument("--tips-json", help="覆盖 techniques 文件（测试用）")
    ap.add_argument("--candidates-json", help="覆盖 candidates 文件（测试用）")
    ap.add_argument("--json", action="store_true", help="打印完整 JSON")
    a = ap.parse_args(argv)

    if a.text is not None:
        text = a.text
    elif a.file:
        text = Path(a.file).read_text(encoding="utf-8")
    elif not sys.stdin.isatty():
        text = sys.stdin.read()
    else:
        ap.print_help()
        return 2

    index = load_author_index(a.tips_json, a.candidates_json)
    result = check_text(text, index)
    if a.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(format_report(result))
        if not result["ok"]:
            for p in result["problems"]:
                print("-", p)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
