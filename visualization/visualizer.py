# =============================================================================
# visualization/visualizer.py —— 可视化分析模块
#
# 提供四类图表：
#   1. 价格 + 信号图（买卖点标注）
#   2. 净值曲线 vs 基准（Buy & Hold）
#   3. 回撤深度图
#   4. 交易收益分布直方图
#   5. 综合 Dashboard（一图显示全部关键信息）
# =============================================================================

import os
import logging
import numpy as np
import pandas as pd
import matplotlib
import matplotlib.pyplot as plt
import matplotlib.gridspec as gridspec
from matplotlib.ticker import FuncFormatter

logger = logging.getLogger(__name__)


class Visualizer:
    """
    回测结果可视化类。

    使用示例：
        viz = Visualizer(viz_config)
        viz.plot_dashboard(df, result, symbol="SPY")
    """

    def __init__(self, viz_config: dict):
        self.output_dir = viz_config.get("output_dir", "output")
        self.show_plot  = viz_config.get("show_plot",  True)
        self.dpi        = viz_config.get("dpi",        150)
        self.style      = viz_config.get("style",      "seaborn-v0_8")

        os.makedirs(self.output_dir, exist_ok=True)

        # 设置 matplotlib 样式（兼容不同版本）
        try:
            plt.style.use(self.style)
        except OSError:
            plt.style.use("seaborn-darkgrid")

        # 解决中文字体显示问题（Windows / Linux 自动适配）
        self._setup_font()

    # ------------------------------------------------------------------
    # 综合 Dashboard（推荐使用）
    # ------------------------------------------------------------------
    def plot_dashboard(
        self,
        df: pd.DataFrame,
        result: dict,
        symbol: str = "",
        strategy_name: str = "",
        save_filename: str = "dashboard.png",
    ):
        """
        输出综合回测 Dashboard，包含：
          - 价格 K 线 + 均线 + 买卖信号
          - 净值曲线 vs Buy&Hold 基准
          - 回撤深度
          - 交易 PnL 分布

        参数
        ----
        df            : 带 signal 列的因子 DataFrame
        result        : BacktestEngine.run() 返回的结果字典
        symbol        : 品种代码（用于标题）
        strategy_name : 策略名称（用于标题）
        save_filename : 保存文件名
        """
        equity_curve = result.get("equity_curve", pd.Series())
        trades_df    = result.get("trades",        pd.DataFrame())
        metrics      = result.get("metrics",       {})

        fig = plt.figure(figsize=(18, 14), constrained_layout=True)
        gs  = gridspec.GridSpec(3, 2, figure=fig, height_ratios=[3, 2, 2])

        ax_price    = fig.add_subplot(gs[0, :])   # 行 0，跨全列
        ax_equity   = fig.add_subplot(gs[1, 0])
        ax_drawdown = fig.add_subplot(gs[1, 1])
        ax_pnl_dist = fig.add_subplot(gs[2, 0])
        ax_metrics  = fig.add_subplot(gs[2, 1])

        title = f"量化回测分析 | {symbol} | {strategy_name}"
        fig.suptitle(title, fontsize=16, fontweight="bold")

        # 绘制各子图
        self._plot_price_with_signals(ax_price, df, trades_df, symbol)
        self._plot_equity_curve(ax_equity, equity_curve, df)
        self._plot_drawdown(ax_drawdown, equity_curve)
        self._plot_pnl_distribution(ax_pnl_dist, trades_df)
        self._plot_metrics_table(ax_metrics, metrics)

        save_path = os.path.join(self.output_dir, save_filename)
        fig.savefig(save_path, dpi=self.dpi, bbox_inches="tight")
        logger.info(f"[Visualizer] Dashboard 已保存至: {save_path}")

        if self.show_plot:
            plt.show()
        plt.close(fig)

    # ------------------------------------------------------------------
    # 子图：价格 + 均线 + 买卖信号
    # ------------------------------------------------------------------
    def _plot_price_with_signals(
        self,
        ax: plt.Axes,
        df: pd.DataFrame,
        trades_df: pd.DataFrame,
        symbol: str,
    ):
        """绘制价格折线 + 均线 + 买卖点标记"""
        ax.set_title(f"{symbol} 价格 & 交易信号", fontsize=12)

        # 价格主线
        ax.plot(df.index, df["close"], color="#2196F3", linewidth=1.2,
                label="收盘价", zorder=2)

        # 均线（若存在）
        ma_colors = {"ma5": "#FF9800", "ma10": "#9C27B0", "ma20": "#4CAF50",
                     "ma30": "#F44336", "ma60": "#795548"}
        for ma_col, color in ma_colors.items():
            if ma_col in df.columns:
                ax.plot(df.index, df[ma_col], color=color, linewidth=0.8,
                        alpha=0.7, label=ma_col.upper(), zorder=1)

        # 买入点（绿色上三角）
        if not trades_df.empty and "action" in trades_df.columns:
            buy_trades  = trades_df[trades_df["action"] == "BUY"]
            sell_trades = trades_df[trades_df["action"].isin(["SELL", "STOP_LOSS"])]

            if not buy_trades.empty:
                buy_dates  = pd.to_datetime(buy_trades["date"])
                buy_prices = buy_trades["price"].values
                ax.scatter(buy_dates, buy_prices, marker="^", color="#00C853",
                           s=80, zorder=5, label="买入", alpha=0.9)

            if not sell_trades.empty:
                sell_dates  = pd.to_datetime(sell_trades["date"])
                sell_prices = sell_trades["price"].values
                sell_colors = ["#FF1744" if a == "STOP_LOSS" else "#FF6F00"
                               for a in sell_trades["action"]]
                ax.scatter(sell_dates, sell_prices, marker="v", color=sell_colors,
                           s=80, zorder=5, label="卖出/止损", alpha=0.9)

        ax.set_ylabel("价格", fontsize=10)
        ax.legend(loc="upper left", fontsize=8, ncol=4)
        ax.grid(True, alpha=0.3)
        ax.yaxis.set_major_formatter(FuncFormatter(lambda x, _: f"{x:.2f}"))

    # ------------------------------------------------------------------
    # 子图：净值曲线 vs 基准
    # ------------------------------------------------------------------
    def _plot_equity_curve(
        self,
        ax: plt.Axes,
        equity_curve: pd.Series,
        df: pd.DataFrame,
    ):
        """绘制策略净值曲线与 Buy&Hold 基准对比"""
        ax.set_title("净值曲线 vs Buy&Hold 基准", fontsize=11)

        if equity_curve.empty:
            ax.text(0.5, 0.5, "无数据", ha="center", va="center", transform=ax.transAxes)
            return

        # 策略净值（归一化）
        norm_equity = equity_curve / equity_curve.iloc[0]
        ax.plot(equity_curve.index, norm_equity, color="#2196F3",
                linewidth=1.5, label="策略净值", zorder=3)

        # Buy&Hold 基准
        if "close" in df.columns:
            # 对齐索引
            common_idx = equity_curve.index.intersection(df.index)
            if len(common_idx) > 0:
                bh = df.loc[common_idx, "close"]
                norm_bh = bh / bh.iloc[0]
                ax.plot(common_idx, norm_bh, color="#FF9800", linewidth=1.2,
                        linestyle="--", label="Buy&Hold", alpha=0.8, zorder=2)

        ax.axhline(1.0, color="gray", linewidth=0.8, linestyle=":", alpha=0.6)
        ax.set_ylabel("归一化净值", fontsize=10)
        ax.legend(fontsize=9)
        ax.grid(True, alpha=0.3)
        ax.yaxis.set_major_formatter(FuncFormatter(lambda x, _: f"{x:.2f}x"))

    # ------------------------------------------------------------------
    # 子图：回撤深度
    # ------------------------------------------------------------------
    def _plot_drawdown(self, ax: plt.Axes, equity_curve: pd.Series):
        """绘制策略回撤深度图"""
        ax.set_title("回撤深度", fontsize=11)

        if equity_curve.empty:
            return

        rolling_max = equity_curve.cummax()
        drawdown    = (equity_curve - rolling_max) / rolling_max * 100

        ax.fill_between(equity_curve.index, drawdown, 0,
                        color="#F44336", alpha=0.4, label="回撤")
        ax.plot(equity_curve.index, drawdown, color="#F44336", linewidth=0.8)

        max_dd = drawdown.min()
        max_dd_date = drawdown.idxmin()
        ax.axhline(max_dd, color="#B71C1C", linewidth=1, linestyle="--",
                   label=f"最大回撤 {max_dd:.1f}%")
        ax.annotate(f"{max_dd:.1f}%", xy=(max_dd_date, max_dd),
                    xytext=(0, -15), textcoords="offset points",
                    ha="center", color="#B71C1C", fontsize=8)

        ax.set_ylabel("回撤 (%)", fontsize=10)
        ax.legend(fontsize=9)
        ax.grid(True, alpha=0.3)

    # ------------------------------------------------------------------
    # 子图：交易 PnL 分布
    # ------------------------------------------------------------------
    def _plot_pnl_distribution(self, ax: plt.Axes, trades_df: pd.DataFrame):
        """绘制每笔交易盈亏分布直方图"""
        ax.set_title("逐笔 PnL 分布", fontsize=11)

        if trades_df.empty or "pnl" not in trades_df.columns:
            ax.text(0.5, 0.5, "暂无交易记录", ha="center", va="center",
                    transform=ax.transAxes)
            return

        closed = trades_df[trades_df["action"].isin(["SELL", "STOP_LOSS"])]["pnl"]
        if closed.empty:
            return

        win_pnl  = closed[closed >= 0]
        loss_pnl = closed[closed < 0]

        bins = min(30, max(10, len(closed) // 3))
        ax.hist(win_pnl,  bins=bins, color="#4CAF50", alpha=0.7, label=f"盈利({len(win_pnl)}笔)")
        ax.hist(loss_pnl, bins=bins, color="#F44336", alpha=0.7, label=f"亏损({len(loss_pnl)}笔)")

        ax.axvline(0, color="black", linewidth=1, linestyle="--")
        ax.axvline(closed.mean(), color="#FF9800", linewidth=1.5,
                   linestyle="--", label=f"均值 {closed.mean():.1f}")

        ax.set_xlabel("每笔盈亏 (元/USD)", fontsize=9)
        ax.set_ylabel("频次", fontsize=9)
        ax.legend(fontsize=8)
        ax.grid(True, alpha=0.3)

    # ------------------------------------------------------------------
    # 子图：绩效指标表格
    # ------------------------------------------------------------------
    def _plot_metrics_table(self, ax: plt.Axes, metrics: dict):
        """绘制绩效指标汇总表"""
        ax.set_title("绩效指标汇总", fontsize=11)
        ax.axis("off")

        if not metrics:
            ax.text(0.5, 0.5, "无绩效数据", ha="center", va="center",
                    transform=ax.transAxes)
            return

        rows = [
            ("总收益率",       f"{metrics.get('total_return', 0):.2f}%"),
            ("年化收益 (CAGR)", f"{metrics.get('annual_return', 0):.2f}%"),
            ("最大回撤",       f"{metrics.get('max_drawdown', 0):.2f}%"),
            ("夏普比率",       f"{metrics.get('sharpe_ratio', 0):.3f}"),
            ("卡玛比率",       f"{metrics.get('calmar_ratio', 0):.3f}"),
            ("年化波动率",     f"{metrics.get('volatility', 0):.2f}%"),
            ("胜率",           f"{metrics.get('win_rate', 0):.2f}%"),
            ("盈亏比",         f"{metrics.get('profit_loss_ratio', 0):.3f}"),
            ("总交易次数",     f"{metrics.get('total_trades', 0)}"),
            ("平均持仓天数",   f"{metrics.get('avg_holding_days', 'N/A')}"),
            ("最终资产",       f"{metrics.get('final_equity', 0):,.2f}"),
        ]

        table = ax.table(
            cellText=[[r[0], r[1]] for r in rows],
            colLabels=["指标", "数值"],
            loc="center",
            cellLoc="center",
        )
        table.auto_set_font_size(False)
        table.set_fontsize(10)
        table.scale(1.1, 1.6)

        # 着色：正指标绿色，负指标红色
        positive_rows = {"总收益率", "年化收益 (CAGR)", "夏普比率", "卡玛比率", "胜率", "盈亏比"}
        for i, (label, value) in enumerate(rows, start=1):
            color = "white"
            if label in positive_rows:
                try:
                    val = float(value.replace("%", "").replace(",", ""))
                    color = "#E8F5E9" if val >= 0 else "#FFEBEE"
                except ValueError:
                    pass
            elif label == "最大回撤":
                try:
                    val = float(value.replace("%", ""))
                    color = "#FFEBEE" if val < -15 else "#FFF9C4"
                except ValueError:
                    pass
            table[i, 0].set_facecolor("#F5F5F5")
            table[i, 1].set_facecolor(color)

        table[0, 0].set_facecolor("#1565C0")
        table[0, 1].set_facecolor("#1565C0")
        table[0, 0].set_text_props(color="white", fontweight="bold")
        table[0, 1].set_text_props(color="white", fontweight="bold")

    # ==================================================================
    # 逆势策略专用 Dashboard
    # ==================================================================
    def plot_contrarian_dashboard(
        self,
        df: pd.DataFrame,
        result: dict,
        symbol: str = "",
        save_filename: str = "contrarian_dashboard.png",
    ):
        """
        逆势加仓策略专用可视化，包含：
          图1（上）: 价格走势 + 所有建仓 / 止盈 / 止损标记 + VIX 分级色带
          图2（中）: 资金结构图 — 底仓市值 / T仓市值 / 现金的堆叠面积
          图3左（下）: 净值曲线 vs Buy&Hold
          图3右（下）: 最大回撤深度

        交易流水改为独立 Excel 文件输出（与 PNG 同目录，扩展名 .xlsx）。

        参数
        ----
        df            : run_simulation() 返回的 df_signals（含 vix_tier / action_desc 列）
        result        : run_simulation() 返回的结果字典
        symbol        : 品种代码
        save_filename : 图表保存文件名（.png）；Excel 使用相同前缀自动命名
        """
        equity_curve = result.get("equity_curve", pd.Series())
        trades_df    = result.get("trades",        pd.DataFrame())
        metrics      = result.get("metrics",       {})
        initial_cap  = float(equity_curve.iloc[0]) if not equity_curve.empty else 100_000

        fig = plt.figure(figsize=(20, 16), constrained_layout=True)
        gs  = gridspec.GridSpec(
            3, 2, figure=fig,
            height_ratios=[3, 2.5, 2],
        )

        ax_price   = fig.add_subplot(gs[0, :])   # 行0，全宽
        ax_capital = fig.add_subplot(gs[1, :])   # 行1，全宽
        ax_equity  = fig.add_subplot(gs[2, 0])   # 行2左
        ax_dd      = fig.add_subplot(gs[2, 1])   # 行2右

        title = (
            f"左侧逆势策略分析 | {symbol}\n"
            f"总收益 {metrics.get('total_return', 0):+.2%}  "
            f"年化 {metrics.get('annual_return', 0):+.2%}  "
            f"最大回撤 {metrics.get('max_drawdown', 0):.2%}  "
            f"夏普 {metrics.get('sharpe_ratio', 0):.2f}  "
            f"共 {metrics.get('total_trades', 0)} 笔交易"
        )
        fig.suptitle(title, fontsize=14, fontweight="bold")

        self._plot_contrarian_price(ax_price, df, trades_df, symbol)
        self._plot_capital_structure(ax_capital, df, trades_df, equity_curve, initial_cap)
        self._plot_equity_curve(ax_equity, equity_curve, df)
        self._plot_drawdown(ax_dd, equity_curve)

        # ---- 保存图表 ----
        save_path = os.path.join(self.output_dir, save_filename)
        fig.savefig(save_path, dpi=self.dpi, bbox_inches="tight")
        logger.info(f"[Visualizer] 逆势策略 Dashboard 已保存至: {save_path}")

        if self.show_plot:
            plt.show()
        plt.close(fig)

        # ---- 交易流水 → Excel ----
        excel_name = os.path.splitext(save_filename)[0] + "_trades.xlsx"
        self.export_trades_excel(
            trades_df   = trades_df,
            initial_cap = initial_cap,
            symbol      = symbol,
            save_filename = excel_name,
        )

    # ------------------------------------------------------------------
    # 子图：价格 + 建仓 / 止盈 / 止损标注（逆势专用）
    # ------------------------------------------------------------------
    def _plot_contrarian_price(
        self,
        ax: plt.Axes,
        df: pd.DataFrame,
        trades_df: pd.DataFrame,
        symbol: str,
    ):
        """价格折线 + VIX 档位背景色带 + 分类交易标注"""
        ax.set_title(f"{symbol}  价格走势 & 交易标注（▲建仓  ▼止盈  X止损）", fontsize=12)

        # ---- 价格主线 ----
        ax.plot(df.index, df["close"], color="#1565C0", linewidth=1.4,
                label="收盘价", zorder=3)

        # ---- VIX 档位背景色带 ----
        if "vix_tier" in df.columns:
            tier_colors = {
                "low":     ("#C8E6C9", "VIX<20 低恐慌"),
                "neutral": ("#FFF9C4", "20≤VIX<30"),
                "high":    ("#FFE0B2", "30≤VIX<40"),
                "extreme": ("#FFCDD2", "VIX≥40 极恐慌"),
            }
            plotted_tiers = set()
            i = 0
            idx = df.index
            while i < len(df):
                tier = df["vix_tier"].iat[i]
                color, label = tier_colors.get(tier, ("#FFFFFF", ""))
                j = i + 1
                while j < len(df) and df["vix_tier"].iat[j] == tier:
                    j += 1
                lbl = label if tier not in plotted_tiers else "_nolegend_"
                ax.axvspan(idx[i], idx[j - 1], alpha=0.18, color=color,
                           label=lbl, zorder=1)
                plotted_tiers.add(tier)
                i = j

        # ---- 交易标注 ----
        if not trades_df.empty:
            dates  = pd.to_datetime(trades_df["date"])
            prices = trades_df["price"].values
            types  = trades_df["type"].values

            # 建仓（绿色上三角，大小随档位递增）
            for i, (d, p, t) in enumerate(zip(dates, prices, types)):
                if "建仓" in str(t):
                    tranche_num = int(str(t).replace("建仓第", "").replace("档", "")) \
                        if "档" in str(t) else 1
                    size = 80 + tranche_num * 25
                    ax.scatter(d, p, marker="^", color="#00C853", s=size,
                               zorder=6, edgecolors="#007B33", linewidths=0.8,
                               label="建仓" if i == next(
                                   (k for k, tt in enumerate(types) if "建仓" in str(tt)), -1
                               ) else "_nolegend_")
                    ax.annotate(str(t), xy=(d, p), xytext=(0, 8),
                                textcoords="offset points", ha="center",
                                fontsize=6.5, color="#007B33", zorder=7)

            # 止盈（橙色下三角）
            tp_dates  = dates[pd.Series(types).str.contains("止盈", na=False)]
            tp_prices = prices[pd.Series(types).str.contains("止盈", na=False).values]
            if len(tp_dates):
                ax.scatter(tp_dates, tp_prices, marker="v", color="#FF6F00",
                           s=60, zorder=6, edgecolors="#E65100", linewidths=0.8,
                           label=f"止盈 ({len(tp_dates)}次)")

            # 止损（红色 X）
            sl_dates  = dates[pd.Series(types).str.contains("止损", na=False)]
            sl_prices = prices[pd.Series(types).str.contains("止损", na=False).values]
            if len(sl_dates):
                ax.scatter(sl_dates, sl_prices, marker="X", color="#D32F2F",
                           s=100, zorder=6, edgecolors="#B71C1C", linewidths=0.8,
                           label=f"止损 ({len(sl_dates)}次)")

        ax.set_ylabel("价格", fontsize=10)
        ax.legend(loc="upper left", fontsize=8, ncol=5)
        ax.grid(True, alpha=0.3)
        ax.yaxis.set_major_formatter(FuncFormatter(lambda x, _: f"{x:.2f}"))

    # ------------------------------------------------------------------
    # 子图：资金结构图（底仓市值 / T仓市值 / 现金 堆叠面积）
    # ------------------------------------------------------------------
    def _plot_capital_structure(
        self,
        ax: plt.Axes,
        df: pd.DataFrame,
        trades_df: pd.DataFrame,
        equity_curve: pd.Series,
        initial_cap: float,
    ):
        """
        按日重建底仓市值 / T仓市值 / 现金三段堆叠面积图，
        并叠加累计投入金额折线。
        """
        ax.set_title("资金结构：底仓市值 / T仓市值 / 现金  &  累计投入金额", fontsize=12)

        if trades_df.empty or equity_curve.empty:
            ax.text(0.5, 0.5, "暂无数据", ha="center", va="center",
                    transform=ax.transAxes)
            return

        dates = df.index
        closes = df["close"].values.astype(float)

        # ---- 按时间顺序重建底仓 / T仓 / 现金 ----
        base_shares = 0.0
        t_shares    = 0.0
        cash        = initial_cap
        cum_invest  = 0.0   # 累计投入（仅含买入）

        base_vals   = np.zeros(len(dates))
        t_vals      = np.zeros(len(dates))
        cash_vals   = np.zeros(len(dates))
        invest_vals = np.zeros(len(dates))   # 累计投入曲线

        trades_sorted = trades_df.copy()
        trades_sorted["date"] = pd.to_datetime(trades_sorted["date"])
        trades_sorted = trades_sorted.sort_values("date").reset_index(drop=True)
        trade_idx = 0

        for i, (date, close) in enumerate(zip(dates, closes)):
            # 处理当日所有交易
            while trade_idx < len(trades_sorted):
                t_date = trades_sorted.at[trade_idx, "date"]
                if pd.Timestamp(t_date).normalize() > pd.Timestamp(date).normalize():
                    break
                ttype  = str(trades_sorted.at[trade_idx, "type"])
                shares = float(trades_sorted.at[trade_idx, "shares"])
                amount = float(trades_sorted.at[trade_idx, "amount"])

                if "建仓" in ttype:
                    base_frac  = 0.5   # 与策略保持一致
                    t_frac     = 0.5
                    new_base   = abs(shares) * base_frac
                    new_t      = abs(shares) * t_frac
                    base_shares += new_base
                    t_shares    += new_t
                    cash        += amount   # amount 为负（支出）
                    cum_invest  -= amount   # 累计投入增加

                elif "止盈" in ttype or "止损" in ttype:
                    # 从 T 仓卖出（止损时全清 T 仓）
                    sold = abs(shares)
                    sold = min(sold, t_shares)
                    t_shares = max(0.0, t_shares - sold)
                    cash    += amount

                trade_idx += 1

            base_vals[i]   = base_shares * close
            t_vals[i]      = t_shares    * close
            cash_vals[i]   = max(cash, 0.0)
            invest_vals[i] = cum_invest

        # ---- 堆叠面积图 ----
        ax.stackplot(
            dates,
            cash_vals, t_vals, base_vals,
            labels=["现金", "T仓市值（可操作）", "底仓市值（永锁）"],
            colors=["#B0BEC5", "#FFB74D", "#42A5F5"],
            alpha=0.75,
        )

        # ---- 累计投入折线 ----
        ax2 = ax.twinx()
        ax2.plot(dates, invest_vals, color="#D32F2F", linewidth=1.8,
                 linestyle="--", label="累计投入金额", zorder=5)
        ax2.set_ylabel("累计投入金额", fontsize=10, color="#D32F2F")
        ax2.tick_params(axis="y", labelcolor="#D32F2F")
        ax2.yaxis.set_major_formatter(
            FuncFormatter(lambda x, _: f"{x/1e4:.1f}万" if x >= 1e4 else f"{x:.0f}")
        )

        # ---- 建仓事件竖线 ----
        if not trades_df.empty:
            build_trades = trades_df[trades_df["type"].str.contains("建仓", na=False)]
            for _, row in build_trades.iterrows():
                ax.axvline(pd.to_datetime(row["date"]), color="#2E7D32",
                           linewidth=0.8, linestyle=":", alpha=0.7)

        ax.set_ylabel("市值 / 现金", fontsize=10)
        ax.yaxis.set_major_formatter(
            FuncFormatter(lambda x, _: f"{x/1e4:.1f}万" if x >= 1e4 else f"{x:.0f}")
        )

        # 合并两轴图例
        h1, l1 = ax.get_legend_handles_labels()
        h2, l2 = ax2.get_legend_handles_labels()
        ax.legend(h1 + h2, l1 + l2, loc="upper left", fontsize=8, ncol=4)
        ax.grid(True, alpha=0.3)

    # ------------------------------------------------------------------
    # 子图：完整交易流水表格
    # ------------------------------------------------------------------
    # ==================================================================
    # 交易流水 → Excel 导出
    # ==================================================================
    def export_trades_excel(
        self,
        trades_df: pd.DataFrame,
        initial_cap: float,
        symbol: str = "",
        save_filename: str = "trades.xlsx",
    ) -> str:
        """
        将交易流水导出为格式化 Excel 文件，包含两个 Sheet：
          Sheet1「交易流水」: 全部逐笔记录，带颜色标注 + 累计盈亏
          Sheet2「绩效摘要」: 建仓 / 止盈 / 止损分类统计

        参数
        ----
        trades_df     : run_simulation() 返回的 trades DataFrame
        initial_cap   : 初始资金（用于计算收益率）
        symbol        : 品种代码（写入表头）
        save_filename : 保存文件名（.xlsx）

        返回
        ----
        str : 保存的绝对路径
        """
        try:
            import openpyxl
            from openpyxl.styles import (
                PatternFill, Font, Alignment, Border, Side, numbers
            )
            from openpyxl.utils import get_column_letter
        except ImportError:
            raise ImportError(
                "导出 Excel 需要 openpyxl，请执行: pip install openpyxl"
            )

        save_path = os.path.join(self.output_dir, save_filename)
        wb = openpyxl.Workbook()

        # ================================================================
        # Sheet 1：交易流水
        # ================================================================
        ws = wb.active
        ws.title = "交易流水"

        # ---------- 颜色定义 ----------
        fill_header = PatternFill("solid", fgColor="1565C0")
        fill_build  = PatternFill("solid", fgColor="E8F5E9")   # 建仓：浅绿
        fill_tp     = PatternFill("solid", fgColor="FFF8E1")   # 止盈：浅黄
        fill_sl     = PatternFill("solid", fgColor="FFEBEE")   # 止损：浅红
        fill_even   = PatternFill("solid", fgColor="FAFAFA")
        fill_odd    = PatternFill("solid", fgColor="F0F4F8")
        font_header = Font(name="微软雅黑", bold=True, color="FFFFFF", size=10)
        font_body   = Font(name="微软雅黑", size=9)
        font_pos    = Font(name="微软雅黑", size=9, color="2E7D32", bold=True)
        font_neg    = Font(name="微软雅黑", size=9, color="C62828", bold=True)
        align_c     = Alignment(horizontal="center", vertical="center")
        align_r     = Alignment(horizontal="right",  vertical="center")
        thin        = Side(style="thin", color="CCCCCC")
        border      = Border(left=thin, right=thin, top=thin, bottom=thin)

        if trades_df.empty:
            ws["A1"] = f"{symbol} 暂无交易记录"
            ws["A1"].font = font_header
        else:
            df_out = trades_df.copy()
            df_out["date"] = pd.to_datetime(df_out["date"])

            # 计算各行的市值列（成交价 × 持仓数）
            df_out["base_value"] = df_out["base_shares_after"] * df_out["price"]
            df_out["t_value"]    = df_out["t_shares_after"]    * df_out["price"]
            df_out["total_shares_after"] = df_out["base_shares_after"] + df_out["t_shares_after"]
            # 浮动盈亏比 = (成交价 - 持仓均价) / 持仓均价（均价为0时显示 None）
            def _profit_ratio(row):
                ac = row.get("avg_cost", 0)
                if not ac or ac < 1e-6:
                    return None
                return (row.get("price", 0) - ac) / ac
            df_out["profit_ratio"] = df_out.apply(_profit_ratio, axis=1)

            # 计算累计盈亏（仅含止盈/止损的 amount 累加）——保留兼容旧逻辑
            cum_pnl = 0.0
            cum_list = []
            for _, row in df_out.iterrows():
                if "建仓" in str(row["type"]):
                    cum_list.append(None)
                else:
                    cum_pnl += float(row.get("amount", 0))
                    cum_list.append(round(cum_pnl, 4))
            df_out["cum_pnl"] = cum_list

            # 列定义：(header, key, width, number_fmt, alignment)
            align_l = Alignment(horizontal="left", vertical="center", wrap_text=True)
            COL_DEFS = [
                ("序号",         "_idx",              6,   "0",               align_c),
                ("日期",         "date",              13,  "YYYY-MM-DD",      align_c),
                ("操作类型",     "type",              16,  "@",               align_c),
                ("VIX档位",     "tier",              10,  "@",               align_c),
                ("股数",         "shares",            12,  "+0.0000;-0.0000", align_r),
                ("成交价",       "price",             12,  "0.0000",          align_r),
                ("金额",         "amount",            14,  "#,##0.00;[Red]-#,##0.00", align_r),
                ("涨跌幅",       "pnl_pct",           10,  "0.00%",           align_r),
                ("累计盈亏",     "cum_pnl",           14,  "#,##0.00;[Red]-#,##0.00", align_r),
                ("持仓总市值",   "total_mkt_value",   15,  "#,##0.00",        align_r),
                ("剩余总股数",   "total_shares_after",13,  "0.0000",          align_r),
                ("底仓股数",     "base_shares_after", 13,  "0.0000",          align_r),
                ("底仓市值",     "base_value",        14,  "#,##0.00",        align_r),
                ("T仓股数",     "t_shares_after",    13,  "0.0000",          align_r),
                ("T仓市值",     "t_value",           14,  "#,##0.00",        align_r),
                ("投入总金额",   "total_invested",    14,  "#,##0.00",        align_r),
                ("已实现盈亏",   "cum_realized_pnl",  14,  "#,##0.00;[Red]-#,##0.00", align_r),
                ("持仓均价",     "avg_cost",          12,  "0.0000",          align_r),
                ("盈亏比",       "profit_ratio",      10,  "0.00%",           align_r),
                ("交易原因",     "reason",            50,  "@",               align_l),
            ]
            n_cols = len(COL_DEFS)

            # ------ 第 1 行：备注行（显示策略计划投入金额）------
            fill_note = PatternFill("solid", fgColor="FFF9C4")
            font_note = Font(name="微软雅黑", bold=True, size=9, color="5D4037")
            note_text = f"【策略备注】计划投入总金额：{initial_cap:,.2f}"
            note_cell = ws.cell(row=1, column=1, value=note_text)
            note_cell.font      = font_note
            note_cell.fill      = fill_note
            note_cell.alignment = Alignment(horizontal="left", vertical="center")
            ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=n_cols)
            ws.row_dimensions[1].height = 20

            # ------ 第 2 行：表头 ------
            for c_idx, (header, _, width, _, _align) in enumerate(COL_DEFS, start=1):
                cell = ws.cell(row=2, column=c_idx, value=header)
                cell.fill      = fill_header
                cell.font      = font_header
                cell.alignment = align_c
                cell.border    = border
                ws.column_dimensions[get_column_letter(c_idx)].width = width

            ws.row_dimensions[2].height = 22
            ws.freeze_panes = "A3"   # 冻结备注行+表头行

            # ------ 写数据行（从第 3 行起）------
            for r_idx, (_, row) in enumerate(df_out.iterrows(), start=3):
                type_str = str(row.get("type", ""))
                if "建仓" in type_str:
                    row_fill = fill_build
                elif "止盈" in type_str:
                    row_fill = fill_tp
                elif "止损" in type_str:
                    row_fill = fill_sl
                elif r_idx % 2 == 0:
                    row_fill = fill_even
                else:
                    row_fill = fill_odd

                for c_idx, (_, key, _, num_fmt, _align) in enumerate(COL_DEFS, start=1):
                    if key == "_idx":
                        val = r_idx - 2   # 备注行占了1行，序号从1开始
                    else:
                        val = row.get(key)
                        if pd.isna(val) if not isinstance(val, str) else False:
                            val = None

                    cell = ws.cell(row=r_idx, column=c_idx, value=val)
                    cell.fill      = row_fill
                    cell.border    = border
                    cell.alignment = _align
                    cell.number_format = num_fmt

                    # 盈亏列字体着色
                    if key in ("amount", "cum_pnl", "cum_realized_pnl", "profit_ratio") and val is not None:
                        try:
                            cell.font = font_pos if float(val) >= 0 else font_neg
                        except (TypeError, ValueError):
                            cell.font = font_body
                    else:
                        cell.font = font_body

                ws.row_dimensions[r_idx].height = 18 if str(row.get("reason", "")) == "" else 36

            # 自动筛选
            ws.auto_filter.ref = ws.dimensions

        # ================================================================
        # Sheet 2：绩效摘要
        # ================================================================
        ws2 = wb.create_sheet("绩效摘要")
        ws2.column_dimensions["A"].width = 20
        ws2.column_dimensions["B"].width = 18
        ws2.column_dimensions["C"].width = 18
        ws2.column_dimensions["D"].width = 18

        summary_header = ["类别", "笔数", "总金额", "均价"]
        for c_idx, h in enumerate(summary_header, start=1):
            cell = ws2.cell(row=1, column=c_idx, value=h)
            cell.fill = fill_header
            cell.font = font_header
            cell.alignment = align_c
            cell.border = border
        ws2.row_dimensions[1].height = 22

        if not trades_df.empty:
            groups = [
                ("建仓",  fill_build),
                ("止盈",  fill_tp),
                ("止损",  fill_sl),
            ]
            r = 2
            for keyword, gfill in groups:
                sub = trades_df[trades_df["type"].str.contains(keyword, na=False)]
                cnt    = len(sub)
                total  = round(sub["amount"].sum(), 4) if cnt else 0
                avg_px = round(sub["price"].mean(), 4) if cnt else 0
                for c_idx, val in enumerate([keyword, cnt, total, avg_px], start=1):
                    cell = ws2.cell(row=r, column=c_idx, value=val)
                    cell.fill      = gfill
                    cell.font      = font_body
                    cell.alignment = align_c
                    cell.border    = border
                    if c_idx in (3, 4):
                        cell.number_format = "#,##0.0000"
                ws2.row_dimensions[r].height = 18
                r += 1

            # 合计行
            total_amt = round(trades_df["amount"].sum(), 4)
            for c_idx, val in enumerate(["合计", len(trades_df), total_amt, ""], start=1):
                cell = ws2.cell(row=r, column=c_idx, value=val)
                cell.fill = PatternFill("solid", fgColor="E3F2FD")
                cell.font = Font(name="微软雅黑", bold=True, size=9)
                cell.alignment = align_c
                cell.border = border
                if c_idx == 3:
                    cell.number_format = "#,##0.0000"
                    cell.font = font_pos if total_amt >= 0 else font_neg
                    cell.font = Font(
                        name="微软雅黑", bold=True, size=9,
                        color="2E7D32" if total_amt >= 0 else "C62828"
                    )

        wb.save(save_path)
        logger.info(
            f"[Visualizer] 交易流水 Excel 已保存至: {save_path}  "
            f"（共 {len(trades_df)} 笔记录）"
        )
        return save_path

    # ------------------------------------------------------------------
    # 工具：中文字体适配
    # ------------------------------------------------------------------
    @staticmethod
    def _setup_font():
        """设置中文字体，兼容 Windows / macOS / Linux"""
        import platform
        system = platform.system()
        if system == "Windows":
            font_candidates = ["Microsoft YaHei", "SimHei", "FangSong"]
        elif system == "Darwin":
            font_candidates = ["PingFang SC", "Heiti SC", "STHeiti"]
        else:
            font_candidates = ["WenQuanYi Micro Hei", "Noto Sans CJK SC", "DejaVu Sans"]

        from matplotlib import font_manager
        available = {f.name for f in font_manager.fontManager.ttflist}
        for font in font_candidates:
            if font in available:
                matplotlib.rcParams["font.family"] = font
                break
        else:
            # 未找到中文字体时，使用默认并警告
            logger.warning("[Visualizer] 未找到中文字体，图表可能出现乱码。"
                           "建议安装 Microsoft YaHei 或 SimHei 字体。")

        matplotlib.rcParams["axes.unicode_minus"] = False  # 解决负号显示问题
