# -*- coding: utf-8 -*-
"""
一键运行测试并生成 allure 报告。

用法：
    python run_tests.py
    APITEST_ENV=test python run_tests.py   # Windows PowerShell: $env:APITEST_ENV="test"; python run_tests.py
"""
import os
import shutil
import sys

import pytest

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
os.chdir(BASE_DIR)

pytest_args = [
    "-s", "-v",
    "--capture=sys",
    "--clean-alluredir",
    "--alluredir=allure-results",
    "tests",
]

print(f"[run_tests] 运行环境: APITEST_ENV={os.getenv('APITEST_ENV', 'dev')}")
print(f"[run_tests] BASE_URL={os.getenv('APITEST_BASE_URL', '(config 默认)')}")
exit_code = pytest.main(pytest_args)

# 生成 allure 报告（需要本机已安装 allure 命令行工具）
if shutil.which("allure"):
    os.system("allure generate -c -o allure-report")
    try:
        from allure_combine import combine_allure
        combine_allure("allure-report")
    except ImportError:
        print("[run_tests] 未安装 allure-combine，跳过合并单页报告")
else:
    print("[run_tests] 未检测到 allure 命令行工具，跳过生成报告。")
    print("[run_tests] 安装地址: https://allurereport.org/docs/install/")

sys.exit(exit_code)
