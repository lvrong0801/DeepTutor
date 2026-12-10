---
name: executor
description: 通过 run_webtest_suite 执行 workspace/webtest 中的 python+playwright+pytest+allure 套件，分析 junit/allure 结果、分类失败原因并驱动修复闭环。当需要运行 Web 测试套件或解读执行结果时使用。
---

# Web 套件执行（playwright-cli 语义）

执行入口只有一个：本地工具 `run_webtest_suite`。它用 pytest 子进程跑 `workspace/webtest` 套件（python+playwright+pytest+allure），自动产出 junit、per-run allure 结果目录，并把运行记录登记到「Web 测试 → 测试报告」。

**Agent 只发起套件执行或经收集验证的单条执行并分析结果，不逐步驱动页面。** 已有脚本收到运行/重跑命令后直接调用本工具；登录、数据、步骤、断言及 teardown 都交给原脚本，不先用 BrowserSkill/Playwright 重放。没有 `web_test_id` 时用 `find_web_test(sub_function_id=...)` 查当前记录，不能查不到就重存脚本或重新探索。

默认不传 `case_name` 表示整套。用户明确指定“依赖超级管理员登录成功”等单条前置时，先调用 `list_webtest_suite_cases(web_test_id=...)` 收集真实候选，再只传唯一正向成功案例的精确 `case_name`；不得把错误密码、空密码、锁定、导航等无关用例一起运行。零匹配、候选语义不唯一或同名歧义时停止并说明，不任意选第一条或退回整套；传入路径、表达式、参数化节点也会被拒绝。参数化函数执行其全部收集参数行。不能利用选择参数绕过原定执行预算。

## 执行方式

```python
result = run_webtest_suite(
    web_test_id="<用例库 Web 测试 ID>",   # save_web_test_script 的返回值
    base_url="https://staging.example.com",  # 可选: 覆盖 WebTest 记录的目标站点
    headless=True,                          # 默认 True; 调试时 False 看浏览器界面
)

# 仅限用户明确提出的单条前置验证：从真实收集结果复制函数名。
candidates = list_webtest_suite_cases(web_test_id="<前置套件真实 ID>")
result = run_webtest_suite(
    web_test_id="<前置套件真实 ID>",
    case_name="test_super_admin_login_success",
    headless=True,
)
```

返回的 `selection_mode`、`selected_cases`、`resolved_cases` 是选择证据；`preview_only` 的收集本身不表示前置用例已经执行通过。
- ❌ 自己写 shell 命令跑 pytest
- ❌ 用 `execute_web_script` 执行 python 套件（那是存量 typescript 脚本的通道）

## 返回结构

```json
{
  "success": true,
  "status": "completed",            // completed | failed | error
  "run_id": "…", "run_identifier": "WTR-YYYYMMDD-xxxxxx",
  "total": 3, "passed": 2, "failed": 1, "skipped": 0,
  "cases": [                         // junit 逐用例
    {"name": "test_login", "classname": "…", "status": "failed", "time": 1.23, "error": "…"}
  ],
  "stdout_tail": "…", "stderr_tail": "…",
  "report_path": "…"                 // allure 单文件报告(后台异步产出)
}
```

- `status == "error"`：执行器本身出错（脚本不存在/环境缺依赖），读 `error` 字段
- `status == "failed"`：跑完但有失败用例 → 进入失败分类

## 结果分析

### 1. 逐用例看 `cases`

- `status: passed/failed/skipped/error`
- 失败用例的 `error`/`message` 提取关键行（断言差异、超时定位器）

### 2. 失败分类（决定修不修、谁来修）

| 类别 | 信号 | 处置 |
|------|------|------|
| 断言失败 | `AssertionError` / `expect(...)` mismatch | 交 healer 修改断言 |
| 定位器失效 | `Timeout` + `waiting for locator` | 交 healer 重新探索定位 |
| 超时/加载慢 | `TimeoutError` 无明确元素 | 加显式等待；确认站点可达 |
| 环境问题 | `net::ERR_` / 连接拒绝 | 不重试，报告用户检查目标站点 |
| 框架/语法 | `SyntaxError` / `ModuleNotFoundError` | 修脚本语法；依赖缺失报告用户 |

### 3. 报告产物

- 运行记录自动登记到「Web 测试 → 测试报告」页（含通过数、耗时、逐用例）
- allure 报告在同一页面可在线查看；本地产物：
  - junit：`workspace/webtest/allure-results/<PR-x>/<WTR-…>/` 同目录
  - allure 结果：同样目录；单文件报告：`allure-reports/<PR-x>/<WTR-…>/index.html`

## 执行策略

- **冒烟**：生成脚本后立即跑一次 `run_webtest_suite` 验证
- **回归**：关键流程全量跑；大套件 headless=True
- **换环境**：同一份脚本用 `base_url=` 覆盖指向测试/预发环境
- **失败闭环**：`failed` → healer 修复 → `save_web_test_script` 更新 → 重跑（同一 web_test_id），最多 3 轮后人工介入

## 分析报告模板

```markdown
## 执行报告

- 套件：<WT-XXX 名称>（<web_test_id>）
- 运行：<WTR-…>，状态 <completed/failed>
- 结果：<total> 用例 = <passed> 通过 / <failed> 失败 / <skipped> 跳过，耗时 <duration_ms>ms

### 失败明细
1. **<test_xxx>** — <类别：断言/定位器/超时/环境>
   - 错误：<error 关键行>
   - 处置：<已交 healer 修复 / 需人工介入：原因>

### 建议
- <稳定性/覆盖度建议>
```

## 常见处置

| 现象 | 处置 |
|------|------|
| `web_test_id 不存在` | 从 save_web_test_script 的返回里取，或让用户在用例库页复制 |
| `script_language != python` 报错 | 存量 TS 脚本，改用 `execute_web_script` |
| 全部用例 `error` + stderr 有 `chromium executable doesn't exist` | 浏览器二进制未装，报告用户执行 `python -m playwright install chromium` |
| 站点不可达 | 不重试；提示用户确认 URL / 网络，需要时换 base_url |
