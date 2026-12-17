"""两阶段、无前视偏差的「尾盘买、次日冲高卖（1–2 天）」保守回测引擎。

隔离文件：不改现役 evaluator / backtester / 模拟盘。本模块本身不消耗 DSR 额度 N；
正式研究必须另走 PREREG + 总账。任何传入日期若晚于 2020-12-31，立即抛 ValueError。
"""
from __future__ import annotations

import csv
import gzip
import math
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Iterable, Sequence

DEFAULT_MAX_DATE = "2020-12-31"
DEFAULT_EDGAR_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "earnings", "edgar_8k_202_dates.csv.gz")


class HoldoutLeakageError(ValueError):
    """检测到 2021+ 留存期日期。"""


def _to_iso(d: Any) -> str:
    if d is None:
        raise ValueError("日期不能为空")
    if isinstance(d, datetime):
        return d.date().isoformat()
    if isinstance(d, date):
        return d.isoformat()
    s = str(d).strip()
    if len(s) >= 10 and s[4] == "-" and s[7] == "-":
        return s[:10]
    if hasattr(d, "strftime"):
        return d.strftime("%Y-%m-%d")
    raise ValueError(f"无法解析日期：{d!r}")


def assert_no_holdout_leakage(dates: Iterable[Any], max_date: str = DEFAULT_MAX_DATE) -> None:
    """只要传入任何 > max_date（默认 2020-12-31）的日期，立刻抛 ValueError。"""
    cap = _to_iso(max_date)
    bad = []
    for d in dates:
        if d is None or d == "":
            continue
        iso = _to_iso(d)
        if iso > cap:
            bad.append(iso)
    if bad:
        bad_sorted = sorted(set(bad))
        raise HoldoutLeakageError(
            f"禁止加载 {cap} 之后的留存期数据，发现 {len(bad_sorted)} 个违规日期："
            f"{bad_sorted[:8]}{'…' if len(bad_sorted) > 8 else ''}"
        )


def _sma(values: Sequence[float], n: int, i: int) -> float | None:
    if i + 1 < n or n <= 0:
        return None
    window = values[i + 1 - n : i + 1]
    if any(v is None or (isinstance(v, float) and math.isnan(v)) for v in window):
        return None
    return sum(window) / n


def _std(values: Sequence[float]) -> float | None:
    xs = [float(v) for v in values if v is not None]
    if len(xs) < 2:
        return None
    mu = sum(xs) / len(xs)
    var = sum((x - mu) ** 2 for x in xs) / (len(xs) - 1)
    return math.sqrt(var) if var > 0 else 0.0


def _true_range(high, low, prev_close) -> float:
    if prev_close is None:
        return float(high) - float(low)
    return max(float(high) - float(low), abs(float(high) - float(prev_close)), abs(float(low) - float(prev_close)))


@dataclass
class DeviationPoint:
    index: int
    date: str | None
    close: float
    ma: float | None
    raw_dev: float | None
    zscore: float | None
    atr_multiple: float | None
    realized_vol: float | None
    atr_pct: float | None
    abs_depth_ok: bool
    panic_on: bool
    signal: bool


def compute_vol_normalized_ma_deviation(
    closes: Sequence[float],
    *,
    ma_n: int = 25,
    vol_window: int = 60,
    vol_method: str = "std",
    highs: Sequence[float] | None = None,
    lows: Sequence[float] | None = None,
    dates: Sequence[Any] | None = None,
    abs_depth_floor: float | None = -0.20,
    breadth_panic: bool | Sequence[bool] | None = None,
    atr_n: int = 20,
    max_date: str = DEFAULT_MAX_DATE,
) -> list[DeviationPoint]:
    """计算 (Close / MA_n - 1)，以及按个股波动率标准化后的 Z-score / ATR 倍数。

    vol_method:
      - "std"：用过去 vol_window 日收益率标准差做分母，zscore = raw_dev / vol
      - "atr20" / "atr"：用 ATR_n / Close 做分母，atr_multiple = raw_dev / atr_pct
    同时返回两种度量（数据足够时）。绝对深度下限默认 raw_dev <= -20%。
    市场广度恐慌开关：breadth_panic 为 False 的日子信号关闭；可为标量或与 closes 等长的序列。
    """
    if dates is not None:
        assert_no_holdout_leakage(dates, max_date=max_date)
    n = len(closes)
    closes_f = [float(c) for c in closes]
    rets = [None]
    for i in range(1, n):
        if closes_f[i - 1] > 0:
            rets.append(closes_f[i] / closes_f[i - 1] - 1.0)
        else:
            rets.append(None)

    atr_pcts: list[float | None] = [None] * n
    if highs is not None and lows is not None and len(highs) == n and len(lows) == n:
        trs = []
        for i in range(n):
            prev = closes_f[i - 1] if i else None
            trs.append(_true_range(highs[i], lows[i], prev))
        for i in range(n):
            if i + 1 < atr_n:
                continue
            window = trs[i + 1 - atr_n : i + 1]
            atr = sum(window) / atr_n
            atr_pcts[i] = (atr / closes_f[i]) if closes_f[i] else None

    out: list[DeviationPoint] = []
    for i in range(n):
        ma = _sma(closes_f, ma_n, i)
        raw = (closes_f[i] / ma - 1.0) if ma and ma != 0 else None
        vol = None
        if i >= vol_window:
            window = [r for r in rets[i - vol_window + 1 : i + 1] if r is not None]
            vol = _std(window)
        zscore = None
        atr_mult = None
        atr_pct = atr_pcts[i]
        if raw is not None and vol not in (None, 0):
            zscore = raw / vol
        if raw is not None and atr_pct not in (None, 0):
            atr_mult = raw / atr_pct
        # 若指定方法，主信号用该方法；另一种度量仍保留
        abs_ok = True
        if abs_depth_floor is not None:
            abs_ok = raw is not None and raw <= float(abs_depth_floor)
        if isinstance(breadth_panic, (list, tuple)):
            panic = bool(breadth_panic[i]) if i < len(breadth_panic) else False
        elif breadth_panic is None:
            panic = True
        else:
            panic = bool(breadth_panic)
        method = str(vol_method).lower()
        has_vol = (zscore is not None) if method in ("std", "z", "zscore") else (atr_mult is not None)
        if method in ("both", "all"):
            has_vol = zscore is not None or atr_mult is not None
        signal = bool(abs_ok and panic and raw is not None and has_vol)
        dt = _to_iso(dates[i]) if dates is not None and i < len(dates) else None
        out.append(DeviationPoint(
            index=i, date=dt, close=closes_f[i], ma=ma, raw_dev=raw,
            zscore=zscore, atr_multiple=atr_mult, realized_vol=vol, atr_pct=atr_pct,
            abs_depth_ok=abs_ok, panic_on=panic, signal=signal,
        ))
    return out


def load_edgar_earnings_blacklist(
    path: str = DEFAULT_EDGAR_PATH,
    window_days: tuple[int, int] = (-1, 1),
    max_date: str = DEFAULT_MAX_DATE,
    primary_only: bool = True,
    date_field: str = "reaction_date",
) -> dict[str, set[str]]:
    """只读加载本地免费 SEC EDGAR 8-K Item 2.02 财报日期表，生成财报窗口过滤集合（仅限 <= max_date）。

    返回 {TICKER: {YYYY-MM-DD, ...}}，日期为事件日加上 window_days 闭区间（默认事件前 1 天到后 1 天）。
    若源文件出现晚于 max_date 的日期，直接丢弃，不进入集合；并断言结果集不含留存期。
    """
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"找不到 EDGAR 财报日期表：{p}")
    cap = _to_iso(max_date)
    lo, hi = int(window_days[0]), int(window_days[1])
    if lo > hi:
        raise ValueError(f"window_days 下限不能大于上限：{window_days}")
    out: dict[str, set[str]] = {}
    opener = gzip.open if str(p).endswith(".gz") else open
    with opener(p, "rt", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        if date_field not in (reader.fieldnames or []):
            raise ValueError(f"财报表缺少字段 {date_field}：{reader.fieldnames}")
        for row in reader:
            if primary_only:
                flag = str(row.get("primary_event") or "").strip().lower()
                if flag not in {"1", "true", "t", "yes", "y"}:
                    continue
            ticker = (row.get("ticker") or "").strip().upper()
            ev = (row.get(date_field) or "").strip()
            if not ticker or not ev:
                continue
            ev = _to_iso(ev)
            if ev > cap:
                continue
            base = date.fromisoformat(ev)
            bucket = out.setdefault(ticker, set())
            for offset in range(lo, hi + 1):
                d = (base + timedelta(days=offset)).isoformat()
                if d <= cap:
                    bucket.add(d)
    all_dates = [d for s in out.values() for d in s]
    assert_no_holdout_leakage(all_dates, max_date=cap)
    return out


# ------------------------------------------------------------------ 日线 / 分钟线数据结构
@dataclass
class DailyBar:
    date: str
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0

    def __post_init__(self) -> None:
        self.date = _to_iso(self.date)
        self.open = float(self.open)
        self.high = float(self.high)
        self.low = float(self.low)
        self.close = float(self.close)


@dataclass
class MinuteBar:
    ts: str
    open: float
    high: float
    low: float
    close: float

    def __post_init__(self) -> None:
        self.ts = str(self.ts)
        self.open = float(self.open)
        self.high = float(self.high)
        self.low = float(self.low)
        self.close = float(self.close)


@dataclass
class Signal:
    symbol: str
    date: str
    quantity: int | None = None

    def __post_init__(self) -> None:
        self.symbol = str(self.symbol).upper()
        self.date = _to_iso(self.date)


@dataclass
class Trade:
    symbol: str
    entry_date: str
    exit_date: str
    entry_price: float
    exit_price: float
    quantity: int
    reason: str
    gross_pnl: float
    commission: float
    net_pnl: float
    net_return: float
    hold_days: int
    ambiguous: bool = False


@dataclass
class SimResult:
    trades: list[Trade]
    equity_curve: list[tuple[str, float]]
    initial_capital: float
    final_capital: float
    annualized_return: float | None
    max_drawdown: float | None
    sharpe: float | None
    win_rate: float | None
    avg_net_pnl: float | None
    avg_net_return: float | None
    n_trades: int
    ambiguous_bar_count: int
    incomplete_count: int = 0
    skipped_risk: int = 0
    notes: str = ""


def _apply_slippage(price: float, bps: float, side: str) -> float:
    """买入上滑、卖出下滑。"""
    adj = float(bps) / 10000.0
    if str(side).upper() == "BUY":
        return float(price) * (1.0 + adj)
    return float(price) * (1.0 - adj)


def _commission(notional: float, commission_bps: float, commission_fixed: float = 0.0) -> float:
    return abs(float(notional)) * float(commission_bps) / 10000.0 + float(commission_fixed)


def _index_prices(prices: dict[str, Sequence[DailyBar]] | Sequence[DailyBar], symbol: str | None = None) -> dict[str, dict[str, DailyBar]]:
    if isinstance(prices, dict):
        out = {}
        for sym, bars in prices.items():
            out[str(sym).upper()] = {_to_iso(b.date if isinstance(b, DailyBar) else b["date"]): (b if isinstance(b, DailyBar) else DailyBar(**b)) for b in bars}
        return out
    # 单序列
    key = (symbol or "ASSET").upper()
    return {key: {_to_iso(b.date if isinstance(b, DailyBar) else b["date"]): (b if isinstance(b, DailyBar) else DailyBar(**b)) for b in prices}}


def _calendar(book: dict[str, DailyBar]) -> list[str]:
    return sorted(book.keys())


def _next_days(cal: list[str], entry_date: str, n: int) -> list[str]:
    return [d for d in cal if d > entry_date][:n]


def _metrics(equity: list[tuple[str, float]], trades: list[Trade], initial: float) -> dict:
    n_trades = len(trades)
    wins = sum(1 for t in trades if t.net_pnl > 0)
    win_rate = (wins / n_trades) if n_trades else None
    avg_pnl = (sum(t.net_pnl for t in trades) / n_trades) if n_trades else None
    avg_ret = (sum(t.net_return for t in trades) / n_trades) if n_trades else None
    final = equity[-1][1] if equity else initial
    # 日收益
    rets = []
    for i in range(1, len(equity)):
        prev, cur = equity[i - 1][1], equity[i][1]
        if prev > 0:
            rets.append(cur / prev - 1.0)
    sharpe = None
    if len(rets) >= 2:
        mu = sum(rets) / len(rets)
        sd = _std(rets) or 0.0
        if sd > 0:
            sharpe = (mu / sd) * math.sqrt(252)
        else:
            sharpe = 0.0
    ann = None
    if equity and initial > 0 and len(equity) >= 2:
        days = max(1, len(equity) - 1)
        ann = (final / initial) ** (252 / days) - 1.0
    max_dd = 0.0
    peak = equity[0][1] if equity else initial
    for _, v in equity:
        if v > peak:
            peak = v
        if peak > 0:
            dd = v / peak - 1.0
            if dd < max_dd:
                max_dd = dd
    return dict(
        final_capital=final,
        annualized_return=ann,
        max_drawdown=max_dd,
        sharpe=sharpe,
        win_rate=win_rate,
        avg_net_pnl=avg_pnl,
        avg_net_return=avg_ret,
        n_trades=n_trades,
    )


def _size_shares(
    *,
    capital: float,
    entry_price: float,
    stop_pct: float,
    max_risk_per_trade: float,
    max_concurrent: int,
    open_positions: int,
    requested: int | None,
) -> int:
    if requested is not None:
        return max(0, int(requested))
    if entry_price <= 0 or capital <= 0:
        return 0
    if open_positions >= max_concurrent:
        return 0
    slot = capital / float(max(max_concurrent, 1))
    risk_budget = capital * float(max_risk_per_trade)
    risk_per_share = entry_price * float(stop_pct) if stop_pct > 0 else entry_price
    by_risk = int(risk_budget // risk_per_share) if risk_per_share > 0 else 0
    by_slot = int(slot // entry_price)
    return max(0, min(by_risk, by_slot) if by_risk and by_slot else by_slot)


def simulate_daily_conservative(
    prices: dict[str, Sequence[DailyBar]] | Sequence[DailyBar],
    signals: Sequence[Signal | dict],
    *,
    exit_mode: str = "conservative_bracket",
    entry_slippage_bps: float = 25,
    exit_slippage_bps: float = 25,
    commission_bps: float = 10,
    commission_fixed: float = 0.0,
    target_pct: float = 0.05,
    stop_pct: float = 0.05,
    max_hold_days: int = 1,
    max_risk_per_trade: float = 0.02,
    max_concurrent: int = 5,
    initial_capital: float = 100_000.0,
    max_date: str = DEFAULT_MAX_DATE,
    symbol: str = "ASSET",
) -> SimResult:
    """阶段一：日线保守粗筛。

    买入：T 日收盘价 + 进场滑点（默认 25 bp）。
    退出模式：
      - close_to_open：T+1 开盘扣滑点卖出
      - close_to_close：T+max_hold_days 收盘扣滑点卖出（max_hold_days ∈ {1,2}）
      - conservative_bracket：目标/止损 + 持有上限
        * 次日 Open <= stop → 按 Open 扣滑点止损（不假装在 stop 成交）
        * 次日 Open >= target → 按 Open 扣滑点止盈
        * 同一根日线同时 High>=target 且 Low<=stop → 一律先止损，ambiguous_bar_count += 1
        * 持有到 max_hold_days 仍未触发 → 当日收盘扣滑点时间止损
    """
    if max_hold_days not in (1, 2):
        raise ValueError(f"max_hold_days 只允许 1 或 2，得到 {max_hold_days}")
    mode = str(exit_mode)
    if mode not in {"close_to_open", "close_to_close", "conservative_bracket"}:
        raise ValueError(f"未知 exit_mode：{exit_mode}")

    sigs: list[Signal] = []
    for s in signals:
        sigs.append(s if isinstance(s, Signal) else Signal(**s))
    if not isinstance(prices, dict):
        syms = {s.symbol for s in sigs}
        bind = next(iter(syms)) if len(syms) == 1 else symbol
        books = _index_prices(prices, symbol=bind)
    else:
        books = _index_prices(prices, symbol=symbol)

    all_dates = [d for book in books.values() for d in book]
    all_dates += [s.date for s in sigs]
    assert_no_holdout_leakage(all_dates, max_date=max_date)

    # 全局交易日历（所有品种日期的并集）用于权益曲线
    calendar = sorted(set(all_dates))
    cash = float(initial_capital)
    # open pos: list of dicts
    open_pos: list[dict] = []
    trades: list[Trade] = []
    equity: list[tuple[str, float]] = []
    ambiguous = 0
    incomplete = 0
    skipped_risk = 0

    sig_by_date: dict[str, list[Signal]] = {}
    for s in sorted(sigs, key=lambda x: (x.date, x.symbol)):
        sig_by_date.setdefault(s.date, []).append(s)

    def mtm(asof: str) -> float:
        total = cash
        for p in open_pos:
            book = books[p["symbol"]]
            bar = book.get(asof)
            px = bar.close if bar else p["entry_price"]
            total += px * p["quantity"]
        return total

    def close_trade(pos, exit_date, raw_px, reason, is_ambiguous=False) -> None:
        nonlocal cash, ambiguous
        exit_px = _apply_slippage(raw_px, exit_slippage_bps, "SELL")
        qty = int(pos["quantity"])
        comm = _commission(pos["entry_price"] * qty, commission_bps, commission_fixed)
        comm += _commission(exit_px * qty, commission_bps, commission_fixed)
        gross = (exit_px - pos["entry_price"]) * qty
        net = gross - comm
        ret = net / (pos["entry_price"] * qty) if pos["entry_price"] * qty else 0.0
        hold = sum(1 for d in _calendar(books[pos["symbol"]]) if pos["entry_date"] < d <= exit_date)
        trades.append(Trade(
            symbol=pos["symbol"], entry_date=pos["entry_date"], exit_date=exit_date,
            entry_price=pos["entry_price"], exit_price=exit_px, quantity=qty,
            reason=reason, gross_pnl=gross, commission=comm, net_pnl=net,
            net_return=ret, hold_days=hold, ambiguous=is_ambiguous,
        ))
        cash += exit_px * qty - _commission(exit_px * qty, commission_bps, commission_fixed)
        if is_ambiguous:
            ambiguous += 1

    def try_exit_on_bar(pos, bar: DailyBar, hold_day: int) -> bool:
        nonlocal incomplete
        target = pos["target"]
        stop = pos["stop"]
        if mode == "close_to_open":
            close_trade(pos, bar.date, bar.open, "close_to_open")
            return True
        if mode == "close_to_close":
            if hold_day >= max_hold_days:
                close_trade(pos, bar.date, bar.close, "close_to_close_time_stop")
                return True
            return False
        # conservative_bracket
        # 跳空
        if bar.open <= stop:
            close_trade(pos, bar.date, bar.open, "stop_gap_open")
            return True
        if bar.open >= target:
            close_trade(pos, bar.date, bar.open, "target_gap_open")
            return True
        hit_stop = bar.low <= stop
        hit_target = bar.high >= target
        if hit_stop and hit_target:
            close_trade(pos, bar.date, stop, "stop_ambiguous_same_bar", is_ambiguous=True)
            return True
        if hit_stop:
            close_trade(pos, bar.date, stop, "stop")
            return True
        if hit_target:
            close_trade(pos, bar.date, target, "target")
            return True
        if hold_day >= max_hold_days:
            close_trade(pos, bar.date, bar.close, "time_stop")
            return True
        return False

    for dt in calendar:
        # 先处理已有持仓在当日的退出（持有日从进入后的下一根日线起算）
        still = []
        for pos in open_pos:
            book = books.get(pos["symbol"], {})
            bar = book.get(dt)
            if bar is None:
                still.append(pos)
                continue
            # hold_day = 该品种日历上 entry 之后第几天
            fwd = _next_days(_calendar(book), pos["entry_date"], max_hold_days + 1)
            if dt not in fwd:
                still.append(pos)
                continue
            hold_day = fwd.index(dt) + 1
            if try_exit_on_bar(pos, bar, hold_day):
                continue
            still.append(pos)
        open_pos = still

        # 再处理当日信号进场（T 收盘买入，当天不再出场）
        for s in sig_by_date.get(dt, []):
            book = books.get(s.symbol)
            if not book or dt not in book:
                incomplete += 1
                continue
            bar = book[dt]
            entry_px = _apply_slippage(bar.close, entry_slippage_bps, "BUY")
            # 后续是否有足够的持有日数据
            fwd = _next_days(_calendar(book), dt, max_hold_days)
            if not fwd:
                incomplete += 1
                continue
            qty = _size_shares(
                capital=cash, entry_price=entry_px, stop_pct=stop_pct,
                max_risk_per_trade=max_risk_per_trade, max_concurrent=max_concurrent,
                open_positions=len(open_pos), requested=s.quantity,
            )
            comm_in = _commission(entry_px * qty, commission_bps, commission_fixed) if qty else 0.0
            if qty <= 0 or cash < entry_px * qty + comm_in:
                skipped_risk += 1
                continue
            cash -= entry_px * qty + comm_in
            open_pos.append({
                "symbol": s.symbol,
                "entry_date": dt,
                "entry_price": entry_px,
                "quantity": qty,
                "target": entry_px * (1.0 + float(target_pct)),
                "stop": entry_px * (1.0 - float(stop_pct)),
            })
        equity.append((dt, mtm(dt)))

    # 期末仍未平的仓位记为 incomplete，不虚构退出
    incomplete += len(open_pos)
    mets = _metrics(equity, trades, initial_capital)
    return SimResult(
        trades=trades,
        equity_curve=equity,
        initial_capital=float(initial_capital),
        ambiguous_bar_count=ambiguous,
        incomplete_count=incomplete,
        skipped_risk=skipped_risk,
        notes=f"exit_mode={mode}; entry_slip={entry_slippage_bps}bp; exit_slip={exit_slippage_bps}bp; commission={commission_bps}bp/side",
        **mets,
    )


def simulate_intraday_bars(
    bars: Sequence[MinuteBar | dict | tuple],
    *,
    entry_price: float,
    target_price: float,
    stop_price: float,
    time_stop_ts: str | None = None,
    exit_slippage_bps: float = 25,
    commission_bps: float = 10,
    commission_fixed: float = 0.0,
    quantity: int = 1,
    max_date: str = DEFAULT_MAX_DATE,
) -> dict:
    """阶段二：按时间先后走分钟 K 线，分辨止盈 / 止损 / 时间止损谁先触发。

    单根分钟线若同时触及止盈与止损，仍按最保守先止损。用于通过阶段一粗筛的极少数历史暴跌日精测。
    """
    parsed: list[MinuteBar] = []
    for b in bars:
        if isinstance(b, MinuteBar):
            parsed.append(b)
        elif isinstance(b, dict):
            parsed.append(MinuteBar(**{k: b[k] for k in ("ts", "open", "high", "low", "close")}))
        else:
            ts, o, h, l, c = b
            parsed.append(MinuteBar(ts=str(ts), open=o, high=h, low=l, close=c))
    if any(parsed[i].ts > parsed[i + 1].ts for i in range(len(parsed) - 1)):
        raise ValueError("分钟 K 线必须按时间升序")

    # 从时间戳抽出日期做留存期封锁（允许带空格/T 的日内时间）
    dates = []
    for b in parsed:
        token = b.ts.replace("T", " ").split(" ")[0]
        if len(token) >= 10 and token[4] == "-":
            dates.append(token[:10])
    if time_stop_ts:
        token = str(time_stop_ts).replace("T", " ").split(" ")[0]
        if len(token) >= 10 and token[4] == "-":
            dates.append(token[:10])
    assert_no_holdout_leakage(dates, max_date=max_date)

    target = float(target_price)
    stop = float(stop_price)
    qty = int(quantity)
    entry = float(entry_price)

    def finish(raw_px: float, reason: str, ts: str, ambiguous: bool = False) -> dict:
        exit_px = _apply_slippage(raw_px, exit_slippage_bps, "SELL")
        comm = _commission(entry * qty, commission_bps, commission_fixed) + _commission(exit_px * qty, commission_bps, commission_fixed)
        gross = (exit_px - entry) * qty
        net = gross - comm
        return {
            "exit_ts": ts,
            "exit_price": exit_px,
            "raw_price": raw_px,
            "reason": reason,
            "ambiguous": ambiguous,
            "gross_pnl": gross,
            "commission": comm,
            "net_pnl": net,
            "net_return": (net / (entry * qty)) if entry * qty else 0.0,
            "quantity": qty,
        }

    for b in parsed:
        # 跳空（该分钟开盘已越过边界）优先于盘中路径
        if b.open <= stop:
            return finish(b.open, "stop_gap_open", b.ts)
        if b.open >= target:
            return finish(b.open, "target_gap_open", b.ts)
        hit_stop = b.low <= stop
        hit_target = b.high >= target
        # 时间止损棒：若本棒时间已到达/超过 time_stop_ts
        timed = bool(time_stop_ts) and b.ts >= str(time_stop_ts)
        if hit_stop and hit_target:
            return finish(stop, "stop_ambiguous_same_bar", b.ts, ambiguous=True)
        if hit_stop:
            return finish(stop, "stop", b.ts)
        if hit_target:
            return finish(target, "target", b.ts)
        if timed:
            return finish(b.close, "time_stop", b.ts)
    # 序列结束仍未触发：按最后收盘时间止损
    last = parsed[-1] if parsed else None
    if last is None:
        raise ValueError("分钟 K 线为空")
    return finish(last.close, "time_stop_eod", last.ts)
