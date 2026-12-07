# -*- coding: utf-8 -*-
"""通用断言：HTTP 状态码 + 业务码 + JSON 字段"""
import allure

from config.settings import BIZ_CODE_FIELD, BIZ_SUCCESS_VALUE


@allure.step("校验 HTTP 状态码 == {expected}")
def assert_status_code(resp, expected: int = 200):
    assert resp.status_code == expected, (
        f"HTTP 状态码错误：期望 {expected}，实际 {resp.status_code}\n响应：{resp.text[:500]}"
    )


@allure.step("校验业务码 {code_field} == {expected_code}")
def assert_biz_code(resp, expected_code=BIZ_SUCCESS_VALUE, code_field=BIZ_CODE_FIELD):
    """校验响应 JSON 中的业务码，并返回解析后的 dict，方便继续断言其它字段。"""
    data = resp.json()
    actual = data.get(code_field)
    assert actual == expected_code, (
        f"业务码错误：期望 {code_field}={expected_code}，实际 {actual}\n"
        f"msg={data.get('msg')}，完整响应：{data}"
    )
    return data


@allure.step("校验字段 {path} == {expected}")
def assert_json_value(data: dict, path: str, expected):
    """按点分路径校验 JSON 字段值，如 'data.user.name'。"""
    current = data
    for key in path.split("."):
        assert isinstance(current, dict) and key in current, (
            f"字段缺失：路径 {path} 中的 {key} 不存在\n完整数据：{data}"
        )
        current = current[key]
    assert current == expected, (
        f"字段值错误：{path} 期望 {expected!r}，实际 {current!r}"
    )
    return current
