"""
QQQ 0DTE 期权实盘交易引擎 v6.1
策略: 全过滤双向突破 + 衰竭反转双信号路径
标的: QQQ 0DTE虚值期权（±$2偏移）
"""

import os
import json
import time
import csv
import logging
import threading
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
    import importlib.util, sys
    _cfg_path = Path(__file__).parent.parent.parent / 'config.py'
    _spec = importlib.util.spec_from_file_location('_root_config', _cfg_path)
    _root_cfg = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(_root_cfg)
    _OVERRIDE = getattr(_root_cfg, 'QQQ_0DTE', {})
except Exception:
    _OVERRIDE = {}

from longbridge.openapi import (
    Config, QuoteContext, TradeContext,
    OrderSide, OrderType, TimeInForceType,
    PushCandlestick, Period
)

# ── 常量 ─────────────────────────────────────────────────────────────────────
TZ_ET = ZoneInfo("America/New_York")
RECORDS_DIR = Path(__file__).parent / 'records'
STATE_FILE  = Path(__file__).parent / 'state.json'
CSV_FILE    = Path(__file__).parent / 'today.csv'

# ── 策略配置 ──────────────────────────────────────────────────────────────────
# 以下为回退默认值，config.py 不存在时生效。
# ★ 正常使用请在根目录 config.py 的 QQQ_0DTE 字典中修改参数。
_DEFAULTS = {
    'symbol': 'QQQ.US',
    # 止损 / 止盈
    'sl': 0.25,
    'tp_partial_pct': 1.00,
    'tp_trail_drop': 0.30,
    # 信号回看窗口（1分钟K线根数）
    'lookback': 5,
    # 信号过滤
    'vol_mult': 0.8,
    'min_body': 0.0003,
    'max_gap': 0.0020,
    # 衰竭反转
    'reversal_drop': 0.002,
    'reversal_bounce': 0.001,
    # 期权
    'option_offset': 2.0,
    'min_contracts': 10,
    'contract_multiplier': 100,
    # 资金管理
    'pos_pct': 2,
    'capital': 100_000,
    # 风控
    'max_trades': 8,
    'daily_limit': 5,
    # 交易时间窗口（美东）
    'start_time': '09:35',
    'end_time':   '15:50',
    # 轮询间隔（秒）
    'check_interval': 20,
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

def get_option_symbol(stock_price: float, direction: str, offset: float = 2.0) -> str:
    """生成0DTE期权合约代码"""
    now_et = datetime.now(TZ_ET)
    if direction == 'call':
        strike = round(stock_price + offset)
        opt_type = 'C'
    else:
        strike = round(stock_price - offset)
        opt_type = 'P'
    expiry = now_et.strftime('%y%m%d')
    return f"QQQ{expiry}{opt_type}{strike * 1000:06d}.US"


def _in_trading_window() -> bool:
    now_et = datetime.now(TZ_ET)
    cur = now_et.hour * 60 + now_et.minute
    sh, sm = map(int, CONFIG['start_time'].split(':'))
    eh, em = map(int, CONFIG['end_time'].split(':'))
    return (sh * 60 + sm) <= cur <= (eh * 60 + em)


def _et_now_str() -> str:
    return datetime.now(TZ_ET).strftime('%H:%M:%S')


def _sma(values: list, n: int) -> float:
    if len(values) < n:
        return sum(values) / len(values)
    return sum(values[-n:]) / n


# ── 主交易引擎 ────────────────────────────────────────────────────────────────

class LiveTrader:
    def __init__(self):
        self.cfg = CONFIG
        self.candles: list[dict] = []
        self.position: dict | None = None
        self.trades_today: list[dict] = []
        self.daily_pnl: float = 0.0
        self.day_high: float = 0.0
        self.day_low: float = float('inf')
        self.reversal_used: bool = False
        self.partial_done: bool = False
        self.peak_pnl: float = 0.0
        self.connected: bool = False
        self.running: bool = False
        self._lock = threading.Lock()

        RECORDS_DIR.mkdir(exist_ok=True)
        self._init_csv()

        config = Config.from_apikey_env()
        self.quote_ctx = QuoteContext(config)
        self.quote_ctx.set_on_candlestick(self._on_candlestick)
        self.trade_ctx = TradeContext(config)

    # ── 初始化 ──────────────────────────────────────────────────────────────

    def _init_csv(self):
        today_str = date.today().isoformat()
        if CSV_FILE.exists():
            with open(CSV_FILE, newline='') as f:
                reader = csv.reader(f)
                header = next(reader, None)
                first = next(reader, None)
                if first and first[0].startswith(today_str):
                    return
        with open(CSV_FILE, 'w', newline='') as f:
            writer = csv.writer(f)
            writer.writerow(['datetime', 'open', 'high', 'low', 'close', 'volume'])

    def _write_csv(self, bar: dict):
        with open(CSV_FILE, 'a', newline='') as f:
            writer = csv.writer(f)
            writer.writerow([
                bar['datetime'],
                bar['open'], bar['high'], bar['low'], bar['close'], bar['volume']
            ])

    def _save_state(self):
        pos_info = None
        if self.position:
            pos_info = {
                'symbol': self.position.get('opt_symbol'),
                'direction': self.position.get('direction'),
                'qty': self.position.get('qty'),
                'entry_price': self.position.get('entry_price'),
                'entry_opt_price': self.position.get('entry_opt_price'),
                'open_time': self.position.get('open_time'),
            }
        state = {
            'connected': self.connected,
            'running': self.running,
            'candle_count': len(self.candles),
            'updated': datetime.now(TZ_ET).isoformat(),
            'position': pos_info,
            'daily_pnl': self.daily_pnl,
            'trades_today': len(self.trades_today),
            'wins': sum(1 for t in self.trades_today if t.get('pnl', 0) > 0),
            'filters': {
                'reversal_used': self.reversal_used,
                'partial_done': self.partial_done,
                'peak_pnl': round(self.peak_pnl, 4),
            },
        }
        tmp = STATE_FILE.with_suffix('.tmp')
        with open(tmp, 'w') as f:
            json.dump(state, f, indent=2, default=str)
        tmp.replace(STATE_FILE)

    def _save_record(self, trade: dict):
        today_str = date.today().isoformat()
        record_file = RECORDS_DIR / f"{today_str}.json"
        records = []
        if record_file.exists():
            try:
                with open(record_file) as f:
                    records = json.load(f)
            except (json.JSONDecodeError, OSError):
                records = []
        records.append(trade)
        with open(record_file, 'w') as f:
            json.dump(records, f, indent=2, default=str)

    # ── K线处理 ──────────────────────────────────────────────────────────────

    def _on_candlestick(self, symbol: str, candle: PushCandlestick):
        if symbol != self.cfg['symbol']:
            return
        if not candle.is_confirmed:
            return
        cs = candle.candlestick
        bar = {
            'datetime': datetime.now(TZ_ET).strftime('%Y-%m-%d %H:%M'),
            'open':   float(cs.open),
            'high':   float(cs.high),
            'low':    float(cs.low),
            'close':  float(cs.close),
            'volume': int(cs.volume),
        }
        with self._lock:
            self.candles.append(bar)
            if len(self.candles) > 500:
                self.candles = self.candles[-500:]
            self.day_high = max(self.day_high, bar['high'])
            self.day_low  = min(self.day_low,  bar['low'])
        self._write_csv(bar)
        log.info(f"[K线] {bar['datetime']} O:{bar['open']:.2f} H:{bar['high']:.2f} "
                 f"L:{bar['low']:.2f} C:{bar['close']:.2f} V:{bar['volume']}")
        self._process_bar(bar)

    def _build_simulated_bar(self, price: float) -> dict | None:
        if not self.candles:
            return None
        prev = self.candles[-1]
        return {
            'datetime': datetime.now(TZ_ET).strftime('%Y-%m-%d %H:%M'),
            'open':   prev['close'],
            'high':   max(prev['close'], price),
            'low':    min(prev['close'], price),
            'close':  price,
            'volume': 0,
        }

    # ── 信号检测 ──────────────────────────────────────────────────────────────

    def _detect_breakout(self, bar: dict) -> str | None:
        cs = self.candles
        lb = self.cfg['lookback']
        if len(cs) < lb + 2:
            return None

        close = bar['close']
        upper = max(c['high'] for c in cs[-lb-1:-1])
        lower = min(c['low']  for c in cs[-lb-1:-1])

        is_up_break   = close > upper
        is_down_break = close < lower
        if not is_up_break and not is_down_break:
            return None

        direction = 'call' if is_up_break else 'put'
        log.info(f"[过滤] 突破方向={direction} 上轨={upper:.2f} 下轨={lower:.2f} 当前={close:.2f}")

        if not _in_trading_window():
            log.info("[过滤] ❌ 时间窗口外")
            return None

        ref = upper if is_up_break else lower
        gap = abs(close - ref) / ref
        if gap > self.cfg['max_gap']:
            log.info(f"[过滤] ❌ 跳空过大 gap={gap:.4f} > {self.cfg['max_gap']}")
            return None

        closes = [c['close'] for c in cs]
        sma20 = _sma(closes, 20)
        if is_up_break and close < sma20:
            log.info(f"[过滤] ❌ 做多但价格({close:.2f})<SMA20({sma20:.2f})")
            return None
        if is_down_break and close > sma20:
            log.info(f"[过滤] ❌ 做空但价格({close:.2f})>SMA20({sma20:.2f})")
            return None

        if bar['volume'] > 0:
            vols = [c['volume'] for c in cs if c['volume'] > 0]
            avg_vol = _sma(vols, 20) if len(vols) >= 20 else (sum(vols) / len(vols) if vols else 0)
            if avg_vol > 0 and bar['volume'] < avg_vol * self.cfg['vol_mult']:
                log.info(f"[过滤] ❌ 量能不足 vol={bar['volume']} < avg*{self.cfg['vol_mult']}={avg_vol * self.cfg['vol_mult']:.0f}")
                return None

        body = bar['close'] - bar['open']
        if is_up_break and body < 0:
            log.info("[过滤] ❌ 做多但当前K线为阴线（动量不足）")
            return None
        if is_down_break and body > 0:
            log.info("[过滤] ❌ 做空但当前K线为阳线（动量不足）")
            return None

        body_pct = abs(body) / bar['open'] if bar['open'] > 0 else 0
        if body_pct < self.cfg['min_body']:
            log.info(f"[过滤] ❌ 实体过小 body_pct={body_pct:.4f} < {self.cfg['min_body']}")
            return None

        log.info(f"[过滤] ✅ 突破信号通过 direction={direction}")
        return direction

    def _detect_reversal(self, bar: dict) -> str | None:
        if self.reversal_used:
            return None
        if not _in_trading_window():
            return None

        close = bar['close']
        body  = abs(bar['close'] - bar['open'])
        body_pct = body / bar['open'] if bar['open'] > 0 else 0

        drop_from_high = (self.day_high - close) / self.day_high if self.day_high > 0 else 0
        if (drop_from_high >= self.cfg['reversal_drop']
                and bar['close'] > bar['open']
                and body_pct >= self.cfg['reversal_bounce']):
            log.info(f"[反转] ✅ 下跌反弹 high={self.day_high:.2f} drop={drop_from_high:.4f}")
            return 'call'

        rise_from_low = (close - self.day_low) / self.day_low if self.day_low > 0 else 0
        if (rise_from_low >= self.cfg['reversal_drop']
                and bar['close'] < bar['open']
                and body_pct >= self.cfg['reversal_bounce']):
            log.info(f"[反转] ✅ 上涨衰竭 low={self.day_low:.2f} rise={rise_from_low:.4f}")
            return 'put'

        return None

    # ── 下单 ──────────────────────────────────────────────────────────────────

    def _calc_qty(self, opt_price: float) -> int:
        capital = self.cfg['capital']
        pos_value = capital * self.cfg['pos_pct'] / 100
        qty = int(pos_value / (opt_price * self.cfg['contract_multiplier']))
        return max(qty, self.cfg['min_contracts'])

    def _open_position(self, direction: str, stock_price: float, signal_type: str):
        if self.position:
            log.warning("[开仓] 已有持仓，跳过")
            return
        if len(self.trades_today) >= self.cfg['max_trades']:
            log.warning(f"[开仓] 已达日最大交易次数 {self.cfg['max_trades']}")
            return
        if self.daily_pnl / self.cfg['capital'] <= -self.cfg['daily_limit'] / 100:
            log.warning("[开仓] 日亏损熔断，停止交易")
            return

        opt_symbol = get_option_symbol(stock_price, direction, self.cfg['option_offset'])

        try:
            q = self.quote_ctx.quote([opt_symbol])
            if not q or float(q[0].last_done) <= 0:
                log.error(f"[开仓] 期权报价无效 {opt_symbol}")
                return
            opt_price = float(q[0].last_done)
        except Exception as e:
            log.error(f"[开仓] 获取期权报价失败: {e}")
            return

        qty = self._calc_qty(opt_price)
        log.info(f"[开仓] {signal_type} {direction} {opt_symbol} qty={qty} opt_price={opt_price:.4f}")

        try:
            resp = self.trade_ctx.submit_order(
                symbol=opt_symbol,
                order_type=OrderType.MO,
                side=OrderSide.Buy,
                submitted_quantity=qty,
                time_in_force=TimeInForceType.Day,
                remark=f"live_trader_{signal_type}",
            )
            order_id = resp.order_id
            log.info(f"[开仓] 订单提交成功 order_id={order_id}")
        except Exception as e:
            log.error(f"[开仓] 下单失败: {e}")
            return

        time.sleep(1)
        try:
            opt_q = self.quote_ctx.quote([opt_symbol])
            entry_opt_price = float(opt_q[0].last_done) if opt_q and float(opt_q[0].last_done) > 0 else opt_price
        except Exception:
            entry_opt_price = opt_price

        self.position = {
            'opt_symbol':       opt_symbol,
            'direction':        direction,
            'qty':              qty,
            'entry_price':      stock_price,
            'entry_opt_price':  entry_opt_price,
            'open_time':        datetime.now(TZ_ET).isoformat(),
            'candle_count':     0,
            'signal_type':      signal_type,
            'order_id':         order_id,
        }
        self.partial_done = False
        self.peak_pnl = 0.0

        if signal_type == 'reversal':
            self.reversal_used = True

        self._save_state()
        log.info(f"[开仓] ✅ 持仓建立 entry_opt_price={entry_opt_price:.4f}")

    def _close_position(self, reason: str, qty: int | None = None):
        if not self.position:
            return

        pos = self.position
        close_qty = qty if qty is not None else pos['qty']
        opt_symbol = pos['opt_symbol']

        log.info(f"[平仓] {reason} {opt_symbol} qty={close_qty}")

        try:
            resp = self.trade_ctx.submit_order(
                symbol=opt_symbol,
                order_type=OrderType.MO,
                side=OrderSide.Sell,
                submitted_quantity=close_qty,
                time_in_force=TimeInForceType.Day,
                remark=f"live_trader_close_{reason}",
            )
            log.info(f"[平仓] 订单提交成功 order_id={resp.order_id}")
        except Exception as e:
            log.error(f"[平仓] 下单失败（不清空持仓）: {e}")
            return

        time.sleep(1)
        try:
            opt_q = self.quote_ctx.quote([opt_symbol])
            exit_opt_price = float(opt_q[0].last_done) if opt_q and float(opt_q[0].last_done) > 0 else pos['entry_opt_price']
        except Exception:
            exit_opt_price = pos['entry_opt_price']

        entry_p = pos['entry_opt_price']
        pnl_pct = (exit_opt_price - entry_p) / entry_p if entry_p > 0 else 0
        pnl_abs = (exit_opt_price - entry_p) * close_qty * self.cfg['contract_multiplier']

        self.daily_pnl += pnl_abs

        is_full_close = (qty is None or close_qty >= pos['qty'])
        if is_full_close:
            trade_record = {
                'date':            date.today().isoformat(),
                'signal_type':     pos['signal_type'],
                'direction':       pos['direction'],
                'opt_symbol':      opt_symbol,
                'entry_opt_price': entry_p,
                'exit_opt_price':  exit_opt_price,
                'qty':             pos['qty'],
                'close_qty':       close_qty,
                'pnl_pct':         round(pnl_pct, 4),
                'pnl_abs':         round(pnl_abs, 2),
                'reason':          reason,
                'open_time':       pos['open_time'],
                'close_time':      datetime.now(TZ_ET).isoformat(),
            }
            self.trades_today.append(trade_record)
            self._save_record(trade_record)
            log.info(f"[平仓] ✅ PnL={pnl_pct:+.2%} ({pnl_abs:+.2f}) reason={reason}")
            self.position = None
            self.partial_done = False
            self.peak_pnl = 0.0
        else:
            self.position['qty'] -= close_qty
            self.partial_done = True
            log.info(f"[半仓平仓] ✅ 剩余qty={self.position['qty']} PnL本次={pnl_pct:+.2%}")

        self._save_state()

    # ── 持仓监控（动态止盈）─────────────────────────────────────────────────

    def _monitor_position(self, current_opt_price: float):
        if not self.position:
            return

        pos = self.position
        entry_p = pos['entry_opt_price']
        if entry_p <= 0:
            return

        pnl_pct = (current_opt_price - entry_p) / entry_p
        self.peak_pnl = max(self.peak_pnl, pnl_pct)

        pos['candle_count'] = pos.get('candle_count', 0) + 1
        log.info(f"[监控] pnl={pnl_pct:+.2%} peak={self.peak_pnl:+.2%} "
                 f"candles={pos['candle_count']} opt={current_opt_price:.4f}")

        if pnl_pct <= -self.cfg['sl']:
            self._close_position('stop_loss')
            return

        if pnl_pct >= self.cfg['tp_partial_pct'] and not self.partial_done:
            half_qty = max(pos['qty'] // 2, 1)
            self._close_position('take_profit_half', qty=half_qty)
            return

        if self.partial_done and self.peak_pnl > 0:
            drop_from_peak = (self.peak_pnl - pnl_pct) / (1 + self.peak_pnl)
            if drop_from_peak >= self.cfg['tp_trail_drop']:
                self._close_position('trail_stop')
                return

        if pos['candle_count'] >= 15:
            self._close_position('timeout')
            return

    # ── 主循环 ────────────────────────────────────────────────────────────────

    def _process_bar(self, bar: dict):
        with self._lock:
            if self.position:
                opt_symbol = self.position['opt_symbol']
                try:
                    q = self.quote_ctx.quote([opt_symbol])
                    if q and float(q[0].last_done) > 0:
                        self._monitor_position(float(q[0].last_done))
                except Exception as e:
                    log.warning(f"[监控] 获取期权报价失败: {e}")
                return

            direction = self._detect_breakout(bar)
            if direction:
                self._open_position(direction, bar['close'], 'breakout')
                return

            direction = self._detect_reversal(bar)
            if direction:
                self._open_position(direction, bar['close'], 'reversal')

    def _polling_loop(self):
        while self.running:
            time.sleep(self.cfg['check_interval'])
            if not self.running:
                break
            try:
                quotes = self.quote_ctx.quote([self.cfg['symbol']])
                if not quotes:
                    continue
                price = float(quotes[0].last_done)
                if price <= 0:
                    continue

                with self._lock:
                    self.day_high = max(self.day_high, price)
                    self.day_low  = min(self.day_low, price)

                if self.position:
                    opt_symbol = self.position['opt_symbol']
                    try:
                        q = self.quote_ctx.quote([opt_symbol])
                        if q and float(q[0].last_done) > 0:
                            with self._lock:
                                self._monitor_position(float(q[0].last_done))
                    except Exception as e:
                        log.warning(f"[轮询] 期权报价失败: {e}")
                else:
                    sim_bar = self._build_simulated_bar(price)
                    if sim_bar and self.candles:
                        self._process_bar(sim_bar)

                self._save_state()
            except Exception as e:
                log.error(f"[轮询] 异常: {e}")

    def run(self):
        log.info("=" * 60)
        log.info("QQQ 0DTE 交易引擎 v6.1 启动")
        log.info("=" * 60)

        self.quote_ctx.subscribe_candlesticks(
            symbol=self.cfg['symbol'],
            period=Period.Min_1,
        )
        self.connected = True
        self.running   = True
        self._save_state()
        log.info(f"[启动] 订阅 {self.cfg['symbol']} 1分钟K线")

        poll_thread = threading.Thread(target=self._polling_loop, daemon=True)
        poll_thread.start()
        log.info(f"[启动] 轮询线程启动 间隔={self.cfg['check_interval']}s")

        try:
            while True:
                time.sleep(60)
                now_et = datetime.now(TZ_ET)
                if now_et.hour == 9 and now_et.minute == 30:
                    with self._lock:
                        self.day_high = 0.0
                        self.day_low  = float('inf')
                        self.reversal_used = False
                        self.trades_today = []
                        self.daily_pnl = 0.0
                        self.candles = []
                    self._init_csv()
                    log.info("[重置] 新交易日，状态已重置")
        except KeyboardInterrupt:
            log.info("[停止] 收到中断信号，停止交易")
            self.running = False
            self._save_state()


if __name__ == '__main__':
    trader = LiveTrader()
    trader.run()
