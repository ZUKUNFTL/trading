# =============================================================================
# strategy/grid_strategy.py —— 网格交易策略
#
# 逻辑：
#   以基准价为中心，上下各划分 grid_num/2 条网格线。
#   价格下跌到某网格时买入 1 份；价格上涨到某网格时卖出 1 份。
#   适合震荡行情，趋势行情中效果较差。
#
# 参数调优：
#   grid_num    : 网格数量，越多每格利润越小但交易越频繁（8-20）
#   price_range : 网格总价格区间比例（如 0.20 = ±10%）
#   base_price  : 网格中心价（None 则自动取第一根 K 线收盘价）
# =============================================================================

import pandas as pd
import numpy as np
from .base_strategy import BaseStrategy


class GridStrategy(BaseStrategy):
    """
    网格交易策略（Grid Trading）。

    配置示例（config.py）：
        "grid": {
            "grid_num":    10,
            "price_range": 0.20,
            "base_price":  None,
        }
    """

    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        """
        生成网格交易信号。

        实现思路：
          1. 以 base_price 为中心，构造 grid_num+1 条价格线
          2. 记录上一根 K 线收盘价所在网格层级
          3. 若当前收盘价跌入更低网格 → 买入；涨入更高网格 → 卖出
        """
        grid_num    = self.params.get("grid_num",    10)
        price_range = self.params.get("price_range", 0.20)
        base_price  = self.params.get("base_price",  None)

        df = df.copy()
        df["signal"] = 0

        # 确定基准价
        if base_price is None or pd.isna(base_price):
            base_price = df["close"].iloc[0]

        # 构造网格价格线（等差）
        half_range = base_price * price_range / 2
        grid_levels = np.linspace(
            base_price - half_range,
            base_price + half_range,
            grid_num + 1,
        )

        def price_to_grid(price: float) -> int:
            """将价格映射到网格层级（0 = 最低，grid_num = 最高）"""
            if price <= grid_levels[0]:
                return 0
            if price >= grid_levels[-1]:
                return grid_num
            # searchsorted 使用已排好序的 grid_levels
            return int(np.searchsorted(grid_levels, price, side="right")) - 1

        signals = []
        prev_grid_level = price_to_grid(df["close"].iloc[0])

        for i in range(1, len(df)):
            curr_price      = df["close"].iloc[i]
            curr_grid_level = price_to_grid(curr_price)

            if curr_grid_level < prev_grid_level:
                # 价格下移到更低网格 → 买入信号
                signals.append(1)
            elif curr_grid_level > prev_grid_level:
                # 价格上移到更高网格 → 卖出信号
                signals.append(-1)
            else:
                signals.append(0)

            prev_grid_level = curr_grid_level

        # 第一行无信号
        df["signal"] = [0] + signals
        return df
