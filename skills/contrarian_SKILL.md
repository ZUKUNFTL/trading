---
name: contrarian-strategy
description: '左侧逆势加仓策略（ContrarianStrategy）的设计、参数配置与扩展指南。USE FOR: 新增/修改建仓档位、止盈止损规则、底仓T仓分账逻辑、回测结果分析。DO NOT USE FOR: 一般Python调试、非本策略的回测引擎问题。'
argument-hint: '要修改的策略模块（如 止盈逻辑 / 建仓触发价 / 档位权重）'
---

# ContrarianStrategy — 左侧逆势加仓策略

文件位置：`strategy/contrarian/trader.py`

---

## 核心设计思路

**左侧分批建仓 + 永久底仓 + T仓波段**：不预测底部，而是在下跌过程中分档买入。底仓永不卖出（长期价值持有），T仓负责止盈波段收益、止损风控。

---

## 策略三层结构

### 层1：建仓触发（跌幅分档）
- **阶段高点**：近 `lookback_high`（默认60）个交易日的最高收盘价，滚动更新
- **触发链**：
  - 第1档：价格 ≤ 高点 × (1 − `initial_drop`)，默认跌15%触发
  - 第2~4档：以**上一档买入价**为基准，再跌 `tranche_drop_step`（默认4%）触发（链式，非固定百分比）
- **档位数**：`num_tranches`，默认4档
- **硬性规则**：未到触发价绝不加仓

### 层2：双仓位账户（底仓 / T仓）
| 仓位 | 比例 | 规则 |
|------|------|------|
| 底仓 `base_shares` | `base_ratio`=50% | 永久持有，**任何操作均不得触碰** |
| T仓 `t_shares` | `t_ratio`=50% | 止盈/止损/波段操作对象 |

- **底仓锁定**：4档全部建完后 `base_locked=True`，后续轮次建仓全部进T仓，底仓不再增加
- **轮次重置**：T仓清空后（止盈完毕或止损），重置建仓状态，以当前价为新起点开启下一轮；底仓始终保留

---

## 止盈规则（等额分批）
- **基准**：第1档建仓成本价 `first_cost`
- **触发**：涨幅 ≥ `take_profit_trigger`（默认20%）触发第1次
- **后续**：每再涨 `take_profit_step`（默认4%）卖出一档
- **数量**：共 `take_profit_rounds`（默认4档），每档卖出 **T仓初始量 / 4**，最后一档清空剩余
- **底仓**：任何止盈操作均不触碰底仓

---

## 执行优先级（逐Bar状态机）
```
每个Bar按以下顺序检查（先触发先执行，执行后 continue）：

0. T仓清空检测 → 重置轮次状态（在最高点更新之前）
1. 更新阶段高点 + 第1档触发价（仅0档未开仓时滚动）
2. 优先级1: 风控止损（浮亏超阈值 → 清T仓）
3. 优先级2: 止盈（以first_cost为基准，等额分档卖T仓）
4. 优先级3: 建仓（价格≤触发价 → 买入，更新链式触发价）
```

---

## 关键状态变量
| 变量 | 含义 |
|------|------|
| `stage_high` | 当前阶段高点（60日最高收盘价） |
| `next_trigger_px` | 下一档建仓触发价（链式动态） |
| `tranches_done` | 已建仓档数（0=未开始） |
| `base_shares` | 底仓持股数（只增不减） |
| `t_shares` | T仓持股数（可操作） |
| `avg_cost` | 整体持仓均价（止损判断基准） |
| `first_cost` | 本轮第1档买入价（止盈判断基准） |
| `base_locked` | True=4档建完，底仓永久锁定 |
| `stop_adding` | True=风控触发，停止加仓 |
| `t_cleared` | True=T仓已清（等待轮次重置） |
| `tp_levels_hit` | 已触发止盈档数 |
| `t_shares_at_start` | 本轮T仓初始量（等额止盈分母） |

---

## 配置参数（在 config.py 中修改）

```python
CONTRARIAN = {
    'initial_drop':         0.15,   # 第1档触发跌幅（从高点）
    'tranche_drop_step':    0.04,   # 后续档链式触发跌幅
    'num_tranches':         4,      # 总建仓档数
    'tranche_weights':      [1,1,1,1],  # 各档资金权重
    'base_ratio':           0.50,   # 底仓占每档资金比例
    't_ratio':              0.50,   # T仓占每档资金比例
    'take_profit_trigger':  0.20,   # 首次止盈触发涨幅
    'take_profit_step':     0.04,   # 后续止盈档间距
    'take_profit_rounds':   4,      # 止盈总档数
    'lookback_high':        60,     # 阶段高点回溯交易日
    'stop_loss_pct':       -0.32,   # 整体浮亏止损线
    'check_interval':       300,    # 持续运行检查间隔(秒)
}
```

---

## 运行方式

```bash
# 检查当前状态
python strategy/contrarian/trader.py status

# 执行一次检查
python strategy/contrarian/trader.py once

# 持续运行
python strategy/contrarian/trader.py run

# 回测
python strategy/contrarian/backtest.py --days 600 --drop 0.15
```

---

## 常见修改场景

### 修改档位权重（让后档加码）
```python
# config.py
CONTRARIAN = {
    'tranche_weights': [1, 2, 3, 4],  # 越跌越买越多
}
```

### 增加建仓档位（如5档）
1. 修改 `num_tranches = 5`
2. 同步更新 `tranche_weights` 为5个元素

### 修改止盈策略
调整 `take_profit_trigger`（首次触发点）、`take_profit_step`（档间距）、`take_profit_rounds`（总档数）。

---

## 注意事项

- **底仓永不操作**：所有止盈/止损逻辑仅针对 `t_shares`，任何减少 `base_shares` 的修改均为错误
- **链式触发价**：第2~4档触发价基于**实际买入价**而非高点，不要改为从高点固定比例计算
- **轮次重置时机**：T仓清空检测必须在 `stage_high` 更新**之前**，否则会用当前价立即触发建仓
- **资金上限**：`remaining_budget` 基于 `initial_capital`，防止多轮超出计划本金
