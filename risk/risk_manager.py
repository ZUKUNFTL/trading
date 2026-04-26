# =============================================================================
# risk/risk_manager.py —— 风控 & 仓位管理模块
#
# 职责：
#   1. 信号过滤层：对策略原始信号进行风控审查，不通过则屏蔽信号
#   2. 仓位计算：支持固定比例 / ATR 波动率 / Kelly 公式三种仓位模型
#   3. 动态风控：连续亏损检测、总回撤熔断、单日仓位上限
#   4. 独立于回测引擎，可插拔式使用
#
# 设计思想：
#   风控不干预策略逻辑，仅对信号进行"过滤"与"调整"，
#   保证策略逻辑与风控逻辑完全解耦。
# =============================================================================

import logging
import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)


class RiskManager:
    """
    风控与仓位管理类。

    使用方式：
        rm = RiskManager(risk_config, backtest_config)
        # 批量过滤信号列（回测前预处理）
        df = rm.filter_signals(df)
        # 单次仓位计算（实盘使用）
        shares = rm.calculate_position_size(cash, price, atr)
    """

    def __init__(self, risk_config: dict, backtest_config: dict):
        self.max_position_ratio   = risk_config.get("max_position_ratio",    0.95)
        self.stop_loss_pct        = risk_config.get("stop_loss_pct",        -0.05)
        self.take_profit_pct      = risk_config.get("take_profit_pct",       0.15)
        self.max_consec_losses    = risk_config.get("max_consecutive_losses", 5)
        self.max_daily_pos_ratio  = risk_config.get("max_daily_position_ratio", 1.0)
        self.max_drawdown_limit   = risk_config.get("max_drawdown_limit",   -0.20)

        self.initial_capital      = backtest_config.get("initial_capital",  100_000)
        self.commission_rate      = backtest_config.get("commission_rate",   0.001)
        self.min_lot_size         = backtest_config.get("min_lot_size",      1)

    # ------------------------------------------------------------------
    # 信号过滤（回测前批量处理）
    # ------------------------------------------------------------------
    def filter_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        """
        对整个 DataFrame 的信号列进行规则过滤。

        过滤规则：
          - 成交量为 0 的 Bar 屏蔽买入信号（停牌保护）
          - 价格异常（NaN 或 <= 0）屏蔽信号

        返回过滤后的 df（原地修改 signal 列）
        """
        df = df.copy()

        # 屏蔽成交量为 0 的买入信号（A 股停牌日）
        if "volume" in df.columns:
            zero_vol = df["volume"] == 0
            df.loc[zero_vol & (df["signal"] == 1), "signal"] = 0
            if zero_vol.sum() > 0:
                logger.info(f"[RiskManager] 过滤 {zero_vol.sum()} 个停牌日信号")

        # 屏蔽价格异常的信号
        invalid_price = (df["close"].isna()) | (df["close"] <= 0)
        df.loc[invalid_price, "signal"] = 0

        return df

    # ------------------------------------------------------------------
    # 仓位计算模型
    # ------------------------------------------------------------------
    def calculate_position_size(
        self,
        available_cash: float,
        price: float,
        method: str = "fixed_ratio",
        atr: float = None,
        win_rate: float = None,
        avg_win: float = None,
        avg_loss: float = None,
    ) -> int:
        """
        计算开仓股数。

        参数
        ----
        available_cash : 可用现金
        price          : 买入价格
        method         : 仓位模型
            "fixed_ratio"  : 固定比例（默认，使用 max_position_ratio）
            "atr_volatility": ATR 波动率仓位（需传 atr）
            "kelly"        : Kelly 公式（需传 win_rate/avg_win/avg_loss）
        atr            : ATR 值（method="atr_volatility" 时必填）
        win_rate       : 胜率小数（method="kelly" 时必填）
        avg_win        : 平均盈利（method="kelly" 时必填）
        avg_loss       : 平均亏损（绝对值，method="kelly" 时必填）

        返回
        ----
        int  : 建议买入股数（已对齐最小手数）
        """
        if price <= 0:
            return 0

        if method == "fixed_ratio":
            max_invest = available_cash * self.max_position_ratio
            shares = int(max_invest / price / self.min_lot_size) * self.min_lot_size

        elif method == "atr_volatility":
            if atr is None or atr <= 0:
                logger.warning("[RiskManager] ATR 未提供或无效，退回固定比例模式")
                return self.calculate_position_size(available_cash, price, "fixed_ratio")
            # 单笔风险金额 = 总资金 × |stop_loss_pct|
            risk_amount = self.initial_capital * abs(self.stop_loss_pct)
            # ATR 止损：以 2*ATR 为止损距离
            atr_stop_dist = 2 * atr
            shares = int(risk_amount / atr_stop_dist / self.min_lot_size) * self.min_lot_size
            # 不超过可用资金的最大比例
            max_shares = int(available_cash * self.max_position_ratio / price / self.min_lot_size) * self.min_lot_size
            shares = min(shares, max_shares)

        elif method == "kelly":
            if None in (win_rate, avg_win, avg_loss) or avg_loss == 0:
                logger.warning("[RiskManager] Kelly 参数不完整，退回固定比例模式")
                return self.calculate_position_size(available_cash, price, "fixed_ratio")
            # Kelly: f = W/L - (1-W)
            b = avg_win / avg_loss  # 盈亏比
            kelly_f = win_rate - (1 - win_rate) / b
            kelly_f = max(0.0, min(kelly_f, 0.25))  # 限制在 [0, 25%]，防止过度杠杆
            max_invest = available_cash * kelly_f
            shares = int(max_invest / price / self.min_lot_size) * self.min_lot_size

        else:
            raise ValueError(f"不支持的仓位模型: {method}")

        return max(0, shares)

    # ------------------------------------------------------------------
    # 止损价 / 止盈价计算
    # ------------------------------------------------------------------
    def get_stop_loss_price(self, entry_price: float, atr: float = None) -> float:
        """
        计算止损价。
        若提供 ATR，则使用 ATR 动态止损（entry - 2*ATR）；
        否则使用固定比例止损。
        """
        if atr and atr > 0:
            return max(entry_price * (1 + self.stop_loss_pct),
                       entry_price - 2 * atr)
        return entry_price * (1 + self.stop_loss_pct)

    def get_take_profit_price(self, entry_price: float) -> float:
        """计算止盈价"""
        return entry_price * (1 + self.take_profit_pct)

    # ------------------------------------------------------------------
    # 实时风控状态检查（实盘使用）
    # ------------------------------------------------------------------
    def check_risk_status(
        self,
        current_equity: float,
        peak_equity: float,
        consec_losses: int,
    ) -> dict:
        """
        检查当前风控状态，返回风控建议。

        返回
        ----
        dict：
            can_trade        : bool   是否允许继续交易
            halt_reason      : str    熔断原因（空字符串 = 正常）
            drawdown_pct     : float  当前回撤百分比
            consec_losses    : int    当前连续亏损次数
        """
        drawdown = (current_equity - peak_equity) / peak_equity if peak_equity > 0 else 0

        halt_reason = ""
        can_trade   = True

        if drawdown <= self.max_drawdown_limit:
            halt_reason = f"总回撤 {drawdown:.2%} 超过限制 {self.max_drawdown_limit:.2%}"
            can_trade   = False

        if consec_losses >= self.max_consec_losses:
            halt_reason += f" | 连续亏损 {consec_losses} 次超过限制"
            can_trade    = False

        return {
            "can_trade":     can_trade,
            "halt_reason":   halt_reason.strip(" |"),
            "drawdown_pct":  round(drawdown * 100, 2),
            "consec_losses": consec_losses,
        }
