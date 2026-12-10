---
name: generator
description: 根据测试计划与结构化用例生成 python+playwright+pytest+allure 测试脚本，落盘 workspace/webtest 并登记用例库。当需要把测试计划/用例转换为可执行脚本时使用。
---

# Web 测试脚本生成（python + playwright + pytest + allure）

根据 planner 产出的测试计划（含已验证定位器）和 case-designer 产出的结构化用例（JSON），生成可直接执行的 python pytest 脚本。

## 输入 / 输出

### 输入
- **测试计划**（Markdown）：场景 + 每步骤的 `**定位器**: ...`（planner 已从 ARIA 树验证）
- **测试用例**（JSON）：结构化步骤（action/target/locator/data）与验证点
- **前置条件分析**（可选 JSON）：登录、数据、状态要求

### 输出
- **python pytest 脚本**：通过 `save_web_test_script(script_language="python")` 保存，平台自动：
  1. 落盘 `workspace/webtest/tests/<PR-x>/<WT-XXX>/test_*.py`
  2. 同步 MinIO 成果物（WEB_TEST_SCRIPT）
  3. 登记/更新用例库 WebTest 记录（返回 `web_test_id`，后续用 `run_webtest_suite` 执行）

**保存协议（新建 vs 整套重建 vs 局部修改）**：
- **新建脚本**（第一次保存）→ 不带 `expected_version`，直接保存。
- **用户明确要求重新探索并整套重建、重新生成并覆盖旧脚本或替换全部成果** → 默认行为 = **整份替换当前完整计划、用例集与脚本**，不要再提示“不要覆盖”或另行询问。单独的“重新探索/复核页面/继续”不满足此条件，已有脚本先按 orchestrator 直接执行。先 `get_artifact_content` 读取现脚本并取得 `content_version`，用 `download_web_script(script_id=<脚本附件ID>, filename="rebuild-backup")` 留存旧稿；完整计划、完整用例集和完整脚本均基于真实探索结果生成。按留存旧稿 → 整体保存新稿 → `run_webtest_suite` 正式执行 → 核对结果 → 验证成果物的顺序交付。
- **已有脚本执行通过 / 再次复核** → 不进入 generator，先读成果；没有 ID 时 `find_web_test(sub_function_id=...)`，再 `run_webtest_suite(web_test_id=...)`。不重写计划/用例/脚本，也不为取 `web_test_id` 保存；真实执行通过就是页面复核证据。
- **局部修改已有脚本** → 只使用真实失败与 ARIA 证明的元素/交互变化；先 `get_artifact_content(attachment_id=...)` 拿到 `content_version`，保存时传 `expected_version=<该值>`，只合并被修复的部分，保留其他有效用例。仅为重跑或获取 `web_test_id` 不准重存脚本；若返回 `script_version_conflict`，重新读取最新稿并合并自己的局部修复，再用新版本保存，**不得直接用旧稿覆盖**或绕过版本保护。
- **增量新增案例** → 读取当前完整计划、案例与脚本，只探索新增交互并合并新案例，保留全部仍有效用例及共享前置。不能把“新增案例”当整套重建，也不能重放已有登录步骤来替代 fixture/helper。保存使用最新 `expected_version`。
- **整套重建同样受版本保护** → 保存时传读取到的 `expected_version`。若返回 `script_version_conflict`，读取并留存最新稿，核对其是否包含本场景之外的意外改动，确认完整新稿仍满足重建要求后，以新版本重试；不得使用旧版本号强行覆盖。
- **替换边界** → 当前计划/用例用完整新集覆盖，旧 `test_*.py` 由 `save_web_test_script` 正常替换。不得为了“重新生成”调用 `clear_web_sub_function_artifacts`、清空目录、删除场景定义、其他角色成果或历史运行/报告；那些操作另有预览及确认边界。业务失败如实随结果登记，不得用 skip/弱断言掩盖。

## 🚫 硬性约束

1. **你不再探索页面**：直接使用测试计划中的定位器，不要调用 browser_* 重新找
2. **禁止自己启动浏览器**：`page`、`base_url` 由 workspace/webtest/conftest.py 夹具注入
3. **禁止写 class**：一律函数式 `def test_xxx(page, base_url): ...`
4. **禁止硬编码等待**：不要 `time.sleep()` / `page.wait_for_timeout()`
5. **套件必须独立可重跑**：公共登录和准备允许通过既有共享 fixture/helper 注入，不能把 Agent 临时会话或自然语言依赖当作 setup；单个测试函数也不需重复登录。

## 生成流程

### 第 1 步：读计划与用例，建定位器表

```json
{
  "提交按钮": {"primary": "page.get_by_role(\"button\", name=\"提交\")", "verified": true},
  "邮箱输入框": {"primary": "page.get_by_label(\"邮箱\")", "verified": true}
}
```

用例步骤里只有元素描述没有定位器时，按下方「定位器推导」补齐，并在脚本注释标注 `# 定位器由描述推导,计划未验证`。

### 第 2 步：处理前置条件（fixture + yield）

- 先按 **prerequisite** skill 将场景声明与真实 fixture/helper 对齐：依赖成功案例不能只留文字，必须落到共享可执行实现。已有模型广场场景优先复用 `utils.super_admin_session`；
- 需要登录/测试数据：**一律走共享 helper 的跨套件登录态缓存**,不要手写登录/缓存逻辑——
  `backend/workspace/webtest/utils/auth_state.py` 已就位(generator 直接 import,探测/回写/429-skip 全封装):
  ```python
  from utils.auth_state import TOKEN_FACTORY_LOGIN, cached_login_state

  @pytest.fixture(scope="session")
  def ent_state(browser, base_url):
      return cached_login_state(browser, base_url or "http://10.99.135.249:50020",
                                username=acct["username"], password=acct["password"],
                                login=TOKEN_FACTORY_LOGIN, probe_url="/workspace")

  @pytest.fixture()
  def page(browser, base_url, ent_state):
      ctx = browser.new_context(base_url=base_url or None, ignore_https_errors=True,
                                storage_state=ent_state)
      pg = ctx.new_page()
      yield pg
      ctx.close()
  ```
  机制:`.auth_state/<host>__<账号>.json` 按 (站点,账号) 键控;命中探测 = **0 次登录调用**
  (IP 限流无从触发);失效才真登录并覆写,429 自动转 skip;共享缓存态 teardown **不登出**
  (配额净消耗恒定=每账号 1 条长活会话)。其它被测站:不写 TOKEN_FACTORY_LOGIN 的死参数,
  按该站真实登录流程实现同名签名函数传入。
- 缓存文件含会话 cookie,属敏感数据(.gitignore 已覆盖 .auth_state/),不打印、不进报告。
- 失败现场截图已全局自动:webtest 根 conftest 在 `pytest_runtest_makereport` 阶段会把所有打开 page 的
  全页 PNG+DOM attach 到 allure(2026-11-10 落地)——套件**不要再自定义**截图捕获逻辑(避免双份附件);
  唯一盲区:在测试体内 try/finally 直接关 context 的写法(非夹具模式)捕获不到,请保持"teardown 才关"的同构。
- 登录场景套件(测登录/登出本身)不适用缓存:每次真登录是测试内容,每条成功登录必须当条 teardown 登出;
  且这类套件应使用专用测试账号,不得占用管理员账号的配额。
- 其余(数据类)前置:**session 级 yield 夹具**——`yield` 前 setup,`yield` 后 teardown(清数据)。
- 不用缓存模式的登录夹具(兼容旧生成风格)teardown 必须登出那一次登录:`request.post(base + "/api/user/auth/logout")`(中断/强杀的套件 teardown 不跑,会话会泄漏,属已知损耗,执行端有 429 应急 SOP 兜底,见记忆)
- 不需要前置的纯读页用例：直接用框架 `page`/`base_url` 夹具（conftest.py 已是 yield 模式，浏览器/上下文自动回收,且 teardown 会自动登出该页登录)
- 禁止在测试函数里 try/finally 手写资源回收——那是夹具 teardown 的职责

**本站事实(词元工厂,2026-11-10 核实)**:登出接口 = `POST {base}/api/user/auth/logout`(**不是** `/api/user/logout`);服务端会话存活 30 天,单账号并发会话上限约 50;`/api/user/login` 另有 IP 级限流。会话配额与 IP 限流都是站点代码层面行为,测试侧只能靠"少登录 + 必登出"规避,不可用"分页/换参数"绕。

### 第 3 步：生成脚本

固定骨架（标签与 step 是**硬性要求**，详见下方「Allure 报告标签规范」）：

```python
"""<子功能名> 自动化测试

来源: 子功能 <sub_function_id> / 用例库 <WT-XXX>
"""

import allure
import pytest
from playwright.sync_api import expect


@pytest.fixture()
def logged_in_page(page, base_url):
    """套件专属前置夹具:yield 前 setup(登录),yield 后 teardown(登出/清数据)。

    涉及登录态/占资源的用例必须走这套 yield 夹具收尾,保证套件可重复执行
    (不清理会在服务端残留会话/数据,例如 AUTH_SESSION_LIMIT 409)。
    """
    # --- setup ---
    page.goto((base_url or "").rstrip("/") + "/login")
    page.wait_for_load_state("networkidle")
    # ...登录操作...
    yield page
    # --- teardown: 善后,失败也不影响断言结果 ---
    page.request.post((base_url or "").rstrip("/") + "/api/user/auth/logout").ok


@allure.epic("<所属模块,如 Token 工厂>")
@allure.feature("<功能名/子功能名>")
@allure.story("<场景名>")
@allure.title("<用例标题:与用例库一致>")
@allure.severity(allure.severity_level.CRITICAL)  # P0=BLOCKER/CRITICAL P1=NORMAL P2=MINOR
@allure.tag("<用例编号,如 WT-CASE-001>", "web")
@allure.description_html("""
<p><b>测试目的</b>:验证什么业务行为/预期结果</p>
<p><b>前置条件</b>:需要的状态/数据(如无填"无")</p>
<p><b>测试步骤</b>:1) … 2) … 3) …</p>
<p><b>断言点</b>:① 状态码/跳转 ② 关键文案 ③ …</p>
""")
def test_<场景英文标识>(logged_in_page, base_url):
    page = logged_in_page

    with allure.step("步骤1: 填写邮箱"):
        page.get_by_label("邮箱").fill("user@example.com")

    with allure.step("步骤2: 点击登录并等待跳转"):
        page.get_by_role("button", name="登录").click()
        page.wait_for_load_state("networkidle")

    with allure.step("断言: 出现欢迎文案(关键业务结果)"):
        expect(page.get_by_text("欢迎回来", exact=True)).to_be_visible()
```

多场景用例：一个套件可多个 `test_*` 函数；公共 setup/teardown 提到本文件的 yield 夹具，公共登录步提取为辅助函数。**每条 `expect`/`assert` 必须放在以"断言："开头的 `allure.step` 里**，业务动作用"步骤N："step 包裹——Allure 报告里每条脚本都要能直接读到它验证了什么。

## Allure 报告标签规范（每条脚本必备）

| 装饰器/调用 | 内容来源 | 报告位置 |
|---|---|---|
| `@allure.epic` | 所属**模块**（系统一级，如"Token 工厂") | Behaviors 树第一级 |
| `@allure.feature` | 功能/子功能名 | Behaviors 树第二级 |
| `@allure.story` | 场景/用例场景名 | Behaviors 树第三级 |
| `@allure.title` | 用例标题（与用例库一致） | 用例行标题 |
| `@allure.severity` | 用例优先级：P0=BLOCKER/CRITICAL、P1=NORMAL、P2=MINOR/TRIVIAL | Severity 视图 |
| `@allure.tag` | 用例编号 + "web" | 可过滤标签 |
| `@allure.description_html` | 结构化：<b>测试目的</b>/<b>前置条件</b>/<b>测试步骤</b>/<b>断言点</b> 四段 | Overview 描述区 |
| `with allure.step("断言: …")` | **每一条** expect/assert | 用例执行步骤区 |

禁全套标缺失（只挂 feature/story 不收）；脚本 docstring 继续写一句话目的（IDE 可读），但不能替代 `@allure.description_html`。

### 第 4 步：保存

整套重建不得只替换某几个片段：计划是全量设计稿，`test_cases` 是完整新数组，`script_content` 是完整可运行 Python 套件；不要保留上次生成遗留而未被新探索核实的测试函数。先留存旧脚本，再通过正常保存入口替换，不能用先删除成果的方式制造“新建”来绕过版本保护。

```python
save_web_test_script(
    sub_function_id="<子功能ID>",
    script_content="<完整脚本>",
    script_language="python",        # 新默认
    script_format="playwright",
    project_identifier="<上下文注入>"
)
# 返回 web_test_id / suite_info —— 转告用户并可用于 run_webtest_suite 试跑
```

保存后必须立即 `run_webtest_suite(web_test_id=...)` 正式试跑并核对逐用例结果；已保存同一稿的重跑复用该 `web_test_id`，不要再保存一次。整套重建须报告旧稿留存位置、替换的当前计划/用例/脚本和真实通过/失败数。

## 定位器推导（计划中缺失时）

优先级（严格模式防多匹配）：

```python
page.get_by_role("button", name="提交")                # 1 最推荐
page.get_by_label("邮箱")                               # 2 表单
page.get_by_placeholder("请输入…")                      # 3
page.get_by_text("提交", exact=True)                    # 4 唯一文本
page.get_by_test_id("submit-btn")                      # 5 有 test-id 时
# 实在不唯一:
page.get_by_role("button", name="提交").first
page.get_by_role("listitem").filter(has_text="产品A")
```

❌ 禁用脆弱选择器：`page.locator(".btn-primary-123")`、`page.locator("div > ul > li:nth-child(3)")`、XPath。

## 等待与断言

**等待**：
- 导航/提交后：`page.wait_for_load_state("networkidle")`
- 动态内容：`page.wait_for_selector("text=目标文本")` 或 `expect(...).to_be_visible(timeout=5000)`

**断言策略**：只对关键业务结果断言（登录成功、跳转、错误提示、最终状态），不给每个中间动作加断言 —— 找不到元素 Playwright 自己会报错。

### 断言两条硬纪律（2026-10-28 0/5 实案教训）

1. **URL 断言一律 `re.compile` 正则**:conftest 的 browser context 注入了 `base_url`,字符串 glob(如 `to_have_url("**/login**")`)会被 resolve 拼到 base 后按整串匹配,glob 语义报废必挂；`re.compile` 不参与 base resolve:

   ```python
   import re
   WORKSPACE_URL = re.compile(r"/workspace/models$")

   expect(page).to_have_url(WORKSPACE_URL, timeout=10000)
   expect(page).to_have_url(re.compile(r"/login"))
   ```

2. **文案/toast 断言用实测真实文案，禁止臆造**:站点提示常是后端 message 原文直出（可能是英文，如 "Username or password is incorrect")，且 toast 短暂（~2s）消失。断言文本必须来自 planner 探索快照或实测探针；短命 toast 用 `expect(...).to_be_visible(timeout=8000)` 轮询捕获，只断言稳定前缀。文案不确定时先实测，不要按"合理想象"写断言。

## 常见错误

| 错误 | 原因 | 处理 |
|------|------|------|
| `strict mode violation` | 定位器匹配多个元素 | 加 name/exact 限定，或 `.first` |
| `Timeout ... waiting for locator` | 文案与页面不符 | 断言文本必须逐字来自计划快照 |
| `NameError: page` | 忘了声明夹具参数 | 函数签名带 `page`/`base_url` |
| `ModuleNotFoundError: allure` | 环境缺依赖 | 报告用户，不要绕过装饰器 |

## 生成检查清单

- [ ] 使用了计划中的定位器；缺失处已注明推导来源
- [ ] 函数式 `def test_*`，无 class，无 `sync_playwright()` 自启浏览器
- [ ] 每个 `page.goto` 后有 `wait_for_load_state("networkidle")`
- [ ] 断言聚焦关键业务结果，**每条 expect/assert 都在"断言："step 内**
- [ ] URL 断言全部是 `re.compile` 正则（无字符串 glob)
- [ ] 文案/toast 断言来自探索快照或实测（非臆造）；短命 toast 带 timeout 轮询
- [ ] 全套标签齐全：epic(模块)+feature+story+title+severity+tag+description_html 四段（目的/前置/步骤/断言点）
- [ ] 登录/数据类前置走文件内 yield 夹具，teardown 有善后（登出/清数据）
- [ ] 已调 `save_web_test_script(script_language="python")` 并拿到 `web_test_id`
