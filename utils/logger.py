# =============================================================================
# utils/logger.py —— 日志工具
# =============================================================================

import os
import logging
from config import LOG_CONFIG


def setup_logger():
    """初始化全局日志配置"""
    level     = getattr(logging, LOG_CONFIG.get("level", "INFO").upper(), logging.INFO)
    log_file  = LOG_CONFIG.get("log_file",  "logs/trading.log")
    to_console = LOG_CONFIG.get("log_to_console", True)

    os.makedirs(os.path.dirname(log_file), exist_ok=True)

    handlers = [logging.FileHandler(log_file, encoding="utf-8")]
    if to_console:
        handlers.append(logging.StreamHandler())

    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        handlers=handlers,
    )
    return logging.getLogger("trading")
