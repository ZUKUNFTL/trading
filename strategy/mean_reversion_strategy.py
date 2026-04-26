# =============================================================================
# strategy/mean_reversion_strategy.py —— 均值回归策略
#
# 逻辑：基于 Z-score 衡量价格对均值的偏离程度
#   买入：Z-score < z_entry（价格严重低估，回归预期上涨）
#   平仓：Z-score > z_exit（价格回归均值）
#   止损：Z-score < z_stop（价格继续偏离，止损离场）
#
# 参数调优：
#   window  : 均值计算窗口，10-30 日为短期，60+ 为中长期
#   z_entry : 入场 Z-score，通常 -1.5 ~ -2.5，越负越保守
#   z_exit  : 出场 Z-score，通常 0 ~ 0.5（回归均值附近）
#   z_stop  : 止损 Z-score，通常 -3 ~ -4（防止均值失效场景）
# =============================================================================

import pandas as pd
from .base_strategy import BaseStrategy


class MeanReversionStrategy(BaseStrategy):
    """
    均值回归策略（Mean Reversion / Bollinger Band Reversion）。

    配置示例（config.py）：
        "mean_reversion": {
            "window":   20,
            "z_entry": -2.0,
            "z_exit":   0.0,
        }
    """

    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        """生成均值回归策略信号"""
        window  = self.params.get("window",  20)
        z_entry = self.params.get("z_entry", -2.0)
        z_exit  = self.params.get("z_exit",   0.0)
        z_stop  = self.params.get("z_stop",  -3.5)  # 追加止损参数

        df = df.copy()
        df["signal"] = 0

        # Z-score 计算（使用历史窗口，无前瞻）
        zscore_col = f"zscore{window}"
        if zscore_col not in df.columns:
            rolling_mean = df["close"].rolling(window=window, min_periods=window).mean()
            rolling_std  = df["close"].rolling(window=window, min_periods=window).std()
            df[zscore_col] = (df["close"] - rolling_mean) / rolling_std.replace(0, float("nan"))

        # 用前一日 Z-score 产生今日信号（严格避免前瞻）
        prev_z = df[zscore_col].shift(1)

        # 买入条件：Z-score 触及超低值
        buy_condition  = prev_z <= z_entry

        # 平仓条件：Z-score 回归或触及止损
        close_condition = (prev_z >= z_exit) | (prev_z <= z_stop)

        df.loc[buy_condition,   "signal"] = 1
        df.loc[close_condition, "signal"] = -1

        # 同一天若既有买入又有平仓（参数冲突），平仓优先
        conflict = buy_condition & close_condition
        df.loc[conflict, "signal"] = -1

        return df
