---
name: prerequisite
description: 将 Web 场景认证、权限、数据和状态依赖实现为可重复运行的 Python fixture/helper；当分析登录场景成功案例依赖、生成或修改脚本前置时使用。
---

# Web 前置依赖（可执行实现，不是自然语言提示）

分析 `custom_config.precondition`、`test_data.precondition/role` 和现有登录脚本。输出依赖说明与可复用的 Python Setup/Teardown 实现。**“依赖某成功案例”必须最终落到共享 fixture/helper，不能只是测试计划、用例 JSON 或脚本 docstring 中的一行文字。**

## 职责边界

- 业务数据与凭据：由脚本运行时从授权数据集/仓读取；Agent 仅选择数据绑定，不保存或回显密码。
- 前置动作：由 fixture/helper 按已验证顺序执行；不交给 Agent 每次临时点击。
- 测试断言：留在 `test_*` 函数。setup 可验证必要状态，但不偷偷改变被测结果或吞掉登录失败。
- 资源清理：由 yield fixture 的 teardown 或共享状态管理负责，不在 test 函数中用 Agent 会话代替清理。

## 标准实现流程

1. 列出认证、角色、数据、页面初态及顺序，确认被测页面需要的最小前置。
2. 优先复用当前登录场景已验证的共享 helper/fixture；已有功能套件也优先共用同一登录状态管理。
3. 若依赖的是另一条成功案例，把它的稳定登录逻辑提取或复用到共享模块，再让目标夹具引入；不要用 shell 嵌套 pytest，不要直接调用另一个 fixture 函数。
4. 在测试计划中写清前置来源，在结构化案例的 `preconditions` 写同一事实，在脚本中写出真实 import 与 fixture 链。三者必须一致。
5. 登录后断言落地 URL 和角色/页面可见证据；登录失败应真实失败，禁止无登录继续业务断言。
6. 保存后运行完整套件验证前置；后续重跑直接运行目标脚本，不重新设计前置。
7. 若用户明确要求先验证“依赖某场景登录成功”这一前置案例，必须先用 `list_webtest_suite_cases` 读取真实候选，再只把唯一正向成功案例的 `case_name` 传给 `run_webtest_suite`。不把整个前置场景套件跑一遍；错误密码、空密码、锁定和导航等无关用例均不选，零条或语义歧义时停下说明。不能把此单条前置验证替代目标脚本内的共享登录 fixture/helper。

## 模型广场现有范例

目标套件声明依赖 `WSF-1045-TC-004`，实现则直接导入现有共享登录依赖，不是每个案例都手写登录：

```python
from utils.super_admin_session import (
    admin_page,
    super_admin_context,
    super_admin_state,
)


@pytest.fixture()
def page(admin_page):
    yield admin_page
```

共享模块负责从受保护数据集取账号、调用已验证登录 helper、缓存有效状态并建立 context。测试用例只接收有登录态的页面，职责清晰且登录逻辑只有一处。

## 自定义前置模板

```python
@pytest.fixture()
def prepared_page(page, base_url):
    account = runtime_get("<已授权数据集名称>")
    assert account and account.get("username") and account.get("password"), (
        "缺少已授权登录数据，停止测试"
    )
    # 调用共享 helper 完成登录或业务数据准备；不得在此硬编码密码。
    prepare_authenticated_page(page, base_url, account)
    yield page
    cleanup_test_data()
```

若共享登录状态缓存适用于本站，复用 `utils.auth_state.cached_login_state`，不要另写一套缓存、刷新与限流策略。登录/登出本身的测试按真实业务执行和清理，不把“每次都要验证登录”错误地消除。

## 禁止

- 禁止只有 `precondition` 文本，实际脚本从匿名页面直接开始断言。
- 禁止默认账号、默认密码、读取后打印、把数据集复制进 Skill 或写入交付说明。
- 禁止多个套件各复制一份逐步登录逻辑；流程变化时优先修共享实现与登录回归。
- 禁止假定 pytest 浏览器与 BrowserSkill 自动共享 Cookie；探索态按 explorer 独立核验。
