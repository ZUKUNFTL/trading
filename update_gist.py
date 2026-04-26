"""
update_gist.py
将 records/*.json 交易记录同步到 GitHub Gist
供小程序或外部服务读取
"""

import os
import json
import glob
import urllib.request
import urllib.error
import logging
from pathlib import Path
from datetime import date

# ── 加载 .env ───────────────────────────────────────────────────────────────
def _load_env():
    env_path = Path(__file__).parent / '.env'
    if env_path.exists():
        with open(env_path, encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if line and '=' in line and not line.startswith('#'):
                    k, v = line.split('=', 1)
                    os.environ.setdefault(k.strip(), v.strip().strip('"'))

_load_env()

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [gist] %(message)s',
    datefmt='%Y-%m-%d %H:%M:%S',
)
log = logging.getLogger('update_gist')

BASE_DIR    = Path(__file__).parent
RECORDS_DIR = BASE_DIR / 'records'
STATE_FILE  = BASE_DIR / 'state.json'

# 从环境变量读取 GitHub 配置（在 .env 中配置）
GITHUB_TOKEN = os.environ.get('GITHUB_TOKEN', '')
GIST_ID      = os.environ.get('GIST_ID', '')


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


def _read_state() -> dict:
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def _compute_summary(records: list) -> dict:
    total = len(records)
    wins  = sum(1 for r in records if r.get('pnl_pct', 0) > 0)
    total_pnl = sum(r.get('pnl_abs', 0) for r in records)
    win_rate  = wins / total if total > 0 else 0
    return {
        'total_trades': total,
        'wins': wins,
        'losses': total - wins,
        'win_rate': round(win_rate, 4),
        'total_pnl': round(total_pnl, 2),
        'as_of': date.today().isoformat(),
    }


def update_gist():
    if not GITHUB_TOKEN or not GIST_ID:
        log.error("GITHUB_TOKEN 或 GIST_ID 未配置，跳过Gist同步")
        return False

    records = _read_all_records(30)
    state   = _read_state()
    summary = _compute_summary(records)

    payload = {
        'description': f'QQQ Trading Records - {date.today().isoformat()}',
        'files': {
            'trading_records.json': {
                'content': json.dumps(records, indent=2, default=str),
            },
            'trading_summary.json': {
                'content': json.dumps(summary, indent=2),
            },
            'trading_state.json': {
                'content': json.dumps(state, indent=2, default=str),
            },
        }
    }

    data = json.dumps(payload).encode('utf-8')
    url  = f'https://api.github.com/gists/{GIST_ID}'

    req = urllib.request.Request(
        url,
        data=data,
        method='PATCH',
        headers={
            'Authorization': f'token {GITHUB_TOKEN}',
            'Accept': 'application/vnd.github.v3+json',
            'Content-Type': 'application/json',
            'User-Agent': 'qqq-trading-system',
        }
    )

    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            if resp.status == 200:
                log.info(f"✅ Gist同步成功 records={len(records)} summary={summary}")
                return True
            else:
                log.error(f"Gist同步失败 HTTP={resp.status}")
                return False
    except urllib.error.HTTPError as e:
        log.error(f"Gist同步失败 HTTPError={e.code}: {e.reason}")
        return False
    except Exception as e:
        log.error(f"Gist同步异常: {e}")
        return False


if __name__ == '__main__':
    success = update_gist()
    exit(0 if success else 1)
