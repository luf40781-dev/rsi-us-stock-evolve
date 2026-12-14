#!/usr/bin/env python3
"""族批排期入口（总纲 v1.16 §16.1 / 16.9 / 16.10；ROA-141，2026-11-30）。

新入库的待测条目怎么落到族批：
  python3 tools/fam_assign.py pick --tip-json new_tip.json [--create]
      只读：按固定分族规则定族，打印应写进 schedule 的 {"label": "fam-…", "reason": "…"}。
      没有装得下的未开跑族批时：不带 --create 退出码 2；带 --create 则在 dated_jobs.json 新建次日族批（先备份）。
      分钟 / 逐笔 / 另类数据族不进族批：打印对应受阻任务（c24-minute-group-12-14 / c82-tick-after-c20 /
      alt-data-blocked-review-*）由调用方按原规矩处理。
  python3 tools/fam_assign.py assign --ids tip_1 tip_2 [--create] [--dry-run]
      给已在库的待测条目改到族批：内部调用 tools/schedule_assign.py 的 apply_plan（唯一改标入口）。
写 candidates.json 新条目时：先 pick 拿标签写进 schedule，入库后跑 `python3 tools/schedule_assign.py sync-members --by …`。

分族规则 = results/backlog_reschedule_2026-11-30/cluster.py 的 RULES / ORDER（同一份正则，原样复用）。
额度：每个族批 ≤2 BE（1 BE = 11/30 C37 批实测 12 条约 65 分钟）；成本 0.25 固定 + 0.08/多一族 + 0.0625/条。
每天时点 10:00、13:00、16:00、19:00（每天上限 8 BE，v1.16 §16.9）。只排「今天还没到开跑时刻」或以后的族批。
"""
from __future__ import annotations
import argparse, copy, json, re, shutil, sys
from datetime import datetime, timedelta, date
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
TZ = ZoneInfo("America/Toronto")
DJ = ROOT / "governance" / "dated_jobs.json"
CAND = ROOT / "robust_candidates" / "candidates.json"
CLUSTER = ROOT / "results" / "backlog_reschedule_2026-11-30" / "cluster.py"
SLOTS = ["10:00", "13:00", "16:00", "19:00"]
SLOT_BE = 2.0
F_FIX, F_FAM, G, D = 0.25, 0.08, 0.0625, 0.03   # D = 同一变体组里多出的近重复条目
UNOWNED = {"F01_tick": "c82-tick-after-c20", "F03_minute": "c24-minute-group-12-14", "F02_altdata": "alt-data-blocked-review"}

def _rules():
    src = CLUSTER.read_text(encoding="utf-8")
    a = src.index("RULES=["); b = src.index("FAM_NAME=", a); b = src.index("\n", b)
    ns = {"re": re}
    exec(src[a:b], ns)
    return ns["RULES"], ns["ORDER"], ns["FAM_NAME"]

RULES, ORDER, FAM_NAME = _rules()
FAM_NAME = dict(FAM_NAME); FAM_NAME.setdefault("F20_other", "其他（无法归类，逐条测）")

# C157 / M111：已写好且能唯一映射到官族的 family 字段优先于关键词。
# 对照/不合并说明里的词不参与投票。映射含糊或多义时返回 None，由关键词路径接手。
_FAM_CODE_RE = re.compile(r"\b(F(?:0[1-9]|1[0-9]|20)_[a-z]+)\b", re.I)
# 只收录能独自指向一官族的别名，避免「突破出场」「对照…止损…」这类多义标签抢权。
FAMILY_FIELD_ALIASES = {
    "F11_meta": (
        "研究协议", "置换检验", "非交易线", "回测撮合", "撮合真实性",
        "walk-forward", "walkforward", "元标签", "诊断",
    ),
    "F12_exit": (
        "只改出场", "出场管理", "跟踪止损", "分批出场", "分批止盈", "分批卖出",
        "时间止损", "止损管理", "止损/持有", "离场候选", "出场规则",
        "卖出规则", "离场/止损",
    ),
    "F13_sizing": (
        "只改仓位", "仓位上量", "组合风控", "周度熔断", "月度熔断",
        "固定分数仓位", "仓位管理", "仓位调节",
    ),
}


def _family_primary(raw) -> str:
    s = "" if raw is None else str(raw).strip()
    if not s or s in ("None", "无", "nan"):
        return ""
    s = re.split(r"[（(]\s*对照", s, maxsplit=1)[0]
    s = re.split(r"[（(]\s*不合并", s, maxsplit=1)[0]
    return s.strip()


def _norm_fam(s: str) -> str:
    return re.sub(r"[\s/／、,，;；|（）()]+", "", s).lower()


def map_family_field(raw) -> str | None:
    """family 字段能唯一对上官方族时返回族代码，否则 None（交回关键词）。

    采信顺序：已写的 Fxx 代码 → 中文官名（含去掉括号的官名头）→ 唯一别名。
    两个官族同时命中视为多义，不采信。
    """
    primary = _family_primary(raw)
    if not primary:
        return None
    codes = []
    for m in _FAM_CODE_RE.finditer(primary):
        c = m.group(1)
        for k in FAM_NAME:
            if k.lower() == c.lower():
                codes.append(k)
                break
    codes = list(dict.fromkeys(codes))
    if len(codes) == 1:
        return codes[0]
    if len(codes) >= 2:
        return None

    ns = _norm_fam(primary)
    if not ns:
        return None

    official_hits = []
    for fid, zh in FAM_NAME.items():
        if fid == "F20_other":
            continue
        nz = _norm_fam(zh)
        head = _norm_fam(re.split(r"[（(]", zh, maxsplit=1)[0])
        if not nz:
            continue
        if ns == nz or nz in ns or (head and (ns == head or head in ns)):
            official_hits.append(fid)
            continue
        # 官名用 / 切开后的片段：至少 4 个字符，避免「形态」「事件」过短误伤
        for seg in re.split(r"[/／、]", zh):
            seg = re.split(r"[（(]", seg, maxsplit=1)[0].strip()
            nseg = _norm_fam(seg)
            if len(nseg) >= 4 and nseg == ns:
                official_hits.append(fid)
                break
    official_hits = list(dict.fromkeys(official_hits))
    if len(official_hits) == 1:
        return official_hits[0]
    if len(official_hits) >= 2:
        return None

    alias_hits = []
    for fid, aliases in FAMILY_FIELD_ALIASES.items():
        for a in aliases:
            na = _norm_fam(a)
            if na and na in ns:
                alias_hits.append(fid)
                break
    alias_hits = list(dict.fromkeys(alias_hits))
    if len(alias_hits) == 1:
        return alias_hits[0]
    return None


def _f14_triggered_only_by_rsi(src: str, f14_rx: str) -> bool:
    """True iff the F14_mr regex matches src only via the bare 'rsi' alternative.

    RSI is commonly just a filter on a breakout/trend rule (e.g. RSI(14)>50).
    Stronger mean-reversion terms (超卖, IBS, Connors, 布林, 连跌, …) still count as F14.
    """
    if not re.search(f14_rx, src):
        return False
    rest = "|".join(p for p in f14_rx.split("|") if p.lower() != "rsi")
    return not (rest and re.search(rest, src))


def classify_legacy(x: dict) -> str:
    """2026-12-02 修复前的分族：ORDER 里 F14_mr 在 F16_breakout 之前，规则里只要出现 RSI 就会先命中均值回归。C125 / M103 回归对照用，不要再调用它做正式分族。"""
    r = x.get("rule") or {}
    if not isinstance(r, dict): r = {"entry": str(r)}
    t = " ".join(str(v) for v in [x.get("name"), x.get("family"), x.get("role"), x.get("regime"), r.get("entry")]).lower()
    nt = " ".join(str(v) for v in [x.get("name"), x.get("family"), x.get("role")]).lower()
    d = str(x.get("data") or "").lower()
    if re.search(r"逐笔|nbbo", d): return "F01_tick"
    if re.search(r"分钟", d) and not re.search(r"分钟变体|日线", d): return "F03_minute"
    R = {k: rx for k, _, rx in RULES}
    for fid in ORDER:
        if fid in ("F01_tick", "F03_minute"): continue
        src = nt if fid in ("F12_exit", "F13_sizing", "F11_meta") else t
        if re.search(R[fid], src): return fid
    return "F20_other"


def classify_keywords(x: dict) -> str:
    """关键词分族（含 M103 的 RSI 过滤让位）。不采信 family 字段作为主信号。

    这是 2026-12-03 C157/M111 修复前 classify 的行为，供回归对照和 family 含糊时回退。
    """
    r = x.get("rule") or {}
    if not isinstance(r, dict): r = {"entry": str(r)}
    t = " ".join(str(v) for v in [x.get("name"), x.get("family"), x.get("role"), x.get("regime"), r.get("entry")]).lower()
    nt = " ".join(str(v) for v in [x.get("name"), x.get("family"), x.get("role")]).lower()
    d = str(x.get("data") or "").lower()
    if re.search(r"逐笔|nbbo", d): return "F01_tick"
    if re.search(r"分钟", d) and not re.search(r"分钟变体|日线", d): return "F03_minute"
    R = {k: rx for k, _, rx in RULES}
    first = None
    hits = set()
    src_for = {}
    for fid in ORDER:
        if fid in ("F01_tick", "F03_minute"): continue
        src = nt if fid in ("F12_exit", "F13_sizing", "F11_meta") else t
        if re.search(R[fid], src):
            hits.add(fid)
            src_for[fid] = src
            if first is None:
                first = fid
    if first is None:
        return "F20_other"
    # C125 / M103：F14 若只因规则里的 RSI 而命中（RSI 常是过滤，不是超卖回归本身），
    # 且同时命中回调（F15）或突破/新高/Donchian（F16），则后者优先。
    # 不把 F14 让给更后面的 F17/F18：RSI 上穿 30、RSI 背离等仍应留在 F14。
    if first == "F14_mr" and _f14_triggered_only_by_rsi(src_for["F14_mr"], R["F14_mr"]):
        for fid in ("F15_pullback", "F16_breakout"):
            if fid in hits:
                return fid
    return first


def classify(x: dict) -> str:
    d = str(x.get("data") or "").lower()
    if re.search(r"逐笔|nbbo", d): return "F01_tick"
    if re.search(r"分钟", d) and not re.search(r"分钟变体|日线", d): return "F03_minute"
    mapped = map_family_field(x.get("family"))
    if mapped:
        return mapped
    return classify_keywords(x)

def groups_of(recs):
    """与 cluster.py near_dup_groups 同法：variant_of / duplicate_of 引用的 tip、相同原始 family 字段并成一组。"""
    ids = {r["id"] for r in recs}; par = {i: i for i in ids}
    def f(i):
        while par[i] != i: par[i] = par[par[i]]; i = par[i]
        return i
    def u(a, b):
        if a in ids and b in ids: par[f(a)] = f(b)
    byfam = {}
    for r in recs:
        for k in ("variant_of", "duplicate_of"):
            v = r.get(k)
            for vv in (v if isinstance(v, list) else [v]):
                if isinstance(vv, str):
                    for t in re.findall(r"tip_\d+", vv): u(r["id"], t)
        k = str(r.get("family"))
        if k not in ("None", ""): byfam.setdefault(k, []).append(r["id"])
    for v in byfam.values():
        for a in v[1:]: u(a, v[0])
    return len({f(i) for i in ids})

def job_cost(recs_by_fam: dict) -> float:
    n = sum(len(v) for v in recs_by_fam.values()); ng = sum(groups_of(v) for v in recs_by_fam.values())
    return F_FIX + F_FAM * max(0, len(recs_by_fam) - 1) + G * ng + D * (n - ng)

def now() -> datetime: return datetime.now(TZ)

def load_dj(): return json.loads(DJ.read_text(encoding="utf-8"))

def batch_cost(fams_count: dict) -> float:
    n = sum(fams_count.values())
    return F_FIX + F_FAM * max(0, len(fams_count) - 1) + G * n

def open_fam_jobs(doc):
    t = now(); out = []
    for j in doc["jobs"]:
        if not str(j.get("id", "")).startswith("fam-") or j.get("status") != "pending": continue
        d = date.fromisoformat(j["due_date"]); nb = j.get("not_before") or "00:00"
        start = datetime.combine(d, datetime.strptime(nb, "%H:%M").time(), TZ)
        if start > t: out.append(j)
    return sorted(out, key=lambda j: (j["due_date"], j.get("not_before", "")))

def budget(j) -> float:
    m = re.search(r"本批额度 ([0-9.]+) BE", j.get("brief") or "")
    return float(m.group(1)) if m else SLOT_BE

def fits(j, fid) -> bool:
    fc = {}; mf = j.get("member_families") or {}
    for t in j.get("members") or []:
        f = mf.get(t, "?"); fc[f] = fc.get(f, 0) + 1
    fc[fid] = fc.get(fid, 0) + 1
    return batch_cost(fc) <= budget(j) + 1e-9

def _slot_room(doc, d, s) -> float:
    """C217：本时段还能给新族批的额度（BE）＝ min(本时段 2 BE − 其他测试任务已占, 当天 8 BE − 当天测试任务 − 当天族批额度)。
    其他测试任务＝情境评估 / 组合测试 / 改版重测 / 旧淘汰情境重测（带 est_be）。总检查见 tools/check_test_capacity.py。"""
    ds = d.isoformat(); day = 0.0; slot = 0.0
    for j in doc["jobs"]:
        if j.get("status") != "pending" or j.get("due_date") != ds or str(j.get("id", "")).startswith("fam-"):
            continue
        e = float(j.get("est_be") or 0)
        if e <= 0:
            continue
        day += e
        xs = next((t for t in SLOTS if t >= (j.get("not_before") or "00:00")), None)
        if xs == s:
            slot += e
    fam_day = sum(budget(j) for j in doc["jobs"] if str(j.get("id", "")).startswith("fam-") and j.get("status") == "pending" and j.get("due_date") == ds)
    return round(max(0.0, min(SLOT_BE - slot, 8.0 - day - fam_day)), 4)

MIN_ROOM = 0.5   # 小于 0.5 BE（固定开销 0.25 + 约 4 条）不值得单开一批
ONE_ITEM_COST = F_FIX + G  # 0.3125：一条的固定开销，空日补批至少要装得下 1 条（M128 / §16.9）

def _slot_busy(doc, d, s) -> bool:
    return _slot_room(doc, d, s) < MIN_ROOM - 1e-9

def _pending_fam_days(doc) -> set:
    out = set()
    for j in doc["jobs"]:
        if not str(j.get("id", "")).startswith("fam-") or j.get("status") != "pending":
            continue
        try:
            out.add(date.fromisoformat(j["due_date"]))
        except (KeyError, TypeError, ValueError):
            pass
    return out

def _job_by_id(doc, jid):
    return next((j for j in doc["jobs"] if j.get("id") == jid), None)

def _can_reuse(j) -> bool:
    """空的已取代族批可以收回来填空日，避免 id 已被占而跳过唯一有额度的时段（如 fam-12-11-19）。"""
    return bool(j) and str(j.get("id", "")).startswith("fam-") and j.get("status") == "superseded" and not (j.get("members") or [])

def _needed_room(doc, d) -> float:
    # 空日：只要装得下 1 条就开批（§16.9 不留空日）。已有族批的日子仍要求 0.5 BE 才另开一批。
    return ONE_ITEM_COST if d not in _pending_fam_days(doc) else MIN_ROOM

def _format_new_job(tmpl, jid, d, s, room) -> dict:
    j = copy.deepcopy(tmpl)
    for k in ("members", "member_adds", "removed_members", "done_at", "updated_at", "superseded_by", "superseded_at", "superseded_note"):
        j.pop(k, None)
    j.update(id=jid, due_date=d.isoformat(), not_before=s, status="pending", members=[], member_families={}, supersedes={},
             evidence=f"results/fam_{d.isoformat()}-{s[:2]}/", added_at=now().isoformat(timespec="seconds") + " fam_assign --create",
             hard_dependency="memory_limited_test_queue：族批一次只能跑一批（9–13GB），每执行时段 ≤2.0 BE、每天 ≤8 BE（总纲 v1.16 §16.9），排在第一个有额度的时段",
             brief=re.sub(r"本批额度 [0-9.]+ BE", f"本批额度 {room:g} BE", re.sub(r"按族合并：[^。]*。本批额度 [0-9.]+ BE（估算用量 [0-9.]+ BE）。", "按族合并：由 tools/fam_assign.py 按新入库条目追加。本批额度 2.0 BE。", tmpl["brief"]), count=1).replace(f"{tmpl['due_date']} {tmpl.get('not_before', '')} 多伦多", f"{d.isoformat()} {s} 多伦多").replace(tmpl["due_date"], d.isoformat()))
    return j

def new_job(doc, fid):
    """开一个新族批：从今天起先填没有 pending 族批的最早空日（M128 / §16.9），再考虑往后加批。
    不再从「最后一个已排族批日期」起跳，避免 12/19 已有批时把 12/11–12/18 整段跳过。
    """
    fam = [j for j in doc["jobs"] if str(j.get("id", "")).startswith("fam-")]
    if not fam:
        raise RuntimeError("fam_assign new_job：dated_jobs 里没有可作模板的族批")
    tmpl = sorted(fam, key=lambda j: (j["due_date"], j.get("not_before", "")))[-1]

    def consider(d, s):
        jid = f"fam-{d.strftime('%m-%d')}-{s[:2]}"
        start = datetime.combine(d, datetime.strptime(s, "%H:%M").time(), TZ)
        if start <= now():
            return None
        room = _slot_room(doc, d, s)
        if room < _needed_room(doc, d) - 1e-9:
            return None
        existing = _job_by_id(doc, jid)
        if existing and not _can_reuse(existing):
            return None
        room = min(SLOT_BE, room)
        if existing and _can_reuse(existing):
            existing["status"] = "pending"
            note = existing.pop("superseded_note", None)
            existing.pop("superseded_by", None)
            existing.pop("superseded_at", None)
            existing["brief"] = re.sub(r"本批额度 [0-9.]+ BE", f"本批额度 {room:g} BE", existing.get("brief") or "", count=1)
            existing["due_date"] = d.isoformat()
            existing["not_before"] = s
            existing["members"] = []
            existing["member_families"] = {}
            existing["updated_at"] = now().isoformat(timespec="seconds")
            existing["reactivated_at"] = now().isoformat(timespec="seconds") + " fam_assign new_job 收回空日"
            if note:
                existing["reactivated_from"] = note
            return existing
        return _format_new_job(tmpl, jid, d, s, room)

    start_d = now().date()
    # 第一轮：只填还没有 pending 族批的日子（最早的空日优先）
    d = start_d
    for _ in range(400):
        if d not in _pending_fam_days(doc):
            for s in SLOTS:
                j = consider(d, s)
                if j is not None:
                    return j
        d += timedelta(days=1)
    # 第二轮：已有族批的日子里，找还能另开一批的时段
    d = start_d
    for _ in range(400):
        for s in SLOTS:
            j = consider(d, s)
            if j is not None:
                return j
        d += timedelta(days=1)
    raise RuntimeError("fam_assign new_job：400 天内找不到有额度的时段")

def pick(doc, rec, create=False):
    fid = classify(rec)
    if fid in UNOWNED:
        return None, fid, f"{FAM_NAME[fid]}：数据我们没有，不进族批；按原规矩挂 {UNOWNED[fid]}*"
    cands = open_fam_jobs(doc)
    same = [j for j in cands if fid in (j.get("member_families") or {}).values() and fits(j, fid)]
    anyfit = [j for j in cands if fits(j, fid)]
    j = (same or anyfit or [None])[0]
    created = False
    if j is None:
        if not create: return None, fid, "没有装得下的未开跑族批（加 --create 新建）"
        j = new_job(doc, fid); doc["jobs"].append(j); created = True
    j.setdefault("member_families", {})[rec["id"]] = fid
    reason = f"总纲 v1.16 §16.1/16.10：{FAM_NAME[fid]} 族，进本族下一个未开跑族批 {j['id']}（{j['due_date']} {j.get('not_before')} 多伦多）；测不完顺延本族下一批，不得丢掉。"
    return {"label": j["id"], "reason": reason, "created": created}, fid, ""

def save_dj(doc):
    bak = DJ.with_name(DJ.name + ".bak." + now().strftime("%Y-%m-%d-%H%M") + "-fam_assign")
    shutil.copy2(DJ, bak); tmp = DJ.with_name(DJ.name + ".tmp.fam_assign")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8"); tmp.replace(DJ); return bak

def main(argv=None):
    ap = argparse.ArgumentParser(); sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("pick"); p.add_argument("--tip-json", required=True); p.add_argument("--create", action="store_true")
    pc = sub.add_parser("precheck"); pc.add_argument("--job", required=True)
    a = sub.add_parser("assign"); a.add_argument("--ids", nargs="+", required=True); a.add_argument("--create", action="store_true"); a.add_argument("--dry-run", action="store_true"); a.add_argument("--by", default="fam_assign（总纲 v1.16 §16）")
    x = ap.parse_args(argv)
    doc = load_dj()
    if x.cmd == "precheck":   # §16.8：每批开跑前核对额度和成员数
        j = next((j for j in doc["jobs"] if j["id"] == x.job), None)
        if j is None: print(f"PRECHECK FAIL: 没有任务 {x.job}"); return 1
        C = {c["id"]: c for c in json.loads(CAND.read_text(encoding="utf-8"))["candidates"]}
        mem = j.get("members") or []
        lab = [t for t in mem if (C.get(t, {}).get("schedule") or {}).get("label") == x.job]
        live = [t for t in lab if C[t].get("status") == "待测"]
        mf = j.get("member_families") or {}; rb = {}
        for t in live: rb.setdefault(mf.get(t) or classify(C[t]), []).append(C[t])
        fc = {k: len(v) for k, v in rb.items()}
        cost = job_cost(rb) if live else 0.0; b = budget(j)
        bad = [t for t in mem if t not in lab]
        ok = cost <= b + 1e-9 and not bad
        print(json.dumps({"job": x.job, "members": len(mem), "label_match": len(lab), "pending": len(live), "families": fc,
                          "est_be": round(cost, 3), "budget_be": b, "mismatch": bad, "ok": ok}, ensure_ascii=False))
        # P3（总纲 v1.18 §17.2）：前视检查。本批目录命中 → 失败；最近一批的模板脚本命中 → 只警告（须逐处写 `# lookahead-ok: 理由`）
        try:
            sys.path.insert(0, str(Path(__file__).resolve().parent)); import lookahead_check as _la
            own = Path(__file__).resolve().parent.parent / str(j.get("evidence") or f"results/{x.job}/")
            own_hits = _la.scan_dir(own) if own.is_dir() else []
            tdirs = sorted(d for d in (Path(__file__).resolve().parent.parent / "results").glob("fam_20*") if (d / "run.py").is_file())
            tpl_hits = _la.scan_dir(tdirs[-1]) if tdirs else []
            print(json.dumps({"lookahead_own_dir_hits": len(own_hits), "lookahead_template_hits": len(tpl_hits), "template": tdirs[-1].name if tdirs else None}, ensure_ascii=False))
            for h in tpl_hits[:3]: print("LOOKAHEAD WARN（模板，不阻断）:", h)
            if own_hits:
                for h in own_hits[:5]: print("LOOKAHEAD FAIL:", h)
                ok = False
        except Exception as e:  # noqa: BLE001
            print("LOOKAHEAD 检查没跑成（不阻断，夜检会报）：", type(e).__name__)
        print("PRECHECK OK" if ok else "PRECHECK FAIL：估算超额度或名单与标签不一致——超出部分顺延本族下一批（fam_assign assign），不得丢掉")
        return 0 if ok else 1
    if x.cmd == "pick":
        rec = json.loads(Path(x.tip_json).read_text(encoding="utf-8"))
        res, fid, msg = pick(doc, rec, x.create)
        if res is None: print(json.dumps({"family": fid, "label": None, "note": msg}, ensure_ascii=False)); return 2
        save_dj(doc)   # 记录 member_families（新建族批时连同新任务）；成员由 sync-members 写入
        print(json.dumps({"family": fid, **res}, ensure_ascii=False)); return 0
    cands = {c["id"]: c for c in json.loads(CAND.read_text(encoding="utf-8"))["candidates"]}
    plan, skipped = [], []
    for tid in x.ids:
        rec = cands.get(tid)
        if rec is None or rec.get("status") != "待测": skipped.append((tid, "不是待测")); continue
        sch = rec.get("schedule") if isinstance(rec.get("schedule"), dict) else {}
        if sch.get("kind") == "blocked" or str(sch.get("label") or "").startswith(("c24-", "c82-", "alt-data-blocked")):
            skipped.append((tid, f"挂在受阻 / 分钟 / 逐笔任务 {sch.get('label')}，不改")); continue
        res, fid, msg = pick(doc, rec, x.create)
        if res is None: skipped.append((tid, msg)); continue
        plan.append({"id": tid, "label": res["label"], "reason": res["reason"]})
    print(json.dumps({"plan": plan, "skipped": skipped}, ensure_ascii=False, indent=1))
    if x.dry_run or not plan: return 0 if plan or not skipped else 2
    save_dj(doc)
    sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "tools"))
    import schedule_assign as sa
    out = sa.apply_plan(plan, x.by)
    print(json.dumps({"adds": out["adds"], "removes": out["removes"]}, ensure_ascii=False)); return 0

if __name__ == "__main__":
    sys.exit(main())
