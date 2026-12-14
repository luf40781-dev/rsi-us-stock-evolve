"""Shared, transparent rules for Phase-1 / Phase-1b momentum baselines. NOT evolvable.

Universe is the point-in-time S&P 500 already used by the value island (data["__FUND__"]).
A name may be bought only if it is a member on the decision date. Single-name weight
is capped at 20%. Stops are 7-8% via stop_dist (tighter than the engine's 10% cap).

Limitation (must be stated in any report): USIC champions (Minervini, O'Neil) mostly
trade mid- and small-cap growth names *outside* the S&P 500. This island can only
test the *rules* on large-cap members we actually have prices + EDGAR for.

Phase-1b adds optional params (defaults preserve Phase-1 behaviour):
  idle="cash"|"spy", exit_mode="sma50"|"sma200"|"trail", trail_pct,
  earn_mode="accel"|"yoy_no_accel", mode="breakout"|"cs_mom"|"template_cs_mom".
"""
from __future__ import annotations

import numpy as np
import pandas as pd


def _panel(data, tickers, field, cal):
    cols = [data[t][field].reindex(cal).to_numpy(dtype=float) for t in tickers]
    if not cols:
        return pd.DataFrame(index=cal)
    return pd.DataFrame(np.column_stack(cols), index=cal, columns=tickers)


def _sma(px, n):
    return px.rolling(n, min_periods=n).mean()


def _ibd_rs(close):
    """IBD-style weighted relative strength: 40%*3m + 20%*6m + 20%*9m + 20%*12m price change."""
    r3 = close / close.shift(63) - 1.0
    r6 = close / close.shift(126) - 1.0
    r9 = close / close.shift(189) - 1.0
    r12 = close / close.shift(252) - 1.0
    return 0.4 * r3 + 0.2 * r6 + 0.2 * r9 + 0.2 * r12


def _earnings_ok(F, tickers, min_ni_yoy=0.25, min_rev_yoy=0.10, require_accel=True):
    """CAN SLIM C/A proxy from the PIT panel: TTM net income and revenue.

    True quarterly EPS is not in the panel (only TTM NI and TTM sales). We require:
      * TTM NI up at least min_ni_yoy vs the TTM of 12 month-ends ago, and NI was then positive;
      * (if require_accel) that YoY rate is higher than it was 3 month-ends ago (acceleration);
      * TTM sales up at least min_rev_yoy vs a year ago (sales must also be positive then).
    All inputs come from F (filed strictly before each month-end decision date).
    """
    ni = (F["ep"] * F["mcap"]).reindex(columns=tickers)
    rev = (F["sp"] * F["mcap"]).reindex(columns=tickers)
    ni_lag, rev_lag = ni.shift(12), rev.shift(12)
    with np.errstate(all="ignore"):
        ni_yoy = (ni / ni_lag - 1.0).where(ni_lag > 0)
        rev_yoy = (rev / rev_lag - 1.0).where(rev_lag > 0)
    ok = (ni_yoy >= float(min_ni_yoy)) & (rev_yoy >= float(min_rev_yoy))
    if require_accel:
        ok = ok & (ni_yoy > ni_yoy.shift(3))
    return ok


def _regime(spy_df):
    """ON if SPY > 200DMA, or after a simplified follow-through until a close below the 50DMA.

    Follow-through approximation (not IBD's proprietary definition): after a fresh 10-day
    low, the next up-close starts a rally count (every session counts). A follow-through is
    a session on days 4-10 with a gain of at least 1.5%, volume above the prior session,
    and volume above the prior 50-day average. Stays on until SPY closes below its 50DMA.
    """
    close, vol = spy_df["Close"].astype(float), spy_df["Volume"].astype(float)
    sma200 = _sma(close, 200)
    sma50 = _sma(close, 50)
    above200 = (close > sma200).fillna(False)
    c, v, r = close.to_numpy(), vol.to_numpy(), close.pct_change().to_numpy()
    s50 = sma50.to_numpy()
    n = len(c)
    on = np.zeros(n, dtype=bool)
    state = False
    rally_day = 0
    in_rally = False
    last_low_i = -10_000
    for i in range(n):
        if state and not np.isnan(s50[i]) and c[i] < s50[i]:
            state, in_rally, rally_day = False, False, 0
        if not state and not np.isnan(c[i]):
            window = c[max(0, i - 9): i + 1]
            is_low = (len(window) >= 10) and (c[i] <= np.nanmin(window))
            if is_low:
                last_low_i = i
                in_rally, rally_day = False, 0
            if i > last_low_i and last_low_i >= 0:
                if not in_rally:
                    if i > 0 and c[i] > c[i - 1]:
                        in_rally, rally_day = True, 1
                else:
                    rally_day += 1
                if in_rally and 4 <= rally_day <= 10:
                    prior_vol = np.nanmean(v[max(0, i - 50): i]) if i > 0 else np.nan
                    if (r[i] >= 0.015 and i > 0 and v[i] > v[i - 1]
                            and not np.isnan(prior_vol) and v[i] > prior_vol):
                        state, in_rally, rally_day = True, False, 0
                if rally_day > 10:
                    in_rally, rally_day = False, 0
        on[i] = state
    return above200 | pd.Series(on, index=close.index)


def _trail_exit(entry, close, trail_pct):
    """Causal: after an entry pulse, exit when close < (1-trail_pct) * high since entry."""
    out = pd.DataFrame(False, index=close.index, columns=close.columns)
    e = entry.fillna(False).to_numpy()
    c = close.to_numpy()
    x = np.zeros(c.shape, dtype=bool)
    n, m = c.shape
    for j in range(m):
        on = False
        hi = np.nan
        for i in range(n):
            if on:
                if not np.isnan(c[i, j]):
                    hi = c[i, j] if np.isnan(hi) else max(hi, c[i, j])
                    if (not np.isnan(hi)) and c[i, j] < (1.0 - trail_pct) * hi:
                        x[i, j] = True
                        on, hi = False, np.nan
            if e[i, j] and not on:
                on = True
                hi = c[i, j] if not np.isnan(c[i, j]) else np.nan
    out.iloc[:, :] = x
    return out


def _held_count(entry, exit_, close, stop_pct):
    """Approximate names still held at the close (next-open exits count as held today).

    Used only to size a residual SPY fill. A close-based stop approximation is included
    so cash freed by the engine's stop can be filled; it is slightly conservative vs
    the engine's intraday stop.
    """
    e = entry.fillna(False).to_numpy()
    x = exit_.fillna(False).to_numpy()
    c = close.to_numpy()
    n, m = e.shape
    held = np.zeros((n, m), dtype=bool)
    for j in range(m):
        on = False
        entry_px = np.nan
        for i in range(n):
            if on and stop_pct and (not np.isnan(c[i, j])) and (not np.isnan(entry_px)):
                if c[i, j] <= entry_px * (1.0 - float(stop_pct)):
                    on, entry_px = False, np.nan
                    held[i, j] = False
                    continue
            if e[i, j] and not on:
                on = True
                entry_px = c[i, j] if not np.isnan(c[i, j]) else np.nan
            held[i, j] = on
            if x[i, j] and on:
                # still held at this close; next-open fill exits tomorrow
                held[i, j] = True
                on, entry_px = False, np.nan
    return pd.Series(held.sum(axis=1), index=entry.index, dtype=float)


def _add_spy_fill(sigs, cal, spy_df, n_held, slot_w, stop_pct=0.10, thresh=0.05):
    """Hold residual weight in SPY when idle. Rebalance if residual moves by >= thresh.

    Same-day exit+entry is supported by the next-open backtester (sell then buy at the open).
    Entry is pulsed (not held True every day) so a 10% protective stop can rearm.
    """
    residual = (0.95 - n_held * float(slot_w)).clip(lower=0.0, upper=0.95)
    entry = np.zeros(len(cal), dtype=bool)
    exit_ = np.zeros(len(cal), dtype=bool)
    weight = residual.to_numpy(dtype=float).copy()
    spy_on = False
    cur_w = 0.0
    r = residual.to_numpy(dtype=float)
    for i in range(len(cal)):
        tgt = float(r[i])
        if spy_on:
            if tgt < thresh or abs(tgt - cur_w) >= thresh:
                exit_[i] = True
                if tgt >= thresh:
                    entry[i] = True
                    cur_w = tgt
                    spy_on = True
                else:
                    spy_on, cur_w = False, 0.0
        else:
            if tgt >= thresh:
                entry[i] = True
                cur_w = tgt
                spy_on = True
    close = spy_df["Close"].reindex(cal).astype(float)
    sigs["SPY"] = pd.DataFrame({
        "entry": entry,
        "exit": exit_,
        "weight": weight,
        "stop_dist": close * float(stop_pct),
    }, index=cal)
    return sigs


def _template_mask(close, high, low, member, rs_min, near_high, above_low):
    sma50 = _sma(close, 50)
    sma150 = _sma(close, 150)
    sma200 = _sma(close, 200)
    sma200_rising = sma200 > sma200.shift(21)
    high52 = high.rolling(252, min_periods=200).max()
    low52 = low.rolling(252, min_periods=200).min()
    rs = _ibd_rs(close)
    rs_rank = rs.where(member).rank(axis=1, pct=True)
    rs_ok = rs_rank >= float(rs_min)
    template = (
        (close > sma150) & (close > sma200)
        & (sma150 > sma200) & sma200_rising
        & (sma50 > sma150) & (sma50 > sma200)
        & (close > sma50)
        & (close >= (1.0 + above_low) * low52)
        & (close >= (1.0 - near_high) * high52)
        & rs_ok
        & member
    )
    return template, rs, sma50, sma200


def _breakout_signals(data, params):
    F = data.get("__FUND__")
    if F is None or len(F) == 0 or "SPY" not in data:
        return {}
    cal = data["SPY"].index
    tickers = [t for t in F["mcap"].columns if t in data and t != "SPY"]
    if not tickers:
        return {}
    close = _panel(data, tickers, "Close", cal)
    high = _panel(data, tickers, "High", cal)
    low = _panel(data, tickers, "Low", cal)
    volume = _panel(data, tickers, "Volume", cal)

    member = (F["member"].reindex(columns=tickers) == 1).reindex(cal, method="ffill").fillna(False)
    near_high = float(params.get("near_high", 0.25))
    above_low = float(params.get("above_low", 0.30))
    template, rs, sma50, sma200 = _template_mask(
        close, high, low, member,
        rs_min=float(params.get("rs_min", 0.70)),
        near_high=near_high, above_low=above_low,
    )

    n_bo = int(params.get("breakout_n", 55))
    prior_high = high.shift(1).rolling(n_bo, min_periods=n_bo).max()
    vol_avg = volume.shift(1).rolling(50, min_periods=30).mean()
    vol_mult = float(params.get("vol_mult", 1.5))
    breakout = (close > prior_high) & (volume >= vol_mult * vol_avg)
    breakout_day = breakout & ~breakout.shift(1).fillna(False)

    cand = template & breakout_day
    if int(params.get("use_earnings", 0)):
        require_accel = str(params.get("earn_mode", "accel")) != "yoy_no_accel"
        earn = _earnings_ok(
            F, tickers,
            min_ni_yoy=float(params.get("min_ni_yoy", 0.25)),
            min_rev_yoy=float(params.get("min_rev_yoy", 0.10)),
            require_accel=require_accel,
        ).reindex(cal, method="ffill").fillna(False)
        cand = cand & earn
    if int(params.get("use_regime", 0)):
        reg = _regime(data["SPY"]).reindex(cal).fillna(False)
        cand = cand.mul(reg.astype(bool), axis=0)

    max_names = int(params.get("max_names", 8))
    score = rs.where(cand)
    sel = (score.rank(axis=1, ascending=False, method="first") <= max_names) & cand

    exit_mode = str(params.get("exit_mode", "sma50"))
    if exit_mode == "sma200":
        exit_ = close < sma200
    elif exit_mode == "trail":
        exit_ = _trail_exit(sel, close, float(params.get("trail_pct", 0.15)))
    else:
        exit_ = close < sma50

    stop_pct = float(params.get("stop_pct", 0.08))
    w = min(0.20, 0.95 / max(max_names, 1))
    sigs = {}
    ever = sel.fillna(False) | exit_.fillna(False)
    keep = [t for t in tickers if bool(ever[t].any())]
    for t in keep:
        if not bool(sel[t].fillna(False).any()):
            continue
        sigs[t] = pd.DataFrame({
            "entry": sel[t].fillna(False).astype(bool),
            "exit": exit_[t].fillna(False).astype(bool),
            "weight": w,
            "stop_dist": close[t] * stop_pct,
        }, index=cal)
    if str(params.get("idle", "cash")) == "spy":
        if sigs:
            ent = pd.DataFrame({t: sigs[t]["entry"] for t in sigs})
            exi = pd.DataFrame({t: sigs[t]["exit"] for t in sigs})
            cl = close[list(sigs.keys())]
            n_held = _held_count(ent, exi, cl, stop_pct)
        else:
            n_held = pd.Series(0.0, index=cal)
        sigs = _add_spy_fill(sigs, cal, data["SPY"], n_held, w, stop_pct=0.10)
    return sigs


def _cs_mom_signals(data, params):
    """12-1 month cross-sectional momentum, top n, monthly rebalance, optional stop."""
    F = data.get("__FUND__")
    if F is None or len(F) == 0 or "SPY" not in data:
        return {}
    dates = F.index
    tickers = [t for t in F["mcap"].columns if t in data and t != "SPY"]
    lb, skip = int(params.get("lookback", 252)), int(params.get("skip", 21))
    mom = {}
    for t in tickers:
        c = data[t]["Close"]
        mom[t] = (c.shift(skip) / c.shift(lb) - 1.0).reindex(dates, method="ffill")
    M = pd.DataFrame(mom, index=dates)
    member = F["member"].reindex(columns=tickers) == 1
    score = M.where(member)
    n = int(params.get("n_names", 10))
    sel = (score.rank(axis=1, ascending=False, method="first") <= n) & score.notna()
    w = min(0.20, 0.95 / max(n, 1))
    stop_pct = float(params.get("stop_pct", 0.07))
    sigs = {}
    held = [t for t in tickers if bool(sel[t].any())]
    for t in held:
        idx = data[t].index
        s_on = sel[t].astype(float).reindex(idx, method="ffill").fillna(0.0).astype(bool)
        is_reb = pd.Series(idx.isin(dates), index=idx)
        entry = s_on & is_reb
        exit_ = (~s_on) & is_reb
        sigs[t] = pd.DataFrame({
            "entry": entry, "exit": exit_, "weight": w,
            "stop_dist": data[t]["Close"] * stop_pct,
        }, index=idx)
    return sigs


def _template_cs_mom_signals(data, params):
    """Monthly: Minervini trend template, then top-n by 12-1 month momentum. Optional SPY fill."""
    F = data.get("__FUND__")
    if F is None or len(F) == 0 or "SPY" not in data:
        return {}
    cal = data["SPY"].index
    tickers = [t for t in F["mcap"].columns if t in data and t != "SPY"]
    if not tickers:
        return {}
    close = _panel(data, tickers, "Close", cal)
    high = _panel(data, tickers, "High", cal)
    low = _panel(data, tickers, "Low", cal)
    member = (F["member"].reindex(columns=tickers) == 1).reindex(cal, method="ffill").fillna(False)
    template, _rs, _s50, _s200 = _template_mask(
        close, high, low, member,
        rs_min=float(params.get("rs_min", 0.70)),
        near_high=float(params.get("near_high", 0.25)),
        above_low=float(params.get("above_low", 0.30)),
    )
    lb, skip = int(params.get("lookback", 252)), int(params.get("skip", 21))
    mom = close.shift(skip) / close.shift(lb) - 1.0
    month_ends = F.index.intersection(cal)
    templ_me = template.reindex(month_ends)
    mom_me = mom.reindex(month_ends)
    score = mom_me.where(templ_me)
    n = int(params.get("max_names", 8))
    pick = (score.rank(axis=1, ascending=False, method="first") <= n) & score.notna()
    sel_ff = pick.reindex(cal, method="ffill").fillna(False)
    hold = sel_ff & template.fillna(False)
    entry = hold & ~hold.shift(1).fillna(False)
    exit_ = (~hold) & hold.shift(1).fillna(False)
    stop_pct = float(params.get("stop_pct", 0.08))
    w = min(0.20, 0.95 / max(n, 1))
    sigs = {}
    keep = [t for t in tickers if bool(entry[t].any())]
    for t in keep:
        sigs[t] = pd.DataFrame({
            "entry": entry[t].astype(bool),
            "exit": exit_[t].astype(bool),
            "weight": w,
            "stop_dist": close[t] * stop_pct,
        }, index=cal)
    if str(params.get("idle", "cash")) == "spy":
        if sigs:
            ent = pd.DataFrame({t: sigs[t]["entry"] for t in sigs})
            exi = pd.DataFrame({t: sigs[t]["exit"] for t in sigs})
            n_held = _held_count(ent, exi, close[list(sigs.keys())], stop_pct)
        else:
            n_held = pd.Series(0.0, index=cal)
        sigs = _add_spy_fill(sigs, cal, data["SPY"], n_held, w, stop_pct=0.10)
    return sigs


def generate_signals(data, params):
    mode = params.get("mode", "breakout")
    if mode == "cs_mom":
        return _cs_mom_signals(data, params)
    if mode == "template_cs_mom":
        return _template_cs_mom_signals(data, params)
    return _breakout_signals(data, params)
