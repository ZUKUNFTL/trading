"""
strategy/contrarian/backtest.py — 左侧逆势加仓策略回测 Demo
使用长桥API拉取QQQ历史日线，在本地模拟运行策略逻辑。

用法:
  python strategy/contrarian/backtest.py                # 默认回测近2年
  python strategy/contrarian/backtest.py --days 500     # 指定回测天数
  python strategy/contrarian/backtest.py --capital 200000 --drop 0.12
"""

import os
import argparse
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
try:
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment, numbers
    from openpyxl.utils import get_column_letter
    _HAS_OPENPYXL = True
except ImportError:
    _HAS_OPENPYXL = False

# ── 加载 .env ───────────────────────────────────────────────────────────────
def _load_env():
    env_path = Path(__file__).parent.parent.parent / '.env'
    if env_path.exists():
        with open(env_path, encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if line and '=' in line and not line.startswith('#'):
                    k, v = line.split('=', 1)
                    os.environ.setdefault(k.strip(), v.strip().strip('"'))

_load_env()

from longbridge.openapi import Config, QuoteContext, AdjustType, Period

TZ_ET = ZoneInfo("America/New_York")

# ── 从根目录 config.py 加载 CONTRARIAN 参数覆盖 ────────────────────────────
try:
    import importlib.util
    _cfg_path = Path(__file__).parent.parent.parent / 'config.py'
    _spec = importlib.util.spec_from_file_location('_root_config', _cfg_path)
    _root_cfg = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(_root_cfg)
    _OVERRIDE = getattr(_root_cfg, 'CONTRARIAN', {})
except Exception:
    _OVERRIDE = {}

DEFAULT_CONFIG = {
    **{
        'symbol':              'QQQ.US',
        'initial_capital':     100_000.0,
        'initial_drop':        0.15,
        'tranche_drop_step':   0.04,
        'num_tranches':        4,
        'base_ratio':          0.50,
        't_ratio':             0.50,
        'take_profit_trigger': 0.20,
        'take_profit_step':    0.04,
        'take_profit_rounds':  4,
        'lookback_high':       60,
        'stop_loss_pct':       -0.32,
        'tranche_weights':     [1, 1, 1, 1],
    },
    **_OVERRIDE,
}


def _normalize(weights):
    s = sum(weights)
    return [w / s for w in weights]


def _fetch_history(symbol: str, days: int, forward_adjust: bool = True) -> list[dict]:
    """从长桥拉取历史日线（最多1000根）
    forward_adjust=True：前复权（推荐，自动处理股票拆合股）
    forward_adjust=False：不复权（原始价格，含股票拆股跳价，可能影响回测准确性）
    """
    config = Config.from_apikey_env()
    ctx = QuoteContext(config)
    count = min(days + 100, 1000)
    adj = AdjustType.ForwardAdjust if forward_adjust else AdjustType.NoAdjust
    bars = ctx.history_candlesticks_by_offset(
        symbol, Period.Day, adj, False, count
    )
    result = []
    for b in bars:
        result.append({
            'date':   str(b.timestamp)[:10],
            'close':  float(b.close),
            'high':   float(b.high),
            'low':    float(b.low),
            'open':   float(b.open),
            'volume': int(b.volume),
        })
    adj_label = '前复权' if forward_adjust else '不复权⚠'
    print(f"[数据] 拉取 {symbol} 历史日线 {len(result)} 根 "
          f"({result[0]['date']} ~ {result[-1]['date']}) [{adj_label}]")
    if not forward_adjust:
        print("  ⚠ 警告: 不复权模式下，若标的发生过拆合股，60日滚动高点计算会混入拆股前高价，"
              "导致触发价异常偏高，影响回测准确性。")
    return result


class ContrarianBacktest:

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.reset()

    def reset(self):
        self.stage_high        = 0.0
        self.next_trigger_px   = None
        self.tranches_done     = 0
        self.base_shares       = 0
        self.t_shares          = 0
        self.avg_cost          = 0.0
        self.first_cost        = None
        self.base_locked       = False
        self.stop_adding       = False
        self.t_cleared         = False
        self.tp_levels_hit     = 0
        self.t_shares_at_start = 0
        self.remaining_budget  = self.cfg['initial_capital']
        self.total_invested    = 0.0
        self.total_realized    = 0.0
        self.rounds            = 0
        self.trades            = []
        self.equity_curve      = []
        self.trigger_log       = []   # 每日触发跟踪日志

    def _calc_tranche_budget(self, tranche_idx: int) -> float:
        weights = _normalize(self.cfg['tranche_weights'][:self.cfg['num_tranches']])
        alloc = self.cfg['initial_capital'] * weights[tranche_idx]
        return min(alloc, self.remaining_budget)

    def _calc_shares(self, budget: float, price: float, ratio: float) -> int:
        return max(int(budget * ratio / price), 0)

    def _update_avg_cost(self, added_shares: int, price: float):
        total = self.base_shares + self.t_shares + added_shares
        if total == 0:
            self.avg_cost = 0.0
        else:
            self.avg_cost = ((self.base_shares + self.t_shares) * self.avg_cost
                             + added_shares * price) / total

    def _record(self, date_str, action, qty, price, reason, extra=None):
        entry = {
            'date':     date_str,
            'action':   action,
            'qty':      qty,
            'price':    round(price, 4),
            'reason':   reason,
            'base':     self.base_shares,
            't':        self.t_shares,
            'avg_cost': round(self.avg_cost, 4),
        }
        if extra:
            entry.update(extra)
        self.trades.append(entry)

    def run(self, bars: list[dict], warmup: int = None) -> dict:
        """
        逐Bar运行回测状态机
        bars: 按时间从旧到新排列的日线列表
        warmup: 预热根数（用于计算初始阶段高点，默认=lookback_high）
        """
        if warmup is None:
            warmup = self.cfg['lookback_high']

        self.reset()
        lb  = self.cfg['lookback_high']
        cfg = self.cfg

        for i, bar in enumerate(bars):
            price    = bar['close']
            date_str = bar['date']

            total_shares = self.base_shares + self.t_shares
            equity       = self.remaining_budget + total_shares * price + self.total_realized
            self.equity_curve.append({'date': date_str, 'equity': equity, 'price': price})

            # 预热期只更新高点
            if i < warmup:
                window = bars[max(0, i - lb + 1): i + 1]
                self.stage_high = max(b['close'] for b in window)
                self.next_trigger_px = self.stage_high * (1 - cfg['initial_drop'])
                continue

            # 每日快照（用于 --show-triggers 诊断）
            drop_from_high = ((price - self.stage_high) / self.stage_high
                              if self.stage_high > 0 else 0)
            gap_to_trigger = ((price - self.next_trigger_px) / self.next_trigger_px
                              if self.next_trigger_px else None)
            self.trigger_log.append({
                'date':           date_str,
                'price':          price,
                'stage_high':     self.stage_high,
                'trigger_px':     self.next_trigger_px,
                'drop_pct':       round(drop_from_high, 4),
                'gap_pct':        round(gap_to_trigger, 4) if gap_to_trigger is not None else None,
                'tranches_done':  self.tranches_done,
                'budget_left':    round(self.remaining_budget, 0),
            })

            # 优先级0: T仓清空 → 重置轮次
            if self.t_shares == 0 and self.tranches_done > 0 and not self.t_cleared:
                self.t_cleared         = True
                self.tranches_done     = 0
                self.next_trigger_px   = None
                self.first_cost        = None
                self.tp_levels_hit     = 0
                self.t_shares_at_start = 0
                self.stop_adding       = False
                self.rounds           += 1

            # 优先级1: 更新阶段高点（仅第0档未开始时）
            if self.tranches_done == 0:
                window = bars[max(0, i - lb + 1): i + 1]
                self.stage_high = max(b['close'] for b in window)
                self.next_trigger_px = self.stage_high * (1 - cfg['initial_drop'])

            # 优先级2: 风控止损
            if total_shares > 0 and self.avg_cost > 0:
                pnl_pct = (price - self.avg_cost) / self.avg_cost
                if pnl_pct <= cfg['stop_loss_pct']:
                    if self.t_shares > 0:
                        self.total_realized += self.t_shares * price
                        self._record(date_str, 'SELL', self.t_shares, price, 'stop_loss',
                                     {'pnl_pct': round(pnl_pct, 4)})
                        self.t_shares  = 0
                        self.t_cleared = True
                    continue

            # 优先级3: 止盈
            if (self.t_shares > 0
                    and self.first_cost is not None
                    and self.t_shares_at_start > 0):
                rise_pct = (price - self.first_cost) / self.first_cost
                next_tp  = (cfg['take_profit_trigger']
                            + self.tp_levels_hit * cfg['take_profit_step'])
                if rise_pct >= next_tp:
                    rounds   = cfg['take_profit_rounds']
                    is_last  = (self.tp_levels_hit >= rounds - 1)
                    sell_qty = (self.t_shares if is_last
                                else max(self.t_shares_at_start // rounds, 1))
                    sell_qty = min(sell_qty, self.t_shares)
                    self.total_realized += sell_qty * price
                    self._record(date_str, 'SELL', sell_qty, price,
                                 f"tp_{self.tp_levels_hit+1}of{rounds}",
                                 {'rise_pct': round(rise_pct, 4),
                                  'tp_level': self.tp_levels_hit + 1})
                    self.t_shares      -= sell_qty
                    self.tp_levels_hit += 1
                    continue

            # 优先级4: 建仓
            if (self.stop_adding
                    or self.tranches_done >= cfg['num_tranches']
                    or self.next_trigger_px is None
                    or self.remaining_budget <= 0):
                continue

            if price <= self.next_trigger_px:
                idx    = self.tranches_done
                budget = self._calc_tranche_budget(idx)
                if budget <= 0:
                    continue

                base_qty  = self._calc_shares(budget, price, cfg['base_ratio'])
                t_qty     = self._calc_shares(budget, price, cfg['t_ratio'])
                total_qty = base_qty + t_qty
                if total_qty <= 0:
                    continue

                self._update_avg_cost(total_qty, price)

                if not self.base_locked:
                    self.base_shares += base_qty
                    self.t_shares    += t_qty
                else:
                    self.t_shares    += total_qty

                actual_cost            = total_qty * price
                self.total_invested   += actual_cost
                self.remaining_budget  = max(self.remaining_budget - actual_cost, 0)

                if idx == 0:
                    self.first_cost        = price
                    self.t_shares_at_start = self.t_shares

                self.tranches_done += 1
                self.t_cleared      = False

                if self.tranches_done >= cfg['num_tranches']:
                    self.base_locked = True

                if self.tranches_done < cfg['num_tranches']:
                    self.next_trigger_px = price * (1 - cfg['tranche_drop_step'])
                else:
                    self.next_trigger_px = None

                self._record(date_str, 'BUY', total_qty, price,
                             f"tranche_{idx+1}",
                             {'budget':    round(budget, 2),
                              'base_qty':  base_qty,
                              't_qty':     t_qty,
                              'stage_high': round(self.stage_high, 2),
                              'drop_pct':  round((price - self.stage_high) / self.stage_high, 4)})

        return self._calc_metrics(bars)

    def _calc_metrics(self, bars: list[dict]) -> dict:
        if not self.equity_curve:
            return {}

        last_price   = bars[-1]['close']
        total_shares = self.base_shares + self.t_shares
        final_equity = (self.remaining_budget
                        + total_shares * last_price
                        + self.total_realized)
        init_cap = self.cfg['initial_capital']

        peak = init_cap
        max_dd = 0.0
        for e in self.equity_curve:
            peak = max(peak, e['equity'])
            dd   = (peak - e['equity']) / peak if peak > 0 else 0
            max_dd = max(max_dd, dd)

        n_days    = len(self.equity_curve)
        n_years   = n_days / 252
        total_ret = (final_equity - init_cap) / init_cap
        annual_ret = (1 + total_ret) ** (1 / n_years) - 1 if n_years > 0 else 0

        return {
            'initial_capital':   init_cap,
            'final_equity':      round(final_equity, 2),
            'total_return':      round(total_ret, 4),
            'annual_return':     round(annual_ret, 4),
            'max_drawdown':      round(max_dd, 4),
            'total_buy_trades':  len([t for t in self.trades if t['action'] == 'BUY']),
            'total_sell_trades': len([t for t in self.trades if t['action'] == 'SELL']),
            'total_rounds':      self.rounds,
            'base_shares':       self.base_shares,
            't_shares':          self.t_shares,
            'remaining_budget':  round(self.remaining_budget, 2),
            'total_invested':    round(self.total_invested, 2),
            'total_realized':    round(self.total_realized, 2),
            'unrealized_pnl':    round(total_shares * last_price
                                       - total_shares * self.avg_cost, 2),
        }


_REASON_CN = {
    'tranche_1': '第1档建仓  (触发: 距60日高点跌幅达到设定阈值)',
    'tranche_2': '第2档加仓  (触发: 上档买入价再跌4%)',
    'tranche_3': '第3档加仓  (触发: 上档买入价再跌4%)',
    'tranche_4': '第4档加仓  (触发: 上档买入价再跌4%)',
    'stop_loss': '风控止损   (触发: 整体浮亏超过止损线)',
    'tp_1of4':   '第1次止盈  (触发: 相对第1档成本涨幅达首次止盈线)',
    'tp_2of4':   '第2次止盈  (触发: 第1次止盈后再涨止盈档间距)',
    'tp_3of4':   '第3次止盈  (触发: 第2次止盈后再涨止盈档间距)',
    'tp_4of4':   '第4次止盈  (触发: 最后一档，清空T仓剩余)',
}


def _print_results(metrics: dict, trades: list, equity_curve: list, cfg: dict):
    print("\n" + "=" * 70)
    print("  ContrarianStrategy 回测结果")
    print("=" * 70)
    print(f"  回测区间:   {equity_curve[0]['date']} ~ {equity_curve[-1]['date']}")
    print(f"  初始资金:   ${metrics['initial_capital']:,.0f}")
    print(f"  最终资产:   ${metrics['final_equity']:,.2f}")
    print(f"  总收益率:   {metrics['total_return']:+.2%}")
    print(f"  年化收益率: {metrics['annual_return']:+.2%}")
    print(f"  最大回撤:   {metrics['max_drawdown']:.2%}")
    print(f"  已实现盈亏: ${metrics['total_realized']:+,.2f}")
    print(f"  未实现盈亏: ${metrics['unrealized_pnl']:+,.2f}")
    print("-" * 70)
    print(f"  买入次数:   {metrics['total_buy_trades']} 笔")
    print(f"  卖出次数:   {metrics['total_sell_trades']} 笔")
    print(f"  完整轮次:   {metrics['total_rounds']} 轮")
    print(f"  底仓股数:   {metrics['base_shares']}")
    print(f"  T仓股数:    {metrics['t_shares']}")
    print(f"  剩余预算:   ${metrics['remaining_budget']:,.0f}")
    print("=" * 70)

    print("\n── 策略参数 ──")
    print(f"  第1档触发跌幅:  {cfg['initial_drop']:.0%}")
    print(f"  链式触发跌幅:   {cfg['tranche_drop_step']:.0%}")
    print(f"  档数:           {cfg['num_tranches']}")
    print(f"  档位权重:       {cfg['tranche_weights']}")
    print(f"  首次止盈:       +{cfg['take_profit_trigger']:.0%}")
    print(f"  止盈档间距:     +{cfg['take_profit_step']:.0%}")
    print(f"  止损线:         {cfg['stop_loss_pct']:.0%}")

    if trades:
        print("\n── 全部交易明细 ──")
        print(f"  {'日期':12} {'操作':5} {'股数':>6}  {'价格':>9}  "
              f"{'底仓':>5} {'T仓':>5}  {'均价':>8}  说明")
        print("  " + "-" * 90)
        for t in trades:
            if t['action'] == 'BUY':
                drop_str = f" 跌幅={t['drop_pct']:+.1%}" if 'drop_pct' in t else ''
                high_str = f" 60日高=${t['stage_high']:.2f}" if 'stage_high' in t else ''
                detail = _REASON_CN.get(t['reason'], t['reason']) + drop_str + high_str
            elif t['action'] == 'SELL':
                if 'rise_pct' in t:
                    detail = _REASON_CN.get(t['reason'], t['reason']) + f"  涨幅={t['rise_pct']:+.1%}"
                elif 'pnl_pct' in t:
                    detail = _REASON_CN.get(t['reason'], t['reason']) + f"  浮亏={t['pnl_pct']:+.1%}"
                else:
                    detail = _REASON_CN.get(t['reason'], t['reason'])
            else:
                detail = t['reason']
            action_label = '▲买入' if t['action'] == 'BUY' else '▼卖出'
            print(f"  {t['date']:12} {action_label:5} {t['qty']:>6}股  "
                  f"${t['price']:>8.2f}  "
                  f"{t['base']:>5} {t['t']:>5}  "
                  f"${t['avg_cost']:>7.2f}  {detail}")

    print("\n── 权益曲线（季度采样）──")
    step = max(len(equity_curve) // 12, 1)
    for e in equity_curve[::step]:
        bar_len = int((e['equity'] / metrics['initial_capital'] - 0.8) * 80)
        bar = '█' * max(bar_len, 0)
        print(f"  {e['date']}  ${e['equity']:>10,.0f}  {bar}")
    last = equity_curve[-1]
    print(f"  {last['date']}  ${last['equity']:>10,.0f}  ← 最终")
    print()


def _print_trigger_log(trigger_log: list, cfg: dict):
    """打印每月最大跌幅诊断，帮助理解为什么某些时段没有触发建仓"""
    threshold = cfg['initial_drop'] * 0.6   # 显示跌幅超过触发阈值60%的月份
    print("\n" + "=" * 80)
    print("  触发诊断：跌幅 ≥ {:.0%} 的月份（触发线: -{:.0%}）".format(
        threshold, cfg['initial_drop']))
    print("  格式: 日期 | 当日价 | 60日高点 | 触发价 | 距触发价 | 状态")
    print("=" * 80)

    # 按月分组，每月取跌幅最深的那天
    months: dict[str, dict] = {}
    for row in trigger_log:
        m = row['date'][:7]
        drop = row['drop_pct']   # 负数 = 下跌
        if m not in months or drop < months[m]['drop_pct']:
            months[m] = row

    for m, row in sorted(months.items()):
        if row['drop_pct'] >= -threshold:
            continue  # 跌幅不够深，跳过
        triggered = row['gap_pct'] is not None and row['gap_pct'] <= 0
        status = '✅ 已触发建仓' if triggered else (
            '⏳ 等待中（已建仓 {} 档）'.format(row['tranches_done'])
            if row['tranches_done'] > 0 else
            '❌ 未触发（还差 {:.1%} 到触发价）'.format(abs(row['gap_pct']))
            if row['gap_pct'] is not None else '— 无触发价'
        )
        budget_note = '' if row['budget_left'] > 1000 else '  [预算耗尽]'
        trigger_str = f"${row['trigger_px']:.2f}" if row['trigger_px'] else '  —  '
        gap_str = f"{row['gap_pct']:+.1%}" if row['gap_pct'] is not None else '  —  '
        print(f"  {row['date']}  价=${row['price']:>8.2f}  "
              f"60日高=${row['stage_high']:>8.2f}  "
              f"触发价={trigger_str:>9}  "
              f"距触发={gap_str:>7}  "
              f"{status}{budget_note}")
    print()


def _export_excel(trades: list, metrics: dict, equity_curve: list, cfg: dict,
                  output_path: str):
    """将回测结果输出为 Excel 文件（含交易明细、权益曲线、参数摘要三张 Sheet）"""
    if not _HAS_OPENPYXL:
        print("[Excel] 未安装 openpyxl，跳过导出。可运行: pip install openpyxl")
        return

    wb = openpyxl.Workbook()

    # ── 颜色常量 ──────────────────────────────────────────────────────────
    CLR_HEADER   = 'FF1F4E78'   # 深蓝，表头背景
    CLR_BUY      = 'FFE8F4E8'   # 浅绿，买入行
    CLR_SELL     = 'FFFCE8E8'   # 浅红，卖出行
    CLR_SUBHEAD  = 'FFDCE6F1'   # 蓝灰，摘要子标题
    FONT_HEADER  = Font(bold=True, color='FFFFFFFF', name='微软雅黑')
    FONT_BOLD    = Font(bold=True, name='微软雅黑')
    FONT_NORMAL  = Font(name='微软雅黑')

    def _hdr_fill(color):
        return PatternFill(fill_type='solid', fgColor=color)

    def _set_col_width(ws, col, width):
        ws.column_dimensions[get_column_letter(col)].width = width

    # ════════════════════════════════════════════════════════════════════
    # Sheet 1 — 交易明细
    # ════════════════════════════════════════════════════════════════════
    ws1 = wb.active
    ws1.title = '交易明细'

    headers = ['日期', '操作', '股数', '价格($)', '底仓(股)', 'T仓(股)',
               '均价($)', '触发原因', '本档跌幅/涨幅', '60日阶段高点($)',
               '本档预算($)', '底仓买入', 'T仓买入', '已实现盈亏($)']
    col_widths = [13, 8, 8, 11, 9, 9, 11, 38, 14, 18, 14, 10, 10, 14]

    for ci, (h, w) in enumerate(zip(headers, col_widths), start=1):
        cell = ws1.cell(row=1, column=ci, value=h)
        cell.font = FONT_HEADER
        cell.fill = _hdr_fill(CLR_HEADER)
        cell.alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)
        _set_col_width(ws1, ci, w)
    ws1.row_dimensions[1].height = 30

    for ri, t in enumerate(trades, start=2):
        action_cn = '▲ 买入' if t['action'] == 'BUY' else '▼ 卖出'
        reason_cn = _REASON_CN.get(t['reason'], t['reason'])
        # 跌幅/涨幅
        if t['action'] == 'BUY':
            pct_str = f"{t['drop_pct']:+.2%}" if 'drop_pct' in t else ''
        else:
            if 'rise_pct' in t:
                pct_str = f"{t['rise_pct']:+.2%}"
            elif 'pnl_pct' in t:
                pct_str = f"{t['pnl_pct']:+.2%}"
            else:
                pct_str = ''
        stage_high  = t.get('stage_high', '')
        budget      = t.get('budget', '')
        base_qty    = t.get('base_qty', '')
        t_qty       = t.get('t_qty', '')
        realized    = t.get('realized', '')

        row_data = [
            t['date'], action_cn, t['qty'], t['price'],
            t['base'], t['t'], t['avg_cost'],
            reason_cn, pct_str,
            stage_high if stage_high != '' else None,
            budget if budget != '' else None,
            base_qty if base_qty != '' else None,
            t_qty if t_qty != '' else None,
            realized if realized != '' else None,
        ]
        fill = _hdr_fill(CLR_BUY if t['action'] == 'BUY' else CLR_SELL)
        for ci, val in enumerate(row_data, start=1):
            cell = ws1.cell(row=ri, column=ci, value=val)
            cell.font = FONT_NORMAL
            cell.fill = fill
            cell.alignment = Alignment(horizontal='center')
    ws1.freeze_panes = 'A2'

    # ════════════════════════════════════════════════════════════════════
    # Sheet 2 — 权益曲线（全量日数据）
    # ════════════════════════════════════════════════════════════════════
    ws2 = wb.create_sheet('权益曲线')
    eq_headers = ['日期', '权益($)', '正股价格($)']
    eq_widths  = [13, 14, 14]
    for ci, (h, w) in enumerate(zip(eq_headers, eq_widths), start=1):
        cell = ws2.cell(row=1, column=ci, value=h)
        cell.font = FONT_HEADER
        cell.fill = _hdr_fill(CLR_HEADER)
        cell.alignment = Alignment(horizontal='center')
        _set_col_width(ws2, ci, w)
    for ri, e in enumerate(equity_curve, start=2):
        ws2.cell(row=ri, column=1, value=e['date']).font = FONT_NORMAL
        ws2.cell(row=ri, column=2, value=round(e['equity'], 2)).font = FONT_NORMAL
        ws2.cell(row=ri, column=3, value=round(e['price'], 2)).font = FONT_NORMAL
    ws2.freeze_panes = 'A2'

    # ════════════════════════════════════════════════════════════════════
    # Sheet 3 — 参数与摘要
    # ════════════════════════════════════════════════════════════════════
    ws3 = wb.create_sheet('参数与摘要')
    _set_col_width(ws3, 1, 22)
    _set_col_width(ws3, 2, 18)

    def _section(title):
        nonlocal _row3
        ws3.cell(row=_row3, column=1, value=title).font = FONT_BOLD
        ws3.cell(row=_row3, column=1).fill = _hdr_fill(CLR_SUBHEAD)
        ws3.cell(row=_row3, column=2).fill = _hdr_fill(CLR_SUBHEAD)
        _row3 += 1

    def _kv(k, v):
        nonlocal _row3
        ws3.cell(row=_row3, column=1, value=k).font = FONT_NORMAL
        ws3.cell(row=_row3, column=2, value=v).font = FONT_NORMAL
        _row3 += 1

    _row3 = 1
    _section('── 回测结果摘要')
    _kv('回测区间',    f"{equity_curve[0]['date']} ~ {equity_curve[-1]['date']}")
    _kv('初始资金',    metrics['initial_capital'])
    _kv('最终资产',    metrics['final_equity'])
    _kv('总收益率',    f"{metrics['total_return']:+.2%}")
    _kv('年化收益率',  f"{metrics['annual_return']:+.2%}")
    _kv('最大回撤',    f"{metrics['max_drawdown']:.2%}")
    _kv('已实现盈亏',  metrics['total_realized'])
    _kv('未实现盈亏',  metrics['unrealized_pnl'])
    _kv('买入笔数',    metrics['total_buy_trades'])
    _kv('卖出笔数',    metrics['total_sell_trades'])
    _kv('完整轮次',    metrics['total_rounds'])
    _kv('底仓股数',    metrics['base_shares'])
    _kv('T仓股数',     metrics['t_shares'])
    _kv('剩余预算',    metrics['remaining_budget'])
    _row3 += 1
    _section('── 策略参数')
    _kv('标的',              cfg['symbol'])
    _kv('初始资金',          cfg['initial_capital'])
    _kv('第1档触发跌幅',     f"{cfg['initial_drop']:.0%}")
    _kv('链式触发跌幅',      f"{cfg['tranche_drop_step']:.0%}")
    _kv('总档数',            cfg['num_tranches'])
    _kv('档位权重',          str(cfg['tranche_weights']))
    _kv('底仓占比',          f"{cfg['base_ratio']:.0%}")
    _kv('T仓占比',           f"{cfg['t_ratio']:.0%}")
    _kv('首次止盈触发',      f"+{cfg['take_profit_trigger']:.0%}")
    _kv('止盈档间距',        f"+{cfg['take_profit_step']:.0%}")
    _kv('止盈档数',          cfg['take_profit_rounds'])
    _kv('止损线',            f"{cfg['stop_loss_pct']:.0%}")
    _kv('阶段高点回看(交易日)', cfg['lookback_high'])

    wb.save(output_path)
    print(f"[Excel] 已导出 → {output_path}")


def main():
    parser = argparse.ArgumentParser(description='ContrarianStrategy 回测')
    parser.add_argument('--days',          type=int,   default=600,
                        help='回测历史天数（默认600，约2.4年）')
    parser.add_argument('--capital',       type=float, default=DEFAULT_CONFIG['initial_capital'],
                        help='初始资金（默认100000）')
    parser.add_argument('--drop',          type=float, default=DEFAULT_CONFIG['initial_drop'],
                        help='第1档触发跌幅（默认0.15）')
    parser.add_argument('--step',          type=float, default=DEFAULT_CONFIG['tranche_drop_step'],
                        help='链式档跌幅（默认0.04）')
    parser.add_argument('--sl',            type=float, default=abs(DEFAULT_CONFIG['stop_loss_pct']),
                        help='止损线，输入正数（默认0.32）')
    parser.add_argument('--weights',       type=str,   default='1,1,1,1',
                        help='4档权重，逗号分隔（默认1,1,1,1）')
    parser.add_argument('--symbol',        type=str,   default=DEFAULT_CONFIG['symbol'],
                        help=f'标的代码（默认读 config.py CONTRARIAN.symbol，当前={DEFAULT_CONFIG["symbol"]}）')
    parser.add_argument('--show-triggers', action='store_true',
                        help='输出每月触发跟踪诊断（显示跌幅较深但未触发的时段）')
    parser.add_argument('--no-adjust',     action='store_true',
                        help='使用不复权数据（默认前复权；有拆合股历史的标的建议用前复权）')
    parser.add_argument('--no-excel',      action='store_true',
                        help='跳过 Excel 导出')
    parser.add_argument('--excel-out',     type=str, default=None,
                        help='指定 Excel 输出路径（默认: backtest_<symbol>_<days>d.xlsx）')
    args = parser.parse_args()

    cfg = dict(DEFAULT_CONFIG)
    cfg['initial_capital']   = args.capital
    cfg['initial_drop']      = args.drop
    cfg['tranche_drop_step'] = args.step
    cfg['stop_loss_pct']     = -abs(args.sl)
    cfg['symbol']            = args.symbol
    try:
        cfg['tranche_weights'] = [float(x) for x in args.weights.split(',')]
    except ValueError:
        print("权重格式错误，使用默认 1,1,1,1")

    forward_adjust = not args.no_adjust
    print(f"[配置] 标的={cfg['symbol']} 资金={cfg['initial_capital']:,.0f} "
          f"天数={args.days} 第1档跌幅={cfg['initial_drop']:.0%} "
          f"止损={cfg['stop_loss_pct']:.0%} 复权={'前复权' if forward_adjust else '不复权'}")

    bars = _fetch_history(cfg['symbol'], args.days, forward_adjust=forward_adjust)
    if len(bars) < cfg['lookback_high'] + 10:
        print(f"数据不足，至少需要 {cfg['lookback_high']+10} 根日线")
        return

    bars_to_use = bars[-(args.days + cfg['lookback_high']):]

    bt = ContrarianBacktest(cfg)
    metrics = bt.run(bars_to_use, warmup=cfg['lookback_high'])
    _print_results(metrics, bt.trades, bt.equity_curve, cfg)
    if args.show_triggers:
        _print_trigger_log(bt.trigger_log, cfg)
    if not args.no_excel:
        symbol_safe = cfg['symbol'].replace('.', '_')
        default_name = f"backtest_{symbol_safe}_{args.days}d.xlsx"
        out_path = args.excel_out or str(
            Path(__file__).parent.parent.parent / default_name
        )
        _export_excel(bt.trades, metrics, bt.equity_curve, cfg, out_path)


if __name__ == '__main__':
    main()
