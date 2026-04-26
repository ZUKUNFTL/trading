# 量化交易系统 —— 完整使用说明

## 一、项目架构

```
trading/
├── config.py                    # ★ 全局参数中心（策略/风控/回测参数均在此修改）
├── main.py                      # ★ 主入口，直接运行
├── requirements.txt             # 依赖列表
│
├── data/                        # 数据层
│   ├── data_fetcher.py          # 数据获取（yfinance / akshare / tushare）
│   └── data_cleaner.py          # 数据清洗 & 因子计算（均线/RSI/MACD/布林带等）
│
├── strategy/                    # 策略层
│   ├── base_strategy.py         # 抽象基类（所有策略必须继承）
│   ├── ma_strategy.py           # 单均线策略
│   ├── dual_ma_strategy.py      # 双均线策略（金叉死叉）
│   ├── momentum_strategy.py     # 时间序列动量策略
│   ├── mean_reversion_strategy.py # 均值回归策略（Z-score）
│   └── grid_strategy.py         # 网格交易策略
│
├── backtest/
│   └── backtest_engine.py       # 回测引擎（逐 Bar 推进，含完整风控）
│
├── risk/
│   └── risk_manager.py          # 风控 & 仓位管理（固定比例/ATR/Kelly）
│
├── visualization/
│   └── visualizer.py            # 可视化（净值/回撤/PnL分布/绩效表格）
│
├── broker/
│   └── broker_interface.py      # 模拟盘 & 实盘接口（PaperBroker / LiveBroker 骨架）
│
├── cache/                       # 数据缓存（自动创建）
├── output/                      # 图表输出（自动创建）
└── logs/                        # 日志（自动创建）
```

---

## 二、快速开始

### 1. 安装依赖

```bash
# 安装全部核心依赖
pip install -r requirements.txt

# 仅美股 / 加密货币场景（最简安装）
pip install numpy pandas yfinance matplotlib pyarrow
```

### 2. 运行默认回测（SPY 双均线，2020-2024）

```bash
python main.py
```

### 3. 命令行参数覆盖

```bash
# 指定策略
python main.py --strategy momentum

# 指定品种和时间
python main.py --symbol AAPL --start 2021-01-01 --end 2023-12-31

# A 股（需安装 akshare）
python main.py --source akshare --symbol sh600519 --start 2020-01-01 --end 2024-01-01

# 加密货币
python main.py --symbol BTC-USD --start 2021-01-01 --end 2024-01-01

# 不弹出图表（仅保存文件）
python main.py --no-plot
```

### 4. Python 脚本调用

```python
from main import run_backtest, run_strategy_comparison

# 单策略回测
result = run_backtest(
    strategy_name="dual_ma",
    symbol="SPY",
    start_date="2020-01-01",
    end_date="2024-12-31",
)

# 多策略对比
run_strategy_comparison(
    strategies=["ma", "dual_ma", "momentum", "mean_reversion"],
    symbol="QQQ",
    start_date="2020-01-01",
    end_date="2024-12-31",
)
```

---

## 三、策略切换与修改

### 3.1 切换内置策略

只需修改 `config.py` 中的一行：

```python
STRATEGY_CONFIG = {
    "active_strategy": "dual_ma",  # 改为: ma / momentum / mean_reversion / grid
    ...
}
```

### 3.2 策略参数调优

```python
# config.py

# 双均线参数
"dual_ma": {
    "fast_period": 10,   # 快线：越小越灵敏（5-15）
    "slow_period": 30,   # 慢线：越大越稳定（20-60）
},

# 动量参数
"momentum": {
    "lookback":  20,     # 动量回望窗口（5-60）
    "hold_days":  5,     # 持有天数（3-20）
    "threshold": 0.02,   # 入场动量阈值（0.01-0.05）
},

# 均值回归参数
"mean_reversion": {
    "window":   20,      # 均值窗口（10-60）
    "z_entry": -2.0,     # 入场 Z-score（-1.5 ~ -2.5，越负越保守）
    "z_exit":   0.0,     # 出场 Z-score（-0.5 ~ 0.5）
},
```

### 3.3 自定义新策略（5 步完成）

**Step 1** — 新建文件 `strategy/my_strategy.py`：

```python
import pandas as pd
from .base_strategy import BaseStrategy

class MyStrategy(BaseStrategy):
    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        df = df.copy()
        df["signal"] = 0
        
        # ★ 在此编写你的信号逻辑
        # 示例：RSI 超卖买入
        rsi = df["rsi14"].shift(1)  # 用前一日值，避免前瞻！
        df.loc[rsi < 30, "signal"] = 1   # RSI 低于 30 买入
        df.loc[rsi > 70, "signal"] = -1  # RSI 高于 70 卖出
        
        return df
```

**Step 2** — 注册到 `strategy/__init__.py`：

```python
from .my_strategy import MyStrategy

STRATEGY_REGISTRY = {
    ...
    "my_strategy": MyStrategy,  # 添加这行
}
```

**Step 3** — 添加参数到 `config.py`：

```python
STRATEGY_CONFIG = {
    "active_strategy": "my_strategy",
    ...
    "my_strategy": {
        "rsi_low":  30,
        "rsi_high": 70,
    },
}
```

**Step 4** — 运行：

```bash
python main.py --strategy my_strategy
```

### 3.4 自定义因子

```python
# 在 main.py 或 Notebook 中添加自定义因子
from data.data_cleaner import DataCleaner

cleaner = DataCleaner(raw_df)
df = cleaner.clean()
df = cleaner.add_all_factors()

# 添加自定义因子（确保只用历史数据）
my_factor = df["close"].rolling(10).max() / df["close"].rolling(10).min() - 1
cleaner.add_custom_factor("range_ratio_10", my_factor)
```

---

## 四、风控参数说明

```python
# config.py → RISK_CONFIG

RISK_CONFIG = {
    "max_position_ratio":    0.95,   # 单笔最大仓位 95%（建议 0.5-0.95）
    "stop_loss_pct":        -0.05,   # 单笔止损 -5%（建议 -0.03 ~ -0.08）
    "take_profit_pct":       0.15,   # 单笔止盈 +15%（建议 0.10 ~ 0.30）
    "max_consecutive_losses": 5,     # 最大连续亏损次数（超过则暂停，建议 3-8）
    "max_daily_position_ratio": 1.0, # 单日最大仓位（1.0 = 不限制）
    "max_drawdown_limit":   -0.20,   # 整体最大回撤熔断 -20%（建议 -0.15 ~ -0.30）
}
```

---

## 五、数据源配置

| 数据源 | 市场 | 是否需 Token | 安装 |
|--------|------|------------|------|
| yfinance | 美股 / 加密货币 / ETF | 否 | `pip install yfinance` |
| akshare  | A 股 / 部分加密货币   | 否 | `pip install akshare` |
| tushare  | A 股（更全面）        | 是 | `pip install tushare`，并在 config.py 填写 token |

### A 股代码格式

- **tushare**：`"600519.SH"`（贵州茅台）、`"000001.SZ"`（平安银行）
- **akshare**：`"sh600519"`、`"sz000001"`

### 加密货币代码格式

- **yfinance**：`"BTC-USD"`、`"ETH-USD"`、`"SOL-USD"`

---

## 六、回测绩效指标说明

| 指标 | 说明 | 参考值 |
|------|------|------|
| 年化收益 (CAGR) | 复合年化增长率 | > 15% 为优秀 |
| 最大回撤 | 历史最大净值损失 | < -20% 需警惕 |
| 夏普比率 | 单位风险超额收益 | > 1.0 为合格，> 2.0 为优秀 |
| 卡玛比率 | 年化收益 / 最大回撤绝对值 | > 1.0 为合格 |
| 胜率 | 盈利交易占比 | 需结合盈亏比判断 |
| 盈亏比 | 平均盈利 / 平均亏损 | 胜率 50% 时需 > 1.0 |

---

## 七、实盘对接指引

### 模拟盘测试

```python
from broker.broker_interface import PaperBroker

broker = PaperBroker(initial_capital=100_000, commission_rate=0.001)
broker.connect()

# 注入当前价格
broker.update_price("AAPL", 185.0)

# 下单
order = broker.place_order("AAPL", "BUY", "MARKET", 100)
print(order)

# 查询账户
print(broker.get_account_info())
print(broker.get_positions())
```

### 接入真实交易所（加密货币示例）

```python
# 1. 安装 ccxt: pip install ccxt
# 2. 在 broker/broker_interface.py 中实现 LiveBroker:

import ccxt
class BinanceBroker(LiveBroker):
    def connect(self):
        self.exchange = ccxt.binance({
            "apiKey":  self.api_key,
            "secret":  self.api_secret,
        })
        return True
    
    def get_latest_price(self, symbol):
        ticker = self.exchange.fetch_ticker(symbol)
        return ticker["last"]
    
    def place_order(self, symbol, direction, order_type, quantity, price=None):
        side = "buy" if direction == "BUY" else "sell"
        return self.exchange.create_order(symbol, order_type.lower(), side, quantity, price)
```

---

## 八、常见问题

**Q: 运行时报 `ModuleNotFoundError: No module named 'yfinance'`？**  
A: 执行 `pip install yfinance`

**Q: A 股数据下载失败？**  
A: 1. akshare 代码格式为 `sh600519`（非 `600519.SH`）；2. 部分数据需科学上网

**Q: 图表中文显示为方块？**  
A: Windows 通常自动适配，若出现问题执行：
```python
import matplotlib
matplotlib.rcParams["font.family"] = "Microsoft YaHei"
```

**Q: 如何避免过拟合？**  
A: 1. 样本内（IS）优化参数，样本外（OOS）验证；2. 控制参数数量（≤3个）；3. 走样外测试 Walk-Forward Analysis

---

## 九、参数调优建议

1. **均线周期**：先用 `(10,30)` 基准测试，再搜索 `fast ∈ [5,20]`、`slow ∈ [20,60]`
2. **止损比例**：结合 ATR 计算动态止损（`risk_manager.get_stop_loss_price(price, atr)`）
3. **回测周期**：至少包含 1 个完整牛熊周期（建议 5+ 年）
4. **过拟合检验**：IS 胜率与 OOS 胜率差距 > 15% 则可能过拟合
5. **多品种验证**：在 3+ 个不相关品种上验证策略稳定性
