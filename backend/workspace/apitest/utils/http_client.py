# -*- coding: utf-8 -*-
"""HTTP 请求封装：基于 requests.Session，自动记录日志、上报 allure step"""
import allure
import requests

from config.settings import DEFAULT_TIMEOUT
from utils.logger import logger


class HttpClient:
    def __init__(self, base_url: str, timeout: int = DEFAULT_TIMEOUT):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.session = requests.Session()

    @allure.step("发送请求: {method} {path}")
    def send(self, method: str, path: str, **kwargs):
        """发送 HTTP 请求，method 不区分大小写。

        kwargs 透传给 requests，支持 params / json / data / headers 等。
        """
        url = self.base_url + path
        kwargs.setdefault("timeout", self.timeout)

        logger.info(f"[请求] {method.upper()} {url}")
        if kwargs.get("params"):
            logger.info(f"[请求参数 params] {kwargs['params']}")
        if kwargs.get("json") is not None:
            logger.info(f"[请求体 json] {kwargs['json']}")
        if kwargs.get("data") is not None:
            logger.info(f"[请求体 data] {kwargs['data']}")
        if kwargs.get("headers"):
            logger.info(f"[请求头 headers] {kwargs['headers']}")

        try:
            resp = self.session.request(method, url, **kwargs)
        except requests.exceptions.Timeout:
            logger.error(f"[TIMEOUT] {url} 请求超时")
            raise
        except requests.exceptions.ConnectionError:
            logger.error(f"[CONNECTION ERROR] {url} 连接失败，请检查 BASE_URL / 网络")
            raise

        logger.info(f"[响应] 状态码={resp.status_code} 耗时={resp.elapsed.total_seconds():.3f}s")
        logger.info(f"[响应体] {resp.text[:500]}")
        return resp

    def close(self):
        self.session.close()
