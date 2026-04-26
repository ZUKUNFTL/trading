# QQQ 交易系统

基于长桥（LongPort）API 的量化交易框架，包含两套独立运行的策略：

- **QQQ 0DTE**：日内期权策略，高频交易，全过滤双信号
- **Contrarian**：左侧逆势加仓策略，分档建仓，长线持有

---

## 目录结构

```
qqq-trading-system/
├── config.py               # 统一参数配置（在这里修改参数）
├── watchdog.py             # 守护进程（自动重启所有策略）
├── update_gist.py          # 同步交易记录到GitHub Gist
├── .env                    # 密钥配置（不入库）
├── skills/
│   ├── qqq_0dte_SKILL.md   # QQQ 0DTE 策略知识库
│   └── contrarian_SKILL.md # 逆势策略知识库
└── strategy/
    ├── qqq_0dte/
    │   ├── trader.py       # 0DTE 交易引擎
    │   ├── web.py          # Web仪表盘（端口 8080）
    │   └── README.md
    └── contrarian/
        ├── trader.py       # 逆势交易引擎
        ├── web.py          # Web仪表盘（端口 8081）
        ├── backtest.py     # 回测工具
        └── README.md
```

---

## 快速开始

### 1. 安装依赖

```bash
pip install longbridge flask
```

### 2. 配置 `.env`

在项目根目录创建 `.env`，填入长桥API密钥：

```
LONGPORT_APP_KEY=your_app_key
LONGPORT_APP_SECRET=your_app_secret
LONGPORT_ACCESS_TOKEN=your_access_token
WEB_API_TOKEN=your_dashboard_token
```

> **`.env` 绝对不能提交到Git！**

### 3. 修改参数（可选）

编辑根目录 `config.py`，里面有完整注释。修改后重启策略即可生效。

### 4. 启动

```bash
# 方式一：用 watchdog 一次性启动所有策略（推荐生产环境）
python watchdog.py

# 方式二：单独启动某个策略
python strategy/qqq_0dte/trader.py
python strategy/contrarian/trader.py run
```

---

## 策略对比

| 特性 | QQQ 0DTE | Contrarian 逆势 |
|------|----------|----------------|
| 交易标的 | QQQ 0DTE 期权 | QQQ 正股 |
| 交易频率 | 日内高频（最多8笔/天） | 低频（月级别） |
| 操作方向 | 多空双向 | 只做多 |
| 持仓周期 | 分钟级别 | 数周至数月 |
| 核心信号 | 突破/衰竭信号 | 阶段高点跌幅触发 |
| 风控方式 | 固定止损+追踪止损 | 浮亏止损+底仓保底 |
| 仪表盘端口 | 8080 | 8081 |

---

## 仪表盘访问

启动后，在浏览器打开：

```
http://127.0.0.1:8080/?token=YOUR_TOKEN    # QQQ 0DTE
http://127.0.0.1:8081/?token=YOUR_TOKEN    # Contrarian
```

> 将 `YOUR_TOKEN` 替换为 `.env` 中 `WEB_API_TOKEN` 的值。

---

## 各策略详情

- [QQQ 0DTE 策略文档](strategy/qqq_0dte/README.md)
- [Contrarian 逆势策略文档](strategy/contrarian/README.md)

---

## 注意事项

- 策略为研究演示用途，实盘有亏损风险，请结合自身风险承受能力使用
- 长桥API需要开通相应权限（行情权限、交易权限）
- 建议先用小资金或模拟账户测试
