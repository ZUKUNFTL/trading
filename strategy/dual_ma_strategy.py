# =============================================================================
# strategy/dual_ma_strategy.py —— 双均线策略（金叉死叉）
#
# 逻辑：
#   买入（金叉）：快均线从下方穿越慢均线
#   卖出（死叉）：快均线从上方穿越慢均线
#
# 参数调优：
#   fast_period : 快线周期，5-15 常见。越小越灵敏，换手率高
#   slow_period : 慢线周期，20-60 常见。越大越稳定，滞后性强
#   经典组合：(5,20), (10,30), (20,60), (50,200) —— 越长周期越稳健
# =============================================================================

import pandas as pd
from .base_strategy import BaseStrategy


class DualMAStrategy(BaseStrategy):
    """
    双均线策略（Dual Moving Average Crossover）。

    配置示例（config.py）：
        "dual_ma": {
            "fast_period": 10,
            "slow_period": 30,
        }
    """

    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        """生成双均线金叉/死叉信号"""
        fast_period = self.params.get("fast_period", 10)
        slow_period = self.params.get("slow_period", 30)

        fast_col = f"ma{fast_period}"
        slow_col = f"ma{slow_period}"

        df = df.copy()

        # 若均线因子不存在则临时计算
        if fast_col not in df.columns:
            df[fast_col] = df["close"].rolling(window=fast_period, min_periods=fast_period).mean()
        if slow_col not in df.columns:
            df[slow_col] = df["close"].rolling(window=slow_period, min_periods=slow_period).mean()

        df["signal"] = 0

        fast_ma = df[fast_col]
        slow_ma = df[slow_col]

        # 金叉：快线从下方穿越慢线 → 买入
        golden_cross = self._crossover(fast_ma, slow_ma)
        # 死叉：快线从上方穿越慢线 → 卖出
        death_cross  = self._crossunder(fast_ma, slow_ma)

        df.loc[golden_cross, "signal"] = 1
        df.loc[death_cross,  "signal"] = -1

        return df
