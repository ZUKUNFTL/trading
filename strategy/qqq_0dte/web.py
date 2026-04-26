"""
QQQ 0DTE 交易系统 Web仪表盘 v6.1
Flask Web仪表盘：读取 state.json / today.csv / records/*.json
"""

import os
import json
import csv
import glob
from datetime import date, datetime
from pathlib import Path
from functools import wraps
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

from flask import Flask, jsonify, request, abort, render_template_string

# ── 配置 ─────────────────────────────────────────────────────────────────────
API_TOKEN = os.environ.get('WEB_API_TOKEN', 'CHANGE_ME_TOKEN')

TZ_ET = ZoneInfo("America/New_York")
BASE_DIR    = Path(__file__).parent
STATE_FILE  = BASE_DIR / 'state.json'
CSV_FILE    = BASE_DIR / 'today.csv'
RECORDS_DIR = BASE_DIR / 'records'

app = Flask(__name__)


def require_token(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        token = request.args.get('token') or request.headers.get('X-API-Token')
        if not token or token != API_TOKEN:
            abort(401)
        return f(*args, **kwargs)
    return decorated


def _read_state() -> dict:
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {
            'connected': False, 'running': False, 'candle_count': 0,
            'updated': None, 'position': None, 'daily_pnl': 0.0,
            'trades_today': 0, 'wins': 0, 'filters': {},
        }


def _read_candles(limit: int = 100) -> list:
    rows = []
    try:
        with open(CSV_FILE, newline='') as f:
            reader = csv.DictReader(f)
            for row in reader:
                rows.append(row)
    except FileNotFoundError:
        pass
    return rows[-limit:]


def _read_today_records() -> list:
    today_str = date.today().isoformat()
    record_file = RECORDS_DIR / f"{today_str}.json"
    try:
        with open(record_file) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return []


def _read_all_records(days: int = 30) -> list:
    all_records = []
    pattern = str(RECORDS_DIR / '*.json')
    files = sorted(glob.glob(pattern), reverse=True)[:days]
    for fp in files:
        try:
            with open(fp) as f:
                records = json.load(f)
                all_records.extend(records)
        except (json.JSONDecodeError, OSError):
            pass
    return all_records


@app.route('/api/state')
@require_token
def api_state():
    return jsonify(_read_state())


@app.route('/api/candles')
@require_token
def api_candles():
    limit = min(int(request.args.get('limit', 100)), 500)
    return jsonify(_read_candles(limit))


@app.route('/api/trades')
@require_token
def api_trades():
    today_only = request.args.get('today', 'false').lower() == 'true'
    if today_only:
        records = _read_today_records()
    else:
        days = min(int(request.args.get('days', 30)), 90)
        records = _read_all_records(days)
    return jsonify(records)


@app.route('/api/summary')
@require_token
def api_summary():
    records = _read_all_records(30)
    total = len(records)
    wins  = sum(1 for r in records if r.get('pnl_pct', 0) > 0)
    total_pnl = sum(r.get('pnl_abs', 0) for r in records)
    win_rate  = wins / total if total > 0 else 0
    avg_win   = sum(r.get('pnl_pct', 0) for r in records if r.get('pnl_pct', 0) > 0) / wins if wins > 0 else 0
    losses    = total - wins
    avg_loss  = sum(r.get('pnl_pct', 0) for r in records if r.get('pnl_pct', 0) <= 0) / losses if losses > 0 else 0
    return jsonify({
        'total_trades': total, 'wins': wins, 'losses': losses,
        'win_rate': round(win_rate, 4), 'total_pnl': round(total_pnl, 2),
        'avg_win_pct': round(avg_win, 4), 'avg_loss_pct': round(avg_loss, 4),
    })


DASHBOARD_HTML = r"""
<!DOCTYPE html>
<html lang="zh">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>QQQ Trading Dashboard</title>
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body { font-family: 'Segoe UI', Arial, sans-serif; background: #0d1117; color: #c9d1d9; min-height: 100vh; }
  .header { background: #161b22; border-bottom: 1px solid #30363d; padding: 16px 24px; display: flex; align-items: center; gap: 12px; }
  .header h1 { font-size: 20px; color: #f0f6fc; }
  .dot { width: 10px; height: 10px; border-radius: 50%; display: inline-block; }
  .dot.green { background: #2ea043; } .dot.red { background: #f85149; } .dot.gray { background: #484f58; }
  .container { max-width: 1200px; margin: 0 auto; padding: 24px; }
  .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 16px; margin-bottom: 24px; }
  .card { background: #161b22; border: 1px solid #30363d; border-radius: 8px; padding: 20px; }
  .card .label { font-size: 12px; color: #8b949e; text-transform: uppercase; letter-spacing: 0.5px; margin-bottom: 8px; }
  .card .value { font-size: 28px; font-weight: 600; color: #f0f6fc; }
  .card .value.green { color: #3fb950; } .card .value.red { color: #f85149; } .card .value.yellow { color: #d29922; }
  .section { background: #161b22; border: 1px solid #30363d; border-radius: 8px; margin-bottom: 24px; overflow: hidden; }
  .section-header { padding: 14px 20px; border-bottom: 1px solid #30363d; font-size: 14px; font-weight: 600; color: #f0f6fc; }
  table { width: 100%; border-collapse: collapse; font-size: 13px; }
  th { padding: 10px 16px; text-align: left; color: #8b949e; font-weight: 500; border-bottom: 1px solid #21262d; }
  td { padding: 10px 16px; border-bottom: 1px solid #21262d; }
  tr:last-child td { border-bottom: none; }
  .badge { display: inline-block; padding: 2px 8px; border-radius: 4px; font-size: 11px; font-weight: 600; }
  .badge.call { background: rgba(63,185,80,0.15); color: #3fb950; }
  .badge.put  { background: rgba(248,81,73,0.15);  color: #f85149; }
  .badge.win  { background: rgba(63,185,80,0.15); color: #3fb950; }
  .badge.loss { background: rgba(248,81,73,0.15); color: #f85149; }
  .status-row { display: flex; gap: 24px; padding: 16px 20px; flex-wrap: wrap; }
  .status-item { display: flex; flex-direction: column; gap: 4px; }
  .status-item .s-label { font-size: 11px; color: #8b949e; }
  .status-item .s-value { font-size: 14px; font-weight: 500; }
  .refresh-btn { background: #21262d; border: 1px solid #30363d; color: #c9d1d9; padding: 6px 14px; border-radius: 6px; cursor: pointer; font-size: 13px; }
  .refresh-btn:hover { background: #30363d; }
  .empty { padding: 24px; text-align: center; color: #8b949e; font-size: 13px; }
</style>
</head>
<body>
<div class="header">
  <span class="dot" id="conn-dot"></span>
  <h1>QQQ 0DTE Trading Dashboard</h1>
  <span style="margin-left:auto; font-size:12px; color:#8b949e;" id="updated-time"></span>
  <button class="refresh-btn" onclick="loadAll()">刷新</button>
</div>
<div class="container">
  <div class="grid" id="stat-cards">
    <div class="card"><div class="label">日盈亏</div><div class="value" id="daily-pnl">--</div></div>
    <div class="card"><div class="label">今日交易</div><div class="value" id="trades-today">--</div></div>
    <div class="card"><div class="label">今日胜率</div><div class="value" id="win-rate-today">--</div></div>
    <div class="card"><div class="label">K线根数</div><div class="value" id="candle-count">--</div></div>
  </div>
  <div class="section">
    <div class="section-header">当前持仓</div>
    <div id="position-area" class="status-row empty">无持仓</div>
  </div>
  <div class="section">
    <div class="section-header">今日交易记录</div>
    <div id="trades-area"><div class="empty">加载中...</div></div>
  </div>
</div>
<script>
const TOKEN = '{{ token }}';
async function fetchJSON(url) {
  const r = await fetch(url + '&token=' + TOKEN);
  if (!r.ok) throw new Error(r.status);
  return r.json();
}
function pnlClass(v) { return v > 0 ? 'green' : v < 0 ? 'red' : ''; }
async function loadState() {
  const s = await fetchJSON('/api/state?_=1');
  const dot = document.getElementById('conn-dot');
  dot.className = 'dot ' + (s.connected && s.running ? 'green' : s.connected ? 'yellow' : 'gray');
  document.getElementById('updated-time').textContent = s.updated ? '更新: ' + s.updated.substring(11,19) + ' ET' : '';
  document.getElementById('candle-count').textContent = s.candle_count ?? '--';
  const pnl = s.daily_pnl ?? 0;
  const pnlEl = document.getElementById('daily-pnl');
  pnlEl.textContent = (pnl >= 0 ? '+' : '') + '$' + pnl.toFixed(2);
  pnlEl.className = 'value ' + pnlClass(pnl);
  document.getElementById('trades-today').textContent = s.trades_today ?? 0;
  document.getElementById('win-rate-today').textContent = s.trades_today > 0 ? ((s.wins / s.trades_today) * 100).toFixed(1) + '%' : '--';
  const el = document.getElementById('position-area');
  if (!s.position) { el.innerHTML = '<span class="empty">无持仓</span>'; return; }
  el.className = 'status-row';
  el.innerHTML = `
    <div class="status-item"><div class="s-label">合约</div><div class="s-value">${s.position.symbol??'--'}</div></div>
    <div class="status-item"><div class="s-label">方向</div><div class="s-value"><span class="badge ${s.position.direction}">${s.position.direction??'--'}</span></div></div>
    <div class="status-item"><div class="s-label">张数</div><div class="s-value">${s.position.qty??'--'}</div></div>
    <div class="status-item"><div class="s-label">开仓均价</div><div class="s-value">$${(s.position.entry_opt_price??0).toFixed(4)}</div></div>
    <div class="status-item"><div class="s-label">开仓时间</div><div class="s-value">${(s.position.open_time??'').substring(11,19)}</div></div>`;
}
async function loadTrades() {
  const trades = await fetchJSON('/api/trades?today=true&_=1');
  const el = document.getElementById('trades-area');
  if (!trades.length) { el.innerHTML = '<div class="empty">今日暂无交易记录</div>'; return; }
  const rows = trades.map(t => {
    const pnlPct = ((t.pnl_pct??0)*100).toFixed(2);
    const pnlAbs = (t.pnl_abs??0).toFixed(2);
    const cls = t.pnl_pct > 0 ? 'win' : 'loss';
    return `<tr>
      <td><span class="badge ${t.direction}">${t.direction}</span></td>
      <td>${t.opt_symbol??'--'}</td><td>${t.signal_type??'--'}</td>
      <td>$${(t.entry_opt_price??0).toFixed(4)}</td><td>$${(t.exit_opt_price??0).toFixed(4)}</td>
      <td><span class="badge ${cls}">${pnlPct>0?'+':''}${pnlPct}%</span></td>
      <td>${pnlAbs>0?'+':''}$${pnlAbs}</td><td>${t.reason??'--'}</td>
      <td>${(t.close_time??'').substring(11,19)}</td></tr>`;
  }).join('');
  el.innerHTML = `<table><thead><tr>
    <th>方向</th><th>合约</th><th>信号类型</th><th>开仓价</th><th>平仓价</th>
    <th>盈亏%</th><th>盈亏$</th><th>原因</th><th>平仓时间</th>
  </tr></thead><tbody>${rows}</tbody></table>`;
}
async function loadAll() {
  try { await Promise.all([loadState(), loadTrades()]); } catch(e) { console.error('加载失败:', e); }
}
loadAll();
setInterval(loadAll, 15000);
</script>
</body>
</html>
"""


@app.route('/')
@require_token
def dashboard():
    return render_template_string(DASHBOARD_HTML, token=API_TOKEN)


if __name__ == '__main__':
    port = int(os.environ.get('WEB_PORT', 8080))
    app.run(host='0.0.0.0', port=port, debug=False)
