"""Data loading with a local cache (engine/data/). NOT evolvable.

Prices are total-return adjusted: factor = Adj Close / Close is applied to Open/High/Low/Close,
so overnight (close->next open) and intraday returns both include dividends consistently.

Constitution v4 additions (2026-11-17):
  * Sector ETFs, TLT, GLD, 2x leveraged ETFs, and a fixed liquid-stock basket.
  * Pre-listing history for SSO/QLD/UWM/DDM is a *synthetic* daily-rebalanced 2x of the
    underlying, minus ~0.9%/yr expense and a 1x financing cost (13-week T-bill, else 3%).
  * Pre-listing TLT uses VUSTX (TLT_PROXY); pre-listing GLD uses gold futures GC=F minus
    ~0.40%/yr (GLD_PROXY). All splices are documented in data/synthetic_meta.json.
"""
from __future__ import annotations

import io
import json
import os
import pickle
import time
from typing import Dict, List, Optional, Sequence

import numpy as np
import pandas as pd

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
os.makedirs(DATA_DIR, exist_ok=True)

# ---------------- universes ----------------
CORE_ETFS = ["SPY", "QQQ", "IWM", "DIA"]
SECTOR_ETFS = ["XLK", "XLF", "XLE", "XLV", "XLI", "XLY", "XLP", "XLU", "XLB", "XLRE", "XLC"]
ALT_ETFS = ["TLT", "GLD"]
LEVERAGED_2X = {
    # listed dates are fallbacks; the splice uses the first date actually present in the download
    "SSO": {"underlying": "SPY", "listed_fallback": "2006-06-21", "expense": 0.009, "borrow": 1.0},
    "QLD": {"underlying": "QQQ", "listed_fallback": "2006-06-21", "expense": 0.009, "borrow": 1.0},
    "UWM": {"underlying": "IWM", "listed_fallback": "2007-01-23", "expense": 0.009, "borrow": 1.0},
    "DDM": {"underlying": "DIA", "listed_fallback": "2006-06-21", "expense": 0.009, "borrow": 1.0},
}
LEVERAGED_3X_PLUS = {
    "TQQQ", "UPRO", "TNA", "UDOW", "SPXL", "TMF", "UGLD", "SOXL", "TECL", "FAS",
    "SQQQ", "SPXU", "SPXS", "SRTY", "SDOW", "TZA", "FAZ", "LABD", "SOXS", "TECS",
    "UDOW", "QLD3", "URTY",
}
# Fixed "existed throughout" large liquid names. STILL survivorship-biased — see caveat.
LIQUID_STOCKS = [
    "MSFT", "AAPL", "INTC", "CSCO", "IBM", "ORCL", "TXN", "QCOM", "ADBE", "AMAT",
    "KO", "PEP", "PG", "JNJ", "MRK", "PFE", "ABT", "LLY", "BMY", "AMGN",
    "WMT", "HD", "COST", "MCD", "NKE", "DIS", "LOW", "SBUX",
    "XOM", "CVX",
    "JPM", "BAC", "WFC", "C", "AXP",
    "BA", "CAT", "MMM", "HON", "UNP", "GE",
    "T", "VZ",
]
LIQUID_STOCKS_CAVEAT = (
    "This is a fixed basket of large, continuously listed US names from about 1998 through "
    "the sample end, not a point-in-time universe. It is still survivorship-biased: names that "
    "went bankrupt, were acquired, or left the large-cap set (Enron, WorldCom, Lehman, "
    "pre-bankruptcy GM, etc.) are absent. AAPL was a mid/small cap in 1999 and later became "
    "the world's largest company, so including it tilts toward later winners. Current S&P 500 "
    "membership (SP500_CURRENT) is even more biased and is not on the evolution whitelist."
)

# TLT / GLD pre-listing proxies
TLT_PROXY = {"ticker": "VUSTX", "listed_fallback": "2002-07-26", "expense_extra": 0.0, "label": "TLT_PROXY"}
GLD_PROXY = {"ticker": "GC=F", "listed_fallback": "2004-11-18", "expense_extra": 0.004, "label": "GLD_PROXY"}

ETF_SET = {
    "SPY", "QQQ", "IWM", "DIA", "TLT", "IEF", "GLD", "EEM", "EFA", "DBC",
    "XLK", "XLF", "XLE", "XLV", "XLY", "XLP", "XLI", "XLB", "XLU", "XLRE", "XLC",
    "VTV", "IWD", "IWF", "QUAL", "MTUM", "USMV",
    "SSO", "QLD", "UWM", "DDM",
    "SHY", "BIL", "AGG", "LQD", "HYG", "SLV",
    "TBILL",  # synthetic T-bill from ^IRX, used as the off-equity sleeve in bookmark tests
} | set(LEVERAGED_2X) | set(SECTOR_ETFS) | set(ALT_ETFS)

NAMED_UNIVERSES = {
    "LIQUID_1999": list(LIQUID_STOCKS),
    "LIQUID_STOCKS": list(LIQUID_STOCKS),
}


def instrument_type(ticker: str) -> str:
    t = ticker.upper()
    return "etf" if t in ETF_SET else "stock"


def leverage_of(ticker: str) -> float:
    """Nominal daily leverage of the product (1.0 for vanilla, 2.0 for SSO/QLD/...)."""
    return 2.0 if ticker.upper() in LEVERAGED_2X else 1.0


def expand_universe(universe) -> List[str]:
    """Resolve a STRATEGY_META universe value to a list of tickers (SPY always included by the loader)."""
    if universe == "SP500_CURRENT":
        return sp500_current_tickers()
    if isinstance(universe, str) and universe in NAMED_UNIVERSES:
        return list(NAMED_UNIVERSES[universe])
    if isinstance(universe, (list, tuple)):
        return list(universe)
    raise ValueError(f"unrecognized universe {universe!r}")


# ---------------- low-level cache I/O ----------------
def _safe_fname(ticker: str) -> str:
    return ticker.replace("^", "IDX_").replace("=", "_") + ".csv.gz"


def _adjust(raw: pd.DataFrame) -> pd.DataFrame:
    f = raw["Adj Close"] / raw["Close"]
    out = pd.DataFrame({
        "Open": raw["Open"] * f, "High": raw["High"] * f, "Low": raw["Low"] * f,
        "Close": raw["Adj Close"], "Volume": raw["Volume"],
    }, index=pd.to_datetime(raw.index).tz_localize(None))
    out = out.dropna(subset=["Open", "High", "Low", "Close"])
    out = out[(out["Open"] > 0) & (out["Close"] > 0)]
    return out


def _download(tickers: List[str], start: str) -> Dict[str, pd.DataFrame]:
    import yfinance as yf
    out: Dict[str, pd.DataFrame] = {}
    for i in range(0, len(tickers), 100):
        chunk = tickers[i:i + 100]
        df = None
        for attempt in range(3):
            try:
                df = yf.download(chunk, start=start, auto_adjust=False, progress=False,
                                 group_by="ticker", threads=True)
                break
            except Exception:  # network hiccup
                time.sleep(5)
        if df is None:
            continue
        for t in chunk:
            try:
                sub = df[t] if isinstance(df.columns, pd.MultiIndex) else df
                sub = sub.dropna(how="all")
                if len(sub) > 0 and "Adj Close" in sub:
                    out[t] = _adjust(sub)
            except KeyError:
                pass
    return out


def _csv_dir(name: str) -> str:
    return os.path.join(DATA_DIR, name)


def _write_manifest(d: str, tickers: Sequence[str]) -> None:
    man = { _safe_fname(t): t for t in tickers }
    with open(os.path.join(d, "manifest.json"), "w", encoding="utf-8") as fh:
        json.dump(man, fh, indent=2, sort_keys=True)


def _read_manifest(d: str) -> Dict[str, str]:
    path = os.path.join(d, "manifest.json")
    if os.path.isfile(path):
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    return {}


def _read_csv_dir(d: str) -> Dict[str, pd.DataFrame]:
    out = {}
    man = _read_manifest(d)
    for f in sorted(os.listdir(d)):
        if not f.endswith(".csv.gz"):
            continue
        ticker = man.get(f, f[:-7])
        df = pd.read_csv(os.path.join(d, f), index_col=0, parse_dates=True)
        df.index = pd.DatetimeIndex(df.index).tz_localize(None)
        out[ticker] = df.astype(float)
    return out


def _write_csv_dir(d: str, data: Dict[str, pd.DataFrame]) -> None:
    os.makedirs(d, exist_ok=True)
    for t, df in data.items():
        df.to_csv(os.path.join(d, _safe_fname(t)), float_format="%.10g", compression="gzip")
    _write_manifest(d, list(data.keys()))


def load(tickers: List[str], start: str = "1993-01-01", end: str | None = None,
         cache_name: str | None = None, refresh: bool = False) -> Dict[str, pd.DataFrame]:
    """Load adjusted daily bars from the local cache.

    Cache formats: data/<cache_name>/<TICKER>.csv.gz (portable, preferred) or legacy data/<cache_name>.pkl.
    Missing cache -> download from yfinance and write the CSV cache.
    """
    name = cache_name or "_".join(sorted(tickers))
    cdir, pkl = _csv_dir(name), os.path.join(DATA_DIR, f"{name}.pkl")
    if os.path.isdir(cdir) and not refresh and any(f.endswith(".csv.gz") for f in os.listdir(cdir)):
        data = _read_csv_dir(cdir)
        missing = [t for t in tickers if t not in data]
        if missing and not refresh:
            extra = _download(missing, start)
            if extra:
                data.update(extra)
                _write_csv_dir(cdir, data)
    elif os.path.exists(pkl) and not refresh:
        with open(pkl, "rb") as fh:
            data = pickle.load(fh)
    else:
        data = _download(tickers, start)
        _write_csv_dir(cdir, data)
    if end is not None:
        data = {k: v.loc[:end] for k, v in data.items()}
    return {k: v for k, v in data.items() if len(v) > 0}


def sp500_current_tickers() -> List[str]:
    """CURRENT S&P 500 members from Wikipedia (survivorship-biased by construction!)."""
    path = os.path.join(DATA_DIR, "sp500_current_members.csv")
    if not os.path.exists(path):
        import urllib.request
        req = urllib.request.Request("https://en.wikipedia.org/wiki/List_of_S%26P_500_companies",
                                     headers={"User-Agent": "Mozilla/5.0 (research backtest)"})
        html = urllib.request.urlopen(req, timeout=60).read().decode("utf-8")
        table = pd.read_html(io.StringIO(html))[0]
        table.to_csv(path, index=False)
    table = pd.read_csv(path)
    return sorted({str(s).replace(".", "-") for s in table["Symbol"]})


# ---------------- synthetic 2x and proxies ----------------
def _daily_rate(index: pd.DatetimeIndex, irx: Optional[pd.Series], default_annual: float = 0.03) -> pd.Series:
    """Per-bar financing rate (annualized decimal, then /252 applied by caller)."""
    if irx is None or len(irx) == 0:
        return pd.Series(default_annual, index=index)
    s = irx.reindex(index).ffill().bfill()
    # ^IRX is a percent yield (e.g. 5.12)
    s = s.astype(float) / 100.0
    s = s.fillna(default_annual)
    return s


def _repair_ohlc(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    hi = out[["Open", "Close", "High"]].max(axis=1)
    lo = out[["Open", "Close", "Low"]].min(axis=1)
    lo = lo.clip(lower=1e-6)
    out["High"], out["Low"] = hi, lo
    return out


def make_synthetic_2x(underlying: pd.DataFrame, irx: Optional[pd.Series],
                      expense: float = 0.009, borrow: float = 1.0) -> pd.DataFrame:
    """Daily-rebalanced 2x of `underlying` (already total-return adjusted).

    Close-to-close:  2 * r_under - expense/252 - borrow * short_rate/252
    OHLC are built from the same 2x scaling of the underlying's moves vs the prior close,
    then the daily fee/financing drag is applied to all four prices so High/Low stay consistent.
    This is a research proxy, not a tradable NAV.
    """
    u = underlying.copy()
    prev = u["Close"].shift(1)
    rate = _daily_rate(u.index, irx)
    drag = expense / 252.0 + borrow * rate / 252.0

    # Daily-rebalanced NAV: each day's close return is 2x the underlying close-to-close
    # minus fees. OHLC are the same 2x move versus the prior underlying close, applied
    # to the prior *synthetic* NAV (not to the underlying price itself).
    r_c = (2.0 * (u["Close"] / prev - 1.0) - drag).clip(lower=-0.99)
    nav = (1.0 + r_c.fillna(0.0)).cumprod()
    # first bar has no prior close; drop it
    prev_nav = nav.shift(1)

    def from_prev_nav(px):
        r = (2.0 * (px / prev - 1.0) - drag).clip(lower=-0.99)
        return prev_nav * (1.0 + r)

    syn = pd.DataFrame({
        "Open": from_prev_nav(u["Open"]),
        "High": from_prev_nav(u["High"]),
        "Low": from_prev_nav(u["Low"]),
        "Close": nav,
        "Volume": 0.0,
    }, index=u.index)
    syn = syn.dropna(subset=["Open", "High", "Low", "Close"])
    syn = syn[(syn["Close"] > 0) & (syn["Open"] > 0)]
    return _repair_ohlc(syn)


def _apply_annual_drag(df: pd.DataFrame, expense: float) -> pd.DataFrame:
    if not expense:
        return df.copy()
    out = df.copy()
    prev = out["Close"].shift(1)
    drag = expense / 252.0
    for col in ("Open", "High", "Low", "Close"):
        r = out[col] / prev - 1.0 - drag
        out[col] = prev * (1.0 + r)
    out.iloc[0] = df.iloc[0]
    out["Volume"] = df["Volume"] if "Volume" in df else 0.0
    return _repair_ohlc(out.dropna(subset=["Close"]))


def splice_at_listing(synthetic: pd.DataFrame, real: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    """Scale `synthetic` so it meets `real` on the first common date, then use real thereafter."""
    if real is None or len(real) == 0:
        meta = {"listed_from": None, "n_synthetic_days": int(len(synthetic)), "scale": 1.0,
                "note": "no real series; used synthetic throughout"}
        return synthetic.copy(), meta
    common = real.index.intersection(synthetic.index)
    if len(common) == 0:
        # no overlap: concatenate if synthetic ends before real starts (or vice versa)
        joined = pd.concat([synthetic, real]).sort_index()
        joined = joined[~joined.index.duplicated(keep="last")]
        meta = {"listed_from": str(real.index[0].date()), "n_synthetic_days": int(len(synthetic)),
                "scale": 1.0, "note": "no overlapping dates; concatenated"}
        return joined, meta
    t0 = common[0]
    syn_px = float(synthetic.loc[t0, "Close"])
    real_px = float(real.loc[t0, "Close"])
    scale = real_px / syn_px if syn_px > 0 else 1.0
    pre = synthetic.loc[:t0].iloc[:-1].copy()
    for col in ("Open", "High", "Low", "Close"):
        pre[col] = pre[col] * scale
    if "Volume" not in pre:
        pre["Volume"] = 0.0
    combined = pd.concat([pre, real]).sort_index()
    combined = combined[~combined.index.duplicated(keep="last")]
    meta = {
        "listed_from": str(t0.date()),
        "scale": float(scale),
        "n_synthetic_days": int(len(pre)),
        "synthetic_start": str(pre.index[0].date()) if len(pre) else None,
        "real_end": str(real.index[-1].date()),
    }
    return _repair_ohlc(combined), meta


def _meta_path() -> str:
    return os.path.join(DATA_DIR, "synthetic_meta.json")


def load_synthetic_meta() -> dict:
    path = _meta_path()
    if os.path.isfile(path):
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    return {}


def _save_synthetic_meta(meta: dict) -> None:
    with open(_meta_path(), "w", encoding="utf-8") as fh:
        json.dump(meta, fh, indent=2, default=str)


def ensure_v4_caches(start: str = "1993-01-01", refresh: bool = False) -> dict:
    """Download (if needed) and build v4 caches, including spliced synthetic/proxy series."""
    meta = load_synthetic_meta()
    # rates
    rates = load(["^IRX"], start=start, cache_name="rates", refresh=refresh)
    irx = rates.get("^IRX", rates.get("IRX"))
    irx_close = irx["Close"] if irx is not None and "Close" in irx.columns else None

    # underlyings already cached as etf_core / etf_extra
    core = load(["SPY", "QQQ"], start=start, cache_name="etf_core", refresh=refresh)
    extra = load(["IWM", "DIA"], start=start, cache_name="etf_extra", refresh=refresh)
    under = {**core, **extra}

    # sector ETFs
    load(SECTOR_ETFS, start=start, cache_name="etf_v4_sectors", refresh=refresh)

    # alts + proxies raw
    raw_alts = load(["TLT", "GLD", TLT_PROXY["ticker"], GLD_PROXY["ticker"]],
                    start=start, cache_name="etf_v4_alts_raw", refresh=refresh)

    # leveraged raw
    raw_lev = load(list(LEVERAGED_2X.keys()), start=start, cache_name="etf_v4_lev_raw", refresh=refresh)

    # stocks
    load(LIQUID_STOCKS, start=start, cache_name="stocks_liquid_1999", refresh=refresh)

    spliced: Dict[str, pd.DataFrame] = {}

    # TLT proxy
    tlt_real = raw_alts.get("TLT")
    tlt_px = raw_alts.get(TLT_PROXY["ticker"])
    if tlt_px is not None and tlt_real is not None:
        proxy = _apply_annual_drag(tlt_px, TLT_PROXY["expense_extra"])
        series, info = splice_at_listing(proxy, tlt_real)
        spliced["TLT"] = series
        info.update({"kind": TLT_PROXY["label"], "proxy": TLT_PROXY["ticker"],
                     "expense_extra": TLT_PROXY["expense_extra"]})
        meta["TLT"] = info
    elif tlt_real is not None:
        spliced["TLT"] = tlt_real
        meta["TLT"] = {"kind": "real_only", "listed_from": str(tlt_real.index[0].date())}

    # GLD proxy
    gld_real = raw_alts.get("GLD")
    gld_px = raw_alts.get(GLD_PROXY["ticker"])
    if gld_px is not None and gld_real is not None:
        proxy = _apply_annual_drag(gld_px, GLD_PROXY["expense_extra"])
        series, info = splice_at_listing(proxy, gld_real)
        spliced["GLD"] = series
        info.update({"kind": GLD_PROXY["label"], "proxy": GLD_PROXY["ticker"],
                     "expense_extra": GLD_PROXY["expense_extra"]})
        meta["GLD"] = info
    elif gld_real is not None:
        spliced["GLD"] = gld_real
        meta["GLD"] = {"kind": "real_only", "listed_from": str(gld_real.index[0].date())}

    # 2x synthetics
    for lev, cfg in LEVERAGED_2X.items():
        und = under.get(cfg["underlying"])
        real = raw_lev.get(lev)
        if und is None:
            if real is not None:
                spliced[lev] = real
                meta[lev] = {"kind": "real_only", "reason": "underlying missing"}
            continue
        syn = make_synthetic_2x(und, irx_close, expense=cfg["expense"], borrow=cfg["borrow"])
        # also store unspliced synthetic for sanity checks
        meta_key_syn = f"{lev}_SYN_UNSPLICED_START"
        meta[meta_key_syn] = str(syn.index[0].date()) if len(syn) else None
        if real is not None:
            series, info = splice_at_listing(syn, real)
        else:
            series, info = syn, {"kind": "synthetic_only", "n_synthetic_days": int(len(syn))}
        info.update({
            "kind": "synthetic_2x_spliced" if real is not None else "synthetic_2x_only",
            "underlying": cfg["underlying"],
            "expense": cfg["expense"],
            "borrow": cfg["borrow"],
            "financing": "13-week T-bill ^IRX / 252, default 3%/yr when missing",
            "label": "synthetic",
        })
        spliced[lev] = series
        meta[lev] = info
        # overlap correlation vs real (for the report)
        if real is not None and len(syn):
            a = syn["Close"].pct_change()
            b = real["Close"].pct_change()
            al = pd.concat([a, b], axis=1, join="inner").dropna()
            if len(al) > 20:
                meta[lev]["overlap_corr_daily"] = float(al.iloc[:, 0].corr(al.iloc[:, 1]))
                meta[lev]["overlap_n"] = int(len(al))
                meta[lev]["overlap_start"] = str(al.index[0].date())
                meta[lev]["overlap_end"] = str(al.index[-1].date())
                # tracking error of daily returns
                te = float((al.iloc[:, 0] - al.iloc[:, 1]).std())
                meta[lev]["overlap_te_daily"] = te
                meta[lev]["overlap_te_ann"] = te * float(np.sqrt(252))

    _write_csv_dir(_csv_dir("etf_v4_spliced"), spliced)
    # also cache unspliced synthetics for the sanity script
    unsyn = {}
    for lev, cfg in LEVERAGED_2X.items():
        und = under.get(cfg["underlying"])
        if und is None:
            continue
        unsyn[lev + "_SYN"] = make_synthetic_2x(und, irx_close, expense=cfg["expense"], borrow=cfg["borrow"])
    if unsyn:
        _write_csv_dir(_csv_dir("etf_v4_syn_unspliced"), unsyn)
    meta["built_at"] = pd.Timestamp.now().strftime("%Y-%m-%d %H:%M:%S")
    meta["caveat_stocks"] = LIQUID_STOCKS_CAVEAT
    _save_synthetic_meta(meta)
    return meta


def load_v4_pool(tickers: Sequence[str], end: str | None = None) -> Dict[str, pd.DataFrame]:
    """Load any mix of v4-allowed tickers, using the appropriate caches. Call ensure_v4_caches first."""
    want = list(dict.fromkeys(tickers))  # unique, stable
    groups: Dict[str, List[str]] = {
        "etf_core": [], "etf_extra": [], "etf_v4_sectors": [],
        "etf_v4_spliced": [], "stocks_liquid_1999": [],
    }
    for t in want:
        if t in ("SPY", "QQQ"):
            groups["etf_core"].append(t)
        elif t in ("IWM", "DIA"):
            groups["etf_extra"].append(t)
        elif t in SECTOR_ETFS:
            groups["etf_v4_sectors"].append(t)
        elif t in LEVERAGED_2X or t in ("TLT", "GLD"):
            groups["etf_v4_spliced"].append(t)
        elif t in LIQUID_STOCKS:
            groups["stocks_liquid_1999"].append(t)
        else:
            # last-resort: try a one-off cache (should not happen for evolution whitelist)
            groups.setdefault("ad_hoc_" + t, []).append(t)
    pool: Dict[str, pd.DataFrame] = {}
    for name, ts in groups.items():
        if not ts:
            continue
        if name.startswith("ad_hoc_"):
            got = load(ts, cache_name="ad_hoc", end=end)
        else:
            got = load(ts, cache_name=name, end=end)
        pool.update(got)
    if end is not None:
        pool = {k: v.loc[:end] for k, v in pool.items()}
    want_set = set(want)
    return {k: v for k, v in pool.items() if k in want_set and len(v) > 0}
