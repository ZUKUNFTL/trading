# =============================================================================
# strategy/contrarian_strategy.py —— 左侧逆势加仓策略（VIX 动态分级）
#
# 核心规则（全量化，无主观干预）：
#
#   【建仓规则】
#     - 以近 lookback_high 个交易日最高收盘价为"阶段高点"
#     - 下跌 initial_drop（默认 15%）触发第 1 档建仓
#     - 后续每跌 tranche_drop_step（默认 4%）触发下一档，共 4 档
#
#   【仓位结构 5:5 分仓】
#     - 底仓 50%：每档资金的 base_ratio 比例，永久持有，永不卖出
#     - T 仓 50%：每档资金的 t_ratio 比例，用于止盈 / 止损 / 波段
#
#   【止盈规则】
#     - 以第 1 档成本为基准
#     - 上涨 take_profit_trigger（默认 20%）时启动首次止盈
#     - 每再上涨 take_profit_step（默认 4%），卖出当前 T 仓剩余的 50%（循环）
#
#   【VIX 分级加仓权重】
#     低恐慌（VIX<20）    : 2 : 3 : 3 : 2   均衡布局
#     中性（20≤VIX<30）  : 1.5:3:3.5:2     后移重心
#     高恐慌（30≤VIX<40）: 1:2.5:3.5:3     压缩前期
#     极度恐慌（VIX≥40） : 0.5:2:3:4.5     极度后移
#
#   【VIX 分级动态止损】（整体持仓浮亏触发）
#     low     VIX<20   : 浮亏 -35% → 清 T 仓
#     neutral 20-30    : 浮亏 -32% → 清 T 仓
#     high    30-40    : 浮亏 -28% → 清 T 仓 + 停止加仓
#     extreme VIX≥40   : 浮亏 -20% → 清 T 仓 + 停止加仓
#
#   【硬性原则】
#     - 未到达指定跌幅绝不加仓
#     - 未到达止盈阈值不主动卖出
#     - 所有加减仓全部量化条件触发，无主观操作
#
# 使用方式：
#   1. 常规信号（兼容现有 BacktestEngine，精度略低）：
#        strategy = ContrarianStrategy(STRATEGY_CONFIG["contrarian"])
#        df_with_signals = strategy.generate_signals(df)
#
#   2. 专用完整模拟（底仓/T仓双账户，结果更精确，推荐）：
#        result = strategy.run_simulation(df, initial_capital=100_000)
#        # result["equity_curve"], result["trades"], result["metrics"]
# =============================================================================

import numpy as np
import pandas as pd
import logging

from .base_strategy import BaseStrategy

logger = logging.getLogger(__name__)


def _vix_tier(vix: float) -> str:
    """将 VIX 值映射到四档风险标签"""
    if vix < 20:
        return "low"
    if vix < 30:
        return "neutral"
    if vix < 40:
        return "high"
    return "extreme"


class ContrarianStrategy(BaseStrategy):
    """
    左侧逆势加仓策略（Contrarian DCA with VIX Scaling）

    配置项见 config.py STRATEGY_CONFIG["contrarian"]。
    推荐通过 run_simulation() 运行以获取完整的双仓位绩效报告。
    """

    # ---------- VIX 分级加仓权重默认值 ----------
    _DEFAULT_VIX_RATIOS: dict = {
        "low":     [2,   3,   3,   2  ],
        "neutral": [1.5, 3,   3.5, 2  ],
        "high":    [1,   2.5, 3.5, 3  ],
        "extreme": [0.5, 2,   3,   4.5],
    }

    # ---------- VIX 分级止损默认阈值 ----------
    _DEFAULT_VIX_STOP: dict = {
        "low":     -0.35,
        "neutral": -0.32,
        "high":    -0.28,
        "extreme": -0.20,
    }

    # ------------------------------------------------------------------
    # generate_signals：与现有 BacktestEngine 兼容的入口
    # ------------------------------------------------------------------
    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        """
        生成交易信号（兼容现有 BacktestEngine）。

        内部调用 run_simulation()，提取 signal 列及辅助信息列：
          signal         : +1 买入 / -1 卖出 / 0 持仓
          position_ratio : 本次操作建议占总资金的比例
          tranche_num    : 当前属于第几档建仓（1-4）
          vix_tier       : 当日 VIX 档位标签
          action_desc    : 操作描述文本（便于调试）

        注意：底仓/T仓精确分账需使用 run_simulation()。
        """
        result = self.run_simulation(df, initial_capital=1_000_000)
        return result["df_signals"]

    # ------------------------------------------------------------------
    # run_simulation：底仓 / T 仓双账户完整模拟（主要接口）
    # ------------------------------------------------------------------
    def run_simulation(
        self,
        df: pd.DataFrame,
        initial_capital: float = 100_000,
    ) -> dict:
        """
        基于底仓 / T 仓双账户模型执行完整策略模拟。

        参数
        ----
        df              : 含 OHLCV 列的 DataFrame；
                          若含 'vix' 列则启用 VIX 四档分级，否则默认 20（中性）
        initial_capital : 初始资金

        返回
        ----
        dict：
            df_signals   : 原始 df 副本，附加 signal / position_ratio /
                           tranche_num / vix_tier / action_desc 列
            equity_curve : pd.Series，每日总资产（底仓 + T 仓 + 现金）
            trades       : pd.DataFrame，逐笔交易记录
            metrics      : dict，绩效指标汇总
            base_shares  : float，最终底仓持股数（永锁仓位）
            t_shares     : float，最终 T 仓持股数
        """
        p = self.params

        # ---------- 参数读取 ----------
        initial_drop  = float(p.get("initial_drop",           0.15))
        tranche_step  = float(p.get("tranche_drop_step",      0.04))
        num_tranches  = int(  p.get("num_tranches",           4   ))
        base_frac     = float(p.get("base_ratio",             0.50))
        t_frac        = float(p.get("t_ratio",                0.50))
        tp_trigger    = float(p.get("take_profit_trigger", 0.20))
        tp_step       = float(p.get("take_profit_step",    0.04))
        tp_rounds     = int(  p.get("take_profit_rounds",  4   ))   # 止盈总档数
        lookback      = int(  p.get("lookback_high",       60  ))

        # VIX 分级权重（优先读配置，缺省用默认值）
        cfg_ratios = p.get("vix_tranche_ratios", {})
        vix_ratios = {
            tier: cfg_ratios.get(tier, self._DEFAULT_VIX_RATIOS[tier])
            for tier in ("low", "neutral", "high", "extreme")
        }

        # VIX 分级止损（优先读配置，缺省用默认值）
        cfg_stop = p.get("vix_stop_loss", {})
        vix_stop = {
            tier: float(cfg_stop.get(tier, self._DEFAULT_VIX_STOP[tier]))
            for tier in ("low", "neutral", "high", "extreme")
        }

        # ---------- 数组准备 ----------
        df       = df.copy()
        closes   = df["close"].values.astype(float)
        n        = len(closes)
        has_vix  = "vix" in df.columns

        if not has_vix:
            logger.warning(
                "[Contrarian] DataFrame 中无 'vix' 列，VIX 默认 20（neutral 档）。"
                "可通过 DataFetcher.fetch_vix() 预先合并 VIX 数据以启用动态分级。"
            )

        # ---------- 输出数组 ----------
        equity_arr    = np.zeros(n, dtype=float)
        signals_arr   = np.zeros(n, dtype=int)
        pos_ratio_arr = np.zeros(n, dtype=float)
        tranche_arr   = np.zeros(n, dtype=int)
        tier_arr      = [""] * n
        action_arr    = [""] * n

        # ---------- 状态变量 ----------
        cash              = float(initial_capital)
        base_shares       = 0.0    # 底仓（永锁，永不减少，任何操作均不得触碰）
        t_shares          = 0.0    # T 仓（可操作：止盈/止损）
        t_shares_at_start = 0.0    # 本轮建仓完毕时的 T 仓初始总量（用于等额止盈计算）
        stage_high        = None   # 阶段高点（收盘价计算）
        tranches_done     = 0      # 已建仓档数（0 = 未开始）
        first_cost        = 0.0    # 第一档买入价（止盈基准）
        avg_cost          = 0.0    # 整体持仓均价（止损基准）
        stop_adding       = False  # True = 风控触发，停止加仓
        t_cleared         = False  # True = T 仓已清
        tp_levels_hit     = 0      # 已触发的止盈档数
        cum_realized_pnl  = 0.0    # 累计已实现盈亏
        total_invested    = 0.0    # 累计投入本金（含多轮）
        next_trigger_px   = None   # 下档建仓触发价（链式计算：第1档=高点×(1-drop)，后续=上档买价×(1-step)）
        base_locked       = False  # True = 底仓已锁定（首次完成{num_tranches}档后永久为 True）
        trades            = []     # 交易流水

        # ------------------------------------------------------------------
        # 辅助：计算各档触发价
        # 注：已废弃，触发价改为链式动态计算（见逐Bar状态机）
        # ------------------------------------------------------------------

        # ------------------------------------------------------------------
        # 逐 Bar 状态机
        # ------------------------------------------------------------------
        for i in range(n):
            close_px     = closes[i]
            vix          = float(df["vix"].iat[i]) if has_vix else 20.0
            tier         = _vix_tier(vix)
            tier_arr[i]  = tier
            total_shares = base_shares + t_shares

            # ==============================================================
            # 最高优先级：T 仓清空 → 重置，开启下一轮循环
            #   必须放在 stage_high 更新和建仓检查之前，防止用旧高点立即触发建仓
            #   底仓永不重置，仅 T 仓状态归零
            # ==============================================================
            if tranches_done > 0 and t_shares < 1e-9 and (tp_levels_hit >= tp_rounds or t_cleared):
                logger.info(
                    f"[Contrarian] bar={i} {df.index[i].date()} | "
                    f"T仓清空，重置状态 | 原高点={stage_high:.2f} → 新起点={close_px:.2f} | "
                    f"底仓持续持有{base_shares:.4f}股"
                )
                tranches_done     = 0
                t_cleared         = False
                stop_adding       = False
                tp_levels_hit     = 0
                t_shares_at_start = 0.0
                first_cost        = 0.0
                next_trigger_px   = None   # 重置后由 stage_high 更新时重新计算
                stage_high        = close_px   # 初始值，下方会被60日最高价覆盖
                # total_invested 随止盈逐步扣回，此处应已自然归零，不需手动清零

            # ---- 更新阶段高点（仅在 0 档未开仓且未停止加仓时滚动更新）----
            if tranches_done == 0 and not stop_adding:
                start      = max(0, i - lookback + 1)
                stage_high = float(np.max(closes[start : i + 1]))
                # 第1档触发价随高点滚动更新
                next_trigger_px = stage_high * (1.0 - initial_drop)

            equity_arr[i] = cash + total_shares * close_px

            if stage_high is None or next_trigger_px is None:
                continue

            # ==============================================================
            # 优先级 1：风控止损检查
            #   - 整体浮亏超过 VIX 分级阈值 → 清 T 仓（底仓永远不动）
            #   - high / extreme 档额外触发"停止加仓"
            # ==============================================================
            if total_shares > 0.0 and avg_cost > 0.0 and not t_cleared:
                pnl_pct   = (close_px - avg_cost) / avg_cost
                sl_thresh = vix_stop[tier]

                if pnl_pct <= sl_thresh and t_shares > 1e-9:
                    proceeds       = t_shares * close_px
                    trade_pnl      = proceeds - t_shares * avg_cost
                    cum_realized_pnl += trade_pnl
                    total_invested -= t_shares * avg_cost   # 按成本价扛回投入金额
                    cash          += proceeds
                    signals_arr[i] = -1
                    pos_ratio_arr[i] = -(t_shares / max(total_shares, 1e-9))
                    reason = (
                        f"整体浮亏{pnl_pct:.1%} 触及 VIX-{tier} 止损线{sl_thresh:.0%}，"
                        f"清出全部T仓{t_shares:.4f}股"
                        + ("，同时停止后续加仓" if tier in ("high", "extreme") else "")
                    )
                    desc = f"【止损-清T仓】{reason} | 成交{close_px:.2f} | 回收{proceeds:.2f}"
                    action_arr[i] = desc
                    trades.append({
                        "date":             df.index[i],
                        "type":             "止损清T仓",
                        "tier":             tier,
                        "shares":           -t_shares,
                        "price":            close_px,
                        "amount":           proceeds,
                        "pnl_pct":          pnl_pct,
                        "reason":           reason,
                        "trade_pnl":        trade_pnl,
                        "cum_realized_pnl": cum_realized_pnl,
                        "total_invested":   total_invested,
                        "base_shares_after": base_shares,
                        "t_shares_after":   0.0,
                        "total_mkt_value":  base_shares * close_px,   # T仓已清
                        "avg_cost":         avg_cost,
                    })
                    logger.info(f"[Contrarian] bar={i} | {desc}")
                    t_shares     = 0.0
                    t_cleared    = True
                    if tier in ("high", "extreme"):
                        stop_adding = True
                    equity_arr[i] = cash + base_shares * close_px   # 底仓不变
                    continue

            # ==============================================================
            # 优先级 2：止盈检查（等额分 tp_rounds 份，底仓永不触碰）
            #   - 以第 1 档成本为基准，每档涨幅 = trigger + n×step
            #   - 每次卖出 初始T仓总量 / tp_rounds（等额），最后一档清空剩余
            # ==============================================================
            if first_cost > 0.0 and t_shares > 1e-9 \
                    and not t_cleared and tp_levels_hit < tp_rounds:
                gain_pct = (close_px - first_cost) / first_cost
                next_tp  = tp_trigger + tp_levels_hit * tp_step

                if gain_pct >= next_tp:
                    # 首次止盈时若初始量未记录（建仓档数未满），用当前 t_shares 初始化
                    if t_shares_at_start < 1e-9:
                        t_shares_at_start = t_shares
                    # 最后一档：清出剩余全部 T 仓；其余档：等额 1/tp_rounds
                    is_last  = (tp_levels_hit == tp_rounds - 1)
                    sell_shr = t_shares if is_last else t_shares_at_start / tp_rounds
                    sell_shr = min(sell_shr, t_shares)   # 防止超卖
                    proceeds = sell_shr * close_px
                    pnl      = proceeds - sell_shr * avg_cost
                    cum_realized_pnl += pnl
                    total_invested -= sell_shr * avg_cost   # 按成本价扛回投入金额
                    cash          += proceeds
                    tp_levels_hit += 1
                    signals_arr[i] = -1
                    pos_ratio_arr[i] = -(sell_shr / max(base_shares + t_shares, 1e-9))
                    tp_label = f"止盈第{tp_levels_hit}/{tp_rounds}档"
                    if is_last:
                        tp_label += "(清仓)"
                    reason = (
                        f"以第1档成本{first_cost:.2f}为基准，涨幅{gain_pct:.1%} "
                        f"≥ 目标{next_tp:.0%}（第{tp_levels_hit}档 / 共{tp_rounds}档），"
                        f"等额卖出{sell_shr:.4f}股，底仓{base_shares:.4f}股保持不动"
                    )
                    desc = f"【{tp_label}】{reason} | 成交{close_px:.2f} | 盈利{pnl:+.2f}"
                    action_arr[i] = desc
                    t_shares_after_tp = t_shares - sell_shr
                    trades.append({
                        "date":             df.index[i],
                        "type":             tp_label,
                        "tier":             tier,
                        "shares":           -sell_shr,
                        "price":            close_px,
                        "amount":           proceeds,
                        "pnl_pct":          gain_pct,
                        "reason":           reason,
                        "trade_pnl":        pnl,
                        "cum_realized_pnl": cum_realized_pnl,
                        "total_invested":   total_invested,
                        "base_shares_after": base_shares,
                        "t_shares_after":   t_shares_after_tp,
                        "total_mkt_value":  (base_shares + t_shares_after_tp) * close_px,
                        "avg_cost":         avg_cost,
                    })
                    logger.info(f"[Contrarian] bar={i} | {desc}")
                    t_shares     -= sell_shr
                    equity_arr[i] = cash + (base_shares + t_shares) * close_px
                    continue

            # ==============================================================
            # 优先级 3：建仓逻辑
            #   - 只要价格跌破当档触发价（且未停止加仓），立即执行
            #   - 资金分配：initial_capital × (本档权重 / 权重总和)
            #   - 买入股数按底仓 / T 仓比例拆分
            # ==============================================================
            if tranches_done < num_tranches and not stop_adding:
                trigger_px = next_trigger_px

                if close_px <= trigger_px:
                    ratios       = vix_ratios[tier]
                    total_weight = sum(ratios)
                    this_weight  = ratios[tranches_done]

                    # 本档分配资金（基于初始本金），同时确保挖仓总金额不超过 initial_capital
                    alloc_cash = initial_capital * (this_weight / total_weight)
                    remaining_budget = max(0.0, initial_capital - total_invested)
                    alloc_cash = min(alloc_cash, cash, remaining_budget)   # 不超现金且不超剩余本金预算
                    if alloc_cash <= 1e-6:
                        equity_arr[i] = cash + (base_shares + t_shares) * close_px
                        continue

                    new_total  = alloc_cash / close_px
                    # 底仓锁定后：后续所有建仓全部进 T 仓，底仓不再增加
                    if base_locked:
                        new_base = 0.0
                        new_t    = new_total
                    else:
                        new_base = new_total * base_frac
                        new_t    = new_total * t_frac
                    old_total  = base_shares + t_shares

                    # 更新均价
                    if tranches_done == 0:
                        first_cost    = close_px
                        t_cleared     = False
                        tp_levels_hit = 0
                        if old_total < 1e-9:
                            # 第一轮首档，尚无任何持仓，直接以成交价作均价
                            avg_cost = close_px
                        else:
                            # 后续轮次首档，底仓仍在，需与底仓加权
                            avg_cost = (
                                (avg_cost * old_total + close_px * new_total)
                                / (old_total + new_total)
                            )
                    else:
                        avg_cost = (
                            (avg_cost * old_total + close_px * new_total)
                            / (old_total + new_total)
                        )

                    total_invested += alloc_cash
                    cash          -= alloc_cash
                    base_shares   += new_base
                    t_shares      += new_t
                    tranches_done += 1

                    # 全部档位建完时锁定 T 仓初始量（供等额止盈计算）
                    if tranches_done == num_tranches:
                        t_shares_at_start = t_shares
                        base_locked = True   # 底仓永久锁定，后续轮次建仓全部进 T 仓

                    # 链式触发价：下档 = 本次买入价 × (1 - tranche_step)
                    next_trigger_px = close_px * (1.0 - tranche_step)

                    drop_from_high = (stage_high - close_px) / stage_high
                    base_note = "(底仓已锁定，本次全部进 T 仓)" if base_locked and new_base < 1e-9 else f"底仓+{new_base:.4f}股(永锁)"
                    reason = (
                        f"价格{close_px:.2f}较阶段高点{stage_high:.2f}下跌{drop_from_high:.1%}，"
                        f"触发第{tranches_done}/{num_tranches}档建仓（VIX-{tier}权重{this_weight}/{total_weight}），"
                        f"{base_note} T仓+{new_t:.4f}股，均价→{avg_cost:.2f}，"
                        + (f"下档触发价→{next_trigger_px:.2f}（再跌{tranche_step:.0%}触发）"
                           if tranches_done < num_tranches else "已完成全部建仓")
                    )
                    signals_arr[i]   = 1
                    pos_ratio_arr[i] = this_weight / total_weight
                    tranche_arr[i]   = tranches_done
                    desc = f"【建仓第{tranches_done}/{num_tranches}档】{reason}"
                    action_arr[i] = desc
                    trades.append({
                        "date":             df.index[i],
                        "type":             f"建仓第{tranches_done}档",
                        "tier":             tier,
                        "shares":           new_total,
                        "price":            close_px,
                        "amount":           -alloc_cash,
                        "pnl_pct":          0.0,
                        "reason":           reason,
                        "trade_pnl":        0.0,
                        "cum_realized_pnl": cum_realized_pnl,
                        "total_invested":   total_invested,
                        "base_shares_after": base_shares,
                        "t_shares_after":   t_shares,
                        "total_mkt_value":  (base_shares + t_shares) * close_px,
                        "avg_cost":         avg_cost,
                    })
                    logger.info(f"[Contrarian] bar={i} | {desc}")
                    equity_arr[i] = cash + (base_shares + t_shares) * close_px

        # ------------------------------------------------------------------
        # 汇总输出
        # ------------------------------------------------------------------
        equity_series = pd.Series(equity_arr, index=df.index, name="equity")

        df["signal"]         = signals_arr
        df["position_ratio"] = pos_ratio_arr
        df["tranche_num"]    = tranche_arr
        df["vix_tier"]       = tier_arr
        df["action_desc"]    = action_arr

        trades_df = pd.DataFrame(trades) if trades else pd.DataFrame(
            columns=["date", "type", "tier", "shares", "price", "amount", "pnl_pct",
                     "reason", "trade_pnl", "cum_realized_pnl", "total_invested",
                     "base_shares_after", "t_shares_after", "total_mkt_value", "avg_cost"]
        )

        # 绩效指标
        rets       = equity_series.pct_change().dropna()
        total_ret  = float(equity_series.iloc[-1] / initial_capital - 1)
        n_days     = max((df.index[-1] - df.index[0]).days, 1)
        annual_ret = float((1 + total_ret) ** (365.25 / n_days) - 1)
        peak       = equity_series.cummax()
        drawdown   = (equity_series - peak) / peak
        max_dd     = float(drawdown.min())
        sharpe     = (
            float(rets.mean() / rets.std() * np.sqrt(252))
            if rets.std() > 1e-10 else 0.0
        )

        # 卖出交易胜率
        sell_trades = (
            trades_df[trades_df["shares"] < 0]
            if len(trades_df) else pd.DataFrame()
        )
        win_rate = (
            float((sell_trades["pnl_pct"] > 0).sum() / len(sell_trades))
            if len(sell_trades) else 0.0
        )

        metrics = {
            "total_return":  total_ret,
            "annual_return": annual_ret,
            "max_drawdown":  max_dd,
            "sharpe_ratio":  sharpe,
            "win_rate":      win_rate,
            "total_trades":  len(trades_df),
            "final_equity":  float(equity_series.iloc[-1]),
            "base_shares":   base_shares,
            "t_shares":      t_shares,
        }

        return {
            "df_signals":   df,
            "equity_curve": equity_series,
            "trades":       trades_df,
            "metrics":      metrics,
            "base_shares":  base_shares,
            "t_shares":     t_shares,
        }
