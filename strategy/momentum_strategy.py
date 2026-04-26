# =============================================================================
# strategy/momentum_strategy.py —— 动量策略
#
# 逻辑：
#   买入：过去 lookback 天收益率 > threshold（正动量）
#   持有 hold_days 天后强制平仓（时间止盈）
#
# 参数调优：
#   lookback  : 动量回望窗口，5-252 日均有应用
#   hold_days : 持有天数，5-20 适用于中短期动量
#   threshold : 最低动量阈值，过滤低效信号（建议 0.01-0.05）
# =============================================================================

import pandas as pd
import numpy as np
from .base_strategy import BaseStrategy


class MomentumStrategy(BaseStrategy):
    """
    时间序列动量策略（Time-Series Momentum）。

    配置示例（config.py）：
        "momentum": {
            "lookback":  20,
            "hold_days": 5,
            "threshold": 0.02,
        }
    """

    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        """
        生成动量策略信号。

        信号逻辑：
          - 计算过去 lookback 日的收益率
          - 收益率 > threshold → 买入信号（+1）
          - 持仓满 hold_days 天 → 平仓信号（-1）
          - 收益率 < -threshold → 做空/出场信号（-1）（如允许做空）
        """
        lookback  = self.params.get("lookback",  20)
        hold_days = self.params.get("hold_days",  5)
        threshold = self.params.get("threshold",  0.02)

        df = df.copy()
        df["signal"] = 0

        # 动量：lookback 日前收益，使用 shift(1) 避免当日收盘前瞻
        # pct_change(lookback) 已是历史数据，再 shift(1) 确保 T 日信号用 T-1 收盘计算
        mom_col = f"momentum{lookback}"
        if mom_col not in df.columns:
            df[mom_col] = df["close"].pct_change(lookback)

        # 用前一日的动量值产生当日信号（shift 避免前瞻）
        prev_mom = df[mom_col].shift(1)

        buy_condition = prev_mom > threshold
        df.loc[buy_condition, "signal"] = 1

        # 简单时间退出：持有满 hold_days 后平仓
        # 通过检测信号间距实现：在买入信号后的第 hold_days 天放置卖出信号
        signals = df["signal"].copy()
        buy_indices = df.index[signals == 1].tolist()

        for buy_idx in buy_indices:
            loc = df.index.get_loc(buy_idx)
            exit_loc = loc + hold_days
            if exit_loc < len(df):
                exit_idx = df.index[exit_loc]
                # 仅在该位置没有新买入信号时才设置卖出
                if df.at[exit_idx, "signal"] != 1:
                    df.at[exit_idx, "signal"] = -1

        return df
