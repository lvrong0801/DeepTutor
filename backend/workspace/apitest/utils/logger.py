# -*- coding: utf-8 -*-
"""统一日志：控制台彩色输出 + 按天滚动文件 + 错误单独落盘"""
import os
import sys

from loguru import logger

LOG_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "logs")
os.makedirs(LOG_DIR, exist_ok=True)

logger.remove()
logger.add(
    sys.stdout,
    colorize=True,
    format="<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | <cyan>{message}</cyan>",
    level="INFO",
)
logger.add(
    os.path.join(LOG_DIR, "test_{time:YYYY-MM-DD}.log"),
    rotation="00:00",
    retention="7 days",
    encoding="utf-8",
    format="{time:YYYY-MM-DD HH:mm:ss} | {level: <8} | {message}",
    level="DEBUG",
)
logger.add(
    os.path.join(LOG_DIR, "errors_{time:YYYY-MM-DD}.log"),
    level="ERROR",
    rotation="00:00",
    retention="30 days",
    encoding="utf-8",
    format="{time:YYYY-MM-DD HH:mm:ss} | {level: <8} | {message}",
)
