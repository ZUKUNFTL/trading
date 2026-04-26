# strategy 包初始化
from .base_strategy import BaseStrategy
from .ma_strategy import MAStrategy
from .dual_ma_strategy import DualMAStrategy
from .momentum_strategy import MomentumStrategy
from .mean_reversion_strategy import MeanReversionStrategy
from .grid_strategy import GridStrategy
from .contrarian_strategy import ContrarianStrategy

# 策略注册表 —— 通过名称动态获取策略类
STRATEGY_REGISTRY = {
    "ma":             MAStrategy,
    "dual_ma":        DualMAStrategy,
    "momentum":       MomentumStrategy,
    "mean_reversion": MeanReversionStrategy,
    "grid":           GridStrategy,
    "contrarian":     ContrarianStrategy,
}

__all__ = [
    "BaseStrategy",
    "MAStrategy",
    "DualMAStrategy",
    "MomentumStrategy",
    "MeanReversionStrategy",
    "GridStrategy",
    "ContrarianStrategy",
    "STRATEGY_REGISTRY",
]
