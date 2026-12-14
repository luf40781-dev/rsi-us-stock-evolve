#!/usr/bin/env python3
"""qtmath 折损夏普门禁（DSR/PSR/Kelly/蒙特卡洛/破产风险）通用封装。2026-12-11 批次 batch_20261211_qtmath_gann_ibs 建立。

来源：github.com/51bodila/quant-trading-math（MIT，numpy+scipy），本地副本 vendor/quant-trading-math
（commit 19e52378，已 pip install -e 进 /workspace/pyenvs/research-venv，226 个单元测试全过）。
若当前解释器没装 qtmath，本文件会把 vendor 目录加进 sys.path 再导入。

用法（任何回测脚本）：
    import sys; sys.path.insert(0, '/workspace/rsi-trading/tools')
    from qtmath_gate import gate, format_gate
    g = gate(daily_returns, n_trials=100, trials_sharpe_std=sd_of_annual_sharpes, trade_returns=per_trade_net)
    print(format_gate(g))
命令行： python tools/qtmath_gate.py returns.csv --trials 100 [--column ret] [--self-test]

门禁口径（本仓库自定，不改 qtmath 本身的判定）：
  PASS   = DSR >= 0.95 且 PSR >= 0.975 且 夏普 > 0
  WATCH  = DSR >= 0.80
  FAIL   = 其余
DSR 的「试过多少个变体」n_trials 必须如实填参数网格格子数；trials_sharpe_std 优先填网格里各格年化夏普的标准差，
不填则用 qtmath 默认（同长度纯噪声策略夏普的标准误）。两个口径都会算，门禁取较严（较小）的 DSR。

蒙特卡洛 / 破产风险是本封装自己补的（qtmath 只有赌徒破产公式，没有对收益序列的自助法）：
  - 平稳块自助法（block=20 个交易日）重抽日收益，horizon 默认 10 年，2000 次；
  - 报 CAGR / 最大回撤的 5%/50%/95% 分位，和「最大回撤超过 30% / 50%」的概率（=破产风险口径）；
  - 交易层面 Kelly 用 qtmath.kelly_bet_fraction(胜率, 平均盈/平均亏)，连续 Kelly 用 qtmath 的 mu/sigma^2。
"""
from __future__ import annotations
import math, os, sys, json
import numpy as np

_VENDOR = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'vendor', 'quant-trading-math')
try:
    import qtmath  # noqa: F401
except ImportError:  # pragma: no cover
    sys.path.insert(0, os.path.abspath(_VENDOR))
    import qtmath  # noqa: F401
from qtmath.check import check_strategy
from qtmath.level08_portfolio_risk import kelly_bet_fraction
from qtmath.level06_stochastic_calculus import gamblers_ruin_unfair

PASS_DSR, PASS_PSR, WATCH_DSR = 0.95, 0.975, 0.80


def _mc(r: np.ndarray, years: float = 10.0, sims: int = 2000, block: int = 20, seed: int = 7, ppy: int = 252):
    rng = np.random.default_rng(seed)
    n = len(r); h = int(years * ppy)
    nb = int(math.ceil(h / block))
    starts = rng.integers(0, max(1, n - block), size=(sims, nb))
    idx = (starts[:, :, None] + np.arange(block)[None, None, :]).reshape(sims, -1)[:, :h]
    paths = r[idx]
    eq = np.cumprod(1 + paths, axis=1)
    cagr = eq[:, -1] ** (1 / years) - 1
    mdd = (eq / np.maximum.accumulate(eq, axis=1) - 1).min(axis=1)
    q = lambda a, p: float(np.percentile(a, p))
    return dict(years=years, sims=sims, block=block,
                cagr_p05=q(cagr, 5), cagr_p50=q(cagr, 50), cagr_p95=q(cagr, 95),
                mdd_p05=q(mdd, 5), mdd_p50=q(mdd, 50), mdd_p95=q(mdd, 95),
                p_loss_over_horizon=float((eq[:, -1] < 1).mean()),
                ror_dd30=float((mdd <= -0.30).mean()), ror_dd50=float((mdd <= -0.50).mean()))


def gate(daily_returns, n_trials: int = 1, trials_sharpe_std: float | None = None, trade_returns=None,
         mc_years: float = 10.0, mc_sims: int = 2000, seed: int = 7) -> dict:
    r = np.asarray(daily_returns, dtype=float)
    r = r[np.isfinite(r)]
    out: dict = {}
    base = check_strategy(r, 252, n_trials=int(n_trials))
    out['qtmath_default'] = {k: base[k] for k in ('n_obs', 'n_trials', 'cagr', 'ann_vol', 'sharpe', 'sharpe_t', 'psr', 'dsr', 'min_track_record', 'max_drawdown', 'kelly_full', 'kelly_half', 'skew', 'kurtosis', 'var_historical', 'es_historical', 'verdict')}
    out['qtmath_default']['reasons'] = base['reasons']
    dsr_list = [base['dsr']] if base['dsr'] is not None else []
    if n_trials > 1 and trials_sharpe_std is not None and trials_sharpe_std > 0:
        g2 = check_strategy(r, 252, n_trials=int(n_trials), trials_sharpe_std=float(trials_sharpe_std))
        out['qtmath_gridsd'] = dict(trials_sharpe_std=float(trials_sharpe_std), dsr=g2['dsr'], verdict=g2['verdict'])
        dsr_list.append(g2['dsr'])
    dsr = min(dsr_list) if dsr_list else base['psr']
    psr = base['psr']
    out['dsr_strict'] = dsr; out['psr'] = psr; out['sharpe'] = base['sharpe']; out['n_trials'] = int(n_trials)
    if base['sharpe'] > 0 and dsr >= PASS_DSR and psr >= PASS_PSR:
        out['gate'] = 'PASS'
    elif base['sharpe'] > 0 and dsr >= WATCH_DSR:
        out['gate'] = 'WATCH'
    else:
        out['gate'] = 'FAIL'
    if trade_returns is not None and len(trade_returns) > 0:
        t = np.asarray(trade_returns, dtype=float)
        w, l = t[t > 0], t[t < 0]
        p = float((t > 0).mean())
        if len(w) and len(l):
            b = float(w.mean() / -l.mean())
            kf = kelly_bet_fraction(p, b)
            # 赌徒破产（qtmath）：把每笔近似为等额输赢，起始 20 单位、目标 40 单位
            try:
                ror = 1 - gamblers_ruin_unfair(20, 40, p) if abs(p - 0.5) > 1e-9 else 0.5
            except Exception:
                ror = None
        else:
            b, kf, ror = None, None, None
        out['trade_kelly'] = dict(n=int(len(t)), win=p, payoff=b, kelly_fraction=kf, gamblers_ruin_20to40=ror)
    out['monte_carlo'] = _mc(r, mc_years, mc_sims, seed=seed)
    return out


def format_gate(g: dict) -> str:
    d = g['qtmath_default']; m = g['monte_carlo']
    s = (f"[{g['gate']}] 夏普 {d['sharpe']:.2f} PSR {g['psr']:.1%} DSR(严) {g['dsr_strict']:.1%} (试 {g['n_trials']} 个) "
         f"CAGR {d['cagr']:.2%} MaxDD {d['max_drawdown']:.1%} 半Kelly {d['kelly_half']:.2f}x | "
         f"MC{m['years']:.0f}年 CAGR p05/p50 {m['cagr_p05']:.1%}/{m['cagr_p50']:.1%} 回撤>30%概率 {m['ror_dd30']:.1%} >50% {m['ror_dd50']:.1%}")
    if 'trade_kelly' in g and g['trade_kelly'].get('kelly_fraction') is not None:
        tk = g['trade_kelly']; s += f" | 交易Kelly {tk['kelly_fraction']:.2f}（胜率 {tk['win']:.1%} 盈亏比 {tk['payoff']:.2f}）"
    return s


def _self_test() -> int:
    rng = np.random.default_rng(0)
    noise = rng.normal(0, 0.01, 2520)                       # 10 年纯噪声
    edge = rng.normal(0.0008, 0.01, 2520)                   # 年化夏普约 1.27 的真优势
    g0 = gate(noise, n_trials=100); g1 = gate(edge, n_trials=1); g2 = gate(edge, n_trials=1000, trials_sharpe_std=1.0)
    ok = [g0['gate'] == 'FAIL', g1['gate'] == 'PASS', g2['dsr_strict'] < g1['psr'],
          0 <= g1['monte_carlo']['ror_dd50'] <= 1, abs(g1['qtmath_default']['psr'] - g1['psr']) < 1e-12]
    t = gate(edge, n_trials=5, trade_returns=rng.normal(0.003, 0.02, 300))
    ok.append(t['trade_kelly']['kelly_fraction'] is not None)
    print('noise   :', format_gate(g0)); print('edge x1 :', format_gate(g1)); print('edge x1000:', format_gate(g2))
    print('SELFTEST', 'OK' if all(ok) else f'FAIL {ok}')
    return 0 if all(ok) else 1


if __name__ == '__main__':
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument('csv', nargs='?'); ap.add_argument('--trials', type=int, default=1)
    ap.add_argument('--column'); ap.add_argument('--trials-sharpe-std', type=float)
    ap.add_argument('--self-test', action='store_true')
    a = ap.parse_args()
    if a.self_test or not a.csv:
        sys.exit(_self_test())
    import pandas as pd
    df = pd.read_csv(a.csv)
    col = a.column or df.select_dtypes('number').columns[-1]
    g = gate(df[col].values, a.trials, a.trials_sharpe_std)
    print(format_gate(g)); print(json.dumps(g, ensure_ascii=False, indent=1, default=float))
