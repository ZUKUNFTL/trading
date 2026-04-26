# =============================================================================
# broker/broker_interface.py —— 模拟 / 实盘对接预留接口
#
# 架构设计：
#   BrokerInterface  ：抽象基类，定义所有 Broker 的统一接口契约
#   PaperBroker      ：模拟盘实现（内存撮合，用于实时模拟交易）
#   （预留）LiveBroker：实盘对接骨架，对接真实券商 / 交易所 API
#
# 对接实盘只需：
#   1. 继承 BrokerInterface
#   2. 实现所有抽象方法（参考 PaperBroker 的接口签名）
#   3. 在 main.py 中将 broker 参数替换为实盘实例
# =============================================================================

import logging
from abc import ABC, abstractmethod
from datetime import datetime
from typing import Optional, List, Dict

logger = logging.getLogger(__name__)


# =============================================================================
# 抽象基类
# =============================================================================
class BrokerInterface(ABC):
    """
    券商 / 交易所对接抽象基类。

    所有实盘 / 模拟盘适配器必须实现以下接口。
    """

    @abstractmethod
    def connect(self) -> bool:
        """
        建立连接（登录认证）。
        返回 True 表示成功，False 表示失败。
        """
        raise NotImplementedError

    @abstractmethod
    def disconnect(self):
        """断开连接"""
        raise NotImplementedError

    @abstractmethod
    def get_account_info(self) -> dict:
        """
        获取账户信息。

        返回示例：
            {
                "total_assets":  100000.0,   # 总资产
                "cash":           50000.0,   # 可用现金
                "market_value":   50000.0,   # 持仓市值
                "profit_loss":     1000.0,   # 当日盈亏
            }
        """
        raise NotImplementedError

    @abstractmethod
    def get_positions(self) -> List[dict]:
        """
        获取当前持仓列表。

        返回示例：
            [
                {
                    "symbol":       "AAPL",
                    "shares":       100,
                    "avg_cost":     150.0,
                    "current_price": 155.0,
                    "market_value": 15500.0,
                    "unrealized_pnl": 500.0,
                }
            ]
        """
        raise NotImplementedError

    @abstractmethod
    def place_order(
        self,
        symbol: str,
        direction: str,      # "BUY" | "SELL"
        order_type: str,     # "MARKET" | "LIMIT"
        quantity: int,
        price: Optional[float] = None,
    ) -> dict:
        """
        下单接口。

        参数
        ----
        symbol     : 品种代码
        direction  : "BUY" 买入 / "SELL" 卖出
        order_type : "MARKET" 市价单 / "LIMIT" 限价单
        quantity   : 数量（股 / 张 / 手）
        price      : 限价单价格（市价单传 None）

        返回
        ----
        dict：
            {
                "order_id":  "20240101-001",
                "status":    "SUBMITTED",   # SUBMITTED / FILLED / REJECTED
                "filled_px": 150.0,
                "filled_qty": 100,
                "timestamp": "2024-01-01T09:30:00",
            }
        """
        raise NotImplementedError

    @abstractmethod
    def cancel_order(self, order_id: str) -> bool:
        """撤销委托单，返回是否成功"""
        raise NotImplementedError

    @abstractmethod
    def get_order_status(self, order_id: str) -> dict:
        """查询委托状态"""
        raise NotImplementedError

    @abstractmethod
    def get_latest_price(self, symbol: str) -> float:
        """获取最新价格（实盘对接 Tick 数据）"""
        raise NotImplementedError


# =============================================================================
# 模拟盘实现
# =============================================================================
class PaperBroker(BrokerInterface):
    """
    模拟盘 Broker。

    完全基于内存撮合，适合：
      - 策略实盘前的完整流程测试
      - 实时信号验证
      - 不同策略的并行模拟跟踪

    注意：价格数据需从外部注入（调用 update_price 方法）
    """

    def __init__(self, initial_capital: float = 100_000, commission_rate: float = 0.001):
        self.initial_capital  = initial_capital
        self.commission_rate  = commission_rate

        # 账户状态
        self._cash            = initial_capital
        self._positions: Dict[str, dict] = {}  # symbol -> position_info
        self._orders: Dict[str, dict]    = {}  # order_id -> order_info
        self._order_counter   = 0
        self._latest_prices: Dict[str, float] = {}
        self._connected       = False

    # ---- 连接管理 ----
    def connect(self) -> bool:
        self._connected = True
        logger.info("[PaperBroker] 模拟盘已连接，初始资金: {:.2f}".format(self.initial_capital))
        return True

    def disconnect(self):
        self._connected = False
        logger.info("[PaperBroker] 模拟盘已断开")

    def update_price(self, symbol: str, price: float):
        """注入最新价格（供外部实时驱动）"""
        self._latest_prices[symbol] = price

    # ---- 账户信息 ----
    def get_account_info(self) -> dict:
        market_value = sum(
            pos["shares"] * self._latest_prices.get(sym, pos["avg_cost"])
            for sym, pos in self._positions.items()
        )
        total_assets = self._cash + market_value
        return {
            "total_assets":  round(total_assets, 2),
            "cash":          round(self._cash, 2),
            "market_value":  round(market_value, 2),
            "profit_loss":   round(total_assets - self.initial_capital, 2),
        }

    # ---- 持仓查询 ----
    def get_positions(self) -> List[dict]:
        result = []
        for symbol, pos in self._positions.items():
            current_px = self._latest_prices.get(symbol, pos["avg_cost"])
            market_val = pos["shares"] * current_px
            result.append({
                "symbol":          symbol,
                "shares":          pos["shares"],
                "avg_cost":        round(pos["avg_cost"], 4),
                "current_price":   round(current_px, 4),
                "market_value":    round(market_val, 2),
                "unrealized_pnl":  round(market_val - pos["shares"] * pos["avg_cost"], 2),
            })
        return result

    # ---- 下单 ----
    def place_order(
        self,
        symbol: str,
        direction: str,
        order_type: str,
        quantity: int,
        price: Optional[float] = None,
    ) -> dict:
        if not self._connected:
            raise RuntimeError("模拟盘未连接！请先调用 connect()")

        # 确定成交价
        fill_price = price if order_type == "LIMIT" and price else \
                     self._latest_prices.get(symbol, 0)

        if fill_price <= 0:
            logger.error(f"[PaperBroker] {symbol} 价格无效，下单失败")
            return self._make_order_result("REJECTED", symbol, direction, quantity, 0, 0)

        self._order_counter += 1
        order_id = f"PAPER-{datetime.now().strftime('%Y%m%d%H%M%S')}-{self._order_counter:04d}"
        timestamp = datetime.now().isoformat()

        if direction == "BUY":
            cost = quantity * fill_price
            fee  = cost * self.commission_rate
            total_cost = cost + fee

            if self._cash < total_cost:
                logger.warning(f"[PaperBroker] 资金不足！需要 {total_cost:.2f}，可用 {self._cash:.2f}")
                return self._make_order_result("REJECTED", symbol, direction, quantity, fill_price, order_id)

            self._cash -= total_cost

            if symbol in self._positions:
                old = self._positions[symbol]
                new_shares = old["shares"] + quantity
                new_cost   = (old["shares"] * old["avg_cost"] + quantity * fill_price) / new_shares
                self._positions[symbol] = {"shares": new_shares, "avg_cost": new_cost}
            else:
                self._positions[symbol] = {"shares": quantity, "avg_cost": fill_price}

            logger.info(f"[PaperBroker] BUY  {symbol} × {quantity} @ {fill_price:.4f} "
                        f"| fee={fee:.2f} | cash_after={self._cash:.2f}")

        elif direction == "SELL":
            if symbol not in self._positions or self._positions[symbol]["shares"] < quantity:
                logger.warning(f"[PaperBroker] 持仓不足，无法卖出 {quantity} 股 {symbol}")
                return self._make_order_result("REJECTED", symbol, direction, quantity, fill_price, order_id)

            proceeds = quantity * fill_price
            fee      = proceeds * self.commission_rate
            self._cash += proceeds - fee

            self._positions[symbol]["shares"] -= quantity
            if self._positions[symbol]["shares"] == 0:
                del self._positions[symbol]

            logger.info(f"[PaperBroker] SELL {symbol} × {quantity} @ {fill_price:.4f} "
                        f"| fee={fee:.2f} | cash_after={self._cash:.2f}")

        order_info = {
            "order_id":   order_id,
            "status":     "FILLED",
            "symbol":     symbol,
            "direction":  direction,
            "filled_px":  fill_price,
            "filled_qty": quantity,
            "timestamp":  timestamp,
        }
        self._orders[order_id] = order_info
        return order_info

    def cancel_order(self, order_id: str) -> bool:
        """模拟盘订单默认立即成交，无法撤单"""
        logger.warning("[PaperBroker] 模拟盘订单已立即成交，无法撤单")
        return False

    def get_order_status(self, order_id: str) -> dict:
        return self._orders.get(order_id, {"order_id": order_id, "status": "NOT_FOUND"})

    def get_latest_price(self, symbol: str) -> float:
        return self._latest_prices.get(symbol, 0.0)

    @staticmethod
    def _make_order_result(status, symbol, direction, quantity, price, order_id):
        return {
            "order_id":   order_id,
            "status":     status,
            "symbol":     symbol,
            "direction":  direction,
            "filled_px":  price,
            "filled_qty": 0,
            "timestamp":  datetime.now().isoformat(),
        }


# =============================================================================
# 实盘对接骨架（待实现）
# =============================================================================
class LiveBroker(BrokerInterface):
    """
    实盘 Broker 骨架。

    对接真实券商 / 交易所时，继承此类并实现各方法。

    常用对接方案：
      - A 股实盘：easytrader（同花顺/东方财富客户端自动化）
      - 美股实盘：Interactive Brokers (ib_insync) / Alpaca (alpaca-trade-api)
      - 加密货币：ccxt（支持 100+ 交易所）

    示例（ccxt 加密货币）：
        import ccxt
        exchange = ccxt.binance({
            "apiKey":  "YOUR_API_KEY",
            "secret":  "YOUR_SECRET",
        })
        # 在各方法中调用 exchange 的对应接口
    """

    def __init__(self, api_key: str = "", api_secret: str = "", **kwargs):
        self.api_key    = api_key
        self.api_secret = api_secret
        self.kwargs     = kwargs
        # TODO: 初始化具体 SDK 客户端

    def connect(self) -> bool:
        # TODO: 实现真实认证逻辑
        logger.warning("[LiveBroker] 实盘接口尚未实现！请参考代码注释完成对接。")
        raise NotImplementedError("请实现 connect() 方法以对接真实券商")

    def disconnect(self):
        raise NotImplementedError

    def get_account_info(self) -> dict:
        raise NotImplementedError

    def get_positions(self) -> List[dict]:
        raise NotImplementedError

    def place_order(self, symbol, direction, order_type, quantity, price=None) -> dict:
        raise NotImplementedError

    def cancel_order(self, order_id: str) -> bool:
        raise NotImplementedError

    def get_order_status(self, order_id: str) -> dict:
        raise NotImplementedError

    def get_latest_price(self, symbol: str) -> float:
        raise NotImplementedError
