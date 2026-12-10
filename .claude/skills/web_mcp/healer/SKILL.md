---
name: healer
description: 诊断并修复执行失败的 python+playwright+pytest Web 测试（断言失败、定位器失效、超时等），更新套件并用 run_webtest_suite 重跑验证，最多 3 轮。当测试执行失败需要自愈时使用。
---

# Web 测试自愈（healer）

> 探索统一按 **explorer** skill：BrowserSkill 的 `mcp__browserskill__bsk_*` 优先；仅 daemon、扩展、连接或会话创建等通道级不可用时，单次切到实际 `playwright__browser_*` 互补。页面加载、登录和断言失败不能切换通道掩盖。已有套件正常执行/重跑不探索。

输入：`run_webtest_suite` 的失败结果（逐用例 error + stdout/stderr 尾部）。
输出：修复后的 python 脚本 → `save_web_test_script` 原地更新 → `run_webtest_suite` 重跑验证。

## 与“再次探索复核”及“明确整套重建”的边界

已有套件执行/重跑，包括用户仅要求“重新探索/复核页面/继续”时，先按 orchestrator 读取原成果、用 `find_web_test` 定位并直接运行：执行通过即保留全部成果，不调用 explorer、generator 或任何保存工具，不探索、不改脚本、不重存任何计划/用例/脚本，不能用“看起来没变”替代真实通过。

healer 只负责现有套件确证的定位器、断言、等待、前置条件等**最小必要局部修复**；不因重跑或取得 `web_test_id` 需要重新保存，也不把局部修复扩展为丢弃其他有效用例。真实失败先分类，只有定位/步态失败和页面 ARIA 证明变化才修改失败步骤的相关实现；环境、服务、凭证和真实业务断言不得被误改为定位器或弱化断言。

用户明确要求**重新探索并整套重建、重新生成并覆盖旧脚本或替换全部成果**时，才不套用局部修复“保留其他有效用例”的规则，改走 generator 的整套重建路径：留存旧稿，以完整新计划/完整新用例集/完整脚本按 `expected_version` 替换当前成果，再正式执行与核对。此时不是删除场景或历史运行；另有清理整个套件/历史成果的要求才走独立清理流程。

## 修复循环（硬上限 3 轮）

```
失败结果 → 分类根因 → (需要时 browser_* 重新验证) → 生成修复脚本
→ save_web_test_script 更新 → run_webtest_suite 重跑 → 成功则出报告
                                                   ↘ 仍失败且 <3 轮: 回到分类
                                                    第 3 轮仍失败: 停止,出报告请求人工介入
```

**禁止**：同一参数重试同一工具（loop guard 会拦）；第 3 轮失败必须停止并明确告知用户。

## 第一步：根因分类

| 类别 | 错误信号 | 典型修复 |
|------|----------|----------|
| 断言失败 | `AssertionError`、期望/实际文本不符 | 先区分页面文案/契约变化与真实业务缺陷；缺陷保留断言并报告，不能改成错误现值求通过 |
| URL 断言失灵 | 期望 URL 与实际 URL 目测一致却仍超时 | 字符串 glob 被 context base_url 拼接破坏，改 `re.compile` 正则（见模式 6) |
| 定位器失效 | `TimeoutError: waiting for locator` | 重新探索，换稳定定位器 |
| 严格模式 | `strict mode violation … resolved to N elements` | 加 name/exact 限定或 `.first` |
| 等待不足 | 偶现 `not visible` / 元素尚未渲染 | 加 `wait_for_load_state` / `wait_for_selector` |
| 前置条件 | 401/重定向登录页/数据不存在 | 补登录步骤或数据准备 |
| 环境问题 | `net::ERR_CONNECTION_REFUSED` 等 | **不修脚本**，报告用户 |

## 第二步：取证（仅在需要重新定位时）

修复定位器前必须亲眼看页面：

按 **explorer** 建立/复用本会话前置身份，只打开失败页面并读取当前通道真实 ARIA；必要时使用当前通道的受控截图功能取证，不借切换浏览器重试同一断言。

关键原则：**页面真实文案 > 模型以为的文案，但真实业务缺陷不能被改写成预期**。从 ARIA 树推导新定位器，回写脚本前确认唯一性。只有失败证据和 ARIA 共同支持本次变化时，才修改失败步骤的定位器、等待或对应断言；不重写计划/完整用例集，不动其他有效用例与共享 fixture/helper。前置修复交给 prerequisite 的共享 fixture/helper，不能只在对话里再次手动登录。

## 第三步：常见修复模式

### 模式 1：断言文本不符

```python
# 修复前: expect(page.get_by_text("登录成功")).to_be_visible()
# 修复后: 以 ARIA 树实际文本为准
expect(page.get_by_text("欢迎回来", exact=True)).to_be_visible()
```

### 模式 2：定位器失效

```python
# 修复前: page.get_by_role("button", name="登陆").click()   # 页面实际是"登录"
# 修复后:
page.get_by_role("button", name="登录").click()
```

### 模式 3：严格模式多匹配

```python
# 修复前: page.get_by_role("button").click()
# 修复后: 增加限定保证唯一
page.get_by_role("button", name="提交", exact=True).click()
# 或明确取首个:
page.get_by_role("button", name="删除").first.click()
```

### 模式 4：等待不足

```python
# 修复前:
page.get_by_role("button", name="提交").click()
expect(page.get_by_text("成功")).to_be_visible()   # 偶现失败
# 修复后:
page.get_by_role("button", name="提交").click()
page.wait_for_load_state("networkidle")
expect(page.get_by_text("成功")).to_be_visible(timeout=8000)
```

### 模式 5：前置登录缺失

```python
# 在测试函数开头补登录(或提取为同文件辅助函数)
from utils.runtime_store import runtime_get

page.goto(f"{base_url}/login")
account = runtime_get("<已授权数据集名称>")
page.get_by_label("邮箱").fill(account["username"])
page.get_by_label("密码").fill(account["password"])
page.get_by_role("button", name="登录").click()
page.wait_for_load_state("networkidle")
```

### 模式 6:URL 断言字符串 glob 失灵（base_url 拼接破坏）

```python
# 修复前: expect(page).to_have_url("**/login**")   # context 配了 base_url,glob 被 resolve 拼到 base 后整串匹配必挂
# 修复后(正则不参与 base resolve):
import re
expect(page).to_have_url(re.compile(r"/login"))
```

文案/toast 断言失败同理：先实测页面真实文案（`browser_snapshot` ARIA 树或裸探针），以实测为准——站点提示常是后端 message 原文直出（可能是英文）、toast ~2s 消失，不要凭想象换另一版臆造文案。

## 第四步：保存并重跑（含版本冲突保护）

**已有脚本的修改保存必须做版本校验**，流程如下：

```python
# 1. 读当前版本
read = get_artifact_content(attachment_id="<附件ID>")
# 记下 read["content_version"]，修改基于 read["content"] 的脚本内容

# 2. 带版本保存（同一 sub_function_id 原地更新，复用 WT 标识）
save_web_test_script(
    sub_function_id="<子功能ID>",
    script_content="<修复后的完整脚本>",
    script_language="python",
    project_identifier="<上下文>",
    expected_version=read["content_version"],   # ← 必传
)

# 3. 重跑
result = run_webtest_suite(web_test_id="<web_test_id>")
```

**若保存返回 `code="script_version_conflict"`**（另一 agent 已先保存了新版本）：

```python
# 重新读最新内容，合并自己的修复进去，再用新版本保存
latest = get_artifact_content(attachment_id="<附件ID>")
# 在 latest["content"] 中合并自己修改的 locator/等待等变更
save_web_test_script(
    sub_function_id="<子功能ID>",
    script_content="<合并后的完整脚本>",
    script_language="python",
    project_identifier="<上下文>",
    expected_version=latest["content_version"],
)
```

⚠️ **绝对禁止**直接用旧 `content_version` 的完整稿重试保存——会覆盖另一个 agent 的新修复。
⚠️ 每次修复必须保存完整脚本全文，不是 diff。新建脚本（第一次保存）不需要 `expected_version`。

## 修复报告模板

```markdown
## 修复报告

- 套件：<WT-XXX>（<web_test_id>），运行 <WTR-…>
- 尝试：<n>/3 轮，结果：<已修复✅ / 未修复需人工⚠️>

### 根因
- <类别>：<证据（关键错误行）>

### 修复内容
- <定位器/断言/等待/前置 的变更摘要>

### 逐轮记录
1. 第1轮：<改动> → <结果>
2. …

### 仍需人工介入（若未修复）
- 现象：<…>
- 已排除：<…>
- 建议：<检查目标站点 / 提供测试账号 / 调整页面>
```

## 稳定性原则

- 改最小集：一次只修一类问题，避免引入新失败
- 定位器统一走语义化优先级（get_by_role → get_by_label → get_by_text exact）
- 不加 `time.sleep`；等待一律条件式
- 环境类失败不重试、不改脚本，直接上报
- 标签不降级：不得删除或弱化 Allure 标注（`@allure.epic/feature/story/title/severity/tag`、`description_html`、`with allure.step("断言:...")`）；保留 fixture+yield 夹具结构，不把 yield 夹具改回内联 try/finally
