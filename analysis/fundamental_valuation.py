# =============================================================================
# analysis/fundamental_valuation.py —— 基本面估值 + 宏观事件分析模块
#
# 核心逻辑（三层模型）：
#
# 层1 ─ 宏观事件扰动分析
#   统计历史降息 / 大选 / 财报日前后的平均涨跌幅，
#   量化每类催化剂的「价格弹性」，判断当前是否处于有利催化时间窗口。
#
# 层2 ─ 成长股折现估值（双模式：growth / analyst）
#   growth  模式：保守增速定价 → 匹配PE区间 → 未来EPS → 折现内在价值
#     保守增速 = 原始增速 × 0.7；PE区间按保守增速分三档自动匹配
#     内在价值 = 未来EPS × 合理PE ÷ (1 + 折现率)
#   analyst 模式：分析师目标价直接折现
#     内在价值 = 分析师目标价 ÷ (1 + 折现率)
#
# 层3 ─ 安全边际判断
#   安全边际 = 1 − 当前价 ÷ 内在价值
#   > 20%  → 低估，进入买入区间
#   0~20%  → 合理，观望
#   < 0    → 高估，谨慎
# =============================================================================

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Optional

import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# 内置历史宏观事件表
# ---------------------------------------------------------------------------
# 格式：(日期字符串, 事件类型, 简述)
# 若需扩充，在此列表追加即可；事件类型用于分组统计。
MACRO_EVENTS: list[tuple[str, str, str]] = [
    # ── 美联储 FOMC 降息 ──────────────────────────────────────────────
    ("2019-07-31", "fed_cut",      "降息25bp → 2.25%"),
    ("2019-09-18", "fed_cut",      "降息25bp → 2.00%"),
    ("2019-10-30", "fed_cut",      "降息25bp → 1.75%"),
    ("2020-03-03", "fed_cut",      "紧急降息50bp → 1.25%（新冠）"),
    ("2020-03-15", "fed_cut",      "紧急降息100bp → 0.25%（新冠）"),
    ("2024-09-18", "fed_cut",      "降息50bp → 4.75%（开启降息周期）"),
    ("2024-11-07", "fed_cut",      "降息25bp → 4.50%"),
    ("2024-12-18", "fed_cut",      "降息25bp → 4.25%"),
    # ── 美联储 FOMC 加息 ──────────────────────────────────────────────
    ("2022-03-16", "fed_hike",     "加息25bp → 0.50%（启动加息周期）"),
    ("2022-05-04", "fed_hike",     "加息50bp → 1.00%"),
    ("2022-06-15", "fed_hike",     "加息75bp → 1.75%"),
    ("2022-07-27", "fed_hike",     "加息75bp → 2.50%"),
    ("2022-09-21", "fed_hike",     "加息75bp → 3.25%"),
    ("2022-11-02", "fed_hike",     "加息75bp → 4.00%"),
    ("2022-12-14", "fed_hike",     "加息50bp → 4.50%"),
    ("2023-02-01", "fed_hike",     "加息25bp → 4.75%"),
    ("2023-03-22", "fed_hike",     "加息25bp → 5.00%"),
    ("2023-05-03", "fed_hike",     "加息25bp → 5.25%（末次加息）"),
    # ── 美国大选 ─────────────────────────────────────────────────────
    ("2020-11-03", "us_election",  "2020大选（拜登胜）"),
    ("2022-11-08", "us_election",  "2022中期选举"),
    ("2024-11-05", "us_election",  "2024大选（特朗普胜）"),
    # ── 重大地缘 / 黑天鹅 ────────────────────────────────────────────
    ("2022-02-24", "geopolitical", "俄乌战争爆发"),
    ("2023-03-10", "geopolitical", "硅谷银行SVB倒闭"),
    ("2023-10-07", "geopolitical", "以哈冲突爆发"),
    ("2025-01-20", "geopolitical", "特朗普就职/关税政策冲击"),
]


# ---------------------------------------------------------------------------
# 辅助：构建 yfinance 兼容 Session（curl_cffi 优先，fallback requests）
# ---------------------------------------------------------------------------
def _build_session(proxy_url: str = ""):
    """
    构建 yfinance 兼容 Session。
    yfinance ≥ 0.2.x 要求 curl_cffi Session；若未安装则降级为 requests。
    """
    try:
        from curl_cffi.requests import Session as CurlSession
        session = CurlSession(impersonate="chrome")
        if proxy_url:
            session.proxies = {"http": proxy_url, "https": proxy_url}
        return session
    except ImportError:
        pass

    import requests
    session = requests.Session()
    session.headers.update({
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0.0.0 Safari/537.36"
        )
    })
    if proxy_url:
        session.proxies = {"http": proxy_url, "https": proxy_url}
    return session


# ---------------------------------------------------------------------------
# 辅助：获取 yfinance Ticker（含代理配置）
# ---------------------------------------------------------------------------
def _get_ticker(symbol: str, proxy: str = ""):
    """返回配置了 curl_cffi session 的 yfinance Ticker 对象。"""
    try:
        import yfinance as yf
    except ImportError as exc:
        raise ImportError("请先安装 yfinance: pip install yfinance") from exc

    session = _build_session(proxy)
    return yf.Ticker(symbol, session=session)


# ---------------------------------------------------------------------------
# 主类
# ---------------------------------------------------------------------------
class FundamentalValuator:
    """
    基本面估值 + 宏观事件分析器。

    Parameters
    ----------
    symbol      : str   目标股票代码，如 "NVDA"
    proxy       : str   HTTP 代理地址，如 "http://127.0.0.1:7890"；空字符串表示直连
    years_forward : float  未来折现年数（默认 1 年）
    discount_rate : float  年化折现率（默认 10%，即市场要求回报率）
    margin_of_safety : float  安全边际阈值（默认 20%）
    """

    def __init__(
        self,
        symbol: str,
        proxy: str = "",
        years_forward: float = 1.0,
        discount_rate: float = 0.10,
        margin_of_safety: float = 0.20,
        as_of_date: Optional[str] = None,
    ):
        self.symbol           = symbol.upper()
        self.proxy            = proxy.strip()
        self.years_forward    = years_forward
        self.discount_rate    = discount_rate
        self.margin_of_safety = margin_of_safety
        # 历史回测日期：非 None 时以该日期的收盘价作为「当前价格」，
        # 历史行情数据也只使用该日期之前的数据。
        # 注意：EPS / 增速等基本面数据仍来自 yfinance 当前值，
        # 建议配合 --eps / --growth 手动传入对应时点的数据。
        self.as_of_date = (
            pd.Timestamp(as_of_date) if as_of_date else None
        )

        self._ticker          = None  # 懒加载
        self._info            = None
        self._info_fetched    = False
        self._history         = None  # 近 5 年日线
        self._history_fetched = False

    # ------------------------------------------------------------------
    # 数据拉取
    # ------------------------------------------------------------------
    def _get_ticker(self):
        if self._ticker is None:
            self._ticker = _get_ticker(self.symbol, self.proxy)
        return self._ticker

    def _get_info(self) -> dict:
        """
        拉取 ticker.info，指数退避重试（5s/10s/20s）。
        若仍失败则降级为 fast_info；fast_info 也失败则从本地 parquet 缓存补充 currentPrice。

        与 DataFetcher 保持一致：同时设置 HTTP_PROXY/HTTPS_PROXY 环境变量（双轨代理），
        确保 yfinance 内部的 crumb/timezone 请求也能走代理，避免被 Yahoo 识别限流。
        """
        if not self._info_fetched:
            self._info_fetched = True
            import time, os

            # ── 双轨代理：Session 级 + 环境变量级（参考 DataFetcher）──────
            proxy_url = self.proxy.strip() if self.proxy else None
            _old_http  = os.environ.get("HTTP_PROXY")
            _old_https = os.environ.get("HTTPS_PROXY")
            if proxy_url:
                os.environ["HTTP_PROXY"]  = proxy_url
                os.environ["HTTPS_PROXY"] = proxy_url

            def _restore_proxy():
                if _old_http is None:
                    os.environ.pop("HTTP_PROXY",  None)
                else:
                    os.environ["HTTP_PROXY"]  = _old_http
                if _old_https is None:
                    os.environ.pop("HTTPS_PROXY", None)
                else:
                    os.environ["HTTPS_PROXY"] = _old_https

            try:
                # ── 第一层：ticker.info（指数退避 5/10/20 秒）────────────
                base_wait = 5
                for attempt in range(3):
                    try:
                        raw = self._get_ticker().info or {}
                        if raw:
                            self._info = raw
                            break
                    except Exception as e:
                        wait = base_wait * (2 ** attempt)
                        if attempt < 2:
                            logger.info("ticker.info 第%d次失败，%ds后重试: %s",
                                        attempt + 1, wait, e)
                            time.sleep(wait)
                        else:
                            logger.warning("拉取 ticker.info 失败: %s", e)

                # ── 第二层：fast_info ─────────────────────────────────────
                if not self._info:
                    try:
                        fi = self._get_ticker().fast_info
                        self._info = {
                            "currentPrice":       getattr(fi, "last_price",  None),
                            "regularMarketPrice": getattr(fi, "last_price",  None),
                            "marketCap":          getattr(fi, "market_cap",  None),
                            "trailingPE":         getattr(fi, "p_e_ratio",   None),
                            "fiftyTwoWeekHigh":   getattr(fi, "year_high",   None),
                            "fiftyTwoWeekLow":    getattr(fi, "year_low",    None),
                        }
                        logger.info("降级使用 fast_info")
                    except Exception as e2:
                        logger.warning("fast_info 也失败: %s", e2)
                        self._info = {}

                # ── 第三层：从本地 parquet 缓存补充 currentPrice ──────────
                if not self._info.get("currentPrice"):
                    try:
                        hist = self._get_history()
                        if not hist.empty and "close" in hist.columns:
                            px = float(hist["close"].iloc[-1])
                            self._info["currentPrice"]       = px
                            self._info["regularMarketPrice"] = px
                            logger.info("currentPrice 兜底：来自本地缓存 %.4f", px)
                    except Exception as e3:
                        logger.warning("缓存补充 currentPrice 失败: %s", e3)
            finally:
                _restore_proxy()

        return self._info or {}

    def _get_history(self, period: str = "5y") -> pd.DataFrame:
        """
        获取日线历史行情，列名标准化为小写。
        优先从 DataFetcher 本地缓存读取，避免重复打 Yahoo 限流。
        """
        if not self._history_fetched:
            self._history_fetched = True
            df = pd.DataFrame()

            # ── 优先：DataFetcher（本地 parquet 缓存）──────────────────
            try:
                import sys, os
                _root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
                if _root not in sys.path:
                    sys.path.insert(0, _root)
                from data.data_fetcher import DataFetcher
                from config import DATA_CONFIG
                _years = {"1y": 1, "2y": 2, "3y": 3, "5y": 5, "6y": 6, "7y": 7, "8y": 8, "9y": 9, "10y": 10}
                _n = _years.get(period, 5)
                # as_of_date 模式：start 从 as_of_date 往前一个月，确保取到该日数据
                if self.as_of_date is not None:
                    _start = (self.as_of_date - pd.DateOffset(months=1)).strftime("%Y-%m-%d")
                else:
                    _start = (
                        pd.Timestamp.today() - pd.DateOffset(years=_n)
                    ).strftime("%Y-%m-%d")
                _end = pd.Timestamp.today().strftime("%Y-%m-%d")
                fetcher = DataFetcher(DATA_CONFIG)
                df = fetcher.fetch(self.symbol, _start, _end, interval="1d", market="us")
                logger.info("历史行情来自 DataFetcher 缓存，共 %d 行", len(df))
            except Exception as e:
                logger.info("DataFetcher 读取失败，改用 yfinance 直拉: %s", e)

            # ── 备用：yf.download ──────────────────────────────────────
            if df is None or df.empty:
                import yfinance as yf
                import time
                session = _build_session(self.proxy)
                # as_of_date 模式：使用精确 start/end 而非 period，避免范围不足
                if self.as_of_date is not None:
                    _dl_start = (self.as_of_date - pd.DateOffset(months=1)).strftime("%Y-%m-%d")
                    _dl_end   = (self.as_of_date + pd.DateOffset(days=5)).strftime("%Y-%m-%d")
                    _dl_kwargs = {"start": _dl_start, "end": _dl_end}
                else:
                    _dl_kwargs = {"period": period}
                for attempt in range(3):
                    try:
                        df = yf.download(
                            self.symbol, **_dl_kwargs,
                            session=session, progress=False, auto_adjust=True
                        )
                        if df is not None and not df.empty:
                            break
                    except Exception as e:
                        if attempt < 2:
                            logger.info("download 第%d次失败，3秒后重试", attempt + 1)
                            time.sleep(3)
                        else:
                            logger.warning("拉取历史行情失败: %s", e)

            if df is not None and not df.empty:
                df.columns = [c.lower() for c in df.columns]
                if df.index.tz is not None:
                    df.index = df.index.tz_localize(None)
                # 历史回测模式：只保留 as_of_date 当日及之前的数据
                if self.as_of_date is not None:
                    df = df[df.index <= self.as_of_date]
                self._history = df
            else:
                self._history = pd.DataFrame()
        return self._history if self._history is not None else pd.DataFrame()

    # ------------------------------------------------------------------
    # 层1：基本面数据提取
    # ------------------------------------------------------------------
    def fetch_fundamentals(self) -> dict:
        """
        从 yfinance 提取关键基本面指标。

        Returns
        -------
        dict，包含以下字段（缺失则为 None）：
            current_price      : 当前股价
            trailing_eps       : 过去12个月 EPS
            forward_eps        : 分析师预期 EPS（下一财年）
            trailing_pe        : 市盈率（TTM）
            forward_pe         : 前向市盈率
            peg_ratio          : PEG 比率
            eps_growth_ttm     : 最近一期 EPS 同比增速（自算）
            revenue_growth     : 营收同比增速
            earnings_growth    : 净利润同比增速
            analyst_target     : 分析师平均目标价
            market_cap         : 市值（美元）
            beta               : Beta 系数
        """
        info = self._get_info()

        def _g(key, default=None):
            v = info.get(key, default)
            return v if v not in (None, "N/A", "", "Infinity") else default

        result = {
            "current_price":   _g("currentPrice") or _g("regularMarketPrice"),
            "trailing_eps":    _g("trailingEps"),
            "forward_eps":     _g("forwardEps"),
            "trailing_pe":     _g("trailingPE"),
            "forward_pe":      _g("forwardPE"),
            "ntm_forward_pe":  None,   # 下方自算（NTM 12个月混合，与Yahoo一致）
            "peg_ratio":       _g("trailingPegRatio") or _g("pegRatio"),
            "eps_growth_ttm":  None,   # 下方自算
            "revenue_growth":  _g("revenueGrowth"),
            "earnings_growth": _g("earningsGrowth"),
            "analyst_target":  _g("targetMeanPrice"),
            "market_cap":      _g("marketCap"),
            "beta":            _g("beta"),
            "sector":          _g("sector", "Unknown"),
            "name":            _g("longName", self.symbol),
        }

        # 自算 EPS 增速（用 trailingEps / forwardEps 反推，或用 earningsGrowth）
        if result["earnings_growth"] is not None:
            result["eps_growth_ttm"] = result["earnings_growth"]
        elif result["trailing_eps"] and result["forward_eps"]:
            try:
                result["eps_growth_ttm"] = (
                    result["forward_eps"] - result["trailing_eps"]
                ) / abs(result["trailing_eps"])
            except (ZeroDivisionError, TypeError):
                pass

        # NTM（未来12个月滚动）前向PE：与Yahoo Finance一致
        # yfinance forwardPE 基于下一完整财年(+1y)EPS；NTM PE使用当前财年(0y)加权，更贴近市场惯例
        if self.as_of_date is None:  # 仅实时模式计算（历史回测无未来EPS数据）
            try:
                _px   = result.get("current_price")
                _feps = result.get("forward_eps")   # yfinance forwardEps = +1y

                # ── 优先：从 earnings_estimate 获取 0y / +1y EPS ──────────
                _cy_eps = _ny_eps = None
                try:
                    _ee = self._get_ticker().earnings_estimate
                    if _ee is not None and not _ee.empty:
                        for _row in ("0y", "currentYear", "0Y"):
                            if _row in _ee.index:
                                _v = _ee.loc[_row, "avg"] if "avg" in _ee.columns else None
                                if _v is not None and not pd.isna(_v):
                                    _cy_eps = float(_v)
                                break
                        for _row in ("+1y", "nextYear", "+1Y"):
                            if _row in _ee.index:
                                _v = _ee.loc[_row, "avg"] if "avg" in _ee.columns else None
                                if _v is not None and not pd.isna(_v):
                                    _ny_eps = float(_v)
                                break
                except Exception as _ee_err:
                    logger.debug("earnings_estimate 获取失败: %s", _ee_err)

                if _px and _px > 0:
                    # ── 方案A：fiscalYearEnd 可用时做月份加权混合 ────────
                    _fy_end_str = info.get("fiscalYearEnd", "")
                    _month_map = {
                        "january": 1, "february": 2, "march": 3, "april": 4,
                        "may": 5, "june": 6, "july": 7, "august": 8,
                        "september": 9, "october": 10, "november": 11, "december": 12,
                    }
                    _fy_end_month = _month_map.get(_fy_end_str.lower()) if _fy_end_str else None

                    if _cy_eps and _ny_eps and _cy_eps > 0 and _ny_eps > 0 and _fy_end_month:
                        _today = datetime.today()
                        _fy_end_year = (
                            _today.year if _today.month < _fy_end_month
                            else _today.year + 1
                        )
                        _months_remaining = max(0, min(12,
                            (_fy_end_year - _today.year) * 12
                            + (_fy_end_month - _today.month)
                        ))
                        _months_elapsed = 12 - _months_remaining
                        _ntm_eps = (_months_remaining / 12) * _cy_eps + (_months_elapsed / 12) * _ny_eps
                        result["ntm_forward_pe"] = _px / _ntm_eps
                        logger.info(
                            "NTM PE（月份加权）= %.2fx，cy_eps=%.4f，ny_eps=%.4f，remaining=%dm",
                            result["ntm_forward_pe"], _cy_eps, _ny_eps, _months_remaining,
                        )
                    # ── 方案B：fiscalYearEnd 不可用，直接用 0y EPS（当前财年共识） ──
                    elif _cy_eps and _cy_eps > 0:
                        result["ntm_forward_pe"] = _px / _cy_eps
                        logger.info(
                            "NTM PE（0y EPS直接法，fiscalYearEnd不可用）= %.2fx，cy_eps=%.4f",
                            result["ntm_forward_pe"], _cy_eps,
                        )
                    # ── 方案C：earnings_estimate不可用，用TTM+ForwardEPS备用 ──
                    elif _feps and _feps > 0:
                        _teps = result.get("trailing_eps")
                        if _teps and _teps > 0:
                            # 简单平均作为NTM近似
                            _ntm_eps = (_teps + _feps) / 2
                            result["ntm_forward_pe"] = _px / _ntm_eps
                            logger.info(
                                "NTM PE（TTM/Forward均值备用）= %.2fx",
                                result["ntm_forward_pe"],
                            )
            except Exception as _ntm_err:
                logger.debug("NTM PE 计算失败: %s", _ntm_err)

        # 历史回测模式：用指定日期的收盘价覆盖 yfinance 返回的「当前价」
        if self.as_of_date is not None:
            # 动态计算需要多长历史：从今天到 as_of_date 加 30 天缓冲
            _years_needed = max(
                6,
                int((pd.Timestamp.today() - self.as_of_date).days / 365) + 1
            )
            _period = f"{_years_needed}y"
            hist = self._get_history(period=_period)
            if not hist.empty and "close" in hist.columns:
                result["current_price"] = float(hist["close"].iloc[-1])
                logger.info(
                    "as_of_date=%s，current_price 来自历史收盘价 %.4f",
                    self.as_of_date.date(), result["current_price"]
                )
            else:
                logger.warning(
                    "as_of_date=%s 的历史行情为空，无法覆盖当前价格，"
                    "请检查日期是否在可用历史范围内",
                    self.as_of_date.date()
                )
        # 当前价格兜底：若 info 未拿到，从缓存价格历史取最后收盘价
        elif not result["current_price"]:
            hist = self._get_history()
            if not hist.empty and "close" in hist.columns:
                result["current_price"] = float(hist["close"].iloc[-1])

        # 历史回测模式：用季度财报计算指定日期的历史 TTM EPS 及 YoY 增速
        # yfinance quarterly_income_stmt 提供完整历史季度数据（免费可用）
        if self.as_of_date is not None:
            try:
                import yfinance as yf
                tk = yf.Ticker(self.symbol, session=_build_session(self.proxy))
                qis = tk.quarterly_income_stmt   # 列=季度日期，行=科目

                if qis is not None and not qis.empty:
                    # 找净利润行（Diluted EPS 或 Net Income + 股本）
                    # 优先直接用 Diluted EPS
                    eps_row = None
                    for candidate in ["Diluted EPS", "Basic EPS"]:
                        if candidate in qis.index:
                            eps_row = qis.loc[candidate]
                            break

                    if eps_row is not None:
                        # 只保留 as_of_date 及之前的季度
                        eps_row.index = pd.to_datetime(eps_row.index)
                        eps_past = eps_row[eps_row.index <= self.as_of_date].dropna().sort_index()

                        if len(eps_past) >= 4:
                            # TTM EPS = 最近4季度之和
                            ttm_eps = float(eps_past.iloc[-4:].sum())
                            if ttm_eps > 0:
                                result["trailing_eps"] = ttm_eps
                                logger.info(
                                    "历史TTM EPS（as_of=%s）= %.4f（最近4季度合计）",
                                    self.as_of_date.date(), ttm_eps
                                )

                            # YoY 增速：最近4季度 vs 往前4季度
                            if len(eps_past) >= 8:
                                ttm_prev = float(eps_past.iloc[-8:-4].sum())
                                if ttm_prev > 0:
                                    yoy_growth = (ttm_eps - ttm_prev) / abs(ttm_prev)
                                    result["earnings_growth"] = yoy_growth
                                    result["eps_growth_ttm"]  = yoy_growth
                                    logger.info(
                                        "历史YoY增速（as_of=%s）= %.1f%%（TTM vs 前年TTM）",
                                        self.as_of_date.date(), yoy_growth * 100
                                    )
                    else:
                        # 备用：用 Net Income + 稀释股本 计算
                        ni_row    = None
                        sh_row    = None
                        for ni_key in ["Net Income", "Net Income Common Stockholders"]:
                            if ni_key in qis.index:
                                ni_row = qis.loc[ni_key]
                                break
                        for sh_key in ["Diluted Average Shares", "Basic Average Shares"]:
                            if sh_key in qis.index:
                                sh_row = qis.loc[sh_key]
                                break
                        if ni_row is not None and sh_row is not None:
                            ni_row.index = pd.to_datetime(ni_row.index)
                            sh_row.index = pd.to_datetime(sh_row.index)
                            ni_past = ni_row[ni_row.index <= self.as_of_date].dropna().sort_index()
                            sh_past = sh_row[sh_row.index <= self.as_of_date].dropna().sort_index()
                            common_idx = ni_past.index.intersection(sh_past.index)
                            if len(common_idx) >= 4:
                                ni4  = ni_past.loc[common_idx].iloc[-4:].sum()
                                sh4  = sh_past.loc[common_idx].iloc[-4:].mean()
                                if sh4 > 0:
                                    ttm_eps = float(ni4 / sh4)
                                    if ttm_eps > 0:
                                        result["trailing_eps"] = ttm_eps
                                        logger.info(
                                            "历史TTM EPS（备用算法，as_of=%s）= %.4f",
                                            self.as_of_date.date(), ttm_eps
                                        )
                                    if len(common_idx) >= 8:
                                        ni_prev = ni_past.loc[common_idx].iloc[-8:-4].sum()
                                        sh_prev = sh_past.loc[common_idx].iloc[-8:-4].mean()
                                        if sh_prev > 0 and ni_prev > 0:
                                            ttm_prev = float(ni_prev / sh_prev)
                                            yoy_growth = (ttm_eps - ttm_prev) / abs(ttm_prev)
                                            result["earnings_growth"] = yoy_growth
                                            result["eps_growth_ttm"]  = yoy_growth
            except Exception as e:
                logger.warning("历史季度EPS计算失败（将使用当前EPS作为回退）: %s", e)

        return result

    # ------------------------------------------------------------------
    # 层2：核心估值计算
    # ------------------------------------------------------------------
    def compute_intrinsic_value(
        self,
        eps: Optional[float] = None,
        growth_rate: Optional[float] = None,
        fair_pe_method: str = "growth",   # "growth" | "analyst"
        extra_growth_years: int = 0,      # 保留兼容性，不使用
        terminal_growth: float = 0.04,    # 保留兼容性，不使用
        pe_catalyst_factor: float = 1.0,  # 宏观催化PE调整系数（由 buy_zone_analysis 传入）
        pe_catalyst_note: str = "",       # 调整说明（用于报告展示）
    ) -> dict:
        """
        两种估值模式：

        模式 "growth"（默认，科技股专用）
        ─────────────────────────────────
          1. 保守增速 = 原始增速 × 0.7
          2. 未来EPS = 当前TTM EPS × (1 + 保守增速)
          3. 合理PE（按保守增速自动匹配）：
                 增速 ≥ 25%  → PE = 30~35，中值 32.5
                 增速 15~24% → PE = 24~28，中值 26
                 增速 < 15%  → PE = 16~22，中值 19
          4. 未来股价 = 未来EPS × 合理PE中值
          5. 今日合理价 = 未来股价 ÷ (1 + 折现率)
                 增速 ≥ 25% → 折现率 6%；< 25% → 8%

        模式 "analyst"（分析师目标价折现）
        ─────────────────────────────────
          1. 内在价值 = 分析师目标价 ÷ (1 + 折现率)
          2. 折现率同 growth 模式按增速自动匹配
          3. 若分析师目标价不可用，自动降级为 growth 模式
        """
        fund = self.fetch_fundamentals()
        _requested_pe_method = fair_pe_method

        # 历史回测模式：analyst 依赖实时目标价，无法回溯，自动降级
        if self.as_of_date is not None and fair_pe_method == "analyst":
            logger.warning("--date 历史回测模式下 analyst 方法不可用，自动降级为 growth")
            fair_pe_method = "growth"

        # ── 确定起始 TTM EPS ─────────────────────────────────────────
        if eps is None:
            eps = fund.get("trailing_eps") or fund.get("forward_eps")
        if not eps or eps <= 0:
            return {"error": "无法获取有效 EPS，请手动传入 eps 参数"}

        # ── 确定原始增速（取最新可用值）────────────────────────────────
        _user_specified_growth = growth_rate is not None
        ttm_growth  = None
        fwd_implied = None
        if growth_rate is None:
            ttm_growth = (
                fund.get("earnings_growth")
                or fund.get("eps_growth_ttm")
                or fund.get("revenue_growth")
            )
            # 分析师隐含前向增速
            _t_eps = fund.get("trailing_eps")
            _f_eps = fund.get("forward_eps")
            if _t_eps and _f_eps and _t_eps > 0 and _f_eps > _t_eps:
                fwd_implied = (_f_eps - _t_eps) / _t_eps
            if fwd_implied is None:
                _cp  = fund.get("current_price")
                _fpe = fund.get("forward_pe")
                if _cp and _fpe and _fpe > 0 and _t_eps and _t_eps > 0:
                    _fwd_eps_implied = _cp / _fpe
                    if _fwd_eps_implied > _t_eps:
                        fwd_implied = (_fwd_eps_implied - _t_eps) / _t_eps
            candidates = [g for g in [ttm_growth, fwd_implied] if g is not None]
            if candidates:
                _ttm = ttm_growth or 0
                _fwd = fwd_implied or 0

                # ===================== 修复核心 =====================
                # 1. 优先用【历史TTM增速】（真实经营增速，最可靠）
                # 2. 仅当 TTM 是一次性暴增（远超前向），才切换为保守的前向增速
                # 3. 彻底杜绝成熟股（MSFT/AAPL）虚高增速
                # ====================================================
                if _ttm > 0 and _fwd > 0 and _ttm >= 0.30 and _ttm >= 3 * _fwd:
                    # 仅处理：TTM增速≥30% + 是前向增速3倍 → 判定为一次性收益，用前向
                    growth_rate = _fwd
                    logger.warning(
                        "TTM 增速 %.1f%% 疑似一次性事件（>= 3× 前向隐含 %.1f%%），降级为保守前向增速",
                        _ttm * 100, _fwd * 100,
                    )
                else:
                    # 正常情况：用历史TTM增速（真实、稳定，拒绝虚高）
                    growth_rate = _ttm if _ttm > 0 else _fwd
            else:
                growth_rate = 0.15  # 无数据时默认15%

            # 增速上限截断：美股所有股票，保守封顶 25%（核心修复！杜绝60%虚高）
            growth_rate = min(float(growth_rate), 0.25)
        n = self.years_forward   # 默认1年

        # 折现率按增速自动匹配（两种模式通用基准；growth 模式会按保守增速重算）
        is_high_growth     = growth_rate >= 0.25
        effective_discount = 0.06 if is_high_growth else 0.08

        # ── analyst 模式：分析师目标价直接折现 ──────────────────────
        analyst_target = fund.get("analyst_target")
        if fair_pe_method == "analyst" and (not analyst_target or analyst_target <= 0):
            logger.warning("analyst_target 不可用，自动降级为 growth 模式")
            fair_pe_method = "growth"

        if fair_pe_method == "analyst":
            intrinsic_value     = analyst_target / (1 + effective_discount) ** n
            future_target_price = analyst_target
            future_eps          = eps * (1 + growth_rate) ** n
            fair_pe             = analyst_target / future_eps if future_eps > 0 else None
            conservative_growth = None
            pe_lo = pe_hi       = None
            logger.info(
                "analyst模式：目标价=%.2f，折现率=%.0f%%，内在价值=%.2f",
                analyst_target, effective_discount * 100, intrinsic_value,
            )
        else:
            # ── growth 模式：保守增速定价 ──────────────────────────
            conservative_growth = growth_rate * 0.7
            logger.info(
                "增速递减：原始=%.1f%% × 0.7 = 保守=%.1f%%",
                growth_rate * 100, conservative_growth * 100,
            )
            future_eps = eps * (1 + conservative_growth) ** n
            # ── 动态PE区间（含高增速不可持续折扣）──────────────────
            # 市场对增速定价的是「持续性」而非绝对值：
            # 超高增速往往伴随减速预期 + 久期风险，PE天花板反而受压
            if conservative_growth >= 0.35:
                pe_lo, pe_hi = 45, 55    # 高成长AI/科技龙头（含可持续性折扣）
            elif conservative_growth >= 0.25:
                pe_lo, pe_hi = 35, 45    # 高成长科技股
            elif conservative_growth >= 0.15:
                pe_lo, pe_hi = 25, 35    # 稳健成长股
            else:
                pe_lo, pe_hi = 18, 24    # 成熟/价值股
            fair_pe = (pe_lo + pe_hi) / 2

            # ── 宏观催化PE调整（由 buy_zone_analysis 传入）──────────
            # 原理：即将到来的降息/利多事件 → PE 扩张；加息/利空 → PE 收缩
            # 将事件历史平均价格冲击幅度映射为 PE 倍数调整
            if pe_catalyst_factor != 1.0:
                pe_lo_adj  = round(pe_lo  * pe_catalyst_factor, 1)
                pe_hi_adj  = round(pe_hi  * pe_catalyst_factor, 1)
                fair_pe    = round(fair_pe * pe_catalyst_factor, 2)
                logger.info(
                    "催化PE调整：基础%.1f → 调整后%.1f（系数%.3f）",
                    (pe_lo + pe_hi) / 2, fair_pe, pe_catalyst_factor,
                )
            else:
                pe_lo_adj = pe_lo
                pe_hi_adj = pe_hi

            # 折现率按保守增速重算
            is_high_growth     = conservative_growth >= 0.25
            effective_discount = 0.06 if is_high_growth else 0.08
            future_target_price = future_eps * fair_pe
            intrinsic_value     = future_target_price / (1 + effective_discount) ** n
            logger.info(
                "growth模式：保守增速=%.1f%%，PE=%.1f，折现率=%.0f%%",
                conservative_growth * 100, fair_pe, effective_discount * 100,
            )

        # ── 安全边际与买入信号 ────────────────────────────────────────
        current_price = fund.get("current_price")
        margin = None
        signal = "数据不足"
        if current_price and intrinsic_value and intrinsic_value > 0:
            margin = 1 - current_price / intrinsic_value
            if margin >= self.margin_of_safety:
                signal = f"[LOW]  低估 {margin:.1%}，进入买入区间"
            elif margin >= 0:
                signal = f"[OK]   合理偏低 {margin:.1%}，可小仓观望"
            elif margin >= -0.20:
                signal = f"[HIGH] 合理偏高 {abs(margin):.1%}，暂不追高"
            else:
                signal = f"[SELL] 高估 {abs(margin):.1%}，规避风险"

        return {
            # 输入
            "symbol":                     self.symbol,
            "years_forward":              n,
            "discount_rate":              effective_discount,
            "margin_of_safety_threshold": self.margin_of_safety,
            "growth_type":                "高成长" if is_high_growth else "成熟",
            "growth_source": (
                "用户手动" if _user_specified_growth
                else (
                    "前向隐含(规避一次性)" if (
                        fwd_implied and (ttm_growth or 0) >= 0.40
                        and (ttm_growth or 0) >= 2.0 * fwd_implied
                    )
                    else "前向隐含" if (fwd_implied and fwd_implied > (ttm_growth or 0))
                    else "历史季报YoY" if (self.as_of_date is not None and ttm_growth is not None)
                    else "TTM/手动"
                )
            ),
            # 基本面
            "current_price":              current_price,
            "trailing_eps":               fund.get("trailing_eps"),
            "used_eps":                   eps,
            "growth_rate":                growth_rate,
            "conservative_growth":        conservative_growth,
            "pe_range_lo":                pe_lo,
            "pe_range_hi":                pe_hi,
            "pe_range_lo_adj":            pe_lo_adj if fair_pe_method != "analyst" else None,
            "pe_range_hi_adj":            pe_hi_adj if fair_pe_method != "analyst" else None,
            "pe_catalyst_factor":         pe_catalyst_factor,
            "pe_catalyst_note":           pe_catalyst_note,
            "trailing_pe":                fund.get("trailing_pe"),
            "forward_pe":                 fund.get("forward_pe"),
            "ntm_forward_pe":             fund.get("ntm_forward_pe"),
            "analyst_target":             analyst_target,
            # 估值
            "fair_pe_used":               fair_pe,
            "fair_pe_method_used":        fair_pe_method,
            "fair_pe_method_req":         _requested_pe_method,
            "future_eps":                 future_eps,
            "future_target_price":        future_target_price,
            "intrinsic_value":            intrinsic_value,
            # 结论
            "margin_of_safety":           margin,
            "signal":                     signal,
        }


    # ------------------------------------------------------------------
    # 层1：宏观事件价格冲击分析
    # ------------------------------------------------------------------
    def analyze_event_impact(
        self,
        lookback_days: int = 5,    # 事件前 N 交易日作为基准价
        lookforward_days: int = 20, # 事件后 N 交易日统计涨跌
    ) -> pd.DataFrame:
        """
        统计内置宏观事件表中每个事件发生后，
        目标股票在接下来 lookforward_days 个交易日内的涨跌幅。

        Returns
        -------
        DataFrame，每行对应一个事件，包含：
            date, event_type, description,
            price_before（事件前均价）, price_after（事件后收盘）,
            pct_change（涨跌幅）
        """
        df = self._get_history(period="10y")
        if df.empty:
            return pd.DataFrame()

        rows = []
        for date_str, etype, desc in MACRO_EVENTS:
            try:
                event_dt = pd.Timestamp(date_str)
            except ValueError:
                continue

            # 事件日（或下一个交易日）
            avail = df.index[df.index >= event_dt]
            if len(avail) == 0:
                continue
            event_bar = avail[0]

            # 事件前 lookback_days 均价
            pre_idx  = df.index.get_loc(event_bar)
            pre_start = max(0, pre_idx - lookback_days)
            pre_prices = df["close"].iloc[pre_start:pre_idx]
            if len(pre_prices) == 0:
                continue
            price_before = float(pre_prices.mean())

            # 事件后 lookforward_days 最后一个收盘价
            post_end = min(pre_idx + lookforward_days, len(df) - 1)
            price_after = float(df["close"].iloc[post_end])

            pct = (price_after - price_before) / price_before
            rows.append(
                {
                    "date":         date_str,
                    "event_type":   etype,
                    "description":  desc,
                    "price_before": round(price_before, 4),
                    "price_after":  round(price_after, 4),
                    "pct_change":   round(pct, 4),
                    "lookforward":  lookforward_days,
                }
            )

        return pd.DataFrame(rows)

    def summarize_event_impact(
        self,
        lookforward_days: int = 20,
    ) -> pd.DataFrame:
        """
        按事件类型分组，输出每类事件的平均涨跌幅、胜率、样本数。

        Returns
        -------
        DataFrame，包含 event_type, count, win_rate,
                          avg_pct, median_pct, max_pct, min_pct
        """
        detail = self.analyze_event_impact(lookforward_days=lookforward_days)
        if detail.empty:
            return pd.DataFrame()

        grp = detail.groupby("event_type")["pct_change"]
        summary = pd.DataFrame(
            {
                "样本数":    grp.count(),
                "胜率":      grp.apply(lambda x: (x > 0).mean()).round(3),
                "平均涨跌":  grp.mean().round(4),
                "中位涨跌":  grp.median().round(4),
                "最大涨跌":  grp.max().round(4),
                "最小涨跌":  grp.min().round(4),
            }
        ).reset_index()
        summary.rename(columns={"event_type": "事件类型"}, inplace=True)
        return summary

    # ------------------------------------------------------------------
    # 层3：综合买入区间判断（估值 + 事件催化）
    # ------------------------------------------------------------------
    def buy_zone_analysis(
        self,
        growth_rate: Optional[float] = None,
        fair_pe_method: str = "growth",
        event_lookforward: int = 20,
        eps: Optional[float] = None,
    ) -> dict:
        """
        综合输出「事件催化调整后估值」+「即将到来的宏观催化」的综合判断。

        核心逻辑
        --------
        1. 统计历史宏观事件（降息/加息/大选/黑天鹅）对股价的平均冲击幅度
        2. 找出未来 90 天内即将发生的已知事件
        3. 将历史事件冲击幅度映射为「合理PE催化系数」
           （降息历史上平均+8% → PE上调8%；加息 → PE下调）
        4. 用调整后的PE推算未来股价目标 → 折现回今日合理价
        5. 与当前价格比较 → 输出事件调整后的安全边际和买入信号

        Returns
        -------
        dict，包含：
            valuation         : 纯增速/analyst 基础估值（不含催化调整）
            valuation_adjusted: 宏观催化调整后估值（PE已修正）
            catalyst_factor   : PE催化调整系数
            catalyst_note     : 调整说明文字
            event_summary     : 各类事件历史冲击汇总
            upcoming          : 未来 90 天内的已知宏观事件
            final_signal      : 综合信号字符串（基于调整后估值）
        """
        # ── Step 1: 基础估值（无催化调整）──────────────────────────
        val_base = self.compute_intrinsic_value(
            eps=eps,
            growth_rate=growth_rate,
            fair_pe_method=fair_pe_method,
        )

        # ── Step 2: 历史事件冲击统计 ────────────────────────────────
        ev_sum   = self.summarize_event_impact(lookforward_days=event_lookforward)
        upcoming = self._upcoming_events(days=90)

        # ── Step 3: 计算宏观催化PE系数 ──────────────────────────────
        factor, note = _calc_pe_catalyst_factor(upcoming, ev_sum)

        # ── Step 4: 催化调整后估值（仅 growth 模式有实质意义）────────
        val_adj = self.compute_intrinsic_value(
            eps=eps,
            growth_rate=growth_rate,
            fair_pe_method=fair_pe_method,
            pe_catalyst_factor=factor,
            pe_catalyst_note=note,
        )

        # ── Step 5: 综合信号（优先使用调整后安全边际）──────────────
        margin     = val_adj.get("margin_of_safety")
        margin_raw = val_base.get("margin_of_safety")

        if margin is None:
            final = "数据不足，无法判断"
        else:
            cats = ", ".join(upcoming["event_type"].tolist()) if not upcoming.empty else "无"
            pos  = _positive_event_types(ev_sum)

            # 调整说明（催化系数非1时才显示）
            catalyst_line = ""
            if factor != 1.0:
                adj_pct = factor - 1.0
                catalyst_line = (
                    f"\n   宏观催化PE调整：{adj_pct:+.1%}  {note}"
                    f"\n   基础安全边际：{margin_raw:.1%} → 催化调整后：{margin:.1%}"
                )

            if margin >= self.margin_of_safety:
                final = (
                    f"[BUY]  低估 {margin:.1%}，已进入买入区间。{catalyst_line}\n"
                    f"   未来90天宏观催化：{cats}\n"
                    f"   历史上利多事件类型：{pos}"
                )
            elif margin >= 0:
                final = (
                    f"[WATCH] 估值合理（安全边际 {margin:.1%}），"
                    f"等待回调或下季度 EPS 确认后再建仓。{catalyst_line}"
                )
            else:
                final = (
                    f"[SELL] 当前估值偏高（高估 {abs(margin):.1%}），"
                    f"建议等待系统性回调后再介入。{catalyst_line}"
                )

        return {
            "valuation":          val_base,
            "valuation_adjusted": val_adj,
            "catalyst_factor":    factor,
            "catalyst_note":      note,
            "event_summary":      ev_sum,
            "upcoming":           upcoming,
            "final_signal":       final,
        }

    # ------------------------------------------------------------------
    # 辅助
    # ------------------------------------------------------------------
    def earnings_history_analysis(self, quarters: int = 12) -> dict:
        """
        获取最近 N 个财报节点的历史估值数据。
        【修复版】仅使用yfinance官方稳定接口，无限流、无废弃警告
        对每个财报节点输出：
            date         : 财报日期（季报截止日）
            close_price  : 财报日（或次日）收盘价
            ttm_eps      : 滚动4季度TTM EPS
            ttm_pe       : 财报日TTM PE = close_price / ttm_eps
            eps_yoy      : EPS 同比增速（对比4季度前TTM）
        """
        # 仅使用【稳定接口】quarterly_income_stmt，放弃所有限流/废弃接口
        try:
            tk = self._get_ticker()
            # 官方稳定季度利润表（唯一不限流、无警告的数据源）
            qis = tk.quarterly_income_stmt
            if qis.empty:
                return {"error": "季度财报数据为空，无法解析EPS", "df": pd.DataFrame()}
        except Exception as e:
            logger.warning(f"获取季度财报失败: {str(e)}")
            return {"error": "API限流或网络问题，稍后重试", "df": pd.DataFrame()}

        # 固定从季度财报提取EPS（官方标准字段，100%稳定）
        eps_row = None
        eps_fields = ["Diluted EPS", "Basic EPS", "DilutedEPS", "BasicEPS"]
        for field in eps_fields:
            if field in qis.index:
                eps_row = qis.loc[field].copy()
                break

        # 备用方案：净利润 / 总股本 计算EPS（兼容所有股票）
        if eps_row is None or eps_row.dropna().empty:
            try:
                net_income = qis.loc["Net Income Common Stockholders"] if "Net Income Common Stockholders" in qis.index else qis.loc["Net Income"]
                shares = self._get_info().get("sharesOutstanding")
                if shares and shares > 0:
                    eps_row = net_income / shares
            except:
                return {"error": "无法从财报提取EPS数据", "df": pd.DataFrame()}

        # 数据清洗
        eps_row.index = pd.to_datetime(eps_row.index)
        eps_row = eps_row.dropna().sort_index()
        if len(eps_row) < 4:
            return {"error": f"季度数据不足({len(eps_row)}季)，需至少4季", "df": pd.DataFrame()}

        # 计算TTM EPS（滚动4季度）
        ttm_eps = eps_row.rolling(4).sum().dropna()
        if ttm_eps.empty:
            return {"error": "TTM EPS计算失败", "df": pd.DataFrame()}

        # 获取历史股价
        hist = self._get_history(period="5y")
        if hist.empty or "close" not in hist.columns:
            return {"error": "无法获取历史股价", "df": pd.DataFrame()}

        # 组装财报历史数据
        rows = []
        ttm_dates = ttm_eps.index.sort_values()[-quarters:]
        for q_date in ttm_dates:
            eps_val = float(ttm_eps.loc[q_date])
            if eps_val <= 0:
                continue

            # 匹配财报日收盘价
            avail_dates = hist.index[hist.index >= q_date]
            if avail_dates.empty:
                continue
            price = float(hist.loc[avail_dates[0], "close"])
            ttm_pe = price / eps_val

            # 计算同比增速
            eps_yoy = None
            prev_idx = list(ttm_eps.index).index(q_date) - 4
            if prev_idx >= 0:
                prev_eps = float(ttm_eps.iloc[prev_idx])
                if prev_eps > 0:
                    eps_yoy = (eps_val - prev_eps) / prev_eps

            rows.append({
                "date": q_date.strftime("%Y-%m-%d"),
                "close_price": round(price, 2),
                "ttm_eps": round(eps_val, 4),
                "ttm_pe": round(ttm_pe, 1),
                "eps_yoy": round(eps_yoy, 4) if eps_yoy is not None else None
            })

        if not rows:
            return {"error": "无法生成财报历史数据", "df": pd.DataFrame()}

        df = pd.DataFrame(rows)
        # 统计PE/股价区间
        pe_stats = {}
        price_stats = {}
        if not df["ttm_pe"].empty:
            pe_stats = {
                "min": round(df["ttm_pe"].min(), 2),
                "p25": round(np.percentile(df["ttm_pe"], 25), 2),
                "median": round(np.percentile(df["ttm_pe"], 50), 2),
                "p75": round(np.percentile(df["ttm_pe"], 75), 2),
                "max": round(df["ttm_pe"].max(), 2)
            }
        if not df["close_price"].empty:
            price_stats = {
                "min": round(df["close_price"].min(), 2),
                "p25": round(np.percentile(df["close_price"], 25), 2),
                "median": round(np.percentile(df["close_price"], 50), 2),
                "p75": round(np.percentile(df["close_price"], 75), 2),
                "max": round(df["close_price"].max(), 2)
            }

        return {
            "df": df,
            "pe_stats": pe_stats,
            "price_stats": price_stats
        }


    def _upcoming_events(self, days: int = 90) -> pd.DataFrame:
        """返回未来 days 天内的宏观事件（基于内置表）。"""
        today = datetime.today().date()
        cutoff = today + timedelta(days=days)
        rows  = [
            {"date": d, "event_type": t, "description": desc}
            for d, t, desc in MACRO_EVENTS
            if today <= datetime.strptime(d, "%Y-%m-%d").date() <= cutoff
        ]
        return pd.DataFrame(rows)


def _positive_event_types(ev_sum: pd.DataFrame) -> str:
    """从事件汇总中找出平均涨跌为正的事件类型列表。"""
    if ev_sum.empty or "平均涨跌" not in ev_sum.columns:
        return "无数据"
    pos = ev_sum[ev_sum["平均涨跌"] > 0]["事件类型"].tolist()
    return ", ".join(pos) if pos else "无"


def _calc_pe_catalyst_factor(
    upcoming: pd.DataFrame,
    ev_summary: pd.DataFrame,
    max_adj: float = 0.20,
) -> tuple:
    """
    根据「即将发生的宏观事件」和「该事件类型的历史平均价格冲击」，
    计算对合理PE的催化剂调整系数。

    逻辑
    ----
    • 对每个 upcoming 事件，从 ev_summary 取对应类型的历史平均涨跌幅
    • 价格平均涨跌幅 ≈ PE 扩张/收缩幅度（短期价格变化主要由估值驱动）
    • 将所有即将事件的调整幅度加总，并截断在 ±max_adj 以内
    • 返回 (factor, detail_str)
      - factor > 1 → 催化利多，PE上调（如即将降息历史上平均+8%→factor=1.08）
      - factor < 1 → 催化利空，PE下调

    Parameters
    ----------
    upcoming   : _upcoming_events() 返回的 DataFrame
    ev_summary : summarize_event_impact() 返回的 DataFrame
    max_adj    : 单侧最大调整幅度，默认 ±20%

    Returns
    -------
    (factor: float, explanation: str)
    """
    if upcoming.empty or ev_summary.empty:
        return 1.0, "无即将到来的宏观催化事件"

    if "事件类型" not in ev_summary.columns or "平均涨跌" not in ev_summary.columns:
        return 1.0, "事件统计数据格式异常"

    # 过滤掉字符串百分比（print_event_report 格式化后的副本）
    ev_map = {}
    for _, row in ev_summary.iterrows():
        v = row["平均涨跌"]
        if isinstance(v, (int, float)):
            ev_map[row["事件类型"]] = float(v)

    if not ev_map:
        return 1.0, "事件平均涨跌数据不可用（可能已格式化为字符串）"

    total_adj = 0.0
    parts = []
    for _, row in upcoming.iterrows():
        etype = row.get("event_type", "")
        impact = ev_map.get(etype)
        if impact is not None:
            total_adj += impact
            sign = "+" if impact >= 0 else ""
            parts.append(f"{etype}({sign}{impact:.1%})")

    if not parts:
        return 1.0, "即将事件类型在历史统计中无匹配记录"

    # 截断
    total_adj_capped = max(-max_adj, min(max_adj, total_adj))
    if abs(total_adj) > abs(total_adj_capped):
        cap_note = f"（原始{total_adj:+.1%}，截断至±{max_adj:.0%}）"
    else:
        cap_note = ""

    factor = 1.0 + total_adj_capped
    explanation = (
        f"宏观催化PE调整 {total_adj_capped:+.1%}{cap_note}：{', '.join(parts)}"
    )
    return factor, explanation


# ---------------------------------------------------------------------------
# 格式化输出
# ---------------------------------------------------------------------------
def print_valuation_report(result: dict) -> None:
    """将 compute_intrinsic_value() 的结果打印为可读报告。"""
    if "error" in result:
        print(f"[错误] {result['error']}")
        return

    val  = result
    mode = val.get("fair_pe_method_used", "growth")

    print(f"\n{'═'*60}")
    print(f"  {val.get('symbol')} 基本面估值报告")
    print(f"{'═'*60}")

    print(f"\n【一】基本面快照")
    print(f"  公司名称    : {val.get('name', val.get('symbol'))}")
    print(f"  当前股价    : ${val.get('current_price', 'N/A'):.2f}" if val.get("current_price") else "  当前股价    : N/A")
    print(f"  TTM EPS     : ${val.get('trailing_eps', 'N/A'):.4f}" if val.get("trailing_eps") else "  TTM EPS     : N/A")
    print(f"  TTM PE      : {val.get('trailing_pe', 'N/A'):.1f}x" if val.get("trailing_pe") else "  TTM PE      : N/A")
    if val.get("ntm_forward_pe"):
        print(f"  前向 PE(NTM): {val.get('ntm_forward_pe'):.1f}x  （未来12个月滚动，与Yahoo Finance一致）")
    elif val.get("forward_pe"):
        print(f"  前向 PE     : {val.get('forward_pe'):.1f}x  （下一完整财年）")
    else:
        print(  "  前向 PE     : N/A")
    print(f"  分析师目标价 : ${val.get('analyst_target', 'N/A'):.2f}" if val.get("analyst_target") else "  分析师目标价 : N/A")

    if mode == "analyst":
        print(f"\n【二】analyst 估值模型参数（分析师目标价折现）")
        print(f"  预测年限    : {val.get('years_forward')} 年")
        print(f"  原始增速    : {val.get('growth_rate'):.1%}  （{val.get('growth_source', '')}，用于确定折现率）")
        print(f"  折现率      : {val.get('discount_rate'):.0%}  （{val.get('growth_type', '')}）")
        if val.get("analyst_target"):
            print(f"  分析师目标价: ${val.get('analyst_target'):.2f}  （直接折现，不经PE计算）")
        if val.get("fair_pe_used"):
            print(f"  隐含合理PE  : {val.get('fair_pe_used'):.1f}x  （目标价÷预测EPS，仅供参考）")
    else:
        print(f"\n【二】growth 估值模型参数（科技股保守定价）")
        print(f"  预测年限    : {val.get('years_forward')} 年")
        print(f"  原始增速    : {val.get('growth_rate'):.1%}  （{val.get('growth_source', '')}）")
        print(f"  保守增速    : {val.get('conservative_growth'):.1%}  （原始 × 0.7 递减）")
        _lo     = val.get('pe_range_lo')
        _hi     = val.get('pe_range_hi')
        _lo_adj = val.get('pe_range_lo_adj')
        _hi_adj = val.get('pe_range_hi_adj')
        _factor = val.get('pe_catalyst_factor', 1.0)
        _note   = val.get('pe_catalyst_note', '')
        if _lo:
            if _factor != 1.0 and _lo_adj:
                print(f"  基础PE区间  : {_lo}~{_hi}x  →  基础中值 {(_lo+_hi)/2:.1f}x")
                print(f"  催化PE区间  : {_lo_adj}~{_hi_adj}x  →  调整中值 {val.get('fair_pe_used'):.1f}x  （{_note}）")
            else:
                print(f"  合理PE区间  : {_lo}~{_hi}x  →  中值 {val.get('fair_pe_used'):.1f}x")
        print(f"  折现率      : {val.get('discount_rate'):.0%}  （{val.get('growth_type', '')}）")

    print(f"\n【三】目标价推算")
    print(f"  当前TTM EPS : ${val.get('used_eps'):.4f}" if val.get("used_eps") else "  当前EPS     : N/A")
    print(f"  1年后预测EPS: ${val.get('future_eps'):.4f}" if val.get("future_eps") else "  预测EPS     : N/A")
    print(f"  未来目标股价 : ${val.get('future_target_price'):.2f}" if val.get("future_target_price") else "  未来目标股价 : N/A")
    print(f"  折现后合理价 : ${val.get('intrinsic_value'):.2f}" if val.get("intrinsic_value") else "  折现后合理价 : N/A")

    print(f"\n【四】安全边际 & 信号")
    m = val.get("margin_of_safety")
    print(f"  安全边际    : {m:.1%}" if m is not None else "  安全边际    : N/A")
    print(f"  阈值设定    : {val.get('margin_of_safety_threshold'):.0%}")
    print(f"\n  结论: {val.get('signal')}")
    print(f"{'═'*60}\n")


def print_event_report(ev_detail: pd.DataFrame, ev_summary: pd.DataFrame) -> None:
    """打印宏观事件冲击报告。"""
    print(f"\n{'═'*60}")
    print("  宏观事件对股价冲击分析")
    print(f"{'═'*60}")

    if not ev_summary.empty:
        print("\n【按事件类型汇总】（事件后20交易日涨跌）")
        # 格式化百分比
        for col in ["胜率", "平均涨跌", "中位涨跌", "最大涨跌", "最小涨跌"]:
            if col in ev_summary.columns:
                ev_summary[col] = ev_summary[col].apply(
                    lambda x: f"{x:.1%}" if isinstance(x, (int, float)) else x
                )
        print(ev_summary.to_string(index=False))

    if not ev_detail.empty:
        print(f"\n【明细】（共 {len(ev_detail)} 个事件）")
        d = ev_detail.copy()
        d["pct_change"] = d["pct_change"].apply(lambda x: f"{x:.1%}")
        print(d[["date", "event_type", "description", "pct_change"]].to_string(index=False))

    print(f"{'═'*60}\n")


def print_earnings_history_report(result: dict) -> None:
    """
    打印 FundamentalValuator.earnings_history_analysis() 的结果。

    Parameters
    ----------
    result : dict  earnings_history_analysis() 的返回值
    """
    if "error" in result:
        print(f"[错误] {result['error']}")
        return

    df          = result.get("df", pd.DataFrame())
    pe_stats    = result.get("pe_stats", {})
    price_stats = result.get("price_stats", {})

    print(f"\n{'═'*60}")
    print("  历史财报节点估值追踪")
    print(f"{'═'*60}")

    if df.empty:
        print("  无数据")
        print(f"{'═'*60}\n")
        return

    print(f"\n【一】各财报节点快照（最近 {len(df)} 季）")
    header = f"  {'日期':<12}  {'股价':>8}  {'TTM EPS':>9}  {'TTM PE':>8}  {'EPS同比':>8}"
    print(header)
    print(f"  {'-'*55}")
    for _, row in df.iterrows():
        eps_yoy_str = f"{row['eps_yoy']:+.1%}" if row["eps_yoy"] is not None else "  N/A  "
        print(
            f"  {row['date']:<12}  "
            f"${row['close_price']:>7.2f}  "
            f"${row['ttm_eps']:>8.4f}  "
            f"{row['ttm_pe']:>7.1f}x  "
            f"{eps_yoy_str:>8}"
        )

    if pe_stats:
        print(f"\n【二】历史 TTM PE 区间统计")
        print(f"  最低: {pe_stats['min']}x   25%分位: {pe_stats['p25']}x   "
              f"中位: {pe_stats['median']}x   75%分位: {pe_stats['p75']}x   最高: {pe_stats['max']}x")

    if price_stats:
        print(f"\n【三】历史股价区间统计")
        print(f"  最低: ${price_stats['min']}   25%分位: ${price_stats['p25']}   "
              f"中位: ${price_stats['median']}   75%分位: ${price_stats['p75']}   最高: ${price_stats['max']}")

    print(f"{'═'*60}\n")
