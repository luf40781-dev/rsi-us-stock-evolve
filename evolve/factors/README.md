# Alpha158 因子库（从微软 Qlib 移植）

`evolve/factors/alpha158.py` 把 Qlib 的 Alpha158 共 **158 个量价因子**改写成纯 numpy/pandas，可直接用在我们的美股日线数据上，并且**只看过去**：第 t 天的值只用到 t 天及以前的数据。

- 来源：github.com/microsoft/qlib，提交 `54355232463878d2eebb91fe0ee5fa7fa1f5976c`（2026-10-08）。本地副本在 `/workspace/refs/qlib`。定义见 `qlib/contrib/data/loader.py` 里的 `Alpha158DL.get_feature_config`，配置取自 `qlib/contrib/data/handler.py` 的 Alpha158：`kbar` 全部、`price` 取 OPEN/HIGH/LOW/VWAP 的当天值、`rolling` 全部，窗口 5/10/20/30/60。
- 数量：K线形态 9 + 价格位置 4 + 滚动价格 105 + 滚动量价 40 = **158**，与 Qlib 一一对应（单元测试直接运行 Qlib 源码里的函数，逐个核对名字和公式）。
- 默认的 Alpha158 **不含** VOLUME0–4（成交量当天值）这一族，所以这里也没有。

## 三处必须知道的差别

1. **VWAP 替代。** 我们的数据没有成交量加权均价（VWAP）。`VWAP0 = $vwap/$close` 这一个因子用典型价 (最高+最低+收盘)/3 代替 VWAP。如果以后数据里有 `VWAP` 列，模块会自动改用真值。其余 157 个因子完全不受影响。
2. **标签没有移植。** Alpha158 的训练标签是 `Ref($close, -2)/Ref($close, -1) - 1`，即“明天买、后天卖”的**未来**收益。它只用来训练模型，绝不能当特征，所以模块里只留了说明文字（`LABEL_EXPR`），不能计算；`ref()` 遇到负的天数直接报错。
3. **数据口径。** 开高低收都是复权价（四个价格按同一个复权系数缩放），成交量是 yfinance 原始成交量（数据商已按拆股调整）。Qlib 中国数据用的是复权价和复权量，比值类因子含义相同。

## 算子规则（照 Qlib 原样）

- 所有滚动计算都是 `rolling(N, min_periods=1)`：开头不满 N 天时用已有的天数算，和 Qlib 一样。
- Std 是样本标准差（ddof=1）；Quantile 是线性插值；Rank 是“今天的值在窗口里的百分位”（相同值取平均名次）。
- IdxMax / IdxMin 是窗口内第一次出现最大/最小值的位置，从 1 数起。
- Slope / Rsquare / Resi 是对窗口内序号做最小二乘直线回归，跳过缺失值；Resi 是最后一天的残差。
- Corr 和 Rsquare 在某个输入在窗口内几乎不变（标准差 < 2e-5）时记为缺失，和 Qlib 一样。
- 与缺失值比较一律算“否”。例如 CNTP 第一天前一天没有收盘价，记为“没涨”。

## 用法

```python
from evolve.factors import alpha158 as A
f = A.compute(df, ["ROC20", "STD60"])     # 一只股票 → 日期 × 因子
p = A.panel(data, "RSV20", tickers)         # 一个因子、多只股票 → 日期 × 股票（跳过 __FUND__ 等非行情数据）
r = A.cs_rank(p)                            # 每天横截面百分位排名（只用当天一行）
A.factor_table()                            # 158 行：名字、公式、族、窗口
```

## 进化系统怎么用它

- **白名单导入。** 体检（`evolve/guards/health.py`）原本只准策略导入 numpy、pandas 等标准库。现在额外准许且**只准许** `from evolve.factors import alpha158` 或 `import evolve.factors.alpha158`；`evolve.guards` 等其他项目模块和相对导入仍然拒绝（有测试）。
- **规则照旧。** 用了因子库的策略仍要过完整体检：静态扫描、只给 2009–2014 训练段数据、10 个随机日期截断对照查偷看未来、禁止读文件，然后过去重。
- **种子。** `evolve/seeds_alpha158/` 有 4 个示范种子，可以作为稳健线和价值线进化的起点，AI 可以改它们的打分部分（EVOLVE-BLOCK）。
- **启动方式。** 必须用 `tools/run_one_evolve_guarded.sh` 启动，它会把项目根目录放进 PYTHONPATH。旧的 `run_one_evolve.sh` 单独跑时找不到 `evolve.factors`。

## 测试

```
cd /workspace/rsi-trading
/workspace/openevolve/.venv/bin/python -m unittest evolve.factors.tests.test_alpha158 -v
```

测试只用 1995–2014 年的合成数据，覆盖以下几项：
- 158 个名字和公式与 Qlib 源码完全一致；
- K线和价格因子的公式；
- 滚动算子逐点对照：均值、样本标准差、分位数、百分位排名、1 起数的最大/最小位置、RSV、ROC、相关、CNTP、SUMP、VSUMD、WVMA、VMA；
- Slope/Resi/Rsquare 与 Qlib Cython 源码逐行翻译的版本比对，窗口里含缺失值；
- 开头不满窗口时的行为；
- 8 个随机日期截断后，过去的值全部不变；
- 源码中没有向前取数；
- 计算全程不读文件；
- 体检白名单。

## 158 个因子

| 算子前缀 | 中文含义 |
|---|---|
| ROC | N 天前收盘价 ÷ 今天收盘价（越大＝近期跌得越多） |
| MA | N 日均价 ÷ 今收 |
| STD | N 日收盘价标准差 ÷ 今收（波动） |
| BETA | N 日价格直线斜率 ÷ 今收（趋势方向与速度） |
| RSQR | N 日价格直线拟合度 R²（趋势是否顺直） |
| RESI | 今天偏离 N 日直线的残差 ÷ 今收 |
| MAX | N 日最高价 ÷ 今收 |
| MIN | N 日最低价 ÷ 今收 |
| QTLU | N 日收盘 80% 分位 ÷ 今收 |
| QTLD | N 日收盘 20% 分位 ÷ 今收 |
| RANK | 今收在过去 N 日中的百分位 |
| RSV | 今收在 N 日高低区间中的位置（0 最低，1 最高） |
| IMAX | N 日最高价出现在窗口第几天 ÷ N |
| IMIN | N 日最低价出现在窗口第几天 ÷ N |
| IMXD | (最高日位置 − 最低日位置) ÷ N |
| CORR | 收盘价与 log(成交量+1) 的 N 日相关 |
| CORD | 日涨跌幅与成交量变化率（对数）的 N 日相关 |
| CNTP | N 日中上涨天数占比 |
| CNTN | N 日中下跌天数占比 |
| CNTD | 上涨占比 − 下跌占比 |
| SUMP | N 日涨幅总和 ÷ 涨跌幅绝对值总和（类似 RSI） |
| SUMN | N 日跌幅总和 ÷ 绝对值总和 |
| SUMD | (涨幅和 − 跌幅和) ÷ 绝对值总和 |
| VMA | N 日均量 ÷ 今量 |
| VSTD | N 日成交量标准差 ÷ 今量 |
| WVMA | 量加权涨跌幅的 N 日波动系数（标准差 ÷ 均值） |
| VSUMP | N 日放量总和 ÷ 量变化绝对值总和 |
| VSUMN | N 日缩量总和 ÷ 绝对值总和 |
| VSUMD | (放量和 − 缩量和) ÷ 绝对值总和 |

| # | 因子名 | Qlib 公式 | 族 | 窗口 |
|---|---|---|---|---|
| 1 | KMID | `($close-$open)/$open` | K线形态 | — |
| 2 | KLEN | `($high-$low)/$open` | K线形态 | — |
| 3 | KMID2 | `($close-$open)/($high-$low+1e-12)` | K线形态 | — |
| 4 | KUP | `($high-Greater($open, $close))/$open` | K线形态 | — |
| 5 | KUP2 | `($high-Greater($open, $close))/($high-$low+1e-12)` | K线形态 | — |
| 6 | KLOW | `(Less($open, $close)-$low)/$open` | K线形态 | — |
| 7 | KLOW2 | `(Less($open, $close)-$low)/($high-$low+1e-12)` | K线形态 | — |
| 8 | KSFT | `(2*$close-$high-$low)/$open` | K线形态 | — |
| 9 | KSFT2 | `(2*$close-$high-$low)/($high-$low+1e-12)` | K线形态 | — |
| 10 | OPEN0 | `$open/$close` | 价格位置 | — |
| 11 | HIGH0 | `$high/$close` | 价格位置 | — |
| 12 | LOW0 | `$low/$close` | 价格位置 | — |
| 13 | VWAP0 | `$vwap/$close` | 价格位置 | — |
| 14 | ROC5 | `Ref($close, 5)/$close` | 滚动价格 | 5 |
| 15 | ROC10 | `Ref($close, 10)/$close` | 滚动价格 | 10 |
| 16 | ROC20 | `Ref($close, 20)/$close` | 滚动价格 | 20 |
| 17 | ROC30 | `Ref($close, 30)/$close` | 滚动价格 | 30 |
| 18 | ROC60 | `Ref($close, 60)/$close` | 滚动价格 | 60 |
| 19 | MA5 | `Mean($close, 5)/$close` | 滚动价格 | 5 |
| 20 | MA10 | `Mean($close, 10)/$close` | 滚动价格 | 10 |
| 21 | MA20 | `Mean($close, 20)/$close` | 滚动价格 | 20 |
| 22 | MA30 | `Mean($close, 30)/$close` | 滚动价格 | 30 |
| 23 | MA60 | `Mean($close, 60)/$close` | 滚动价格 | 60 |
| 24 | STD5 | `Std($close, 5)/$close` | 滚动价格 | 5 |
| 25 | STD10 | `Std($close, 10)/$close` | 滚动价格 | 10 |
| 26 | STD20 | `Std($close, 20)/$close` | 滚动价格 | 20 |
| 27 | STD30 | `Std($close, 30)/$close` | 滚动价格 | 30 |
| 28 | STD60 | `Std($close, 60)/$close` | 滚动价格 | 60 |
| 29 | BETA5 | `Slope($close, 5)/$close` | 滚动价格 | 5 |
| 30 | BETA10 | `Slope($close, 10)/$close` | 滚动价格 | 10 |
| 31 | BETA20 | `Slope($close, 20)/$close` | 滚动价格 | 20 |
| 32 | BETA30 | `Slope($close, 30)/$close` | 滚动价格 | 30 |
| 33 | BETA60 | `Slope($close, 60)/$close` | 滚动价格 | 60 |
| 34 | RSQR5 | `Rsquare($close, 5)` | 滚动价格 | 5 |
| 35 | RSQR10 | `Rsquare($close, 10)` | 滚动价格 | 10 |
| 36 | RSQR20 | `Rsquare($close, 20)` | 滚动价格 | 20 |
| 37 | RSQR30 | `Rsquare($close, 30)` | 滚动价格 | 30 |
| 38 | RSQR60 | `Rsquare($close, 60)` | 滚动价格 | 60 |
| 39 | RESI5 | `Resi($close, 5)/$close` | 滚动价格 | 5 |
| 40 | RESI10 | `Resi($close, 10)/$close` | 滚动价格 | 10 |
| 41 | RESI20 | `Resi($close, 20)/$close` | 滚动价格 | 20 |
| 42 | RESI30 | `Resi($close, 30)/$close` | 滚动价格 | 30 |
| 43 | RESI60 | `Resi($close, 60)/$close` | 滚动价格 | 60 |
| 44 | MAX5 | `Max($high, 5)/$close` | 滚动价格 | 5 |
| 45 | MAX10 | `Max($high, 10)/$close` | 滚动价格 | 10 |
| 46 | MAX20 | `Max($high, 20)/$close` | 滚动价格 | 20 |
| 47 | MAX30 | `Max($high, 30)/$close` | 滚动价格 | 30 |
| 48 | MAX60 | `Max($high, 60)/$close` | 滚动价格 | 60 |
| 49 | MIN5 | `Min($low, 5)/$close` | 滚动价格 | 5 |
| 50 | MIN10 | `Min($low, 10)/$close` | 滚动价格 | 10 |
| 51 | MIN20 | `Min($low, 20)/$close` | 滚动价格 | 20 |
| 52 | MIN30 | `Min($low, 30)/$close` | 滚动价格 | 30 |
| 53 | MIN60 | `Min($low, 60)/$close` | 滚动价格 | 60 |
| 54 | QTLU5 | `Quantile($close, 5, 0.8)/$close` | 滚动价格 | 5 |
| 55 | QTLU10 | `Quantile($close, 10, 0.8)/$close` | 滚动价格 | 10 |
| 56 | QTLU20 | `Quantile($close, 20, 0.8)/$close` | 滚动价格 | 20 |
| 57 | QTLU30 | `Quantile($close, 30, 0.8)/$close` | 滚动价格 | 30 |
| 58 | QTLU60 | `Quantile($close, 60, 0.8)/$close` | 滚动价格 | 60 |
| 59 | QTLD5 | `Quantile($close, 5, 0.2)/$close` | 滚动价格 | 5 |
| 60 | QTLD10 | `Quantile($close, 10, 0.2)/$close` | 滚动价格 | 10 |
| 61 | QTLD20 | `Quantile($close, 20, 0.2)/$close` | 滚动价格 | 20 |
| 62 | QTLD30 | `Quantile($close, 30, 0.2)/$close` | 滚动价格 | 30 |
| 63 | QTLD60 | `Quantile($close, 60, 0.2)/$close` | 滚动价格 | 60 |
| 64 | RANK5 | `Rank($close, 5)` | 滚动价格 | 5 |
| 65 | RANK10 | `Rank($close, 10)` | 滚动价格 | 10 |
| 66 | RANK20 | `Rank($close, 20)` | 滚动价格 | 20 |
| 67 | RANK30 | `Rank($close, 30)` | 滚动价格 | 30 |
| 68 | RANK60 | `Rank($close, 60)` | 滚动价格 | 60 |
| 69 | RSV5 | `($close-Min($low, 5))/(Max($high, 5)-Min($low, 5)+1e-12)` | 滚动价格 | 5 |
| 70 | RSV10 | `($close-Min($low, 10))/(Max($high, 10)-Min($low, 10)+1e-12)` | 滚动价格 | 10 |
| 71 | RSV20 | `($close-Min($low, 20))/(Max($high, 20)-Min($low, 20)+1e-12)` | 滚动价格 | 20 |
| 72 | RSV30 | `($close-Min($low, 30))/(Max($high, 30)-Min($low, 30)+1e-12)` | 滚动价格 | 30 |
| 73 | RSV60 | `($close-Min($low, 60))/(Max($high, 60)-Min($low, 60)+1e-12)` | 滚动价格 | 60 |
| 74 | IMAX5 | `IdxMax($high, 5)/5` | 滚动价格 | 5 |
| 75 | IMAX10 | `IdxMax($high, 10)/10` | 滚动价格 | 10 |
| 76 | IMAX20 | `IdxMax($high, 20)/20` | 滚动价格 | 20 |
| 77 | IMAX30 | `IdxMax($high, 30)/30` | 滚动价格 | 30 |
| 78 | IMAX60 | `IdxMax($high, 60)/60` | 滚动价格 | 60 |
| 79 | IMIN5 | `IdxMin($low, 5)/5` | 滚动价格 | 5 |
| 80 | IMIN10 | `IdxMin($low, 10)/10` | 滚动价格 | 10 |
| 81 | IMIN20 | `IdxMin($low, 20)/20` | 滚动价格 | 20 |
| 82 | IMIN30 | `IdxMin($low, 30)/30` | 滚动价格 | 30 |
| 83 | IMIN60 | `IdxMin($low, 60)/60` | 滚动价格 | 60 |
| 84 | IMXD5 | `(IdxMax($high, 5)-IdxMin($low, 5))/5` | 滚动价格 | 5 |
| 85 | IMXD10 | `(IdxMax($high, 10)-IdxMin($low, 10))/10` | 滚动价格 | 10 |
| 86 | IMXD20 | `(IdxMax($high, 20)-IdxMin($low, 20))/20` | 滚动价格 | 20 |
| 87 | IMXD30 | `(IdxMax($high, 30)-IdxMin($low, 30))/30` | 滚动价格 | 30 |
| 88 | IMXD60 | `(IdxMax($high, 60)-IdxMin($low, 60))/60` | 滚动价格 | 60 |
| 89 | CORR5 | `Corr($close, Log($volume+1), 5)` | 滚动量价 | 5 |
| 90 | CORR10 | `Corr($close, Log($volume+1), 10)` | 滚动量价 | 10 |
| 91 | CORR20 | `Corr($close, Log($volume+1), 20)` | 滚动量价 | 20 |
| 92 | CORR30 | `Corr($close, Log($volume+1), 30)` | 滚动量价 | 30 |
| 93 | CORR60 | `Corr($close, Log($volume+1), 60)` | 滚动量价 | 60 |
| 94 | CORD5 | `Corr($close/Ref($close,1), Log($volume/Ref($volume, 1)+1), 5)` | 滚动量价 | 5 |
| 95 | CORD10 | `Corr($close/Ref($close,1), Log($volume/Ref($volume, 1)+1), 10)` | 滚动量价 | 10 |
| 96 | CORD20 | `Corr($close/Ref($close,1), Log($volume/Ref($volume, 1)+1), 20)` | 滚动量价 | 20 |
| 97 | CORD30 | `Corr($close/Ref($close,1), Log($volume/Ref($volume, 1)+1), 30)` | 滚动量价 | 30 |
| 98 | CORD60 | `Corr($close/Ref($close,1), Log($volume/Ref($volume, 1)+1), 60)` | 滚动量价 | 60 |
| 99 | CNTP5 | `Mean($close>Ref($close, 1), 5)` | 滚动价格 | 5 |
| 100 | CNTP10 | `Mean($close>Ref($close, 1), 10)` | 滚动价格 | 10 |
| 101 | CNTP20 | `Mean($close>Ref($close, 1), 20)` | 滚动价格 | 20 |
| 102 | CNTP30 | `Mean($close>Ref($close, 1), 30)` | 滚动价格 | 30 |
| 103 | CNTP60 | `Mean($close>Ref($close, 1), 60)` | 滚动价格 | 60 |
| 104 | CNTN5 | `Mean($close<Ref($close, 1), 5)` | 滚动价格 | 5 |
| 105 | CNTN10 | `Mean($close<Ref($close, 1), 10)` | 滚动价格 | 10 |
| 106 | CNTN20 | `Mean($close<Ref($close, 1), 20)` | 滚动价格 | 20 |
| 107 | CNTN30 | `Mean($close<Ref($close, 1), 30)` | 滚动价格 | 30 |
| 108 | CNTN60 | `Mean($close<Ref($close, 1), 60)` | 滚动价格 | 60 |
| 109 | CNTD5 | `Mean($close>Ref($close, 1), 5)-Mean($close<Ref($close, 1), 5)` | 滚动价格 | 5 |
| 110 | CNTD10 | `Mean($close>Ref($close, 1), 10)-Mean($close<Ref($close, 1), 10)` | 滚动价格 | 10 |
| 111 | CNTD20 | `Mean($close>Ref($close, 1), 20)-Mean($close<Ref($close, 1), 20)` | 滚动价格 | 20 |
| 112 | CNTD30 | `Mean($close>Ref($close, 1), 30)-Mean($close<Ref($close, 1), 30)` | 滚动价格 | 30 |
| 113 | CNTD60 | `Mean($close>Ref($close, 1), 60)-Mean($close<Ref($close, 1), 60)` | 滚动价格 | 60 |
| 114 | SUMP5 | `Sum(Greater($close-Ref($close, 1), 0), 5)/(Sum(Abs($close-Ref($close, 1)), 5)+1e-12)` | 滚动价格 | 5 |
| 115 | SUMP10 | `Sum(Greater($close-Ref($close, 1), 0), 10)/(Sum(Abs($close-Ref($close, 1)), 10)+1e-12)` | 滚动价格 | 10 |
| 116 | SUMP20 | `Sum(Greater($close-Ref($close, 1), 0), 20)/(Sum(Abs($close-Ref($close, 1)), 20)+1e-12)` | 滚动价格 | 20 |
| 117 | SUMP30 | `Sum(Greater($close-Ref($close, 1), 0), 30)/(Sum(Abs($close-Ref($close, 1)), 30)+1e-12)` | 滚动价格 | 30 |
| 118 | SUMP60 | `Sum(Greater($close-Ref($close, 1), 0), 60)/(Sum(Abs($close-Ref($close, 1)), 60)+1e-12)` | 滚动价格 | 60 |
| 119 | SUMN5 | `Sum(Greater(Ref($close, 1)-$close, 0), 5)/(Sum(Abs($close-Ref($close, 1)), 5)+1e-12)` | 滚动价格 | 5 |
| 120 | SUMN10 | `Sum(Greater(Ref($close, 1)-$close, 0), 10)/(Sum(Abs($close-Ref($close, 1)), 10)+1e-12)` | 滚动价格 | 10 |
| 121 | SUMN20 | `Sum(Greater(Ref($close, 1)-$close, 0), 20)/(Sum(Abs($close-Ref($close, 1)), 20)+1e-12)` | 滚动价格 | 20 |
| 122 | SUMN30 | `Sum(Greater(Ref($close, 1)-$close, 0), 30)/(Sum(Abs($close-Ref($close, 1)), 30)+1e-12)` | 滚动价格 | 30 |
| 123 | SUMN60 | `Sum(Greater(Ref($close, 1)-$close, 0), 60)/(Sum(Abs($close-Ref($close, 1)), 60)+1e-12)` | 滚动价格 | 60 |
| 124 | SUMD5 | `(Sum(Greater($close-Ref($close, 1), 0), 5)-Sum(Greater(Ref($close, 1)-$close, 0), 5))/(Sum(Abs($close-Ref($close, 1)), 5)+1e-12)` | 滚动价格 | 5 |
| 125 | SUMD10 | `(Sum(Greater($close-Ref($close, 1), 0), 10)-Sum(Greater(Ref($close, 1)-$close, 0), 10))/(Sum(Abs($close-Ref($close, 1)), 10)+1e-12)` | 滚动价格 | 10 |
| 126 | SUMD20 | `(Sum(Greater($close-Ref($close, 1), 0), 20)-Sum(Greater(Ref($close, 1)-$close, 0), 20))/(Sum(Abs($close-Ref($close, 1)), 20)+1e-12)` | 滚动价格 | 20 |
| 127 | SUMD30 | `(Sum(Greater($close-Ref($close, 1), 0), 30)-Sum(Greater(Ref($close, 1)-$close, 0), 30))/(Sum(Abs($close-Ref($close, 1)), 30)+1e-12)` | 滚动价格 | 30 |
| 128 | SUMD60 | `(Sum(Greater($close-Ref($close, 1), 0), 60)-Sum(Greater(Ref($close, 1)-$close, 0), 60))/(Sum(Abs($close-Ref($close, 1)), 60)+1e-12)` | 滚动价格 | 60 |
| 129 | VMA5 | `Mean($volume, 5)/($volume+1e-12)` | 滚动量价 | 5 |
| 130 | VMA10 | `Mean($volume, 10)/($volume+1e-12)` | 滚动量价 | 10 |
| 131 | VMA20 | `Mean($volume, 20)/($volume+1e-12)` | 滚动量价 | 20 |
| 132 | VMA30 | `Mean($volume, 30)/($volume+1e-12)` | 滚动量价 | 30 |
| 133 | VMA60 | `Mean($volume, 60)/($volume+1e-12)` | 滚动量价 | 60 |
| 134 | VSTD5 | `Std($volume, 5)/($volume+1e-12)` | 滚动量价 | 5 |
| 135 | VSTD10 | `Std($volume, 10)/($volume+1e-12)` | 滚动量价 | 10 |
| 136 | VSTD20 | `Std($volume, 20)/($volume+1e-12)` | 滚动量价 | 20 |
| 137 | VSTD30 | `Std($volume, 30)/($volume+1e-12)` | 滚动量价 | 30 |
| 138 | VSTD60 | `Std($volume, 60)/($volume+1e-12)` | 滚动量价 | 60 |
| 139 | WVMA5 | `Std(Abs($close/Ref($close, 1)-1)*$volume, 5)/(Mean(Abs($close/Ref($close, 1)-1)*$volume, 5)+1e-12)` | 滚动量价 | 5 |
| 140 | WVMA10 | `Std(Abs($close/Ref($close, 1)-1)*$volume, 10)/(Mean(Abs($close/Ref($close, 1)-1)*$volume, 10)+1e-12)` | 滚动量价 | 10 |
| 141 | WVMA20 | `Std(Abs($close/Ref($close, 1)-1)*$volume, 20)/(Mean(Abs($close/Ref($close, 1)-1)*$volume, 20)+1e-12)` | 滚动量价 | 20 |
| 142 | WVMA30 | `Std(Abs($close/Ref($close, 1)-1)*$volume, 30)/(Mean(Abs($close/Ref($close, 1)-1)*$volume, 30)+1e-12)` | 滚动量价 | 30 |
| 143 | WVMA60 | `Std(Abs($close/Ref($close, 1)-1)*$volume, 60)/(Mean(Abs($close/Ref($close, 1)-1)*$volume, 60)+1e-12)` | 滚动量价 | 60 |
| 144 | VSUMP5 | `Sum(Greater($volume-Ref($volume, 1), 0), 5)/(Sum(Abs($volume-Ref($volume, 1)), 5)+1e-12)` | 滚动量价 | 5 |
| 145 | VSUMP10 | `Sum(Greater($volume-Ref($volume, 1), 0), 10)/(Sum(Abs($volume-Ref($volume, 1)), 10)+1e-12)` | 滚动量价 | 10 |
| 146 | VSUMP20 | `Sum(Greater($volume-Ref($volume, 1), 0), 20)/(Sum(Abs($volume-Ref($volume, 1)), 20)+1e-12)` | 滚动量价 | 20 |
| 147 | VSUMP30 | `Sum(Greater($volume-Ref($volume, 1), 0), 30)/(Sum(Abs($volume-Ref($volume, 1)), 30)+1e-12)` | 滚动量价 | 30 |
| 148 | VSUMP60 | `Sum(Greater($volume-Ref($volume, 1), 0), 60)/(Sum(Abs($volume-Ref($volume, 1)), 60)+1e-12)` | 滚动量价 | 60 |
| 149 | VSUMN5 | `Sum(Greater(Ref($volume, 1)-$volume, 0), 5)/(Sum(Abs($volume-Ref($volume, 1)), 5)+1e-12)` | 滚动量价 | 5 |
| 150 | VSUMN10 | `Sum(Greater(Ref($volume, 1)-$volume, 0), 10)/(Sum(Abs($volume-Ref($volume, 1)), 10)+1e-12)` | 滚动量价 | 10 |
| 151 | VSUMN20 | `Sum(Greater(Ref($volume, 1)-$volume, 0), 20)/(Sum(Abs($volume-Ref($volume, 1)), 20)+1e-12)` | 滚动量价 | 20 |
| 152 | VSUMN30 | `Sum(Greater(Ref($volume, 1)-$volume, 0), 30)/(Sum(Abs($volume-Ref($volume, 1)), 30)+1e-12)` | 滚动量价 | 30 |
| 153 | VSUMN60 | `Sum(Greater(Ref($volume, 1)-$volume, 0), 60)/(Sum(Abs($volume-Ref($volume, 1)), 60)+1e-12)` | 滚动量价 | 60 |
| 154 | VSUMD5 | `(Sum(Greater($volume-Ref($volume, 1), 0), 5)-Sum(Greater(Ref($volume, 1)-$volume, 0), 5))/(Sum(Abs($volume-Ref($volume, 1)), 5)+1e-12)` | 滚动量价 | 5 |
| 155 | VSUMD10 | `(Sum(Greater($volume-Ref($volume, 1), 0), 10)-Sum(Greater(Ref($volume, 1)-$volume, 0), 10))/(Sum(Abs($volume-Ref($volume, 1)), 10)+1e-12)` | 滚动量价 | 10 |
| 156 | VSUMD20 | `(Sum(Greater($volume-Ref($volume, 1), 0), 20)-Sum(Greater(Ref($volume, 1)-$volume, 0), 20))/(Sum(Abs($volume-Ref($volume, 1)), 20)+1e-12)` | 滚动量价 | 20 |
| 157 | VSUMD30 | `(Sum(Greater($volume-Ref($volume, 1), 0), 30)-Sum(Greater(Ref($volume, 1)-$volume, 0), 30))/(Sum(Abs($volume-Ref($volume, 1)), 30)+1e-12)` | 滚动量价 | 30 |
| 158 | VSUMD60 | `(Sum(Greater($volume-Ref($volume, 1), 0), 60)-Sum(Greater(Ref($volume, 1)-$volume, 0), 60))/(Sum(Abs($volume-Ref($volume, 1)), 60)+1e-12)` | 滚动量价 | 60 |
