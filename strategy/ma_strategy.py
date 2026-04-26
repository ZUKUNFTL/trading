# =============================================================================
# strategy/ma_strategy.py —— 单均线策略
#
# 逻辑：
#   买入：收盘价上穿 N 日均线
#   卖出：收盘价下穿 N 日均线
#
# 参数调优：
#   period    : 均线周期，短期（5-10）更敏感但噪声大；长期（50-200）更稳定但滞后
#   buy_above : True = 上穿买入（趋势跟踪），False = 下穿买入（逆势）
# =============================================================================

import pandas as pd
from .base_strategy import BaseStrategy


class MAStrategy(BaseStrategy):
    """
    单均线策略（Moving Average Crossover with Price）。

    配置示例（config.py）：
        "ma": {
            "period":    20,
            "buy_above": True,
        }
    """

    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        """生成单均线策略信号"""
        period    = self.params.get("period", 20)
        buy_above = self.params.get("buy_above", True)
        ma_col    = f"ma{period}"

        # 若因子不存在则临时计算
        if ma_col not in df.columns:
            df[ma_col] = df["close"].rolling(window=period, min_periods=period).mean()

        df = df.copy()
        df["signal"] = 0

        close = df["close"]
        ma    = df[ma_col]

        if buy_above:
            # 价格上穿均线 → 买入
            buy_signal  = self._crossover(close, ma)
            # 价格下穿均线 → 卖出
            sell_signal = self._crossunder(close, ma)
        else:
            # 价格下穿均线 → 买入（逆势）
            buy_signal  = self._crossunder(close, ma)
            # 价格上穿均线 → 卖出
            sell_signal = self._crossover(close, ma)

        df.loc[buy_signal,  "signal"] = 1
        df.loc[sell_signal, "signal"] = -1

        return df
