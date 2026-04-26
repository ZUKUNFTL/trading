# =============================================================================
# run_valuation.py —— 基本面估值分析独立入口
#
# 用法（在项目根目录下执行）：
#   python run_valuation.py              # 使用 config.py 中的默认标的
#   python run_valuation.py nvda         # 分析 NVDA
#   python run_valuation.py msft         # 分析 MSFT
#   python run_valuation.py aapl --eps 6.42 --growth 0.12 --pe analyst
#
# 可修改的参数：见下方 ===== 配置区 =====
# =============================================================================

import sys, os
sys.path.insert(0, os.path.dirname(__file__))

from config import DATA_CONFIG, MARKET_CONFIG
from analysis.fundamental_valuation import (
    FundamentalValuator,
    print_valuation_report,
    print_event_report,
    print_earnings_history_report,
)

# ===== 配置区（按需修改） =====================================================

SYMBOL        = MARKET_CONFIG.get("symbol", "NVDA")   # 分析标的
PROXY         = DATA_CONFIG.get("proxy", "")           # 代理地址

# 估值参数
YEARS_FORWARD    = 1.0    # 折现年数（预测 1 年后的合理股价）
DISCOUNT_RATE    = 0.10   # 折现率（市场要求回报率，通常 10%）
MARGIN_OF_SAFETY = 0.20   # 安全边际阈值（超过此值才视为「低估」）

# 增速覆盖（None = 自动从 yfinance 获取；填入小数如 0.35 表示 35%）
GROWTH_RATE_OVERRIDE = None

# 手动输入 EPS（None = 自动获取；当 Yahoo API 限流时可在此填入）
# NVDA TTM EPS 参考：FY2025 全年 ~2.94 美元，前向分析师预期 ~4.3 美元
EPS_OVERRIDE = None   # 示例： EPS_OVERRIDE = 2.94

# PE 估值方法：
#   "growth"  — 保守增速定价（默认，科技股专用；增速×0.7，按区间匹配PE）
#   "analyst" — 分析师目标价折现（需 Yahoo 返回 targetMeanPrice）
FAIR_PE_METHOD = "growth"
# 历史回测日期（None = 分析当下；填入日期如 "2023-01-01" 表示以该日为基准进行历史估值）
AS_OF_DATE = None   # 示例： AS_OF_DATE = "2023-01-01"
# 事件冲击统计窗口（事件后 N 个交易日）
EVENT_LOOKFORWARD_DAYS = 20

# 是否打印每个事件的明细
SHOW_EVENT_DETAIL = True

# 历史财报节点分析：取最近 N 季（0 = 不打印）
EARNINGS_HISTORY_QUARTERS = 4

# =============================================================================

def main():
    date_hint = f"回测至 {AS_OF_DATE}" if AS_OF_DATE else "当前时点"
    print(f"\n正在分析 {SYMBOL}（{date_hint}），请稍候（首次运行需拉取网络数据）…")

    if AS_OF_DATE and not EPS_OVERRIDE:
        print("注意：历史回测模式下，EPS 仍来自 yfinance 当前值，"
              "建议配合 --eps 传入对应日期的历史 EPS 以提高准确性。")

    valuator = FundamentalValuator(
        symbol           = SYMBOL,
        proxy            = PROXY,
        years_forward    = YEARS_FORWARD,
        discount_rate    = DISCOUNT_RATE,
        margin_of_safety = MARGIN_OF_SAFETY,
        as_of_date       = AS_OF_DATE,
    )

    # ── 层2 + 层3：综合估值（含宏观催化PE调整）────────────────────
    # buy_zone_analysis 内部会自动：
    #   1. 统计历史宏观事件平均冲击幅度
    #   2. 计算未来90天即将事件的PE催化系数
    #   3. 用催化调整后的PE推算合理价格
    zone = valuator.buy_zone_analysis(
        growth_rate          = GROWTH_RATE_OVERRIDE,
        fair_pe_method       = FAIR_PE_METHOD,
        event_lookforward    = EVENT_LOOKFORWARD_DAYS,
        eps                  = EPS_OVERRIDE,
    )

    # 优先打印「催化调整后」估值报告；无调整时与基础版相同
    val_to_print = zone.get("valuation_adjusted") or zone.get("valuation")
    print_valuation_report(val_to_print)

    # ── 层1：宏观事件冲击明细 ────────────────────────────────────────
    ev_detail  = valuator.analyze_event_impact(lookforward_days=EVENT_LOOKFORWARD_DAYS)
    ev_summary = zone.get("event_summary", pd.DataFrame())
    if SHOW_EVENT_DETAIL:
        print_event_report(ev_detail, ev_summary)
    else:
        print_event_report(pd.DataFrame(), ev_summary)

    print("=" * 60)
    print("  综合买入区间判断")
    print("=" * 60)

    upcoming = zone.get("upcoming")
    if upcoming is not None and not upcoming.empty:
        print("\n【未来90天已知宏观事件】")
        print(upcoming.to_string(index=False))
    else:
        print("\n【未来90天已知宏观事件】暂无内置事件（可在 MACRO_EVENTS 中追加）")

    print(f"\n{zone.get('final_signal')}\n")
    print("=" * 60)

    # ── 历史财报节点估值追踪 ────────────────────────────────────
    if EARNINGS_HISTORY_QUARTERS > 0:
        eh_result = valuator.earnings_history_analysis(quarters=EARNINGS_HISTORY_QUARTERS)
        print_earnings_history_report(eh_result)


if __name__ == "__main__":
    import argparse
    import pandas as pd   # noqa: F401（供 print_event_report 局部使用）

    parser = argparse.ArgumentParser(description="基本面估值分析")
    parser.add_argument(
        "symbol", nargs="?", default=None,
        help="股票代码，如 nvda / msft / aapl（不区分大小写）"
    )
    parser.add_argument(
        "--eps", type=float, default=None,
        help="手动指定 TTM EPS（Yahoo 限流时使用）"
    )
    parser.add_argument(
        "--growth", type=float, default=None,
        help="手动指定增速，小数形式（如 0.35 表示 35%%）"
    )
    parser.add_argument(
        "--pe", choices=["growth", "analyst"], default=None,
        help="PE 估值方法：growth（默认，保守增速定价）/ analyst（分析师目标价折现）"
    )
    parser.add_argument(
        "--date", type=str, default=None, metavar="YYYY-MM-DD",
        help="历史回测日期，以该日收盘价为基准（建议配合 --eps 使用）"
    )
    parser.add_argument(
        "--history", type=int, nargs="?", const=12, default=None, metavar="N",
        help="打印最近 N 季财报节点的历史PE/EPS追踪（默认 12 季）"
    )
    args = parser.parse_args()

    # 命令行参数覆盖配置区默认值
    if args.symbol:
        SYMBOL = args.symbol.upper()
    if args.eps is not None:
        EPS_OVERRIDE = args.eps
    if args.growth is not None:
        GROWTH_RATE_OVERRIDE = args.growth
    if args.pe is not None:
        FAIR_PE_METHOD = args.pe
    if args.date is not None:
        AS_OF_DATE = args.date
    if args.history is not None:
        EARNINGS_HISTORY_QUARTERS = args.history

    main()
