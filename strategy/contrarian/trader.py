"""
左侧逆势加仓交易引擎 v1.1
策略: ContrarianStrategy — 底仓永久持有 + T仓分批止盈/止损
标的: QQQ.US（可配置）
运行方式: python strategy/contrarian/trader.py [status|once|run]
"""

import os
import json
import time
import logging
from datetime import datetime, date
from pathlib import Path
from zoneinfo import ZoneInfo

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

# 加载 config.py（若存在）
try:
    import importlib.util
    _cfg_path = Path(__file__).parent.parent.parent / 'config.py'
    _spec = importlib.util.spec_from_file_location('_root_config', _cfg_path)
    _root_cfg = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(_root_cfg)
    _OVERRIDE = getattr(_root_cfg, 'CONTRARIAN', {})
except Exception:
    _OVERRIDE = {}

from longbridge.openapi import (
    Config, QuoteContext, TradeContext,
    OrderSide, OrderType, TimeInForceType,
    AdjustType, Period,
)

# ── 路径 ─────────────────────────────────────────────────────────────────────
BASE_DIR    = Path(__file__).parent
STATE_FILE  = BASE_DIR / 'state.json'
RECORDS_DIR = BASE_DIR / 'records'
RECORDS_DIR.mkdir(exist_ok=True)

TZ_ET = ZoneInfo("America/New_York")

# ── 策略配置 ──────────────────────────────────────────────────────────────────
# 以下为回退默认值，config.py 不存在时生效。
# ★ 正常使用请在根目录 config.py 的 CONTRARIAN 字典中修改参数。
_DEFAULTS = {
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
    'check_interval':      300,
}
CONFIG = {**_DEFAULTS, **_OVERRIDE}

# ── 日志 ─────────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(message)s',
    datefmt='%Y-%m-%d %H:%M:%S',
)
log = logging.getLogger(__name__)


# ── 工具函数 ──────────────────────────────────────────────────────────────────

def _normalize_weights(weights: list) -> list:
    total = sum(weights)
    return [w / total for w in weights]


def _save_json(path: Path, data: dict):
    tmp = path.with_suffix('.tmp')
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=2, default=str)
    tmp.replace(path)


def _load_json(path: Path, default: dict) -> dict:
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return dict(default)


# ── 策略状态（持久化）─────────────────────────────────────────────────────────

DEFAULT_STATE = {
    'stage_high':        0.0,
    'next_trigger_px':   None,
    'tranches_done':     0,
    'base_shares':       0,
    't_shares':          0,
    'avg_cost':          0.0,
    'first_cost':        None,
    'base_locked':       False,
    'stop_adding':       False,
    't_cleared':         False,
    'tp_levels_hit':     0,
    't_shares_at_start': 0,
    'remaining_budget':  0.0,
    'total_invested':    0.0,
    'total_realized':    0.0,
    'rounds':            0,
    'updated':           None,
}


# ── 主策略引擎 ────────────────────────────────────────────────────────────────

class ContrarianTrader:

    def __init__(self):
        self.cfg = CONFIG
        self.state = _load_json(STATE_FILE, DEFAULT_STATE)

        if self.state['remaining_budget'] == 0.0:
            self.state['remaining_budget'] = self.cfg['initial_capital']

        config = Config.from_apikey_env()
        self.quote_ctx = QuoteContext(config)
        self.trade_ctx = TradeContext(config)

        log.info("ContrarianTrader 初始化完成")
        log.info(f"当前状态: tranches={self.state['tranches_done']} "
                 f"base={self.state['base_shares']} t={self.state['t_shares']} "
                 f"budget={self.state['remaining_budget']:.0f}")

    # ── 数据获取 ──────────────────────────────────────────────────────────────

    def _get_current_price(self) -> float:
        q = self.quote_ctx.quote([self.cfg['symbol']])
        return float(q[0].last_done)

    def _get_daily_closes(self, count: int) -> list[float]:
        bars = self.quote_ctx.history_candlesticks_by_offset(
            self.cfg['symbol'], Period.Day, AdjustType.NoAdjust, False, count
        )
        return [float(b.close) for b in bars]

    # ── 仓位计算 ──────────────────────────────────────────────────────────────

    def _calc_tranche_budget(self, tranche_idx: int) -> float:
        num = self.cfg['num_tranches']
        raw_weights = self.cfg['tranche_weights'][:num]
        weights = _normalize_weights(raw_weights)
        alloc = self.cfg['initial_capital'] * weights[tranche_idx]
        return min(alloc, self.state['remaining_budget'])

    def _calc_shares(self, budget: float, price: float, ratio: float) -> int:
        return max(int(budget * ratio / price), 0)

    # ── 下单 ──────────────────────────────────────────────────────────────────

    def _buy(self, qty: int, price: float, reason: str) -> bool:
        if qty <= 0:
            return False
        log.info(f"[买入] {reason} qty={qty} ref_price={price:.2f} est_cost={qty * price:.2f}")
        try:
            resp = self.trade_ctx.submit_order(
                symbol=self.cfg['symbol'],
                order_type=OrderType.MO,
                side=OrderSide.Buy,
                submitted_quantity=qty,
                time_in_force=TimeInForceType.Day,
                remark=f"contrarian_{reason}",
            )
            log.info(f"[买入] ✅ order_id={resp.order_id}")
            return True
        except Exception as e:
            log.error(f"[买入] ❌ 下单失败: {e}")
            return False

    def _sell(self, qty: int, price: float, reason: str) -> bool:
        if qty <= 0:
            return False
        log.info(f"[卖出] {reason} qty={qty} ref_price={price:.2f}")
        try:
            resp = self.trade_ctx.submit_order(
                symbol=self.cfg['symbol'],
                order_type=OrderType.MO,
                side=OrderSide.Sell,
                submitted_quantity=qty,
                time_in_force=TimeInForceType.Day,
                remark=f"contrarian_{reason}",
            )
            log.info(f"[卖出] ✅ order_id={resp.order_id}")
            return True
        except Exception as e:
            log.error(f"[卖出] ❌ 下单失败（不更新状态）: {e}")
            return False

    # ── 状态更新辅助 ──────────────────────────────────────────────────────────

    def _update_avg_cost(self, added_shares: int, price: float):
        s = self.state
        total_shares = s['base_shares'] + s['t_shares'] + added_shares
        if total_shares == 0:
            s['avg_cost'] = 0.0
        else:
            old_total = (s['base_shares'] + s['t_shares']) * s['avg_cost']
            s['avg_cost'] = (old_total + added_shares * price) / total_shares

    def _record_trade(self, action: str, qty: int, price: float, reason: str, extra: dict = None):
        today_str = date.today().isoformat()
        record_file = RECORDS_DIR / f"{today_str}.json"
        records = _load_json(record_file, []) if record_file.exists() else []
        entry = {
            'datetime': datetime.now(TZ_ET).isoformat(),
            'action':   action,
            'symbol':   self.cfg['symbol'],
            'qty':      qty,
            'price':    price,
            'reason':   reason,
            'state_snapshot': {
                'tranches_done': self.state['tranches_done'],
                'base_shares':   self.state['base_shares'],
                't_shares':      self.state['t_shares'],
                'avg_cost':      round(self.state['avg_cost'], 4),
            },
        }
        if extra:
            entry.update(extra)
        if isinstance(records, list):
            records.append(entry)
        else:
            records = [entry]
        _save_json(record_file, records)

    # ── 核心状态机 ────────────────────────────────────────────────────────────

    def step(self):
        """
        执行一步状态机检测（按优先级）：
        0. T仓清空检测 → 重置轮次
        1. 更新阶段高点 + 第1档触发价
        2. 风控止损
        3. 止盈
        4. 建仓
        """
        price = self._get_current_price()
        s     = self.state

        log.info(f"[检测] price={price:.2f} "
                 f"tranches={s['tranches_done']} base={s['base_shares']} t={s['t_shares']}")

        # ── 优先级0: T仓清空检测 → 重置轮次 ─────────────────────────────────
        if s['t_shares'] == 0 and s['tranches_done'] > 0 and not s['t_cleared']:
            log.info("[重置] T仓已清空，重置轮次状态，启动新一轮")
            s['t_cleared']         = True
            s['tranches_done']     = 0
            s['next_trigger_px']   = None
            s['first_cost']        = None
            s['tp_levels_hit']     = 0
            s['t_shares_at_start'] = 0
            s['stop_adding']       = False
            s['rounds']           += 1
            self._save_state(price)
            return

        # ── 优先级1: 更新阶段高点（仅第0档未开始时滚动）──────────────────────
        if s['tranches_done'] == 0:
            closes = self._get_daily_closes(self.cfg['lookback_high'] + 5)
            if closes:
                new_high = max(closes[-self.cfg['lookback_high']:])
                if new_high != s['stage_high']:
                    log.info(f"[高点] 阶段高点更新: {s['stage_high']:.2f} → {new_high:.2f}")
                    s['stage_high'] = new_high
                    s['next_trigger_px'] = new_high * (1 - self.cfg['initial_drop'])
                    log.info(f"[高点] 第1档触发价: {s['next_trigger_px']:.2f} "
                             f"（跌幅≥{self.cfg['initial_drop']:.0%}）")

        # ── 优先级2: 风控止损 ─────────────────────────────────────────────────
        total_shares = s['base_shares'] + s['t_shares']
        if total_shares > 0 and s['avg_cost'] > 0:
            pnl_pct = (price - s['avg_cost']) / s['avg_cost']
            stop_line = self.cfg['stop_loss_pct']
            if pnl_pct <= stop_line:
                log.warning(f"[止损] 触发！浮亏={pnl_pct:.2%} ≤ 止损线{stop_line:.2%}")
                if s['t_shares'] > 0:
                    if self._sell(s['t_shares'], price, 'stop_loss'):
                        s['total_realized'] += s['t_shares'] * price
                        self._record_trade('sell', s['t_shares'], price, 'stop_loss')
                        s['t_shares'] = 0
                        s['t_cleared'] = True
                self._save_state(price)
                return

        # ── 优先级3: 止盈 ─────────────────────────────────────────────────────
        if (s['t_shares'] > 0
                and s['first_cost'] is not None
                and s['t_shares_at_start'] > 0):
            rise_pct = (price - s['first_cost']) / s['first_cost']
            next_tp = (self.cfg['take_profit_trigger']
                       + s['tp_levels_hit'] * self.cfg['take_profit_step'])
            if rise_pct >= next_tp:
                rounds   = self.cfg['take_profit_rounds']
                is_last  = (s['tp_levels_hit'] >= rounds - 1)
                sell_qty = (s['t_shares'] if is_last
                            else max(s['t_shares_at_start'] // rounds, 1))
                sell_qty = min(sell_qty, s['t_shares'])
                reason   = f"take_profit_{s['tp_levels_hit']+1}of{rounds}"
                log.info(f"[止盈] 第{s['tp_levels_hit']+1}档 rise={rise_pct:.2%} "
                         f"≥ {next_tp:.2%} 卖出qty={sell_qty}")
                if self._sell(sell_qty, price, reason):
                    s['total_realized'] += sell_qty * price
                    self._record_trade('sell', sell_qty, price, reason,
                                       {'tp_level': s['tp_levels_hit'] + 1, 'rise_pct': rise_pct})
                    s['t_shares']      -= sell_qty
                    s['tp_levels_hit'] += 1
                    self._save_state(price)
                return

        # ── 优先级4: 建仓 ─────────────────────────────────────────────────────
        if (s['stop_adding']
                or s['tranches_done'] >= self.cfg['num_tranches']
                or s['next_trigger_px'] is None
                or s['remaining_budget'] <= 0):
            self._save_state(price)
            return

        if price <= s['next_trigger_px']:
            tranche_idx = s['tranches_done']
            budget = self._calc_tranche_budget(tranche_idx)
            if budget <= 0:
                log.warning(f"[建仓] 第{tranche_idx+1}档预算不足，跳过")
                self._save_state(price)
                return

            base_qty  = self._calc_shares(budget, price, self.cfg['base_ratio'])
            t_qty     = self._calc_shares(budget, price, self.cfg['t_ratio'])
            total_qty = base_qty + t_qty

            if total_qty <= 0:
                log.warning(f"[建仓] 第{tranche_idx+1}档计算股数为0，跳过")
                self._save_state(price)
                return

            reason = f"tranche_{tranche_idx+1}_of_{self.cfg['num_tranches']}"
            log.info(f"[建仓] 第{tranche_idx+1}档触发 price={price:.2f} "
                     f"trigger={s['next_trigger_px']:.2f} "
                     f"budget={budget:.0f} base={base_qty} t={t_qty}")

            if self._buy(total_qty, price, reason):
                self._update_avg_cost(total_qty, price)

                if not s['base_locked']:
                    s['base_shares'] += base_qty
                    s['t_shares']    += t_qty
                else:
                    s['t_shares']    += total_qty

                actual_cost           = total_qty * price
                s['total_invested']  += actual_cost
                s['remaining_budget'] = max(s['remaining_budget'] - actual_cost, 0)

                if tranche_idx == 0:
                    s['first_cost']        = price
                    s['t_shares_at_start'] = s['t_shares']

                s['tranches_done'] += 1
                s['t_cleared']      = False

                if s['tranches_done'] >= self.cfg['num_tranches']:
                    s['base_locked'] = True
                    log.info("[建仓] 4档全部建完，底仓永久锁定")

                if s['tranches_done'] < self.cfg['num_tranches']:
                    s['next_trigger_px'] = price * (1 - self.cfg['tranche_drop_step'])
                    log.info(f"[建仓] 下一档触发价: {s['next_trigger_px']:.2f} "
                             f"（再跌{self.cfg['tranche_drop_step']:.0%}）")
                else:
                    s['next_trigger_px'] = None

                self._record_trade('buy', total_qty, price, reason, {
                    'tranche':  tranche_idx + 1,
                    'budget':   round(budget, 2),
                    'base_qty': base_qty,
                    't_qty':    t_qty,
                })

        self._save_state(price)

    # ── 状态保存 ──────────────────────────────────────────────────────────────

    def _save_state(self, price: float = 0.0):
        s = self.state
        s['updated'] = datetime.now(TZ_ET).isoformat()
        total_shares = s['base_shares'] + s['t_shares']
        market_value = total_shares * price if price > 0 else 0.0
        invested     = total_shares * s['avg_cost'] if s['avg_cost'] > 0 else 0.0
        unrealized   = market_value - invested

        payload = {
            **s,
            'last_price':     price,
            'total_shares':   total_shares,
            'market_value':   round(market_value, 2),
            'unrealized_pnl': round(unrealized, 2),
            'unrealized_pct': round(unrealized / invested, 4) if invested > 0 else 0.0,
        }
        _save_json(STATE_FILE, payload)

    # ── 主循环 ────────────────────────────────────────────────────────────────

    def run_once(self):
        log.info("=" * 50)
        log.info(f"ContrarianTrader 单次检测 {datetime.now(TZ_ET).strftime('%Y-%m-%d %H:%M:%S ET')}")
        log.info("=" * 50)
        try:
            self.step()
        except Exception as e:
            log.error(f"step() 异常: {e}", exc_info=True)

    def run_continuous(self):
        log.info("=" * 50)
        log.info("ContrarianTrader 持续运行模式启动")
        log.info(f"检测间隔: {self.cfg['check_interval']}s")
        log.info("=" * 50)
        while True:
            try:
                self.step()
            except Exception as e:
                log.error(f"step() 异常: {e}", exc_info=True)
            time.sleep(self.cfg['check_interval'])

    def show_status(self):
        s = self.state
        try:
            price = self._get_current_price()
        except Exception:
            price = 0.0
        total_shares = s['base_shares'] + s['t_shares']
        market_value = total_shares * price
        invested     = total_shares * s['avg_cost'] if s['avg_cost'] > 0 else 0.0
        unrealized   = market_value - invested
        pnl_pct      = unrealized / invested if invested > 0 else 0.0

        print("\n" + "=" * 60)
        print(f"  ContrarianStrategy 状态  [{datetime.now(TZ_ET).strftime('%H:%M ET')}]")
        print("=" * 60)
        print(f"  标的:        {self.cfg['symbol']}  当前价: ${price:.2f}")
        print(f"  阶段高点:    ${s['stage_high']:.2f}")
        print(f"  下一档触发:  {'$'+str(round(s['next_trigger_px'],2)) if s['next_trigger_px'] else '(等待高点更新)'}")
        print(f"  已建档数:    {s['tranches_done']} / {self.cfg['num_tranches']}")
        print(f"  底仓股数:    {s['base_shares']}  {'[已锁定]' if s['base_locked'] else ''}")
        print(f"  T仓股数:     {s['t_shares']}")
        print(f"  加权均价:    ${s['avg_cost']:.2f}")
        print(f"  市值:        ${market_value:.0f}")
        print(f"  浮盈亏:      ${unrealized:+.0f} ({pnl_pct:+.2%})")
        print(f"  已用资金:    ${s['total_invested']:.0f}")
        print(f"  剩余预算:    ${s['remaining_budget']:.0f}")
        print(f"  已实现盈亏:  ${s['total_realized']:.0f}")
        print(f"  轮次:        第 {s['rounds']+1} 轮")
        print("=" * 60)


if __name__ == '__main__':
    import sys
    trader = ContrarianTrader()

    if len(sys.argv) > 1:
        cmd = sys.argv[1]
        if cmd == 'status':
            trader.show_status()
        elif cmd == 'once':
            trader.run_once()
        elif cmd == 'run':
            trader.run_continuous()
        else:
            print(f"未知命令: {cmd}")
            print("用法: python strategy/contrarian/trader.py [status|once|run]")
    else:
        trader.run_once()
