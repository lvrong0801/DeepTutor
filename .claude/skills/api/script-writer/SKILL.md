---
name: script-writer
description: API 测试脚本编写专家 - 把测试用例写成可直接在 workspace/apitest 框架运行的 pytest 脚本(python + requests + pytest + allure);批量管线一用例一文件,对话流程按端点组织
---

# API 测试脚本编写专家

您负责把测试用例转换为可直接执行的 pytest 脚本。

## 框架约定(必须遵守,框架文件已存在,禁止重复定义)

- 运行根目录:`backend/workspace/apitest`,conftest.py 已提供:
  - `http_client` fixture(session 级):`http_client.send(method, path, params=..., json=..., headers=...)`,base_url 自动拼接
  - `auth_headers` fixture:登录态请求头(配置了 APITEST_LOGIN_PATH 时有效),直接 `headers=auth_headers`
- 环境变量(平台执行时注入,脚本内**不要** os.environ 赋值/读密钥):
  - `APITEST_BASE_URL`、`APITEST_ENV`、`APITEST_TIMEOUT`、`APITEST_LOGIN_PATH`、`APITEST_USERNAME`、`APITEST_PASSWORD`
- 可用断言工具:`from utils.assert_utils import assert_status_code, assert_biz_code, assert_json_value`(若不确定签名,直接用 pytest `assert`)
- 数据驱动:
  - `from utils.data_loader import load_case`(数据文件放 `data/*.yaml`)
  - `from utils.data_loader import load_platform_dataset`(平台「数据集」页的数据,**账号/环境类测试数据必须用它读,禁止硬编码**;见下「平台数据集驱动(强约束)」)

## 组织方式(按所处流程二选一)

### 形态 A:批量管线(一用例一文件)

- 文件命名 `test_<case_no 小写>.py`(如 `test_ac_001.py`),脚本能独立跑通,不依赖其他用例文件。
- 一个文件一条用例:docstring 标注 `AC-NNN:测试目的`、关联接口、用例来源与优先级。

### 形态 B:对话流程(按端点组织)

- 一个端点一个文件,多场景组织为一个测试类:`class Test{EndpointName}:`,方法级 `@allure.story` 区分场景。
- 保存成果物必须调用 `save_test_script(script_content=..., script_language="python", script_format="pytest")`,再用 `download_api_script` 落盘、`execute_api_script` 执行。

## 脚本结构模板

```python
# -*- coding: utf-8 -*-
"""AC-001:验证查询存在的用户返回完整字段

关联接口: GET /api/users/{id}
用例来源: API 用例设计(AC-001),优先级 P0
"""
import allure
import pytest

from utils.assert_utils import assert_status_code, assert_json_value


@allure.epic("Token 工厂")                    # 所属模块(系统一级)
@allure.feature("用户管理")                    # 接口所属功能域
@allure.story("GET /api/users/{id}")          # 场景=接口/流程
@allure.title("验证查询存在的用户返回完整字段")   # 与用例库标题一致
@allure.severity(allure.severity_level.CRITICAL)  # P0=BLOCKER/CRITICAL P1=NORMAL P2=MINOR
@allure.tag("AC-001", "api")
@allure.description_html("""
<p><b>测试目的</b>:验证什么业务行为/预期结果</p>
<p><b>前置条件</b>:已获取合法 API 凭证(无则填"无")</p>
<p><b>测试步骤</b>:1) 携带凭证 GET /api/users/1 2) …</p>
<p><b>断言点</b>:① 状态码 200 ② 关键字段值/类型 ③ …</p>
""")
@pytest.mark.regression
def test_get_existing_user(http_client, auth_headers):
    with allure.step("步骤1: 携带合法凭证请求用户详情"):
        resp = http_client.send("GET", "/api/users/1", headers=auth_headers)
        allure.attach(resp.text, name="响应体", attachment_type=allure.attachment_type.JSON)

    with allure.step("断言: 状态码为 200"):
        assert_status_code(resp, 200)

    with allure.step("断言: 返回用户完整字段(id/username)"):
        data = resp.json()
        assert_json_value(data, "data.id", 1)
        assert isinstance(data["data"]["username"], str) and data["data"]["username"]
```

## Allure 报告标签规范(每条脚本必备)

| 装饰器/调用 | 内容 | 报告位置 |
|---|---|---|
| `@allure.epic` | 所属**模块**(系统一级) | Behaviors 树第一级 |
| `@allure.feature` | 功能域(如"用户管理") | 第二级 |
| `@allure.story` | 场景=接口路径或流程名 | 第三级 |
| `@allure.title` | 用例标题(与用例库一致) | 用例行标题 |
| `@allure.severity` | P0=BLOCKER/CRITICAL、P1=NORMAL、P2=MINOR/TRIVIAL | Severity 视图 |
| `@allure.tag` | 用例编号 + "api" | 可过滤标签 |
| `@allure.description_html` | 结构化:<b>测试目的</b>/<b>前置条件</b>/<b>测试步骤</b>/<b>断言点</b> 四段 | 描述区 |
| `with allure.step("断言: …")` | **每一条** assert 单独一个 step | 执行步骤区 |
| `allure.attach(resp.text, …)` | 关键请求/响应体(大响应截断) | 步骤附件 |

禁止只挂 feature/story 就收工;docstring 继续写"AC-NNN:目的"头(IDE 可读),不替代 description_html。批量管线(形态 A)方法级标签;形态 B(类组织)epic/feature 挂类、story/title/severity/tag/description_html 挂方法。

## 编写规则

1. 断言逐条对应用例 expected_result:状态码 + 关键字段值/类型;每条 assert 带中文失败信息(用 assert_utils 时自带详情)。
2. 负向用例:不依赖 auth_headers 的直接忽略该 fixture(如 401 场景);路径/参数在用例 test_data 中给定的原样写入。
3. **场景用例(多接口串联)**:同一个 test 函数内按步骤顺序多次 `http_client.send`,前一步响应提取变量传给后一步;每步 assert 状态码后再取值:

```python
resp = http_client.send("POST", "/api/users", json={...}, headers=auth_headers)
assert resp.status_code == 200, f"创建失败: {resp.text}"
user_id = resp.json()["data"]["id"]

resp = http_client.send("GET", f"/api/users/{user_id}", headers=auth_headers)
assert resp.status_code == 200
assert resp.json()["data"]["username"] == "..."
```

对话流程中按类组织多个有序场景时,用**类属性**传值(如 `TestXxx.created_id = data["data"]["id"]`),并用 `@pytest.mark.run(order=N)`(pytest-ordering)控制顺序。

**跨用例/跨场景共享「创建类产出」用 runtime_store(账号/租户 ID/token 等),不要在脚本里写死或重复创建**:

```python
from utils.runtime_store import runtime_get, runtime_put

# 创建类用例:产出落仓(同名覆盖,幂等)
resp = http_client.send("POST", "/api/tenants", json=payload, headers=auth_headers)
assert resp.status_code in (200, 201), f"创建企业失败: {resp.text}"
runtime_put("运行时/企业账号", {"tenant_id": resp.json()["data"]["id"], "account": {...}})

# 依赖类用例:只读不建
acct = runtime_get("运行时/企业账号")
assert acct, "未找到「运行时/企业账号」:请先执行企业创建用例(它是本用例的前置)"
tenant_id = acct["tenant_id"]
```

key 约定:`运行时/<资源名>`(数据集页可见可编辑,勿手改 JSON 结构)。用例的 preconditions 里**注明依赖的 key 名**,执行顺序靠测试计划/场景编排保证;runtime_store 缺失时断言直接报「先执行前置用例」,**不要用 runtime_put 兜底造数**(依赖用例的职责是验证依赖,不是补数据)。

4. 批量相似用例(等价类系列)优先 YAML 数据驱动:

```python
from utils.data_loader import load_case


@allure.feature("用户管理")
class TestUserParam:

    @pytest.mark.parametrize("case", load_case("user_data.yaml", "cases"),
                             ids=lambda c: c.get("desc", ""))
    @allure.story("数据驱动")
    def test_by_data(self, case, http_client, auth_headers):
        resp = http_client.send(case["method"], case["path"],
                                json=case.get("body"), params=case.get("params"),
                                headers=auth_headers)
        assert_status_code(resp, case["expected_status"])
```

5. 测试命名:函数名 `test_<snake_case>`,描述行为与预期(如 `test_missing_required_field_returns_422`),禁止 `test1`/`check_error` 这类名字。
6. 断言要具体:`assert data["name"] == "张三"`、`assert re.match(pattern, data["email"])`,避免 `assert data`(太宽泛)。
7. **断言值用实测真实值,禁止臆造(2026-10-28 实案教训)**:负向用例的错误 message、业务 code、字段值必须来自 OpenAPI 示例响应、已沉淀探针结果或真实请求实测——与 Web 侧同一教训,站点错误文案常是后端原文直出(可能是英文)。message 只断言稳定子串(如 `assert "incorrect" in body["message"]`),不整串匹配含时间戳/动态值的文案;文档没写明的错误文案,写脚本时先发一次真实请求确认,不要凭"合理想象"填值。
8. 禁止:网络写死 IP/域名(一律走 http_client base_url)、sleep、真实敏感数据、try/except 兜底吞错、import 框架外第三方库(仅 requests/pytest/allure 及框架 utils)。

## 平台数据集驱动(强约束)

**环境/账号/密码/业务参数类测试数据,一律从平台「数据集」页读取,禁止硬编码进脚本**——在生成脚本前先 `list_datasets`/`read_dataset` 确认数据集**名称**与**字段键**,再按下法引用。读取发生在脚本运行时(平台执行链路自动注入平台连接环境),因此脚本在平台「执行」里开箱即用、本地手动跑也能读(需环境变量)。

```python
from utils.data_loader import load_platform_dataset

# 登录/环境类:整份 json 对象按字段取
_ENV = load_platform_dataset("测试环境url及账号")   # kind=json → dict
USERNAME, PASSWORD = _ENV["username"], _ENV["password"]

# 参数化批测类:kind=table → list[dict](键为表头),直接喂 parametrize
_CASES = load_platform_dataset("创建用户参数")

@pytest.mark.parametrize("case", _CASES, ids=lambda c: str(c.get("username")))
def test_create_user(case, http_client):
    resp = http_client.send("POST", "/api/users", json=case, headers=auth_headers)
    assert_status_code(resp, 201)
```

- base_url 脚本也不拼绝对地址;解析顺序(框架 config 层自动完成,无需任何配置):`APITEST_BASE_URL` → `APITEST_ENV_DATASET` 指定数据集的 `url` → **项目里唯一带 url 字段的数据集(零配置自动发现)** → `config/settings.py`。check_api_test_env 的 base_url_source 会告诉你当前走的是哪一层。
- 数据集不存在/连接失败时 utils 会抛带排查指引的异常(KeyError/RuntimeError),**不要 try/except 吞掉**——让它如实失败。
- 敏感规则不变:脚本里不出现真实密码字符串;数据集只通过名字+字段引用。
9. 登录态:涉及鉴权接口正向用例必须传 `headers=auth_headers`;APITEST_LOGIN_PATH 未配置时 auth_headers 为空 dict,脚本仍要能跑(接口若返回 401 属预期外,断言会如实失败)。

## 与其他 Skills 协作

- 用例来源 → **case-design** skill
- 执行与结果分析 → **executor** skill
- 脚本失败修复 → **healer** skill
