# =============================================================================
# data/data_cleaner.py —— 数据清洗 & 因子计算模块
#
# 职责：
#   1. 数据质量检查（缺失、异常值、重复）
#   2. 标准化预处理（前向填充、去极值）
#   3. 技术指标 / 因子计算（均线、布林带、RSI、MACD、ATR 等）
#   4. 自定义因子扩展接口
#
# 所有计算严格只用历史数据（shift），杜绝未来函数。
# =============================================================================

import logging
import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)


class DataCleaner:
    """
    数据清洗与因子工厂类。

    使用方式示例：
        cleaner = DataCleaner(df)
        df_clean = cleaner.clean()
        df_clean = cleaner.add_all_factors()
    """

    def __init__(self, df: pd.DataFrame):
        """
        参数
        ----
        df : pd.DataFrame
            原始 OHLCV 数据，列需包含 open/high/low/close/volume
        """
        self.df = df.copy()

    # ------------------------------------------------------------------
    # 数据清洗
    # ------------------------------------------------------------------
    def clean(self) -> pd.DataFrame:
        """
        执行完整数据清洗流程，返回清洗后的 DataFrame。

        流程：
          1. 列名标准化
          2. 删除全 NaN 行
          3. 前向填充少量缺失（连续缺失 > 5 天的行警告）
          4. 去除重复时间戳
          5. 按时间升序排列
          6. 异常价格过滤（0 值或负值）
        """
        df = self.df.copy()

        # 1. 列名统一小写
        df.columns = [c.lower().strip() for c in df.columns]

        required_cols = {"open", "high", "low", "close", "volume"}
        missing_cols = required_cols - set(df.columns)
        if missing_cols:
            raise ValueError(f"数据缺少必要列：{missing_cols}")

        # 2. 去除所有价格列全为 NaN 的行
        df = df.dropna(subset=["open", "high", "low", "close"], how="all")

        # 3. 按时间升序
        df = df.sort_index()

        # 4. 去重（保留最后一条）
        dup_count = df.index.duplicated().sum()
        if dup_count > 0:
            logger.warning(f"[DataCleaner] 发现 {dup_count} 条重复时间戳，已去重")
            df = df[~df.index.duplicated(keep="last")]

        # 5. 前向填充（最多填充 5 个交易日）
        nan_count = df[["open", "high", "low", "close"]].isna().sum().sum()
        if nan_count > 0:
            logger.warning(f"[DataCleaner] 发现 {nan_count} 个缺失值，前向填充处理")
            df = df.fillna(method="ffill", limit=5)
            df = df.dropna(subset=["close"])  # 仍有缺失则删除

        # 6. 过滤异常价格
        invalid_mask = (df["close"] <= 0) | (df["open"] <= 0) | (df["high"] <= 0) | (df["low"] <= 0)
        if invalid_mask.sum() > 0:
            logger.warning(f"[DataCleaner] 过滤 {invalid_mask.sum()} 行异常价格（≤0）")
            df = df[~invalid_mask]

        # 7. 成交量缺失填 0
        df["volume"] = df["volume"].fillna(0)

        logger.info(f"[DataCleaner] 数据清洗完成，有效数据 {len(df)} 条，"
                    f"时间范围: {df.index[0].date()} ~ {df.index[-1].date()}")
        self.df = df
        return df

    # ------------------------------------------------------------------
    # 一键添加所有常用因子
    # ------------------------------------------------------------------
    def add_all_factors(self) -> pd.DataFrame:
        """
        计算并添加所有常用技术指标因子。
        调用顺序：clean() → add_all_factors()

        返回带有因子列的完整 DataFrame（原地修改 + 返回）。
        """
        df = self.df.copy()

        # ---- 均线族 ----
        for period in [5, 10, 20, 30, 60, 120]:
            df[f"ma{period}"] = self._sma(df["close"], period)

        # ---- 指数移动平均 ----
        for period in [12, 26]:
            df[f"ema{period}"] = self._ema(df["close"], period)

        # ---- MACD（避免未来数据：均使用历史计算，无前瞻）----
        df["macd"], df["macd_signal"], df["macd_hist"] = self._macd(
            df["close"], fast=12, slow=26, signal=9
        )

        # ---- RSI ----
        df["rsi14"] = self._rsi(df["close"], period=14)

        # ---- 布林带 ----
        df["boll_mid"], df["boll_upper"], df["boll_lower"] = self._bollinger(
            df["close"], period=20, std_dev=2.0
        )

        # ---- Z-score（用于均值回归策略）----
        df["zscore20"] = self._zscore(df["close"], window=20)

        # ---- ATR（真实波动幅度，用于止损设置）----
        df["atr14"] = self._atr(df["high"], df["low"], df["close"], period=14)

        # ---- 动量因子 ----
        df["momentum5"]  = df["close"].pct_change(5)
        df["momentum20"] = df["close"].pct_change(20)

        # ---- 成交量变化率 ----
        df["vol_ratio5"] = df["volume"] / df["volume"].rolling(5).mean()

        # ---- 日收益率 ----
        df["daily_return"] = df["close"].pct_change()

        logger.info(f"[DataCleaner] 因子计算完成，新增 {len(df.columns)} 列")
        self.df = df
        return df

    # ------------------------------------------------------------------
    # 自定义因子扩展接口
    # ------------------------------------------------------------------
    def add_custom_factor(self, factor_name: str, factor_series: pd.Series) -> pd.DataFrame:
        """
        添加自定义因子。

        参数
        ----
        factor_name   : 因子列名（字符串）
        factor_series : 与 df 同索引的 pd.Series

        示例
        ----
        cleaner.add_custom_factor("my_factor", my_series)
        """
        if len(factor_series) != len(self.df):
            raise ValueError("自定义因子长度与数据不匹配！")
        self.df[factor_name] = factor_series.values
        return self.df

    # ------------------------------------------------------------------
    # 私有因子计算方法（均严格使用历史窗口，无前瞻数据）
    # ------------------------------------------------------------------
    @staticmethod
    def _sma(series: pd.Series, period: int) -> pd.Series:
        """简单移动平均（Simple Moving Average）"""
        return series.rolling(window=period, min_periods=period).mean()

    @staticmethod
    def _ema(series: pd.Series, period: int) -> pd.Series:
        """指数移动平均（Exponential Moving Average）"""
        return series.ewm(span=period, adjust=False).mean()

    @staticmethod
    def _macd(
        series: pd.Series,
        fast: int = 12,
        slow: int = 26,
        signal: int = 9,
    ):
        """
        MACD 指标。
        返回：(macd_line, signal_line, histogram)
        """
        ema_fast   = series.ewm(span=fast, adjust=False).mean()
        ema_slow   = series.ewm(span=slow, adjust=False).mean()
        macd_line  = ema_fast - ema_slow
        signal_line = macd_line.ewm(span=signal, adjust=False).mean()
        histogram  = macd_line - signal_line
        return macd_line, signal_line, histogram

    @staticmethod
    def _rsi(series: pd.Series, period: int = 14) -> pd.Series:
        """
        相对强弱指标（RSI）。
        使用 Wilder 平滑，严格基于历史数据。
        """
        delta  = series.diff()
        gain   = delta.clip(lower=0)
        loss   = (-delta).clip(lower=0)
        avg_gain = gain.ewm(com=period - 1, adjust=False).mean()
        avg_loss = loss.ewm(com=period - 1, adjust=False).mean()
        rs  = avg_gain / avg_loss.replace(0, np.nan)
        rsi = 100 - (100 / (1 + rs))
        return rsi

    @staticmethod
    def _bollinger(
        series: pd.Series,
        period: int = 20,
        std_dev: float = 2.0,
    ):
        """
        布林带（Bollinger Bands）。
        返回：(mid, upper, lower)
        """
        mid   = series.rolling(window=period, min_periods=period).mean()
        std   = series.rolling(window=period, min_periods=period).std()
        upper = mid + std_dev * std
        lower = mid - std_dev * std
        return mid, upper, lower

    @staticmethod
    def _zscore(series: pd.Series, window: int = 20) -> pd.Series:
        """
        滚动 Z-score，用于均值回归判断。
        Z = (price - mean) / std
        """
        rolling_mean = series.rolling(window=window, min_periods=window).mean()
        rolling_std  = series.rolling(window=window, min_periods=window).std()
        return (series - rolling_mean) / rolling_std.replace(0, np.nan)

    @staticmethod
    def _atr(
        high: pd.Series,
        low: pd.Series,
        close: pd.Series,
        period: int = 14,
    ) -> pd.Series:
        """
        平均真实波动幅度（ATR）。
        True Range = max(H-L, |H-prev_C|, |L-prev_C|)
        """
        prev_close = close.shift(1)
        tr = pd.concat([
            high - low,
            (high - prev_close).abs(),
            (low  - prev_close).abs(),
        ], axis=1).max(axis=1)
        return tr.ewm(com=period - 1, adjust=False).mean()
