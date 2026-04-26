# =============================================================================
# main.py —— 主入口 & 完整运行示例
#
# 用法：
#   python main.py                    # 按 config.py 默认配置运行
#   python main.py --strategy dual_ma # 临时指定策略
#   python main.py --symbol AAPL --start 2021-01-01 --end 2023-12-31
#
# 流程：
#   数据获取 → 数据清洗 & 因子计算 → 信号生成 → 风控过滤 → 回测 → 可视化
# =============================================================================

import os
import sys
import argparse
import logging

# 确保项目根目录在 Python 路径中
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# ---------- 配置读取 ----------
from config import (
    DATA_CONFIG, MARKET_CONFIG, STRATEGY_CONFIG,
    BACKTEST_CONFIG, RISK_CONFIG, VIZ_CONFIG, LOG_CONFIG,
)

# ---------- 模块导入 ----------
from data.data_fetcher  import DataFetcher
from data.data_cleaner  import DataCleaner
from backtest.backtest_engine import BacktestEngine
from risk.risk_manager        import RiskManager
from visualization.visualizer import Visualizer
from strategy                 import STRATEGY_REGISTRY


def setup_logger():
    """初始化日志"""
    level      = getattr(logging, LOG_CONFIG.get("level", "INFO").upper(), logging.INFO)
    log_file   = LOG_CONFIG.get("log_file",       "logs/trading.log")
    to_console = LOG_CONFIG.get("log_to_console", True)
    os.makedirs(os.path.dirname(log_file), exist_ok=True)
    handlers = [logging.FileHandler(log_file, encoding="utf-8")]
    if to_console:
        handlers.append(logging.StreamHandler())
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        handlers=handlers,
        force=True,
    )


def parse_args():
    """命令行参数解析（允许临时覆盖 config.py 配置）"""
    parser = argparse.ArgumentParser(description="量化交易回测系统")
    parser.add_argument("--strategy", type=str, help="策略名称（覆盖 config.py）")
    parser.add_argument("--symbol",   type=str, help="品种代码（覆盖 config.py）")
    parser.add_argument("--start",    type=str, help="起始日期 YYYY-MM-DD")
    parser.add_argument("--end",      type=str, help="结束日期 YYYY-MM-DD")
    parser.add_argument("--source",   type=str, help="数据源 yfinance/akshare/tushare")
    parser.add_argument("--no-plot",  action="store_true", help="不弹出图表窗口")
    return parser.parse_args()


def run_backtest(
    strategy_name:  str = None,
    symbol:         str = None,
    start_date:     str = None,
    end_date:       str = None,
    data_source:    str = None,
    show_plot:      bool = True,
):
    """
    完整回测流程函数。

    可直接调用（用于脚本 / Jupyter Notebook）：
        result = run_backtest(strategy_name="momentum", symbol="AAPL",
                              start_date="2020-01-01", end_date="2023-12-31")

    参数（均有默认值，None 时读取 config.py）
    ----
    strategy_name : 策略名称
    symbol        : 品种代码
    start_date    : 回测起始日期
    end_date      : 回测结束日期
    data_source   : 数据源
    show_plot     : 是否弹出图表

    返回
    ----
    dict: {"equity_curve", "trades", "metrics"}
    """
    logger = logging.getLogger(__name__)

    # ---- 参数合并（命令行参数 > 函数参数 > config.py）----
    strategy_name = strategy_name or STRATEGY_CONFIG.get("active_strategy", "dual_ma")
    symbol        = symbol        or MARKET_CONFIG.get("symbol",     "SPY")
    start_date    = start_date    or MARKET_CONFIG.get("start_date", "2020-01-01")
    end_date      = end_date      or MARKET_CONFIG.get("end_date",   "2024-12-31")
    data_source   = data_source   or DATA_CONFIG.get("source",       "yfinance")

    logger.info("=" * 60)
    logger.info(f"  回测启动 | 策略: {strategy_name} | 品种: {symbol}")
    logger.info(f"  区间: {start_date} → {end_date} | 数据源: {data_source}")
    logger.info("=" * 60)

    # =========================================================================
    # Step 1: 数据获取
    # =========================================================================
    logger.info("[Step 1] 数据获取...")
    cfg = DATA_CONFIG.copy()
    cfg["source"] = data_source
    fetcher = DataFetcher(cfg)
    raw_df  = fetcher.fetch(
        symbol     = symbol,
        start_date = start_date,
        end_date   = end_date,
        interval   = MARKET_CONFIG.get("interval", "1d"),
        market     = MARKET_CONFIG.get("market",   "us"),
    )
    logger.info(f"  获取原始数据 {len(raw_df)} 条")

    # =========================================================================
    # Step 2: 数据清洗 & 因子计算
    # =========================================================================
    logger.info("[Step 2] 数据清洗 & 因子计算...")
    cleaner  = DataCleaner(raw_df)
    clean_df = cleaner.clean()
    factor_df = cleaner.add_all_factors()
    logger.info(f"  清洗后数据 {len(factor_df)} 条，共 {len(factor_df.columns)} 列")

    # =========================================================================
    # Step 3: 策略信号生成
    # =========================================================================
    logger.info(f"[Step 3] 策略信号生成 ({strategy_name})...")

    if strategy_name not in STRATEGY_REGISTRY:
        raise ValueError(
            f"未知策略: {strategy_name}。"
            f"可用策略: {list(STRATEGY_REGISTRY.keys())}"
        )

    strategy_params = STRATEGY_CONFIG.get(strategy_name, {})
    strategy = STRATEGY_REGISTRY[strategy_name](strategy_params)

    # ---- contrarian 策略：合并 VIX 数据后走专用模拟路径 ----
    if strategy_name == "contrarian":
        vix_symbol = strategy_params.get("vix_symbol", "^VIX")
        if vix_symbol:
            logger.info(f"  [contrarian] 拉取 VIX 数据 ({vix_symbol})...")
            try:
                vix_series = fetcher.fetch_vix(start_date, end_date, vix_symbol)
                if not vix_series.empty:
                    factor_df["vix"] = vix_series.reindex(factor_df.index).ffill().bfill()
                    logger.info(f"  [contrarian] VIX 合并完成，NaN 数量={factor_df['vix'].isna().sum()}")
                else:
                    logger.warning("  [contrarian] VIX 数据为空，将使用默认值 20")
            except Exception as exc:
                logger.warning(f"  [contrarian] VIX 拉取失败（{exc}），将使用默认值 20")

        logger.info("[Step 3→5] contrarian 专用双仓位模拟...")
        sim_result = strategy.run_simulation(
            factor_df,
            initial_capital=BACKTEST_CONFIG.get("initial_capital", 100_000),
        )
        result     = {
            "equity_curve": sim_result["equity_curve"],
            "trades":       sim_result["trades"],
            "metrics":      sim_result["metrics"],
        }
        signal_df  = sim_result["df_signals"]
        filtered_df = signal_df

        # 绩效报告
        logger.info("[Step 6] 绩效报告输出")
        m = result["metrics"]
        logger.info("-" * 50)
        logger.info(f"  总收益率   : {m['total_return']:+.2%}")
        logger.info(f"  年化收益率 : {m['annual_return']:+.2%}")
        logger.info(f"  最大回撤   : {m['max_drawdown']:.2%}")
        logger.info(f"  夏普比率   : {m['sharpe_ratio']:.2f}")
        logger.info(f"  胜率       : {m['win_rate']:.2%}")
        logger.info(f"  总交易笔数 : {m['total_trades']}")
        logger.info(f"  最终资产   : {m['final_equity']:,.2f}")
        logger.info(f"  底仓持股   : {m['base_shares']:.4f} 股（永锁）")
        logger.info(f"  T仓持股    : {m['t_shares']:.4f} 股")
        logger.info("-" * 50)

        # 可视化
        logger.info("[Step 7] 可视化分析...")
        viz_cfg = VIZ_CONFIG.copy()
        viz_cfg["show_plot"] = show_plot
        visualizer = Visualizer(viz_cfg)
        save_name  = f"{symbol}_{strategy_name}_{start_date[:4]}-{end_date[:4]}.png"
        visualizer.plot_contrarian_dashboard(
            df            = filtered_df,
            result        = result,
            symbol        = symbol,
            save_filename = save_name,
        )
        logger.info("=" * 60)
        logger.info("  回测完成！图表已保存至 output/ 目录")
        logger.info("=" * 60)
        return result

    # ---- 通用策略继续走原有流程 ----
    signal_df = strategy.generate_signals(factor_df)

    buy_count  = (signal_df["signal"] == 1).sum()
    sell_count = (signal_df["signal"] == -1).sum()
    logger.info(f"  信号统计: 买入={buy_count}, 卖出={sell_count}")

    # =========================================================================
    # Step 4: 风控过滤
    # =========================================================================
    logger.info("[Step 4] 风控过滤...")
    risk_manager = RiskManager(RISK_CONFIG, BACKTEST_CONFIG)
    filtered_df  = risk_manager.filter_signals(signal_df)

    # =========================================================================
    # Step 5: 回测执行
    # =========================================================================
    logger.info("[Step 5] 回测执行...")
    engine = BacktestEngine(BACKTEST_CONFIG, RISK_CONFIG)
    result = engine.run(filtered_df)

    # =========================================================================
    # Step 6: 绩效报告
    # =========================================================================
    logger.info("[Step 6] 绩效报告输出")
    engine.print_summary(result)

    # =========================================================================
    # Step 7: 可视化
    # =========================================================================
    logger.info("[Step 7] 可视化分析...")
    viz_cfg = VIZ_CONFIG.copy()
    viz_cfg["show_plot"] = show_plot

    visualizer = Visualizer(viz_cfg)
    save_name  = f"{symbol}_{strategy_name}_{start_date[:4]}-{end_date[:4]}.png"
    visualizer.plot_dashboard(
        df            = filtered_df,
        result        = result,
        symbol        = symbol,
        strategy_name = strategy_name,
        save_filename = save_name,
    )

    logger.info("=" * 60)
    logger.info("  回测完成！图表已保存至 output/ 目录")
    logger.info("=" * 60)

    return result


# =============================================================================
# 策略对比（多策略一键批量回测）
# =============================================================================
def run_strategy_comparison(
    strategies: list = None,
    symbol: str = None,
    start_date: str = None,
    end_date: str = None,
):
    """
    批量运行多个策略并对比绩效。

    示例：
        run_strategy_comparison(
            strategies=["ma", "dual_ma", "momentum"],
            symbol="SPY",
            start_date="2020-01-01",
            end_date="2023-12-31",
        )
    """
    logger = logging.getLogger(__name__)
    strategies = strategies or list(STRATEGY_REGISTRY.keys())
    symbol     = symbol     or MARKET_CONFIG.get("symbol", "SPY")
    start_date = start_date or MARKET_CONFIG.get("start_date", "2020-01-01")
    end_date   = end_date   or MARKET_CONFIG.get("end_date",   "2024-12-31")

    results = {}
    for strat in strategies:
        logger.info(f"\n{'='*40}\n  策略对比：运行 [{strat}]\n{'='*40}")
        try:
            result = run_backtest(
                strategy_name=strat,
                symbol=symbol,
                start_date=start_date,
                end_date=end_date,
                show_plot=False,  # 批量对比不弹图
            )
            results[strat] = result["metrics"]
        except Exception as e:
            logger.error(f"策略 [{strat}] 运行失败: {e}")
            results[strat] = {"error": str(e)}

    # 打印对比表
    import pandas as pd
    comparison_df = pd.DataFrame(results).T
    key_cols = ["total_return", "annual_return", "max_drawdown",
                "sharpe_ratio", "win_rate", "profit_loss_ratio", "total_trades"]
    key_cols = [c for c in key_cols if c in comparison_df.columns]
    print("\n" + "=" * 70)
    print(f"  策略绩效对比 | {symbol} | {start_date} → {end_date}")
    print("=" * 70)
    print(comparison_df[key_cols].to_string())
    print("=" * 70)
    return results


# =============================================================================
# 主入口
# =============================================================================
if __name__ == "__main__":
    setup_logger()
    args = parse_args()

    run_backtest(
        strategy_name = args.strategy,
        symbol        = args.symbol,
        start_date    = args.start,
        end_date      = args.end,
        data_source   = args.source,
        show_plot     = not args.no_plot,
    )
