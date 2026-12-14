"""动量线 IB 模拟盘：算信号（只用收盘后确定的数据；不连 IB，不下单）。
复制自 shadow_momentum/shadow_run.py 的 v2 实现（shadow 的文件和 HASHES 一个字没动），区别：
  * 用 engine/sim_orr.py（同样的交易逻辑 + 返回最后一天的持仓和“明天开盘要做什么”）；
  * 趋势仓取最新一次周调仓的目标权重（不再滞后 2 天）；
  * 只给出目标，真正的股数、止损、刹车由 mom_ib.py 按 IB 子账本算。
2021+ 的历史考试段不用于任何调参或测试：这里只把 2022 年以后的价格当指标预热，规则全部来自已冻结的 v2。"""
import sys, os, json, pickle, numpy as np, pandas as pd
D = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, f'{D}/engine')
OUT = './results/paper_momentum'
CFG = json.load(open(f'{D}/mom_config.json'))
UNI = json.load(open(f'{D}/universe_frozen.json'))
ETFS = ['SPY', 'QQQ', 'TLT', 'IEF', 'GLD', 'DBC', 'UUP', 'FXE', 'FXY']
EXEC_MAP = CFG['exec_map']                     # SPY→IVV, QQQ→QQQM：不和稳健线 run8/run6b 的 SPY/QQQ/IWM/DIA 混在一起
EXTRA = sorted(set(EXEC_MAP.values()))
T6_ETF = EXEC_MAP.get('IWM', 'VTWO')        # T6（宪法 v2.1）：罗素 2000。回测用 IWM，模拟盘用 VTWO（IWM 是稳健线品种，动量线不碰）

def yft(t): return t.replace('.', '-')

def fetch(path):
    import yfinance as yf
    ticks = sorted(set(UNI['stock_universe_top1000_by_adv']) | set(UNI['sp500_members_for_breadth']) | set(ETFS) | set(EXTRA) | {T6_ETF})
    frames = {}
    for i in range(0, len(ticks), 150):
        ch = ticks[i:i + 150]
        x = yf.download([yft(t) for t in ch], start='2022-01-01', auto_adjust=False, actions=False, group_by='column', progress=False, threads=True)
        for f in ['Open', 'High', 'Low', 'Close', 'Adj Close', 'Volume']:
            frames.setdefault(f, []).append(x[f].rename(columns={yft(t): t for t in ch}))
    P = {f: pd.concat(v, axis=1).sort_index() for f, v in frames.items()}
    P = {f: v.loc[:, ~v.columns.duplicated()] for f, v in P.items()}
    try:
        tb = pd.read_csv('https://fred.stlouisfed.org/graph/fredgraph.csv?id=DTB3', parse_dates=[0], index_col=0).iloc[:, 0]
    except Exception:
        tb = pd.read_csv('./results/momentum_formal_v1_2026-11-18/fred_DTB3_1997_2026.csv', parse_dates=[0], index_col=0).iloc[:, 0]
    P['tb'] = pd.to_numeric(tb, errors='coerce')
    os.makedirs(os.path.dirname(path), exist_ok=True)
    pickle.dump(P, open(path, 'wb')); return P

def c1_regime(f):
    """宪法 v2.1 第 3 节 C1 环境（和 results/champion_regime_review_2026-11-22/regimes.py 同一定义），收盘后算，次日开盘执行：
    A：近 63 天 SPY 曾比 52 周高点低 15% 以上，且收在 21 日线上；B：近 252 天曾低 20% 以上、现在不在 -20% 以内、且收在 50 日线上；
    再加：SPY 收在 50 日线上。"""
    from lib import sma
    c = f.spy; s21 = sma(c, 21)
    vrev = (f.dd52.rolling(63, min_periods=1).min() <= -0.15) & (c > s21)
    bear = f.dd52 <= -0.20
    post = (bear.astype(float).rolling(252, min_periods=1).max() > 0) & (c > f.s50) & ~bear
    return ((vrev | post) & (c > f.s50)).fillna(False).astype(bool)

def build(offline=False, block_t2=False, now=None, t6_from=None):
    """t6_from：T6 生效的第一个信号日（字符串）；None = 本周没启用 T6，T2 的模拟和以前完全一样。"""
    pk = f'{OUT}/data/prices.pkl'
    P = pickle.load(open(pk, 'rb')) if offline else fetch(pk)
    now = now or pd.Timestamp.now()        # box 时钟 = 多伦多（和纽约同一时区）
    cutoff = now.normalize() if now.hour * 60 + now.minute < 16 * 60 + 15 else now.normalize() + pd.Timedelta(days=1)
    spyc = P['Adj Close']['SPY'].dropna(); cal = spyc.index[spyc.index < cutoff]
    def M(f, cols): return P[f].reindex(cal)[cols].astype('float64')
    stk = [t for t in UNI['stock_universe_top1000_by_adv'] if t in P['Close'].columns and P['Close'][t].notna().sum() > 0]
    C, AC = M('Close', stk), M('Adj Close', stk); fac = AC / C
    m = dict(o=M('Open', stk) * fac, h=M('High', stk) * fac, l=M('Low', stk) * fac, c=AC, v=M('Volume', stk), pu=C)
    m['adv'] = (C * m['v']).rolling(20, min_periods=15).mean(); m['elig'] = (m['pu'] > 5) & (m['adv'] > 5e6)
    spy = pd.DataFrame({'closeadj': P['Adj Close']['SPY'], 'close': P['Close']['SPY'], 'open': P['Open']['SPY'], 'high': P['High']['SPY'],
                        'low': P['Low']['SPY'], 'volume': P['Volume']['SPY']}).reindex(cal)
    mem = [t for t in UNI['sp500_members_for_breadth'] if t in P['Adj Close'].columns]
    A = P['Adj Close'].reindex(cal)[mem]; s200 = A.rolling(200, min_periods=200).mean(); valid = s200.notna()
    br = pd.DataFrame({'breadth': ((A > s200) & valid).sum(1) / valid.sum(1).replace(0, np.nan)})
    from lib import universes, regime_features, GATES
    from methods import Ind
    from common import cand_spec
    from sim_orr import simulate_tips
    import features as F
    from trendlib import tsmom
    U = universes(m); f = regime_features(spy, br)
    gate = GATES['G11_50>200&rising'](f).reindex(cal).fillna(False).astype(bool); d1 = f.d1.reindex(cal).fillna(False).astype(bool)
    offhold = f.above200.reindex(cal).fillna(False)
    try:
        c1 = c1_regime(f).reindex(cal).fillna(False).astype(bool)
    except Exception:
        if t6_from:
            raise                           # T6 已启用时算不出环境 → 整次运行失败，不下单（宁可不做）
        c1 = pd.Series(False, index=cal)    # T6 没启用时只是报告用，算不出就当关
    t6_mask = (c1 & (cal >= pd.Timestamp(t6_from))) if t6_from else pd.Series(False, index=cal)
    I = Ind(m); tb = (P['tb'].reindex(cal.union(P['tb'].index)).ffill().reindex(cal) / 100.0).fillna(0)
    R = json.load(open(f'{D}/engine/frozen_rules_momentum_formal_v1.json'))
    BASES = {'T3': 'e2_template_breakout', 'T1': 'kell_V3', 'T2': 'csmom_12_1_V2'}
    EXTRA_KW = {'T3': {}, 'T1': dict(risk=dict(base=0.005, wcap=0.20), half_pct=0.10), 'T2': dict(risk=dict(base=0.0125))}
    start = pd.Timestamp(CFG['sim_start_t0'])
    assert start in cal, f"sim start {start.date()} not a trading day"
    lev = gate & d1
    COMMON = dict(e21=I.e21, e10=I.e10, cash_rate=tb, gate=gate, offhold=offhold, lever=lev, start=str(start.date()))
    day = cal[-1]; last_px = P['Close'].reindex(cal).iloc[-1]
    out = dict(signal_date=str(day.date()), computed_at=str(now), gate=bool(gate.iloc[-1]), d1=bool(d1.iloc[-1]),
               spy_above200=bool(offhold.iloc[-1]), tools={},
               c1=bool(c1.iloc[-1]), c1_last10={str(k.date()): bool(v) for k, v in c1.iloc[-10:].items()},
               t6_enabled=bool(t6_from), t6_from=t6_from, t6_on=bool(t6_mask.iloc[-1]),
               spy_dd52=float(f.dd52.reindex(cal).iloc[-1]))
    confirm = (F.ftd_events(spy).reindex(cal).fillna(False) | F.spy_reclaim50(spy).reindex(cal).fillna(False))
    out['t5_confirm'] = bool(confirm.iloc[-1])
    cols = list(m['c'].columns); Cff = m['c'].ffill()
    for tool in ('T3', 'T1', 'T2'):
        rule = R['strategies'][BASES[tool]]; d = cand_spec(I, m, U, rule['base_spec']); kw = dict(d['kw']); kw.update(rule['overrides'])
        if 'tranches' in kw: kw['tranches'] = tuple(kw['tranches'])
        kw.update(EXTRA_KW[tool])
        bn = pd.Series(block_t2 and tool == 'T2', index=cal) if tool == 'T2' else None
        ckw = dict(COMMON)
        if tool == 'T2' and t6_from:
            # T6：C1 环境里 T2 不开新仓、不加仓（模拟器的 block_new），闲钱不拿 SPY（交给 T6 的 VTWO），和回测 b2 完全一致
            bn = bn | t6_mask
            ckw['offhold'] = offhold & ~t6_mask
        r = simulate_tips(m, spy, d['cand'], d['score'], d.get('exitsig'), stop_level=d.get('stop_level'), block_new=bn, live_edge=True, **ckw, **kw)   # M119：信号日不算数据末日
        fs = r['final']; e = fs['e']; T = fs['t']
        tg = []
        sells = set(fs['pend_sell'])
        w_after = {}
        for j, p in fs['pos'].items():
            c = float(Cff.iloc[T, j]); w = p['u'] * c / e
            if j in sells:
                tg.append(dict(ticker=cols[j], action='sell', w=0.0)); continue
            fr = fs['pend_trim'].get(j, 0.0)
            w_after[j] = w * (1 - fr)
            tg.append(dict(ticker=cols[j], action='trim' if fr else 'hold', trim_frac=fr, w=w * (1 - fr),
                           stop_ratio=(p['stop'] / p['entry']) if p['stop'] > 0 else None, age=int(T - p['d0']), entry_adj=p['entry']))
        gross_hold = sum(w_after.values()); cap = fs['cap_next']
        cut = min(1.0, cap / gross_hold) if gross_hold > cap + 1e-9 else 1.0
        SL = d.get('stop_level'); sp = kw.get('stop_pct', 0.08)
        for j, fr, kind in fs['pend_buy']:
            c = float(Cff.iloc[T, j]); sr = 1 - sp
            if kind == 'new' and SL is not None:
                lv = SL.iloc[T, j]
                if pd.notna(lv) and lv < c: sr = max(sr, float(lv) / c)   # 例如 Kell：max(入场价 -5%, 近 5 日最低价)，按收盘价估
            tg.append(dict(ticker=cols[j], action='new' if kind == 'new' else 'add', w=fr, stop_ratio=None if kind == 'add' else round(sr, 6)))
        spyw = fs['spy_frac'] if fs['spy_frac'] is not None else None
        # 给待卖补 exit_reason（只加字段，不改 action / 目标仓位）
        try:
            from explain_exits import attach_to_targets
            tg = attach_to_targets(tool, cols, m, d.get('exitsig'), gate, r, tg, live_edge=True)
        except Exception as _ex_exc:
            # 不吞掉：写进计划，让汇报层去查；不改变卖出名单
            for _x in tg:
                if _x.get('action') == 'sell' and not _x.get('exit_reason'):
                    _x['exit_reason_error'] = f'{type(_ex_exc).__name__}: {_ex_exc}'
        out['tools'][tool] = dict(targets=tg, cap_next=cap, cut_factor=cut, idle_spy_w=spyw,
                                  virtual_nav=e, virtual_gross=float(r['gross'].iloc[-1]), n_virtual=len(fs['pos']),
                                  stop_pct=kw.get('stop_pct', 0.08), be_at=kw.get('be_at'), be_after_add=kw.get('be_after_add', False))
    # T4：9 只 ETF 252 天时间序列动量，波动率目标 12%，每周五调仓；取最新一次调仓的目标权重（相对趋势仓自己的净值）
    E = P['Adj Close'].reindex(cal)[ETFS]; Er = E.pct_change(fill_method=None).fillna(0); Ex = Er.sub(tb / 252, axis=0).where(E.notna(), 0)
    _, info = tsmom(E, Ex, 252, tb=tb, cost=0.0001, roll_cost=0.0, borrow=0.005, lag=0)
    W = info['W']; chg = (W.diff().abs().sum(1) > 1e-12)
    last_reb = str(W.index[chg.to_numpy().nonzero()[0][-1]].date()) if chg.any() else None
    w = W.iloc[-1]
    # 单个品种风险贡献（用过去 252 天协方差），宪法 T4 红线：不超过趋势仓的 25%
    S = np.cov(Ex.iloc[-252:].to_numpy().T) * 252; wv = w.to_numpy(); tot = float(wv @ S @ wv)
    rc = (wv * (S @ wv) / tot) if tot > 0 else np.zeros_like(wv)
    out['T4'] = dict(weights={k: float(v) for k, v in w.items()}, risk_contrib={k: float(x) for k, x in zip(ETFS, rc)},
                     last_rebalance=last_reb, gross=float(np.abs(wv).sum()))
    need = set(EXEC_MAP.get(t, t) for t in ETFS) | {EXEC_MAP['SPY']} | {T6_ETF}
    for tool in ('T1', 'T2', 'T3'):
        need |= {x['ticker'] for x in out['tools'][tool]['targets']}
    need |= set(stk)                         # 整个股票名单的收盘价都给出来，IB 子账本估值要用
    out['px'] = {t: float(last_px[t]) for t in sorted(need) if t in last_px.index and pd.notna(last_px[t])}
    out['adj_factor'] = {t: float(P['Adj Close'][t].reindex(cal).iloc[-1] / last_px[t]) for t in out['px'] if t in P['Adj Close'].columns}
    out['universe'] = sorted(set(stk))
    return out

if __name__ == '__main__':
    o = build(offline='--offline' in sys.argv)
    os.makedirs(f'{OUT}/plans', exist_ok=True)
    p = f"{OUT}/plans/signals_{o['signal_date']}.json"; json.dump(o, open(p, 'w'), ensure_ascii=False, indent=1, default=str)
    print(p)
