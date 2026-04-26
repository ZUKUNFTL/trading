"""
左侧逆势加仓策略 Web仪表盘 v1.1
读取 strategy/contrarian/state.json / records/*.json
"""

import os
import json
import glob
from datetime import date
from pathlib import Path
from functools import wraps
from zoneinfo import ZoneInfo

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

API_TOKEN   = os.environ.get('WEB_API_TOKEN', 'CHANGE_ME_TOKEN')
TZ_ET       = ZoneInfo("America/New_York")
BASE_DIR    = Path(__file__).parent
STATE_FILE  = BASE_DIR / 'state.json'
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
        with open(STATE_FILE, encoding='utf-8') as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def _read_records(days: int = 30) -> list:
    all_records = []
    pattern = str(RECORDS_DIR / '*.json')
    files = sorted(glob.glob(pattern), reverse=True)[:days]
    for fp in files:
        try:
            with open(fp, encoding='utf-8') as f:
                data = json.load(f)
                if isinstance(data, list):
                    all_records.extend(data)
        except (json.JSONDecodeError, OSError):
            pass
    return all_records


@app.route('/api/state')
@require_token
def api_state():
    return jsonify(_read_state())


@app.route('/api/trades')
@require_token
def api_trades():
    days = min(int(request.args.get('days', 30)), 90)
    return jsonify(_read_records(days))


DASHBOARD_HTML = r"""
<!DOCTYPE html>
<html lang="zh">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Contrarian Strategy Dashboard</title>
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body { font-family: 'Segoe UI', Arial, sans-serif; background: #0d1117; color: #c9d1d9; }
  .header { background: #161b22; border-bottom: 1px solid #30363d; padding: 16px 24px; display: flex; align-items: center; gap: 12px; }
  .header h1 { font-size: 18px; color: #f0f6fc; }
  .container { max-width: 1200px; margin: 0 auto; padding: 24px; }
  .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 14px; margin-bottom: 24px; }
  .card { background: #161b22; border: 1px solid #30363d; border-radius: 8px; padding: 18px; }
  .card .label { font-size: 11px; color: #8b949e; text-transform: uppercase; letter-spacing: 0.5px; margin-bottom: 6px; }
  .card .value { font-size: 24px; font-weight: 600; color: #f0f6fc; }
  .card .value.green { color: #3fb950; } .card .value.red { color: #f85149; }
  .section { background: #161b22; border: 1px solid #30363d; border-radius: 8px; margin-bottom: 20px; overflow: hidden; }
  .section-header { padding: 12px 20px; border-bottom: 1px solid #30363d; font-size: 14px; font-weight: 600; color: #f0f6fc; }
  .tranche-row { display: flex; gap: 8px; padding: 16px 20px; flex-wrap: wrap; }
  .tranche-box { width: 60px; height: 60px; border-radius: 8px; display: flex; flex-direction: column; align-items: center; justify-content: center; font-size: 11px; font-weight: 600; border: 2px solid; }
  .tranche-box.done { background: rgba(63,185,80,0.15); border-color: #2ea043; color: #3fb950; }
  .tranche-box.next { background: rgba(210,153,34,0.15); border-color: #d29922; color: #d29922; }
  .tranche-box.waiting { background: #21262d; border-color: #30363d; color: #484f58; }
  table { width: 100%; border-collapse: collapse; font-size: 13px; }
  th { padding: 9px 14px; text-align: left; color: #8b949e; font-weight: 500; border-bottom: 1px solid #21262d; }
  td { padding: 9px 14px; border-bottom: 1px solid #21262d; }
  .badge { display: inline-block; padding: 2px 7px; border-radius: 4px; font-size: 11px; font-weight: 600; }
  .badge.buy  { background: rgba(63,185,80,0.15);  color: #3fb950; }
  .badge.sell { background: rgba(248,81,73,0.15);  color: #f85149; }
  .empty { padding: 20px; text-align: center; color: #8b949e; font-size: 13px; }
  .stat-row { display: flex; gap: 32px; padding: 16px 20px; flex-wrap: wrap; }
  .stat-item .s-label { font-size: 11px; color: #8b949e; margin-bottom: 4px; }
  .stat-item .s-value { font-size: 15px; font-weight: 500; }
  .refresh-btn { margin-left: auto; background: #21262d; border: 1px solid #30363d; color: #c9d1d9; padding: 5px 12px; border-radius: 6px; cursor: pointer; font-size: 12px; }
</style>
</head>
<body>
<div class="header">
  <h1>📊 Contrarian Strategy — 左侧逆势加仓</h1>
  <span style="font-size:12px; color:#8b949e;" id="updated-time"></span>
  <button class="refresh-btn" onclick="loadAll()">刷新</button>
</div>
<div class="container">
  <div class="grid">
    <div class="card"><div class="label">当前价</div><div class="value" id="c-price">--</div></div>
    <div class="card"><div class="label">浮盈亏</div><div class="value" id="c-unrealized">--</div></div>
    <div class="card"><div class="label">底仓股数</div><div class="value" id="c-base">--</div></div>
    <div class="card"><div class="label">T仓股数</div><div class="value" id="c-tshares">--</div></div>
    <div class="card"><div class="label">已用资金</div><div class="value" id="c-invested">--</div></div>
    <div class="card"><div class="label">剩余预算</div><div class="value" id="c-budget">--</div></div>
  </div>
  <div class="section">
    <div class="section-header">建仓档位进度</div>
    <div id="tranche-area" class="tranche-row"></div>
  </div>
  <div class="section">
    <div class="section-header">策略状态</div>
    <div id="strategy-info" class="stat-row"></div>
  </div>
  <div class="section">
    <div class="section-header">最近交易记录</div>
    <div id="trades-area"><div class="empty">加载中...</div></div>
  </div>
</div>
<script>
const TOKEN = '{{ token }}';
async function fetchJSON(url) {
  const r = await fetch(url + (url.includes('?') ? '&' : '?') + 'token=' + TOKEN);
  if (!r.ok) throw new Error(r.status);
  return r.json();
}
function cls(v) { return v > 0 ? 'green' : v < 0 ? 'red' : ''; }
function fmt(v, prefix='$', digits=2) {
  return (v >= 0 ? '+' : '-') + prefix + Math.abs(v).toFixed(digits);
}
async function loadState() {
  const s = await fetchJSON('/api/state?_=1');
  document.getElementById('updated-time').textContent = s.updated ? '更新: ' + (s.updated||'').substring(11,19) + ' ET' : '';
  document.getElementById('c-price').textContent = s.last_price ? '$' + s.last_price.toFixed(2) : '--';
  const unr = s.unrealized_pnl ?? 0;
  const unrEl = document.getElementById('c-unrealized');
  unrEl.textContent = fmt(unr) + ' (' + ((s.unrealized_pct??0)*100).toFixed(1) + '%)';
  unrEl.className = 'value ' + cls(unr);
  document.getElementById('c-base').textContent = (s.base_shares??0) + (s.base_locked ? ' 🔒' : '');
  document.getElementById('c-tshares').textContent = s.t_shares ?? 0;
  document.getElementById('c-invested').textContent = '$' + (s.total_invested??0).toFixed(0);
  document.getElementById('c-budget').textContent = '$' + (s.remaining_budget??0).toFixed(0);

  const num = 4, done = s.tranches_done ?? 0;
  let html = '';
  for (let i = 0; i < num; i++) {
    let c2 = i < done ? 'done' : (i === done ? 'next' : 'waiting');
    let lbl = i < done ? '✓' : (i === done ? '→' : '');
    html += `<div class="tranche-box ${c2}"><span style="font-size:16px">${lbl}</span><span>第${i+1}档</span></div>`;
  }
  document.getElementById('tranche-area').innerHTML = html;

  document.getElementById('strategy-info').innerHTML = `
    <div class="stat-item"><div class="s-label">阶段高点</div><div class="s-value">$${(s.stage_high??0).toFixed(2)}</div></div>
    <div class="stat-item"><div class="s-label">下一档触发</div><div class="s-value">${s.next_trigger_px ? '$'+s.next_trigger_px.toFixed(2) : '—'}</div></div>
    <div class="stat-item"><div class="s-label">均价</div><div class="s-value">$${(s.avg_cost??0).toFixed(2)}</div></div>
    <div class="stat-item"><div class="s-label">第1档成本</div><div class="s-value">${s.first_cost ? '$'+s.first_cost.toFixed(2) : '—'}</div></div>
    <div class="stat-item"><div class="s-label">止盈已完成</div><div class="s-value">${s.tp_levels_hit??0} / 4 档</div></div>
    <div class="stat-item"><div class="s-label">止损线</div><div class="s-value">-${Math.abs((s.stop_loss_pct??-0.32)*100).toFixed(0)}%</div></div>
    <div class="stat-item"><div class="s-label">轮次</div><div class="s-value">第 ${(s.rounds??0)+1} 轮</div></div>
    <div class="stat-item"><div class="s-label">已实现盈亏</div><div class="s-value">$${(s.total_realized??0).toFixed(0)}</div></div>`;
}
const REASON_LABELS = {
  'tranche_1': '第1档建仓',  'tranche_2': '第2档加仓',
  'tranche_3': '第3档加仓',  'tranche_4': '第4档加仓',
  'stop_loss': '风控止损',
  'tp_1of4': '第1次止盈', 'tp_2of4': '第2次止盈',
  'tp_3of4': '第3次止盈', 'tp_4of4': '第4次止盈',
};
const REASON_DESC = {
  'tranche_1': '距60日高点跌幅达到触发阈值',
  'tranche_2': '上档买入价再跌4%', 'tranche_3': '上档买入价再跌4%', 'tranche_4': '上档买入价再跌4%',
  'stop_loss': '整体浮亏超过止损线，清空T仓',
  'tp_1of4': '相对第1档成本涨幅达首次止盈线',
  'tp_2of4': '第1次止盈后再涨止盈档间距',
  'tp_3of4': '第2次止盈后再涨止盈档间距',
  'tp_4of4': '最后一档，清空T仓剩余',
};
async function loadTrades() {
  const trades = await fetchJSON('/api/trades?days=30&_=1');
  const el = document.getElementById('trades-area');
  if (!trades.length) { el.innerHTML = '<div class="empty">暂无交易记录</div>'; return; }
  const recent = trades.slice(-50).reverse();
  const rows = recent.map(t => {
    const isBuy = t.action === 'buy';
    const snap = t.state_snapshot || {};
    const label = REASON_LABELS[t.reason] || t.reason || '—';
    const desc  = REASON_DESC[t.reason]  || '';
    // 涨跌幅附加说明
    let extra = '';
    if (t.rise_pct !== undefined) extra = `<span style="color:#3fb950"> +${(t.rise_pct*100).toFixed(1)}%</span>`;
    if (t.pnl_pct  !== undefined) extra = `<span style="color:#f85149"> ${(t.pnl_pct*100).toFixed(1)}%</span>`;
    // 持仓快照
    const snapHtml = snap.base_shares !== undefined
      ? `底仓 <b>${snap.base_shares}</b> + T仓 <b>${snap.t_shares}</b> (${snap.tranches_done}档)`
      : '—';
    const avgCost = snap.avg_cost ? `$${snap.avg_cost.toFixed(2)}` : (t.avg_cost ? `$${t.avg_cost.toFixed(2)}` : '—');
    return `<tr>
      <td style="white-space:nowrap">${(t.datetime||'').substring(0,16)}</td>
      <td><span class="badge ${t.action}">${isBuy ? '▲ 买入' : '▼ 卖出'}</span></td>
      <td style="text-align:right">${t.qty??'—'} 股</td>
      <td style="text-align:right">$${(t.price??0).toFixed(2)}</td>
      <td style="text-align:right">${avgCost}</td>
      <td><b>${label}</b>${extra}<br><span style="font-size:11px;color:#8b949e">${desc}</span></td>
      <td style="font-size:12px">${snapHtml}</td>
    </tr>`;
  }).join('');
  el.innerHTML = `<table>
    <thead><tr>
      <th>时间</th><th>方向</th><th>股数</th><th>价格</th><th>均价</th>
      <th>操作说明</th><th>交易后持仓</th>
    </tr></thead>
    <tbody>${rows}</tbody></table>`;
}
async function loadAll() {
  try { await Promise.all([loadState(), loadTrades()]); }
  catch(e) { console.error('加载失败:', e); }
}
loadAll();
setInterval(loadAll, 20000);
</script>
</body>
</html>
"""


@app.route('/')
@require_token
def dashboard():
    return render_template_string(DASHBOARD_HTML, token=API_TOKEN)


if __name__ == '__main__':
    port = int(os.environ.get('CONTRARIAN_WEB_PORT', 8081))
    app.run(host='0.0.0.0', port=port, debug=False)
