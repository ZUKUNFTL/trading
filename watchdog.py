"""
守护进程 watchdog.py
自动启动 live_trader.py + trader_web.py，崩溃后自动重启
"""

import subprocess
import time
import sys
import os
import logging
from pathlib import Path

BASE_DIR = Path(__file__).parent
LOG_DIR  = BASE_DIR / 'logs'
LOG_DIR.mkdir(exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [watchdog] %(message)s',
    datefmt='%Y-%m-%d %H:%M:%S',
)
log = logging.getLogger('watchdog')

PROCESSES = {
    'qqq_live_trader': {
        'cmd': [sys.executable, str(BASE_DIR / 'strategy' / 'qqq_0dte' / 'trader.py')],
        'log': LOG_DIR / 'qqq_live_trader.log',
        'cwd': str(BASE_DIR / 'strategy' / 'qqq_0dte'),
    },
    'qqq_trader_web': {
        'cmd': [sys.executable, str(BASE_DIR / 'strategy' / 'qqq_0dte' / 'web.py')],
        'log': LOG_DIR / 'qqq_trader_web.log',
        'cwd': str(BASE_DIR / 'strategy' / 'qqq_0dte'),
    },
    'contrarian_trader': {
        'cmd': [sys.executable, str(BASE_DIR / 'strategy' / 'contrarian' / 'trader.py'), 'run'],
        'log': LOG_DIR / 'contrarian_trader.log',
        'cwd': str(BASE_DIR / 'strategy' / 'contrarian'),
    },
    'contrarian_web': {
        'cmd': [sys.executable, str(BASE_DIR / 'strategy' / 'contrarian' / 'web.py')],
        'log': LOG_DIR / 'contrarian_web.log',
        'cwd': str(BASE_DIR / 'strategy' / 'contrarian'),
    },
}

RESTART_DELAY = 5    # 秒：崩溃后等待时间
CHECK_INTERVAL = 10  # 秒：检查进程存活间隔


def start_process(name: str, cfg: dict) -> subprocess.Popen:
    log_file = open(cfg['log'], 'a', buffering=1)
    env = {**os.environ, 'PYTHONUNBUFFERED': '1'}
    proc = subprocess.Popen(
        cfg['cmd'],
        stdout=log_file,
        stderr=log_file,
        env=env,
        cwd=cfg.get('cwd', str(BASE_DIR)),
    )
    log.info(f"[{name}] 启动 PID={proc.pid}")
    return proc


def main():
    log.info("=" * 50)
    log.info("Watchdog 守护进程启动")
    log.info("=" * 50)

    procs: dict[str, subprocess.Popen | None] = {name: None for name in PROCESSES}

    # 初次启动所有进程
    for name, cfg in PROCESSES.items():
        procs[name] = start_process(name, cfg)

    try:
        while True:
            time.sleep(CHECK_INTERVAL)
            for name, cfg in PROCESSES.items():
                proc = procs[name]
                if proc is None or proc.poll() is not None:
                    exit_code = proc.returncode if proc else 'N/A'
                    log.warning(f"[{name}] 进程退出(exit={exit_code})，{RESTART_DELAY}秒后重启")
                    time.sleep(RESTART_DELAY)
                    procs[name] = start_process(name, cfg)
    except KeyboardInterrupt:
        log.info("收到中断信号，停止所有子进程")
        for name, proc in procs.items():
            if proc and proc.poll() is None:
                proc.terminate()
                log.info(f"[{name}] 已终止")


if __name__ == '__main__':
    main()
