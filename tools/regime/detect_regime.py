#!/usr/bin/env python3
"""第 0 环「行情判断」只记录版（C103 / 用户 2026-12-01 15:07 卡片 t714s3931「行情判断先建只记录版」，请求出处 t708u–t714u）。

只做三件事，全部只写日志：
  label       每个交易日开盘前，用前一交易日收盘算当天正式标签（总纲 §7.6 标准格 + 震荡市 + 快速崩盘 + 扩展格 + 事件日），
              经过防来回切（确认天数 / 缓冲带 / 迟滞）得到 official；同时保留 raw（与回测同口径，不加确认）。
              写 results/situation_daily/<日期>.json；每次正式切换写 results/situation_daily/switches.jsonl。
  intraday    盘中硬触发（VIX 当天涨超 30%、SPY 较前收跌超 3%、SPY 盘中跌破 200 日线；阈值待测建议）：
              只重算、报警、记账（写 intraday 段 + alarms.jsonl + switches.jsonl kind=intraday），**不改当天正式标签、不换工具**。
  attach-pnl  收盘对账后，把 G1 反馈总账 governance/paper_research_ledger.jsonl 当天各线的真实日收益挂到当天标签上（每日记账）。
另：refresh 从免费公开源（FRED VIXCLS / DGS10，stooq SPY）下载到 results/regime/cache/（不写模拟盘数据目录）；
    stooq 失败时改用 Yahoo Finance 日线（SPY/QQQ/IWM，adjclose 复权口径）写入同一 cache（regime-yahoo-1209）。

硬边界：不读写订单、仓位、资金、mom_config、IB；不 import tools/ib、tools/paper、tools/paper_momentum 任何模块；
         缺数据的维度一律标「未知」，趋势或回撤缺失/过期、或超出常见范围 → 主行情归「U0 极端/未知」（只用最保守规矩）。
格子定义唯一来源：tools/regime/grid_v1.json（改格子只能先回测、再经你批准，见 tools/check_regime_grid_rule.py）。

用法：
  python3 tools/regime/detect_regime.py label [--date YYYY-MM-DD] [--refresh] [--force]
  python3 tools/regime/detect_regime.py intraday [--spy LAST] [--vix LAST] [--vix-prev PREV] [--source TEXT] [--meta-json JSON] [--date D] [--fetch]
  （盘中价由 tools/regime/ib_intraday_quote.py 从 IB 只读快照取来再传入；本文件不碰 IB。--fetch 的 stooq 已失效，C114 起不再用。）
  python3 tools/regime/detect_regime.py attach-pnl [--date D]
  python3 tools/regime/detect_regime.py refresh
"""
from __future__ import annotations

import argparse, csv, datetime as dt, gzip, hashlib, io, json, math, os, sys, urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

REPO = Path(__file__).resolve().parents[2]
TZ = ZoneInfo("America/Toronto")
NY = ZoneInfo("America/New_York")
GRID = REPO / "tools/regime/grid_v1.json"
CAL = REPO / "governance/regime_event_calendar.json"
OUT = REPO / "results/situation_daily"
CACHE = REPO / "results/regime/cache"
PAPER_DATA = REPO / "results/paper/data"          # 只读（模拟盘每天刷新的日线），不写
PRF = REPO / "governance/paper_research_ledger.jsonl"
UNK = "未知"
# C265（2026-12-10）：标普 500 成分股宽度（D1 用）——只读动量线每天刷新的本地日线（Yahoo 来源，Adj Close 复权）
# 与冻结的成分股名单（和动量线下单程序 signals.py 同一份、同一口径）。
BREADTH_PRICES = REPO / "results/paper_momentum/data/prices.pkl"   # 只读
BREADTH_UNIVERSE = REPO / "tools/paper_momentum/universe_frozen.json"
BREADTH_SMA = 200
BREADTH_MIN_NAMES = 200      # 与 engine/strategies_momentum/template_exit200_d1_v1.py MIN_NAMES 同口径
D1_BREADTH_MIN = 0.5         # 动量线宪法 v2.75:216「标普一半以上成分股在 200 日线上」


# ------------------------------------------------------------------ 基础
def now() -> dt.datetime:
    s = os.environ.get("REGIME_NOW")
    return dt.datetime.fromisoformat(s).astimezone(TZ) if s else dt.datetime.now(TZ)


def sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def load_json(p: Path, default=None):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def write_json(p: Path, obj) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    tmp.replace(p)


def append_jsonl(p: Path, obj) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(obj, ensure_ascii=False) + "\n")


def holidays(cal: dict) -> set:
    return set(cal.get("NYSE_HOLIDAYS", []))


def is_trading_day(d: dt.date, cal: dict) -> bool:
    return d.weekday() < 5 and d.isoformat() not in holidays(cal)


def prev_trading_day(d: dt.date, cal: dict) -> dt.date:
    x = d - dt.timedelta(days=1)
    while not is_trading_day(x, cal):
        x -= dt.timedelta(days=1)
    return x


def next_trading_day(d: dt.date, cal: dict) -> dt.date:
    x = d + dt.timedelta(days=1)
    while not is_trading_day(x, cal):
        x += dt.timedelta(days=1)
    return x


# ------------------------------------------------------------------ 数据
def read_close_series(path: Path) -> list:
    """[(date, close)]，升序。支持 .csv / .csv.gz，第一列日期，Close 列名或第 5 列。"""
    if not path.is_file():
        return []
    op = gzip.open if path.suffix == ".gz" else open
    with op(path, "rt") as fh:
        rows = list(csv.reader(fh))
    if not rows:
        return []
    head = [h.strip().lower() for h in rows[0]]
    ci = head.index("close") if "close" in head else (1 if len(head) == 2 else 4)
    out = []
    for r in rows[1:]:
        try:
            v = float(r[ci])
            if math.isnan(v):
                continue
            out.append((dt.date.fromisoformat(r[0][:10]), v))
        except (ValueError, IndexError):
            continue
    out.sort()
    return out


def series_upto(s: list, d: dt.date) -> list:
    return [(a, b) for a, b in s if a <= d]


def sma(xs: list, n: int):
    return sum(xs[-n:]) / n if len(xs) >= n else None


def load_inputs(asof: dt.date) -> dict:
    """读各维度原始序列（截到 asof），返回 {name: {"series": [...], "source": str, "last": date|None}}。"""
    def pick(name, cands):
        for p in cands:
            s = read_close_series(p)
            if s:
                s2 = series_upto(s, asof)
                return {"series": s2, "source": _rel(p), "last": s2[-1][0] if s2 else None}
        return {"series": [], "source": UNK, "last": None}
    def freshest(name, cache_p, paper_p):
        # regime-yahoo-1209：cache（stooq 或 stooq 失败后的 Yahoo 备用）与模拟盘日线，取截到 asof 后更新的那份
        return pick(name, [cache_p, paper_p]) if _fresher(cache_p, paper_p, asof) else pick(name, [paper_p, cache_p])
    return {
        "SPY": freshest("SPY", CACHE / "SPY.csv", PAPER_DATA / "SPY.csv.gz"),
        "QQQ": freshest("QQQ", CACHE / "QQQ.csv", PAPER_DATA / "QQQ.csv.gz"),
        "IWM": freshest("IWM", CACHE / "IWM.csv", PAPER_DATA / "IWM.csv.gz"),
        "GLD": pick("GLD", [CACHE / "GLD.csv"]),
        # 2026-12-06（c45-slimdown-1206，当天修）：FRED VIXCLS 常晚 1 天，12/02–12/04 正式标签 VIX 两维因此全是「未知」；
        # Cboe 官方日线（FRED 的上游，同一数）更新更快，两边取最新那份。
        "VIX": pick("VIX", [CACHE / "VIX_CBOE.csv", CACHE / "VIXCLS.csv"]) if _fresher(CACHE / "VIX_CBOE.csv", CACHE / "VIXCLS.csv", asof) else pick("VIX", [CACHE / "VIXCLS.csv", CACHE / "VIX_CBOE.csv"]),
        "DGS10": pick("DGS10", [CACHE / "DGS10.csv"]),
    }


def _rel(p: Path) -> str:
    try:
        return str(p.relative_to(REPO))
    except ValueError:
        return str(p)


def _fresher(a: Path, b: Path, asof: dt.date) -> bool:
    sa, sb = series_upto(read_close_series(a), asof), series_upto(read_close_series(b), asof)
    return bool(sa) and (not sb or sa[-1][0] > sb[-1][0])


def refresh() -> dict:
    """免费公开源，写 results/regime/cache/。失败不报错，只记在返回值里。"""
    CACHE.mkdir(parents=True, exist_ok=True)
    start = (now().date() - dt.timedelta(days=800)).isoformat()
    got = {}
    for sid in ("VIXCLS", "DGS10"):
        url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={sid}&cosd={start}"
        try:
            txt = urllib.request.urlopen(url, timeout=30).read().decode("utf-8")
            lines = [l for l in txt.splitlines() if l.strip()]
            if len(lines) > 10 and lines[0].lower().startswith(("observation_date", "date")):
                (CACHE / f"{sid}.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")
                got[sid] = f"ok {lines[-1]}"
            else:
                got[sid] = "格式不对"
        except Exception as e:  # noqa: BLE001
            got[sid] = f"失败 {type(e).__name__}"
    try:   # Cboe 官方 VIX 日线（FRED VIXCLS 的上游）；转成 FRED 同格式 observation_date,VIXCLS
        req = urllib.request.Request("https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv", headers={"User-Agent": "Mozilla/5.0"})
        txt = urllib.request.urlopen(req, timeout=30).read().decode("utf-8")
        rows = []
        for l in txt.splitlines()[1:]:
            f = l.split(",")
            if len(f) >= 5 and f[4].strip():
                m_, d_, y_ = f[0].split("/"); iso = f"{y_}-{int(m_):02d}-{int(d_):02d}"
                if iso >= start:
                    rows.append(f"{iso},{float(f[4]):.2f}")
        if len(rows) > 10:
            (CACHE / "VIX_CBOE.csv").write_text("observation_date,VIXCLS\n" + "\n".join(rows) + "\n", encoding="utf-8")
            got["VIX_CBOE"] = f"ok {rows[-1]}"
        else:
            got["VIX_CBOE"] = "格式不对"
    except Exception as e:  # noqa: BLE001
        got["VIX_CBOE"] = f"失败 {type(e).__name__}"
    stooq_ok = False
    try:
        txt = urllib.request.urlopen("https://stooq.com/q/d/l/?s=spy.us&i=d", timeout=30).read().decode("utf-8")
        if txt.lower().startswith("date"):
            (CACHE / "SPY.csv").write_text(txt, encoding="utf-8"); got["SPY"] = "ok stooq"; stooq_ok = True
        else:
            got["SPY"] = "stooq 无数据（改用 Yahoo 备用）"
    except Exception as e:  # noqa: BLE001
        got["SPY"] = f"stooq 失败 {type(e).__name__}（改用 Yahoo 备用）"
    if not stooq_ok:   # regime-yahoo-1209
        refresh_yahoo_backup(got)
    return got


# ------------------------------------------------------------------ Yahoo 备用日线（regime-yahoo-1209）
YAHOO_SYMS = ("SPY", "QQQ", "IWM")


def _yahoo_daily_rows(sym: str, now_ny: dt.datetime | None = None) -> list:
    """Yahoo Finance chart 接口日线 → [(date, adj_close)] 升序。
    用 adjclose（分红复权），与 results/paper/data/*.csv.gz 同口径（2026-12-09 核对：重叠 1253 天 0 处差异 >0.01bp；
    未复权 close 有 1197 处差异）。当天若常规交易时段尚未结束（16:00 纽约），丢弃当天那根盘中 K 线。"""
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?period1=0&period2=9999999999&interval=1d&events=div%2Csplit"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    d = json.loads(urllib.request.urlopen(req, timeout=30).read().decode("utf-8"))["chart"]["result"][0]
    ts = d.get("timestamp") or []
    ind = d.get("indicators") or {}
    close = (ind.get("quote") or [{}])[0].get("close") or [None] * len(ts)
    adj = (ind.get("adjclose") or [{}])[0].get("adjclose") or [None] * len(ts)
    now_ny = now_ny or dt.datetime.now(NY)
    today = now_ny.date()
    reg_end = ((d.get("meta") or {}).get("currentTradingPeriod") or {}).get("regular", {}).get("end")
    rows = []
    for i, t in enumerate(ts):
        day = dt.datetime.fromtimestamp(t, NY).date()
        v = adj[i] if i < len(adj) and adj[i] is not None else (close[i] if i < len(close) else None)
        if v is None:
            continue
        if day > today:
            continue
        if day == today:
            end_ts = reg_end if reg_end else dt.datetime.combine(day, dt.time(16, 0), NY).timestamp()
            if now_ny.timestamp() < end_ts + 300:   # 收盘后留 5 分钟让日线定稿
                continue
        rows.append((day, float(v)))
    rows.sort()
    return rows


def refresh_yahoo_backup(got: dict) -> None:
    """stooq 失败后的备用源：SPY/QQQ/IWM 日线写 results/regime/cache/{SYM}.csv（不写模拟盘数据目录）。"""
    for sym in YAHOO_SYMS:
        try:
            rows = _yahoo_daily_rows(sym)
            if len(rows) > 253:
                txt = "Date,Open,High,Low,Close,Volume\n" + "\n".join(f"{d.isoformat()},{v:.6f},{v:.6f},{v:.6f},{v:.6f}," for d, v in rows) + "\n"
                (CACHE / f"{sym}.csv").write_text(txt, encoding="utf-8")
                got[f"{sym}_yahoo"] = f"ok yahoo {rows[-1][0].isoformat()},{rows[-1][1]:.4f}"
            else:
                got[f"{sym}_yahoo"] = f"yahoo 数据不足（{len(rows)} 行）"
        except Exception as e:  # noqa: BLE001
            got[f"{sym}_yahoo"] = f"yahoo 失败 {type(e).__name__}"


# ------------------------------------------------------------------ 标普 500 宽度（C265）
def breadth_asof(asof: dt.date) -> dict:
    """asof 收盘的标普 500 成分股宽度 = 收盘在自身 200 日线上方的成分股数 / 可统计（有 200 日历史且 asof 当天有收盘）的成分股数。
    与动量线下单程序 tools/paper_momentum/signals.py 的宽度同口径（Adj Close、成分股名单 sp500_members_for_breadth、rolling 200）。
    返回 dict：ok、breadth、above、eligible、members、missing（不可统计的成分股）、bounds（把不可统计的全算下方/上方）、来源。
    任何读取失败 → ok=False（调用方标「宽度数据缺失」，不猜）。"""
    out = {"ok": False, "asof": asof.isoformat()}
    try:
        import pandas as pd  # noqa: WPS433  只在这里用，延迟导入
        uni = load_json(BREADTH_UNIVERSE, {}) or {}
        mem = list(dict.fromkeys(uni.get("sp500_members_for_breadth") or []))
        if not mem or not BREADTH_PRICES.is_file():
            out["note"] = "没有成分股名单或本地日线文件"; return out
        P = pd.read_pickle(BREADTH_PRICES)
        A = P["Adj Close"].copy()
        A.index = pd.to_datetime(A.index).tz_localize(None).normalize()
        A = A[~A.index.duplicated(keep="last")].sort_index()
        if pd.Timestamp(asof) not in A.index:
            out["note"] = f"本地日线没有 {asof} 这一天（最后一天 {A.index[-1].date()}）"; return out
        A = A.loc[:pd.Timestamp(asof)]
        not_in = [t for t in mem if t not in A.columns]
        cols = [t for t in mem if t in A.columns]
        A = A[cols].astype(float)
        win = A.iloc[-BREADTH_SMA:]
        last = win.iloc[-1]
        full = (win.notna().sum() == BREADTH_SMA) & last.notna()
        sma_ = win.mean()
        above = (last > sma_) & full
        eligible = int(full.sum()); n_above = int(above.sum())
        missing = not_in + [t for t in cols if not bool(full[t])]
        out.update({
            "members": len(mem), "eligible": eligible, "above": n_above,
            "breadth": round(n_above / eligible, 4) if eligible else None,
            "bounds": [round(n_above / len(mem), 4), round((n_above + len(missing)) / len(mem), 4)] if mem else None,
            "missing": missing,
            "source": _rel(BREADTH_PRICES) + "（Adj Close，动量线每天刷新）", "members_source": _rel(BREADTH_UNIVERSE) + "（sp500_members_for_breadth）",
            "last": A.index[-1].date().isoformat(),
        })
        out["ok"] = eligible >= BREADTH_MIN_NAMES
        if not out["ok"]:
            out["note"] = f"可统计成分股 {eligible} < {BREADTH_MIN_NAMES}"
    except Exception as e:  # noqa: BLE001
        out["note"] = f"读取失败 {type(e).__name__}: {e}"
    return out


def d1_from_breadth(spy_above200, br: dict):
    """D1 = SPY 收在 200 日线上 且 宽度 > 50%。返回 (D1 True/False/None, 说明)。
    宽度 = 上方数 / 可统计数（和动量线下单程序 signals.py、template_exit200_d1_v1.py 同口径：没有 200 日历史的新成分股不计入）。
    SPY 不在 200 日线上 → D1 必为关（不需要宽度）。"""
    if spy_above200 is False:
        return False, "SPY 收在 200 日线下方 → D1 关"
    if spy_above200 is not True:
        return None, "SPY 与 200 日线关系未知"
    if not br.get("ok"):
        return None, "宽度数据缺失：" + str(br.get("note", ""))
    b = br["breadth"]
    on = b > D1_BREADTH_MIN
    return on, (f"SPY 在 200 日线上，宽度 {br['above']}/{br['eligible']} = {b:.1%} "
                f"{'>' if on else '≤'} 50% → D1 {'开' if on else '关'}")


# ------------------------------------------------------------------ 原始判定（与 §7.6 回测同口径）
def raw_flags(inp: dict, label_day: dt.date, asof: dt.date, cal: dict) -> dict:
    spy = [c for _, c in inp["SPY"]["series"]]
    r = {"asof_ok": inp["SPY"]["last"] == asof, "dims": {}, "ext": {}, "values": {}, "unknown": []}
    D = r["dims"]
    if not r["asof_ok"] or len(spy) < 253:
        for k in ("trend", "dd", "range", "crash"):
            D[k] = UNK
        r["unknown"] += ["trend", "dd", "range", "crash"]
        r["x1"] = UNK
    else:
        c = spy[-1]; m200 = sma(spy, 200); m200_20 = sum(spy[-220:-20]) / 200; m200_21 = sum(spy[-221:-21]) / 200
        m50 = sma(spy, 50); hi252 = max(spy[-252:]); ath = max(spy)
        dd = c / hi252 - 1
        rets = [spy[i] / spy[i - 1] - 1 for i in range(len(spy) - 20, len(spy))]
        mu = sum(rets) / len(rets); vol20 = math.sqrt(sum((x - mu) ** 2 for x in rets) / (len(rets) - 1)) * math.sqrt(252)
        r["values"].update(spy_close=round(c, 4), sma200=round(m200, 4), sma50=round(m50, 4), spy_vs_200=round(c / m200 - 1, 5),
                           sma200_20ago=round(m200_20, 4), dd252=round(dd, 5), dd_ath=round(c / ath - 1, 5), vol20=round(vol20, 4),
                           ret1d=round(spy[-1] / spy[-2] - 1, 5))
        D["trend"] = "S1" if c > m200 else "S2"
        # X1：S2 连续成立的头 21 个交易日
        run = 0
        for i in range(len(spy) - 1, 199, -1):
            if spy[i] <= sum(spy[i - 199:i + 1]) / 200:
                run += 1
            else:
                break
        r["values"]["days_below200"] = run
        r["x1"] = 1 <= run <= 21
        D["dd"] = "S9" if dd > -0.05 else ("S10" if dd > -0.15 else "S11")
        up = c > m200 and m200 > m200_20
        bear = c <= m200 and m200 <= m200_20
        D["range"] = "S_RANGE" if not (up or bear) else "-"
        D["crash"] = "S_CRASH" if (dd <= -0.10 and vol20 >= 0.25) else "-"
        r["primary_base"] = "上升" if up else ("熊市" if bear else "震荡市")
        r["ext"]["S23"] = m200 > m200_21
        r["ext"]["S27"] = (c / ath - 1) <= -0.20
        r["ext"]["S28"] = (c / ath - 1) > -0.10
        r["ext"]["S30"] = c > spy[-253]
        # 动量线 C1 / G11
        hi_series = [max(spy[max(0, i - 251):i + 1]) for i in range(len(spy) - 252, len(spy))]
        dd_series = [spy[len(spy) - 252 + j] / hi_series[j] - 1 for j in range(252)]
        m21 = sma(spy, 21)
        cond_a = min(dd_series[-63:]) <= -0.15 and c > m21
        cond_b = min(dd_series) <= -0.20 and dd > -0.20 and c > m50
        r["values"]["G11"] = (m50 > m200) and (m200 > m200_21)
        r["values"]["C1"] = (cond_a or cond_b) and c > m50
    # VIX
    vix = [v for _, v in inp["VIX"]["series"]]
    if inp["VIX"]["last"] == asof and len(vix) >= 50:
        v = vix[-1]; v50 = sma(vix, 50)
        D["vix_level"] = "S3" if v >= 20 else "S4"; D["vix_dir"] = "S5" if v > v50 else "S6"
        r["ext"]["S26"] = v >= 40
        r["values"].update(vix=v, vix_sma50=round(v50, 3))
        if len(vix) >= 2 and inp["VIX"]["series"][-2][0] == prev_trading_day(asof, cal):
            r["values"]["vix_prev"] = vix[-2]
    else:
        D["vix_level"] = UNK; D["vix_dir"] = UNK; r["ext"]["S26"] = UNK; r["unknown"] += ["vix_level", "vix_dir"]
        r["values"]["vix_note"] = f"VIX 最后一笔 {inp['VIX']['last']}，不是 {asof}，按规定标未知"
    # 10 年期：滞后 1 天（与研究 dg_lag 同口径），最后一笔距 asof 超过 5 个交易日 → 未知
    dg = inp["DGS10"]["series"]
    dg_l = [(a, b) for a, b in dg if a < asof]
    stale = True
    if dg_l:
        x, k = asof, 0
        while x > dg_l[-1][0] and k < 10:
            x = prev_trading_day(x, cal); k += 1
        stale = k > 5
    if dg_l and not stale and len(dg_l) >= 64:
        ch = dg_l[-1][1] - dg_l[-64][1]
        D["rates"] = "S7" if ch > 0 else "S8"; r["values"].update(dgs10=dg_l[-1][1], dgs10_63d_chg=round(ch, 3), dgs10_last=dg_l[-1][0].isoformat())
    else:
        D["rates"] = UNK; r["unknown"].append("rates")
    # C265：标普 500 宽度 → D1（只记录，进动量环境名；不改任何格子维度）
    br = breadth_asof(asof)
    spy_above200 = None
    if r["asof_ok"] and isinstance(r["values"].get("spy_close"), (int, float)) and isinstance(r["values"].get("sma200"), (int, float)):
        spy_above200 = r["values"]["spy_close"] > r["values"]["sma200"]
    d1, d1_why = d1_from_breadth(spy_above200, br)
    r["values"]["breadth"] = br
    r["values"]["D1"] = d1
    r["values"]["D1_why"] = d1_why
    D["season"] = "S12" if label_day.month in (11, 12, 1, 2, 3, 4) else "S13"
    for code, sym in (("S33", "QQQ"), ("S35", "GLD"), ("S36", "IWM")):
        s = [c for _, c in inp[sym]["series"]]
        r["ext"][code] = (s[-1] > sma(s, 200)) if (inp[sym]["last"] == asof and len(s) >= 200) else UNK
    return r


# ------------------------------------------------------------------ 防来回切（官方标签）
ORDER = {"trend": ["S1", "S2"], "dd": ["S9", "S10", "S11"], "vix_level": ["S4", "S3"], "vix_dir": ["S6", "S5"],
         "rates": ["S8", "S7"], "range": ["-", "S_RANGE"], "crash": ["-", "S_CRASH"]}


def fast_ok(dim: str, frm: str, to: str, vals: dict, aw: dict) -> bool:
    """幅度超过缓冲带 → 不用等确认天数（只用于「变差」方向；崩盘进入立即生效）。"""
    if dim == "crash" and to == "S_CRASH":
        return bool(aw.get("crash_enter_immediate", True))
    if dim == "trend" and to == "S2" and "spy_vs_200" in vals:
        return vals["spy_vs_200"] <= -aw["trend_band"]
    if dim == "vix_level" and to == "S3" and "vix" in vals:
        return vals["vix"] >= aw["vix_enter_fast"]
    if dim == "dd" and "dd252" in vals and ORDER["dd"].index(to) > ORDER["dd"].index(frm):
        edge = -0.05 if to == "S10" else -0.15
        return vals["dd252"] <= edge - aw["dd_band"]
    return False


def exit_blocked(dim: str, frm: str, to: str, vals: dict, aw: dict) -> bool:
    """迟滞：离开较差格比进入更严。没站稳缓冲带的日子，不算「离开」的确认日。"""
    if dim == "trend" and frm == "S2" and to == "S1" and "spy_vs_200" in vals:
        return vals["spy_vs_200"] <= aw["trend_band"]
    if dim == "vix_level" and frm == "S3" and to == "S4" and "vix" in vals:
        return vals["vix"] >= aw["vix_exit_below"]
    if dim == "dd" and "dd252" in vals and ORDER["dd"].index(to) < ORDER["dd"].index(frm):
        edge = -0.15 if frm == "S11" else -0.05
        return vals["dd252"] <= edge + aw["dd_band"]
    return False


def apply_whipsaw(raw: dict, prev_state: dict | None, aw: dict, label_day: str) -> tuple[dict, dict, list]:
    """返回 (official_dims, new_state, switches)。prev_state=None → 首日按 raw 起步（bootstrap）。"""
    dims, vals = raw["dims"], raw["values"]
    off, st, sw = {}, {}, []
    N = int(aw["confirm_days"])
    for dim, rv in dims.items():
        if dim == "season":
            off[dim] = rv; continue
        p = (prev_state or {}).get(dim)
        if p is None:
            off[dim] = rv; st[dim] = {"official": rv, "cand": None, "n": 0}
            if prev_state is not None:
                sw.append(dict(dim=dim, frm=None, to=rv, trigger="首次出现该维度"))
            continue
        cur = p["official"]
        if rv == UNK:
            off[dim] = UNK; st[dim] = {"official": UNK, "cand": None, "n": 0}
            if cur != UNK:
                sw.append(dict(dim=dim, frm=cur, to=UNK, trigger="数据缺失 → 立即标未知"))
            continue
        if cur == UNK:
            off[dim] = rv; st[dim] = {"official": rv, "cand": None, "n": 0}
            sw.append(dict(dim=dim, frm=UNK, to=rv, trigger="数据恢复"))
            continue
        if rv == cur:
            off[dim] = cur; st[dim] = {"official": cur, "cand": None, "n": 0}; continue
        if exit_blocked(dim, cur, rv, vals, aw):
            off[dim] = cur; st[dim] = {"official": cur, "cand": None, "n": 0, "note": f"迟滞：原始 {rv} 未站稳缓冲带"}; continue
        n = (p["n"] + 1) if p.get("cand") == rv else 1
        if fast_ok(dim, cur, rv, vals, aw) or n >= N:
            trig = "幅度超过缓冲带 / 立即生效" if n < N else f"连续 {n} 个交易日确认"
            off[dim] = rv; st[dim] = {"official": rv, "cand": None, "n": 0}
            sw.append(dict(dim=dim, frm=cur, to=rv, trigger=trig))
        else:
            off[dim] = cur; st[dim] = {"official": cur, "cand": rv, "n": n, "note": f"待确认 {n}/{N}"}
    return off, st, sw


def primary_of(off: dict, raw: dict, vals: dict) -> tuple[str, list]:
    why = []
    if off.get("trend") == UNK or off.get("dd") == UNK:
        why.append("趋势或回撤数据缺失/过期")
    if isinstance(vals.get("vix"), (int, float)) and vals["vix"] >= 60:
        why.append("VIX ≥ 60（超出常见范围）")
    if abs(vals.get("ret1d", 0)) >= 0.07:
        why.append("SPY 单日涨跌 ≥ 7%")
    if vals.get("dd252", 0) <= -0.35:
        why.append("距一年高点 ≤ −35%")
    if why:
        return "U0 极端/未知", why
    if off.get("crash") == "S_CRASH":
        return "S_CRASH 快速崩盘", why
    if off.get("range") == "S_RANGE":
        return "S_RANGE 震荡市", why
    return ("熊市" if off.get("trend") == "S2" else "上升"), why


def momentum_env(off: dict, raw: dict) -> str:
    v = raw["values"]
    if off.get("trend") == UNK:
        return UNK
    if off.get("crash") == "S_CRASH":
        return "MOM_CRASH 快速崩盘"
    if v.get("C1"):
        return "MOM_C1 熊后 V 反转"
    if v.get("G11"):
        d1 = v.get("D1")
        if d1 is True:
            return "MOM_STRONG 强势顺风（G11 开、D1 开）"
        if d1 is False:
            return "MOM_STRONG_NARROW 偏强但宽度不够（G11 开、D1 关）"
        return "MOM_G11_BREADTH_UNKNOWN G11 开、宽度数据缺失（分不出强势顺风 / 偏强但宽度不够）"
    return "MOM_WEAK 弱势 / 慢熊（G11 关）"


def events_for(d: dt.date, cal: dict) -> dict:
    iso = d.isoformat()
    if not (cal.get("coverage_from", "0") <= iso <= cal.get("coverage_to", "0")):
        return {"FOMC": UNK, "CPI": UNK, "NFP": UNK, "coverage": UNK}
    return {"FOMC": iso in cal["FOMC"], "CPI": iso in cal["CPI"], "NFP": iso in cal["NFP"], "coverage": "ok"}


# ------------------------------------------------------------------ 命令
def cmd_label(day: dt.date, do_refresh: bool, force: bool, out_dir: Path | None = None) -> int:
    """out_dir（C265）：重算验证用——标签写到 out_dir，只读正式目录的 state.json 取前一日状态，
    不写正式目录的标签、state.json、switches.jsonl。"""
    cal = load_json(CAL, {}); grid = load_json(GRID, {})
    if not is_trading_day(day, cal):
        print(f"REGIME 跳过：{day} 不是交易日"); return 0
    out_p = (out_dir or OUT) / f"{day.isoformat()}.json"
    if out_p.exists() and not force:
        print(f"REGIME 已有 {out_p.relative_to(REPO)}（要重算加 --force；正式标签当天不改）"); return 0
    ref = refresh() if do_refresh else {}
    asof = prev_trading_day(day, cal)
    inp = load_inputs(asof)
    raw = raw_flags(inp, day, asof, cal)
    state_p = OUT / "state.json"
    state = load_json(state_p, None)
    if state and state.get("last_date"):
        if day.isoformat() == state["last_date"]:
            prev = state.get("before")
        elif day.isoformat() > state["last_date"]:
            prev = state.get("after")
        else:
            print(f"REGIME 拒绝：{day} 早于状态里最后一天 {state['last_date']}（不倒着重算）"); return 1
    else:
        prev = None
    aw = grid["anti_whipsaw"]
    off, new_st, sw = apply_whipsaw(raw, prev, aw, day.isoformat())
    prim, why = primary_of(off, raw, raw["values"])
    cells = [c for c in (off.get("trend"), off.get("vix_level"), off.get("vix_dir"), off.get("rates"), off.get("dd"), off.get("season"))]
    cells = [c for c in cells if c and c != UNK]
    if raw.get("x1") is True and off.get("trend") == "S2":
        cells.append("X1")
    for k in ("range", "crash"):
        if off.get(k) not in (None, "-", UNK):
            cells.append(off[k])
    cells += [k for k, v in raw["ext"].items() if v is True]
    if prim.startswith("U0"):
        cells.append("U0")
    known = {c["code"] for c in grid["cells"]}
    stray = [c for c in cells if c not in known]
    t = now()
    open_ny = dt.datetime.combine(day, dt.time(9, 30), NY)
    rec = {
        "date": day.isoformat(), "asof_close": asof.isoformat(), "made_at": t.isoformat(timespec="seconds"),
        "late": t > open_ny.astimezone(TZ), "record_only": True, "touches_orders": False,
        "grid_version": grid.get("version"), "grid_sha256": sha256(GRID),
        "inputs": {k: {"source": v["source"], "last": v["last"].isoformat() if v["last"] else None} for k, v in inp.items()},
        "refresh": ref, "values": raw["values"],
        "raw": {"dims": raw["dims"], "x1": raw.get("x1"), "ext": raw["ext"], "primary_base": raw.get("primary_base", UNK)},
        "official": {"dims": off, "cells": cells, "label": "+".join(cells), "primary": prim, "fallback_reasons": why,
                     "momentum_env": momentum_env(off, raw), "unknown_dims": sorted({k for k, v in off.items() if v == UNK})},
        "events": events_for(day, cal),
        "anti_whipsaw": {"params": aw, "pending": {k: v for k, v in new_st.items() if v.get("cand") or v.get("note")},
                         "bootstrap": prev is None},
        "stray_cells": stray, "intraday": [], "pnl": None,
        "rule": "交易宪法 v5.13 / 动量线宪法 v2.51「行情格子规则」第 1 条；总纲 v1.17 §7.7",
    }
    if stray:
        rec["official"]["primary"] = "U0 极端/未知"; rec["official"]["fallback_reasons"].append(f"出现格子表里没有的格：{stray}")
    if out_dir is not None:
        rec["recompute_only"] = True
        rec["recompute_note"] = "C265 重算验证：只写本目录，未改 results/situation_daily/ 的正式标签、state.json、switches.jsonl"
    write_json(out_p, rec)
    if out_dir is None:
        write_json(state_p, {"last_date": day.isoformat(), "before": prev, "after": new_st, "updated": t.isoformat(timespec="seconds")})
        for s in sw:
            append_jsonl(OUT / "switches.jsonl", dict(time=t.isoformat(timespec="seconds"), date=day.isoformat(), kind="official", **s))
    ev = [k for k in ("FOMC", "CPI", "NFP") if rec["events"].get(k) is True]
    print(f"REGIME {day} 正式标签：{rec['official']['label']}｜主行情 {prim}｜动量环境 {rec['official']['momentum_env'][:20]}"
          f"｜事件日 {('、'.join(ev) or '无') if rec['events']['coverage'] == 'ok' else UNK}｜未知维度 {rec['official']['unknown_dims'] or '无'}"
          f"｜切换 {len(sw)}｜{'补写（开盘后）' if rec['late'] else '开盘前'}｜只记录，不交易")
    return 0


def _fetch_quote(sym: str):
    try:
        txt = urllib.request.urlopen(f"https://stooq.com/q/l/?s={sym}&f=sd2t2c&h&e=csv", timeout=20).read().decode()
        row = list(csv.reader(io.StringIO(txt)))[1]
        return float(row[4])
    except Exception:  # noqa: BLE001
        return None


def cmd_intraday(day: dt.date, spy_last, vix_last, fetch: bool, vix_prev=None, quote_source=None, quote_meta=None) -> int:
    grid = load_json(GRID, {}); trg = grid["intraday_triggers"]
    p = OUT / f"{day.isoformat()}.json"
    rec = load_json(p, None)
    if rec is None:
        print(f"REGIME-INTRADAY 没有 {day} 的正式标签文件，先跑 label（夜检会报缺标签）"); return 1
    if fetch:
        spy_last = spy_last if spy_last is not None else _fetch_quote("spy.us")
    v = rec.get("values", {})
    hits = []
    if spy_last is not None and v.get("spy_close"):
        ch = spy_last / v["spy_close"] - 1
        if ch <= trg["spy_drop"]:
            hits.append(f"SPY 较前收 {ch:+.2%}（≤ {trg['spy_drop']:.0%}）")
        if trg.get("spy_below_sma200") and v.get("sma200") and v["spy_close"] > v["sma200"] >= spy_last:
            hits.append("SPY 盘中跌破 200 日线")
    # C114（t718u）：正式标签的 VIX 前收常因 FRED 滞后而是「未知」；此时只有调用方显式给了 --vix-prev（IB 快照的前收）才算 VIX 较前收，
    # 并把基准来源写进记录；没有基准就不算、记为未知，绝不猜数。
    vix_base, vix_base_src = (v["vix"], "正式标签 FRED VIXCLS") if isinstance(v.get("vix"), (int, float)) else (vix_prev, quote_source)
    if vix_last is not None and vix_base:
        ch = vix_last / vix_base - 1
        if ch >= trg["vix_jump"]:
            hits.append(f"VIX 较前收 {ch:+.1%}（≥ {trg['vix_jump']:.0%}；前收取自 {vix_base_src}）")
    unknown = []
    if spy_last is None or not v.get("spy_close"):
        unknown.append("spy_drop、spy_below_sma200：没有 SPY 盘中价或前收")
    if vix_last is None or not vix_base:
        unknown.append("vix_jump：没有 VIX 盘中价或前收基准")
    t = now().isoformat(timespec="seconds")
    entry = {"time": t, "spy_last": spy_last, "vix_last": vix_last, "hits": hits,
             "recomputed_trend": (None if spy_last is None or not v.get("sma200") else ("S1" if spy_last > v["sma200"] else "S2")),
             "official_unchanged": rec["official"]["label"], "note": "盘中只重算、报警、记账；不改当天正式标签、不换工具、不下单"}
    if vix_base and vix_base_src and vix_base is not v.get("vix"):
        entry["vix_prev_close"] = vix_base; entry["vix_prev_source"] = vix_base_src
    if quote_source:
        entry["quote_source"] = quote_source
    if quote_meta:
        entry["quote_meta"] = quote_meta
    if unknown:
        entry["unknown_triggers"] = unknown
    rec.setdefault("intraday", []).append(entry)
    write_json(p, rec)
    if hits:
        append_jsonl(OUT / "alarms.jsonl", {"time": t, "date": day.isoformat(), "hits": hits, "official": rec["official"]["label"]})
        append_jsonl(OUT / "switches.jsonl", {"time": t, "date": day.isoformat(), "kind": "intraday", "dim": "hard_trigger",
                                              "frm": rec["official"]["label"], "to": entry["recomputed_trend"], "trigger": "；".join(hits)})
        print("REGIME-INTRADAY 报警：" + "；".join(hits) + "（正式标签不变，只记账）")
    else:
        print("REGIME-INTRADAY 无硬触发" + ("" if (spy_last or vix_last) else "（没有拿到盘中价，未知）"))
    return 0


def cmd_attach_pnl(day: dt.date) -> int:
    p = OUT / f"{day.isoformat()}.json"
    rec = load_json(p, None)
    if rec is None:
        print(f"REGIME-PNL 没有 {day} 的标签文件"); return 1
    rows = []
    if PRF.is_file():
        for line in PRF.read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(line)
            except json.JSONDecodeError:
                continue
            if r.get("kind") == "daily" and (r.get("data") or {}).get("date") == day.isoformat():
                rows.append(r)
    pnl = {}
    for r in rows:
        d = r["data"]
        pnl[d.get("sleeve")] = {"day_return": d.get("day_return", UNK), "reconciled": d.get("reconciled", UNK), "prf_id": r.get("id")}
    rec["pnl"] = {"attached_at": now().isoformat(timespec="seconds"), "source": "governance/paper_research_ledger.jsonl（G1 反馈总账，按线）",
                  "by_line": pnl or UNK, "per_tool": UNK,
                  "per_tool_note": "每件在用工具的单独盈亏还没拆出来（只有按线），见行情格子规则第 1 条 B 状态"}
    write_json(p, rec)
    print(f"REGIME-PNL {day}：挂上 {len(pnl)} 条线的日收益" + ("" if pnl else "（总账里还没有当天行，未知）"))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    a1 = sub.add_parser("label"); a1.add_argument("--date"); a1.add_argument("--refresh", action="store_true"); a1.add_argument("--force", action="store_true")
    a1.add_argument("--out-dir", help="C265：重算验证输出目录（不写 results/situation_daily/）")
    a2 = sub.add_parser("intraday"); a2.add_argument("--date"); a2.add_argument("--spy", type=float); a2.add_argument("--vix", type=float); a2.add_argument("--fetch", action="store_true")
    a2.add_argument("--vix-prev", type=float, dest="vix_prev"); a2.add_argument("--source"); a2.add_argument("--meta-json")
    a3 = sub.add_parser("attach-pnl"); a3.add_argument("--date")
    sub.add_parser("refresh")
    a = ap.parse_args(argv)
    day = dt.date.fromisoformat(a.date) if getattr(a, "date", None) else now().date()
    if a.cmd == "label":
        od = Path(a.out_dir).resolve() if getattr(a, "out_dir", None) else None
        if od is not None and (od == OUT.resolve() or OUT.resolve() in od.parents):
            print("REGIME 拒绝：--out-dir 不能是正式标签目录 results/situation_daily/"); return 2
        return cmd_label(day, a.refresh, a.force, od)
    if a.cmd == "intraday":
        return cmd_intraday(day, a.spy, a.vix, a.fetch, a.vix_prev, a.source, json.loads(a.meta_json) if a.meta_json else None)
    if a.cmd == "attach-pnl":
        if not getattr(a, "date", None):
            day = prev_trading_day(now().date() + dt.timedelta(days=1), load_json(CAL, {}))
        return cmd_attach_pnl(day)
    print(json.dumps(refresh(), ensure_ascii=False)); return 0


if __name__ == "__main__":
    sys.exit(main())
