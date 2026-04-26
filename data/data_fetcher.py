# =============================================================================
# data/data_fetcher.py —— 数据获取模块
#
# 支持三种数据源（按 config.py 中 DATA_CONFIG["source"] 切换）：
#   - yfinance  ：适用于美股 / 加密货币，无需 Token，开箱即用
#   - akshare   ：适用于 A 股，开源免费
#   - tushare   ：适用于 A 股，需注册 Token（数据更全面）
#
# 返回标准化 DataFrame，列名统一为：
#   open / high / low / close / volume，索引为 DatetimeIndex
# =============================================================================

import os
import logging
import hashlib
import pandas as pd

logger = logging.getLogger(__name__)


class DataFetcher:
    """
    数据获取类。
    根据配置从不同数据源拉取 OHLCV 行情数据，
    支持本地文件缓存以减少重复网络请求。
    """

    def __init__(self, data_config: dict):
        """
        参数
        ----
        data_config : dict
            来自 config.py 的 DATA_CONFIG 字典
        """
        self.source    = data_config.get("source", "yfinance")
        self.ts_token  = data_config.get("tushare_token", "")
        self.cache_dir = data_config.get("cache_dir", "cache")
        self.use_cache = data_config.get("use_cache", True)

        # 代理地址（空字符串表示不使用代理）
        proxy = data_config.get("proxy", "").strip()
        self.proxies = {"http": proxy, "https": proxy} if proxy else None

        # 创建缓存目录（不存在时自动创建）
        os.makedirs(self.cache_dir, exist_ok=True)

    # ------------------------------------------------------------------
    # 公共入口
    # ------------------------------------------------------------------
    def fetch(
        self,
        symbol: str,
        start_date: str,
        end_date: str,
        interval: str = "1d",
        market: str = "us",
    ) -> pd.DataFrame:
        """
        获取行情数据，统一返回标准化 DataFrame。

        参数
        ----
        symbol     : 代码，如 "AAPL"、"600519.SH"、"BTC-USD"
        start_date : 起始日期，格式 "YYYY-MM-DD"
        end_date   : 结束日期，格式 "YYYY-MM-DD"
        interval   : 周期（yfinance: "1d"/"1wk"；akshare/tushare: "daily"/"weekly"）
        market     : "us" | "cn" | "crypto"

        返回
        ----
        pd.DataFrame，列：open/high/low/close/volume，索引：DatetimeIndex
        """
        cache_key  = self._cache_key(symbol, start_date, end_date, interval)
        cache_path = os.path.join(self.cache_dir, f"{cache_key}.parquet")

        # 尝试读取缓存
        if self.use_cache and os.path.exists(cache_path):
            logger.info(f"[DataFetcher] 从缓存读取数据: {cache_path}")
            return pd.read_parquet(cache_path)

        # 根据数据源分发
        logger.info(f"[DataFetcher] 从 [{self.source}] 获取 {symbol} 数据 ...")
        if self.source == "yfinance":
            df = self._fetch_yfinance(symbol, start_date, end_date, interval)
        elif self.source == "akshare":
            df = self._fetch_akshare(symbol, start_date, end_date, market)
        elif self.source == "tushare":
            df = self._fetch_tushare(symbol, start_date, end_date)
        else:
            raise ValueError(f"不支持的数据源: {self.source}，请选择 yfinance/akshare/tushare")

        if df is None or df.empty:
            raise RuntimeError(f"[DataFetcher] 获取 {symbol} 数据失败或数据为空！")

        # 保存缓存
        df.to_parquet(cache_path)
        logger.info(f"[DataFetcher] 数据已缓存至: {cache_path}，共 {len(df)} 条")
        return df

    # ------------------------------------------------------------------
    # yfinance 数据源（美股 / 加密货币首选）
    # ------------------------------------------------------------------
    def _fetch_yfinance(
        self, symbol: str, start_date: str, end_date: str, interval: str
    ) -> pd.DataFrame:
        """
        使用 yfinance 拉取 OHLCV 数据。

        防限流三重机制：
          1. curl_cffi Session 伪装 Chrome TLS 指纹（绕过 Yahoo 爬虫检测）
          2. 携带代理（config.py DATA_CONFIG['proxy'] 配置）
          3. 指数退避自动重试（最多 4 次）

        curl_cffi 不可用时自动降级为 requests.Session（仍携带代理）。
        """
        try:
            import yfinance as yf
        except ImportError:
            raise ImportError("请先安装 yfinance: pip install yfinance")

        import os
        import time

        max_retries = 4
        base_wait   = 5   # 首次等待秒数

        # ---- 代理设置：双轨并行 ----
        # 轨道 1：Session 级别（curl_cffi Chrome 指纹 / requests 备选）
        proxy_url = self.proxies.get("https") if self.proxies else None
        session   = self._build_session(proxy_url)

        # 轨道 2：环境变量级别（覆盖 yfinance 内部所有 HTTP 调用，含 timezone 查询）
        _old_http_proxy  = os.environ.get("HTTP_PROXY")
        _old_https_proxy = os.environ.get("HTTPS_PROXY")
        if proxy_url:
            os.environ["HTTP_PROXY"]  = proxy_url
            os.environ["HTTPS_PROXY"] = proxy_url
            logger.info(f"[DataFetcher] 已设置环境变量代理: {proxy_url}")

        def _normalize(raw) -> pd.DataFrame:
            """统一列名 & 时区处理"""
            raw.columns = [c.lower() for c in raw.columns]
            df = raw[["open", "high", "low", "close", "volume"]].copy()
            df.index = pd.to_datetime(df.index).tz_localize(None)
            df.index.name = "date"
            return df

        def _restore_env():
            """回调函数：恢复环境变量，避免污染其他模块"""
            if _old_http_proxy is None:
                os.environ.pop("HTTP_PROXY", None)
            else:
                os.environ["HTTP_PROXY"] = _old_http_proxy
            if _old_https_proxy is None:
                os.environ.pop("HTTPS_PROXY", None)
            else:
                os.environ["HTTPS_PROXY"] = _old_https_proxy

        last_error = None
        try:
            for attempt in range(max_retries):
                try:
                    # ---- 优先 yf.download()（限流更宽松，支持传入 session）----
                    raw = yf.download(
                        tickers           = symbol,
                        start             = start_date,
                        end               = end_date,
                        interval          = interval,
                        auto_adjust       = True,
                        progress          = False,
                        multi_level_index = False,
                        session           = session,
                    )
                    if raw is not None and not raw.empty:
                        return _normalize(raw)

                    # ---- 回退：Ticker.history()（同样注入 session）----
                    ticker = yf.Ticker(symbol, session=session)
                    raw = ticker.history(
                        start       = start_date,
                        end         = end_date,
                        interval    = interval,
                        auto_adjust = True,
                    )
                    if not raw.empty:
                        return _normalize(raw)

                    return pd.DataFrame()

                except Exception as e:
                    last_error = e
                    err_str = str(type(e).__name__)
                    is_rate_limit = (
                        "RateLimit" in err_str
                        or "TooManyRequests" in err_str
                        or "429" in str(e)
                    )
                    if is_rate_limit:
                        wait = base_wait * (2 ** attempt)   # 指数退避：5s/10s/20s/40s
                        logger.warning(
                            f"[DataFetcher] yfinance 限流（attempt {attempt+1}/{max_retries}），"
                            f"{wait}s 后重试... 错误: {e}"
                        )
                        time.sleep(wait)
                        # 限流时重建 session，避免旧 session 携带被封的 cookie
                        session = self._build_session(proxy_url)
                    else:
                        raise
        finally:
            _restore_env()   # 无论成功/异常，均还原环境变量

        raise RuntimeError(
            f"[DataFetcher] yfinance 获取 {symbol} 数据失败（已重试 {max_retries} 次）。"
            f"最后错误: {last_error}\n"
            f"建议：确认 config.py DATA_CONFIG['proxy'] 代理可访问 Yahoo Finance，"
            f"或稍等几分钟后重试。"
        )

    # ------------------------------------------------------------------
    # VIX 数据拉取（供逆势策略使用）
    # ------------------------------------------------------------------
    def fetch_vix(
        self,
        start_date: str,
        end_date:   str,
        vix_symbol: str = "^VIX",
    ) -> pd.Series:
        """
        拉取 CBOE VIX 收盘价序列，可与主标的 DataFrame 对齐合并。

        参数
        ----
        start_date : 起始日期 "YYYY-MM-DD"
        end_date   : 结束日期 "YYYY-MM-DD"
        vix_symbol : yfinance 代码，默认 "^VIX"

        返回
        ----
        pd.Series，索引为 DatetimeIndex（无时区），名称为 "vix"

        示例
        ----
        vix = fetcher.fetch_vix("2020-01-01", "2024-12-31")
        df["vix"] = vix.reindex(df.index).ffill()
        """
        import os
        import yfinance as yf

        proxy_url = self.proxies.get("https") if self.proxies else None
        session   = self._build_session(proxy_url)

        _old_http  = os.environ.get("HTTP_PROXY")
        _old_https = os.environ.get("HTTPS_PROXY")
        if proxy_url:
            os.environ["HTTP_PROXY"]  = proxy_url
            os.environ["HTTPS_PROXY"] = proxy_url

        try:
            raw = yf.download(
                tickers           = vix_symbol,
                start             = start_date,
                end               = end_date,
                interval          = "1d",
                auto_adjust       = True,
                progress          = False,
                multi_level_index = False,
                session           = session,
            )
        finally:
            if _old_http  is None: os.environ.pop("HTTP_PROXY",  None)
            else: os.environ["HTTP_PROXY"]  = _old_http
            if _old_https is None: os.environ.pop("HTTPS_PROXY", None)
            else: os.environ["HTTPS_PROXY"] = _old_https

        if raw is None or raw.empty:
            logger.warning(f"[DataFetcher] 拉取 VIX 数据失败（{vix_symbol}），返回空 Series")
            return pd.Series(dtype=float, name="vix")

        col_map   = {c.lower(): c for c in raw.columns}
        close_col = col_map.get("close", raw.columns[3])
        series = raw[close_col].copy()
        series.index = pd.to_datetime(series.index).tz_localize(None)
        series.name  = "vix"
        logger.info(f"[DataFetcher] VIX 数据获取成功，共 {len(series)} 条")
        return series

    # ------------------------------------------------------------------
    # akshare 数据源（A 股免费）
    # ------------------------------------------------------------------
    def _fetch_akshare(
        self, symbol: str, start_date: str, end_date: str, market: str
    ) -> pd.DataFrame:
        """
        使用 akshare 拉取数据。
        A股示例 symbol: "sh600519"（上海）/ "sz000001"（深圳）
        加密货币：symbol = "BTC"（仅日线）
        """
        try:
            import akshare as ak
        except ImportError:
            raise ImportError("请先安装 akshare: pip install akshare")

        start_fmt = start_date.replace("-", "")  # akshare 需要 "YYYYMMDD"
        end_fmt   = end_date.replace("-", "")

        if market == "cn":
            # A 股日线（后复权）
            raw = ak.stock_zh_a_hist(
                symbol=symbol,
                period="daily",
                start_date=start_fmt,
                end_date=end_fmt,
                adjust="hfq",  # 后复权
            )
            # akshare 返回列：日期/开盘/收盘/最高/最低/成交量...
            col_map = {
                "日期": "date", "开盘": "open", "收盘": "close",
                "最高": "high", "最低": "low", "成交量": "volume",
            }
            raw = raw.rename(columns=col_map)
            raw["date"] = pd.to_datetime(raw["date"])
            raw = raw.set_index("date")
            return raw[["open", "high", "low", "close", "volume"]].copy()

        elif market == "crypto":
            # 加密货币（仅部分币种支持）
            raw = ak.crypto_hist(symbol=symbol, period="daily",
                                  start_date=start_fmt, end_date=end_fmt)
            raw.columns = [c.lower() for c in raw.columns]
            raw["date"] = pd.to_datetime(raw["date"])
            raw = raw.set_index("date")
            return raw[["open", "high", "low", "close", "volume"]].copy()

        else:
            raise ValueError(f"akshare 暂不支持 market={market}，请用 yfinance 获取美股")

    # ------------------------------------------------------------------
    # tushare 数据源（A 股，需 Token）
    # ------------------------------------------------------------------
    def _fetch_tushare(self, symbol: str, start_date: str, end_date: str) -> pd.DataFrame:
        """
        使用 tushare Pro 拉取 A 股日线（后复权）。
        symbol 格式：如 "600519.SH" / "000001.SZ"
        """
        if not self.ts_token or self.ts_token == "YOUR_TUSHARE_TOKEN_HERE":
            raise ValueError("请在 config.py 中填写有效的 tushare_token！")

        try:
            import tushare as ts
        except ImportError:
            raise ImportError("请先安装 tushare: pip install tushare")

        ts.set_token(self.ts_token)
        pro = ts.pro_api()

        start_fmt = start_date.replace("-", "")
        end_fmt   = end_date.replace("-", "")

        raw = pro.daily(
            ts_code=symbol,
            start_date=start_fmt,
            end_date=end_fmt,
            fields="trade_date,open,high,low,close,vol",
        )
        if raw.empty:
            return pd.DataFrame()

        raw = raw.rename(columns={"trade_date": "date", "vol": "volume"})
        raw["date"] = pd.to_datetime(raw["date"])
        raw = raw.sort_values("date").set_index("date")

        # tushare 默认非复权，获取复权因子并调整
        adj = pro.adj_factor(ts_code=symbol, start_date=start_fmt, end_date=end_fmt)
        if not adj.empty:
            adj["trade_date"] = pd.to_datetime(adj["trade_date"])
            adj = adj.set_index("trade_date")["adj_factor"]
            raw = raw.join(adj, how="left")
            raw["adj_factor"] = raw["adj_factor"].fillna(method="ffill").fillna(1.0)
            for col in ["open", "high", "low", "close"]:
                raw[col] = raw[col] * raw["adj_factor"]
            raw = raw.drop(columns=["adj_factor"])

        return raw[["open", "high", "low", "close", "volume"]].copy()

    # ------------------------------------------------------------------
    # 工具方法
    # ------------------------------------------------------------------
    @staticmethod
    def _cache_key(symbol: str, start: str, end: str, interval: str) -> str:
        """生成唯一缓存文件名（基于参数的 MD5 哈希）"""
        raw_str = f"{symbol}_{start}_{end}_{interval}"
        return hashlib.md5(raw_str.encode()).hexdigest()[:12] + f"_{symbol.replace('.', '_')}"

    @staticmethod
    def _build_session(proxy_url: str = None):
        """
        构造 HTTP Session。

        优先使用 curl_cffi（伪装 Chrome TLS 指纹，绕过 Yahoo Finance 反爬）；
        若未安装则降级为标准 requests.Session（仍携带代理）。

        参数
        ----
        proxy_url : 代理地址字符串，如 "http://127.0.0.1:7890"，None 表示直连
        """
        # ---- 尝试 curl_cffi（推荐，解决 TLS 指纹问题）----
        try:
            from curl_cffi.requests import Session as CurlSession
            session = CurlSession(impersonate="chrome")  # 模拟 Chrome 浏览器
            if proxy_url:
                session.proxies = {"http": proxy_url, "https": proxy_url}
                logger.info(f"[DataFetcher] 使用 curl_cffi (Chrome) + 代理: {proxy_url}")
            else:
                logger.info("[DataFetcher] 使用 curl_cffi (Chrome) 直连")
            return session
        except ImportError:
            pass

        # ---- 降级到 requests.Session ----
        import requests
        session = requests.Session()
        # 设置浏览器 User-Agent，减少被识别为爬虫的概率
        session.headers.update({
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            ),
            "Accept":          "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.5",
            "Accept-Encoding": "gzip, deflate, br",
            "Connection":      "keep-alive",
        })
        if proxy_url:
            session.proxies = {"http": proxy_url, "https": proxy_url}
            logger.warning(f"[DataFetcher] curl_cffi 未安装，降级为 requests + 代理: {proxy_url}")
        else:
            logger.warning("[DataFetcher] curl_cffi 未安装，降级为 requests 直连（易触发限流）")
        return session
