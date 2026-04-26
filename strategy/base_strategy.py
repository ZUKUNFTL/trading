# =============================================================================
# strategy/base_strategy.py —— 策略抽象基类
#
# 所有策略必须继承本类并实现 generate_signals() 方法。
#
# 信号约定（signal 列）：
#   +1  -> 买入信号（做多开仓）
#   -1  -> 卖出信号（平多 / 做空）
#    0  -> 无操作
#
# 注意：generate_signals() 内部严禁使用未来数据（不得使用 shift(-n) 等前瞻）
# =============================================================================

from abc import ABC, abstractmethod
import pandas as pd
import logging

logger = logging.getLogger(__name__)


class BaseStrategy(ABC):
    """
    量化策略抽象基类。

    子类只需实现 generate_signals(df) 即可，回测引擎负责执行。
    """

    def __init__(self, strategy_params: dict):
        """
        参数
        ----
        strategy_params : dict
            对应 config.py 中该策略的参数子字典
        """
        self.params = strategy_params
        self.name   = self.__class__.__name__

    @abstractmethod
    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        """
        生成交易信号。

        参数
        ----
        df : pd.DataFrame
            含有 OHLCV 及各因子列的完整 DataFrame

        返回
        ----
        pd.DataFrame，在原 df 基础上新增 "signal" 列（值：-1 / 0 / +1）
        """
        raise NotImplementedError

    # ------------------------------------------------------------------
    # 辅助工具方法（子类可直接使用）
    # ------------------------------------------------------------------
    @staticmethod
    def _crossover(fast: pd.Series, slow: pd.Series) -> pd.Series:
        """
        检测上穿（金叉）：fast 从下方穿越 slow。
        返回 bool Series，True 表示当日发生上穿。
        """
        return (fast.shift(1) < slow.shift(1)) & (fast >= slow)

    @staticmethod
    def _crossunder(fast: pd.Series, slow: pd.Series) -> pd.Series:
        """
        检测下穿（死叉）：fast 从上方穿越 slow。
        返回 bool Series，True 表示当日发生下穿。
        """
        return (fast.shift(1) > slow.shift(1)) & (fast <= slow)

    @staticmethod
    def _validate_columns(df: pd.DataFrame, required: list):
        """检查 DataFrame 是否包含所需列"""
        missing = [c for c in required if c not in df.columns]
        if missing:
            raise KeyError(
                f"策略所需列 {missing} 不存在于 DataFrame 中！"
                f"请先调用 DataCleaner.add_all_factors()。"
            )

    def __repr__(self):
        return f"{self.name}(params={self.params})"
