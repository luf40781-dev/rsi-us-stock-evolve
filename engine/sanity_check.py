"""Independent vectorized cross-checks of the event engine (no stops, zero costs)."""
import numpy as np
import evaluator as ev
from backtester import BTConfig, run_backtest

d = ev.load_universe(["SPY"])
spy = d["SPY"]
seg = slice("2015-01-01", "2020-12-31")
# 1) overnight close->next open, zero cost, no stop
ovn = (spy["Open"].shift(-1) / spy["Close"]).loc[seg]
vec = float(np.prod(ovn.dropna()))
mod = ev._load_module("strategies/tip_033_overnight.py")
res = run_backtest(d, ev._signals(mod, d, mod.PARAMS), mod.STRATEGY_META, BTConfig(cost_multiplier=0, max_loss_per_trade=1.0))
t = res.trades[(res.trades.entry_date >= "2015-01-01") & (res.trades.entry_date <= "2020-12-31")]
eng = float(np.prod(1 + t["ret"]))
print(f"overnight 2015-2020 growth: vectorized {vec:.6f} vs engine {eng:.6f}")
# 2) 200DMA: signal at close t -> hold from open t+1; vectorized open-to-open returns
c = spy["Close"]; sma = c.rolling(200).mean()
state = np.where(c > sma, 1.0, np.where(c < sma, 0.0, np.nan))
state = __import__("pandas").Series(state, index=c.index).ffill().fillna(0)
held = state.shift(1).fillna(0)          # decided at close t-1, in position from open t
oo = spy["Open"].shift(-1) / spy["Open"] - 1   # open t -> open t+1
vec2 = float(np.prod(1 + (held * oo).loc["2015-01-02":"2020-12-30"]))
mod2 = ev._load_module("strategies/tip_002_sma200.py")
res2 = run_backtest(d, ev._signals(mod2, d, mod2.PARAMS), mod2.STRATEGY_META, BTConfig(cost_multiplier=0, max_loss_per_trade=1.0))
e = res2.equity
eng2 = float(e.loc[:"2020-12-30"].iloc[-1] / e.loc[:"2015-01-01"].iloc[-1])
print(f"200DMA 2015-2020 growth (approx, open-to-open vs close-marked): vectorized {vec2:.4f} vs engine {eng2:.4f}")
