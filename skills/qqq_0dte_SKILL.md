---
name: qqq-0dte-strategy
description: QQQ 0DTE期权实盘交易系统 - v6.1全过滤突破+衰竭反转双信号+动态止盈+长桥Python SDK。包含完整的部署、监控、诊断指南。
category: quant-trading
triggers:
  - QQQ 0DTE
  - 期权交易
  - live_trader
  - trader_web
  - 长桥SDK交易
  - 交易系统部署
---

# QQQ 0DTE 期权策略

## 1. 系统概览

**版本**: v6.1 期权版（2026-04-23）
**策略**: 全过滤双向突破 + 衰竭反转双信号路径
**标的**: QQQ 0DTE虚值期权（±$2偏移）
**文件**: `strategy/qqq_0dte/trader.py`、`strategy/qqq_0dte/web.py`

### 架构

```
strategy/qqq_0dte/
├── trader.py          # 信号检测 + 下单 + 持仓监控
└── web.py             # Flask Web仪表盘（端口8080）
        │
        ├──写──→ state.json ←──读
        ├──写──→ today.csv  ←──读
        └──写──→ records/*.json ←─读
```

---

## 2. 策略逻辑

### 双信号路径

| 路径 | 类型 | 方向 | 过滤条件 | 每天限制 |
|------|------|------|---------|---------|
| 突破延续 | 趋势跟随 | 顺势 | SMA20+量能+动量+实体+跳空 | 8次 |
| 衰竭反转 | 均值回归 | 逆势 | 跌幅≥0.2%+收阳/阴+实体 | 1次 |

### 4层过滤（突破信号）

```
1. SMA20趋势 — 做多价格>SMA20，做空<SMA20
2. 量能确认 — 当前量 ≥ 20均量 × 0.8
3. 动量确认 — 当前K线同向（阳线做多/阴线做空）
4. K线实体 — 实体 ≥ 0.03%
```

### 动态止盈

```
1. 止损 25% → 全部平仓
2. 盈利 ≥100% → 平仓一半（锁定利润）
3. 继续持有，追踪最高盈利
4. 从最高盈利回撤 ≥30% → 全部平仓
5. 超时 15根K线 → 全部平仓
```

### 期权合约生成

```python
from zoneinfo import ZoneInfo
TZ_ET = ZoneInfo("America/New_York")

def get_option_symbol(stock_price, direction, offset=2.0):
    now_et = datetime.now(TZ_ET)  # 必须用美东时间！
    if direction == 'call':
        strike = round(stock_price + offset)
        option_type = 'C'
    else:
        strike = round(stock_price - offset)
        option_type = 'P'
    expiry = now_et.strftime('%y%m%d')
    return f"QQQ{expiry}{option_type}{strike * 1000:06d}.US"
```

---

## 3. 部署与启动

### 依赖

```bash
pip install longbridge flask
```

### .env 配置

```
LONGPORT_APP_KEY=...
LONGPORT_APP_SECRET=...
LONGPORT_ACCESS_TOKEN=...
WEB_API_TOKEN=your_token
```

### 启动命令

```bash
# 单独启动
python strategy/qqq_0dte/trader.py
python strategy/qqq_0dte/web.py

# 用 watchdog 统一守护
python watchdog.py
```

---

## 4. 监控与诊断

### 全流程检查清单

#### 1) 进程状态
```bash
ps aux | grep -E 'trader|web' | grep -v grep
```

#### 2) state.json 状态
```python
import json
d = json.load(open('strategy/qqq_0dte/state.json'))
print(f'连接: {d["connected"]} | 运行: {d["running"]}')
print(f'K线数: {d["candle_count"]} | 更新: {d["updated"]}')
```

#### 3) API连接测试
```python
from longbridge.openapi import Config, QuoteContext
config = Config.from_apikey_env()
ctx = QuoteContext(config)
quotes = ctx.quote(['QQQ.US'])
print(f"QQQ: ${float(quotes[0].last_done):.2f}")
```

---

## 5. 关键踩坑

### 时区（最致命）

长桥API返回的时间戳是 **HKT(UTC+8)**，不是美东！

```python
from zoneinfo import ZoneInfo
TZ_ET = ZoneInfo("America/New_York")

now = datetime.now()  # HKT
et_now = now.astimezone(TZ_ET)
```

### 索引边界

突破检测必须用 **前N根K线（不含当前）**：

```python
# 正确
upper = max(c['high'] for c in cs[-lb-1:-1])

# 错误（包含当前K线，永远不触发突破）
upper = max(c['high'] for c in cs[-lb:])
```

### 期权下单方向

```python
# 开仓：不管Call还是Put，都是Buy
side = OrderSide.Buy

# 平仓：不管Call还是Put，都是Sell
side = OrderSide.Sell
```

### PushCandlestick结构

```python
# 正确：
cs = candle.candlestick       # OHLC在.candlestick子对象里
if not candle.is_confirmed:   # 只处理已完成K线
    return
```

---

## 6. 参考文件

- `references/config.md` — CONFIG参数完整参考
- `references/backtest-results.md` — 回测数据与版本对比
- `references/deployment.md` — 详细部署手册
