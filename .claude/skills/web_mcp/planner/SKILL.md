---
name: planner
description: 通过 playwright-mcp 的 playwright__browser_* 工具真实探索页面，生成含已验证定位器的结构化测试计划（Markdown）。当需要为子功能制定 UI 测试计划时使用。
---

# Web 测试计划（planner）

用 playwright-mcp 探索真实页面，产出带**已验证定位器**的测试计划，供 generator 直接转写为 python pytest 脚本。

> 工具命名：浏览器工具由 MCP 服务库注入，真实调用名带 `playwright__` 前缀（如 `playwright__browser_navigate`、`playwright__browser_snapshot`）；下文 `browser_*` 均指加前缀后的同名工具。

## 探索规则（@playwright/mcp）

1. `browser_navigate(url=...)` 打开页面
2. **必须**立即 `browser_snapshot()` —— 等页面稳定并拿到 ARIA 树（后续一切定位器的来源）
3. 每个重要交互元素：从 ARIA 树推导定位器 → 用 `browser_click`/`browser_type` 实际验证 → 记进计划
4. 动态内容：交互后再 `browser_snapshot()` 看新状态
5. 分析用户流：识别认证、数据、权限等前置依赖，记录操作顺序（如先登录再加购）

## 定位器推导（ARIA 树 → python 定位器）

**保存格式**：python API，不带 `page.` 前缀，双引号字符串：

```
get_by_role("button", name="提交")              # 1 最推荐: role + name
get_by_label("邮箱")                             # 2 表单项
get_by_placeholder("请输入…")                    # 3
get_by_text("提交", exact=True)                  # 4 唯一文本
get_by_test_id("submit-btn")                    # 5 有 test-id 时
```

- 从 `browser_snapshot()` 的 ARIA 树读取每个节点的 role/name/text，组合出**唯一**定位
- ARIA 树里 name 就是可访问名（通常等于可见文本）——**逐字照抄，不要"纠正"**
- "登陆" ≠ "登录"、"Sign In" ≠ "Login"：页面显示什么就写什么
- 验证唯一性：定位后用一次 `browser_click`/`browser_type` 实测；多匹配加 `exact=True` 或更多限定，仍不唯一记录 `.first`

**验证后原样保存**：浏览器里验证通过的定位器，写计划时一个字都不许改。

## 场景设计要求

- **前置条件区**（每个场景必有）：认证要求、数据要求、状态要求、Setup 步骤
- 正常路径 + 边界/负向场景（错误提示、校验失败、空态）
- 场景之间相互独立，可任意顺序执行

## 计划格式（强制）

```markdown
# 测试计划: <功能名>

## 前置条件
- 认证: [需要/不需要]（账号、角色）
- 数据: [所需测试数据]
- 初始状态: [起始条件]

## 测试场景

### 场景 1: <场景名>

**前置条件:**
- <特有前置>

**Setup 步骤:**
1. <如何满足前置>

**测试步骤:**

1. 导航到 <页面>
   - URL: `https://example.com/page`
   - **定位器**: N/A
   - **已验证**: ✅

2. 点击 <元素描述>
   - **元素**: <描述>
   - **定位器**: `get_by_role("button", name="提交")`
   - **备选**: `get_by_test_id("submit-btn")`
   - **已验证**: ✅
   - **上下文**: <特殊条件,如"需登录">

3. 填写 <输入描述>
   - **元素**: <描述>
   - **定位器**: `get_by_label("邮箱")`
   - **已验证**: ✅

4. 验证 <预期结果>
   - **元素**: <描述>
   - **定位器**: `get_by_text("欢迎回来", exact=True)`
   - **已验证**: ✅

**预期结果:**
- <业务结果>
- **验证定位器**: `get_by_text("…")`

**清理:**
- <可选状态重置>
```

## 质量标准

- 步骤具体到任何测试人员可复现
- **每个交互元素都必须有已验证定位器** —— 这是 generator 不重新探索的底气
- 认证与数据依赖显式写明

## 保存（强制）

**必须** `save_web_test_plan(plan_content=<完整Markdown>, sub_function_id=..., project_identifier=<上下文>)` 入库 —— 只有入库才算完成。

## 常见错误预防

| 错误 | 预防 |
|------|------|
| "Text not found" | 导航后先 `browser_snapshot()`，文本逐字来自 ARIA 树 |
| 严格模式多匹配 | 定位后实测一次；不唯一加 exact/限定 |
| 动态内容未加载 | 交互后 `browser_snapshot()` 或 `browser_wait_for(text="...")`；**不要** `browser_wait_for(state="networkidle")` |
| 计划没法转脚本 | 每个步骤带 `**定位器**` + `**已验证**` 标记 |

## 探索检查清单

- [ ] 每次 `browser_navigate()` 后紧跟 `browser_snapshot()`
- [ ] 所有文本引用与页面实际内容逐字一致
- [ ] 每个交互元素定位器已实测验证（✅ 标记）
- [ ] 前置条件（认证/数据/状态）已写明
- [ ] 已调用 `save_web_test_plan` 入库
