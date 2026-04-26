# Contrarian 左侧逆势加仓策略

**标的**: QQQ 正股 | **方向**: 只做多 | **风格**: 左侧分批建仓 + 底仓永续

---

## 策略概述

不预测底部，在下跌过程中分4档买入。底仓永久持有（价值投资），T仓负责波段止盈与风控止损。T仓清空后自动开启下一轮，底仓持续累积。

### 建仓逻辑

```
阶段高点（60日滚动最高价）
     │
     ▼ 下跌15%
  第1档买入  ──→ 以买入价为基准
                    │
                    ▼ 再跌4%
                 第2档买入  ──→ ...依次类推至第4档
```

### 止盈逻辑

```
相对第1档成本涨20% → 卖出 T仓 1/4
再涨 4%             → 卖出 T仓 1/4
再涨 4%             → 卖出 T仓 1/4
再涨 4%             → 卖出 T仓 剩余全部
（底仓始终不动）
```

### 止损逻辑

```
整体浮亏 ≥ 32% → 清空 T仓（底仓保留）
```

---

## 启动

```bash
# 检查当前状态（只读）
python strategy/contrarian/trader.py status

# 执行一次检查（单次运行）
python strategy/contrarian/trader.py once

# 持续运行（每5分钟检查一次）
python strategy/contrarian/trader.py run

# 或用 watchdog 统一启动（推荐）
python watchdog.py
```

---

## 仪表盘

```
http://127.0.0.1:8081/?token=YOUR_TOKEN
```

---

## 回测

```bash
# 默认：近600个交易日
python strategy/contrarian/backtest.py

# 自定义参数
python strategy/contrarian/backtest.py --days 500 --drop 0.12 --step 0.05

# 查看所有参数
python strategy/contrarian/backtest.py --help
```

| 参数 | 说明 | 默认值 |
|------|------|--------|
| `--days` | 回测天数 | 600 |
| `--capital` | 初始资金 | 100000 |
| `--drop` | 第1档跌幅触发 | 0.15 |
| `--step` | 链式触发跌幅 | 0.04 |
| `--sl` | 止损线（正数） | 0.32 |
| `--weights` | 4档权重 | 1,1,1,1 |
| `--symbol` | 标的代码 | QQQ.US |

---

## 关键参数（在 `config.py` 中修改）

| 参数 | 默认值 | 说明 |
|------|--------|------|
| `initial_capital` | 100000 | 策略计划总资金 |
| `initial_drop` | 0.15 | 第1档触发跌幅（15%） |
| `tranche_drop_step` | 0.04 | 链式触发跌幅（4%/档） |
| `num_tranches` | 4 | 总建仓档数 |
| `tranche_weights` | [1,1,1,1] | 各档资金权重 |
| `base_ratio` | 0.50 | 底仓占每档资金比例 |
| `t_ratio` | 0.50 | T仓占每档资金比例 |
| `take_profit_trigger` | 0.20 | 首次止盈涨幅（20%） |
| `take_profit_step` | 0.04 | 止盈档间距（4%） |
| `take_profit_rounds` | 4 | 止盈总档数 |
| `stop_loss_pct` | -0.32 | 止损线（-32%） |
| `lookback_high` | 60 | 阶段高点回看窗口（交易日） |
| `check_interval` | 300 | 持续运行检查间隔（秒） |

---

## 状态文件

运行时自动生成在 `strategy/contrarian/` 目录下：

| 文件 | 说明 |
|------|------|
| `state.json` | 实时持仓状态 |
| `records/YYYY-MM-DD.json` | 每日交易记录存档 |
