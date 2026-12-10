---
name: explorer
description: 探索 Web 页面并提取已验证定位器。任何页面探索、重新探索、登录核验、ARIA 取证都使用本流程；BrowserSkill 优先，通道不可用时 Playwright 互补，正式脚本始终 Python + Playwright。
---

# Web 页面探索（BrowserSkill 优先，Playwright 互补）

产出可供 planner 直接使用的结构化探索报告。**BrowserSkill 是默认探索入口，不是随机备选**；真实工具目录中的 `mcp__browserskill__bsk_*` 为首选，`playwright__browser_*` 仅在通道级互补时使用。

先服从 orchestrator 的路由：已有脚本的执行/重跑不进入本 Skill；只有首次生成、明确重建、真实失败取证或新增案例的未知部分才探索。增量任务复用已沉淀前置、导航和有效案例，不重探整页已有内容。

同时加载实际注入的 **browser-skill** 及其 `references/cooperation.md`、`references/tabs-and-profiles.md`。官方 CLI 示例只用于理解语义，本运行必须通过实际 `mcp__browserskill__bsk_*` 工具执行，**不得用 shell 运行 `bsk`，也不得借官方说明切换到别的实例**。

### 平台 MCP 的固定操作顺序

1. `bsk_session(action="start")`，由代理绑定专用实例；保存响应实际 `session_id` 和返回身份，不能使用 DSH thread/session ID 顶替。
2. `bsk_page(action="navigate", session=<真实ID>, url=...)`，只操作本会话创建的任务 tab。
3. `bsk_session(action="sync", session=<真实ID>)`，使用响应真正的 `context_id`；后续 DOM 操作携带这个 context，不把外层 observation_id 当内层 observation 混用。
4. `bsk_inspect` 读取当前页面；`bsk_interact` 的目标和值必须放在 `params` 内，例如：
   ```json
   {
     "action": "fill",
     "session": "<真实ID>",
     "context": "<sync返回的context_id>",
     "params": {"ref": "@e3", "value": "要输入的公开文本"}
   }
   ```
5. 导航、换文档或人工接管后重新 `sync`，再取最新 ref 操作。旧 ref、旧 context、重复点击或同一次未知结果不能反复重放。
6. 登录必须先核验落地 URL、真实业务内容和角色证据；只用“离开登录页”不能冒充角色正确。
7. 成功与失败都只停止同一个真实 session。代理在 EOF 也有有界兜底；停止失败不能被描述为已清理。

### 凭据与通道边界

- 使用运行时从场景绑定的受保护数据集；不得硬编码、读取或回显密码、Cookie、Token。
- 先检查专用 profile 已有登录态；只有运行时明确绑定 `browser_auth_dataset` 时，才能在同一个 BrowserSkill 会话里用原生 `fill` 填写 `TESTLAB_DATA_USERNAME` / `TESTLAB_DATA_PASSWORD`。代理会私密替换；不得把别名发为 URL/query、保存到脚本或要求模型获取真实密码。未绑定账号数据时，不得假定别名存在、猜账号或循环填表；已有有效登录态就直接使用，否则明确报告场景缺少可执行的数据绑定，由可信入口补齐后再继续。
- 登录全程不使用 Playwright 接管，不做 Cookie/localStorage 注入，不让两种工具相互等待。登录按钮只在新的 context 与 ref 下执行一次；随后重新 sync 并核验业务角色。验证码、OTP、扫码、安全确认属于明确阻塞，应保留现场并停止报告，不反复登录或换后端。
- 页面对象、执行结果、角色或授权信息必须来自当前通道的真实返回，不来自文档或推测。
- 页面对象、执行结果、角色或授权信息必须来自当前通道的真实返回，不来自文档或推测。

## 确定性浏览器选择

1. BrowserSkill 已绑定时，必须用实际 schema 创建本会话新任务页，代理会绑定平台专用实例。不得在通道正常时直接选择 Playwright，也不得为了凑双通道各探索一遍。
2. BrowserSkill 未绑定时，说明“本轮未注入 BrowserSkill”，直接使用 Playwright；不猜工具名，不把缺少工具误报为页面失败。
3. BrowserSkill 返回 daemon/扩展断开、连接拒绝、浏览器实例不可用或会话创建失败时，记录原始错误，本轮仅切换一次到 Playwright。切换后继续原目标，不重新塑造目标制造成功。
4. 页面加载超时、登录/断言失败、验证码或安全确认，**不是通道不可用**。不得换通道掩盖问题；本轮已切到 Playwright 后不再来回切换，下一轮重新按 BrowserSkill 优先。
5. 两路共用连续失败预算：连续 4 次浏览器工具失败即停止重试。其他业务查询、非浏览器错误或工具切换均不能复位；只有真实业务成功才可恢复。

## 工作流

### 1. 打开页面与门控

- BrowserSkill 优先：实际创建本会话任务页 → 导航 → 读取 ARIA，不借用其他用户 tab，不启动、停止或重启日常 Chrome。
- 仅在通道级不可用时互补：`browser_navigate(url=...)` → `browser_snapshot()`。此时才由 Playwright 负责后续页面操作；不把普通表单、密码输入或登录失败转给它。
- 导航后必须读取真实 DOM/ARIA 与 URL，确定加载内容及登录身份。HTTP 200、进程启动或 `networkidle` 均不等于业务页可用。
- 登录或权限是前置条件时，先在同 profile 内登录并验证落地页及角色身份，再探索目标；不以“入口打开了”代替“登录有效”。
- 不做无目的截图。加载/登录没有证据时不创建临时采集脚本或正式测试来伪造进展；如实报告未完成。

### 2. 页面结构与元素分析

- 用 ARIA 树识别全部可交互元素：按钮、链接、表单、下拉、弹窗
- 标注动态内容区（懒加载/异步渲染）
- 交互分析：hover 态、键盘可达性、前端路由
- 每个重要元素给出**唯一**定位器（从 ARIA 树推导）：
  1. `get_by_role(..., name=...)`（最稳）
  2. `get_by_label` / `get_by_placeholder`
  3. `get_by_text(..., exact=True)`
  4. `get_by_test_id`（有 test-id 时）
  5. CSS/XPath（最后手段，标注脆弱）

### 3. 网络与状态分析

- `browser_network_requests` 识别 API 端点、认证流、状态变更触发点
- 标注页面状态机：加载中/空态/错误态/成功态及触发条件
- 关注 localStorage/cookie 依赖

### 4. 会话收尾策略（2026-11-10 调整：配合登录态复用）

MCP 浏览器 profile 默认持久（Cookie 跨运行保留 = 下次探索免登录，这正是 IP 限流下的最优解）：
- **默认：登录态留在 profile，不登出**，下次探索先看登录态还活着就直接用（admin 单人场景，
  服务端会话配额有 agent 自助卫生兜底，见记忆 429 手册类型 B）。
- 确需登出的例外：①用例要求验证"未登录/登出后"行为；②用户明确要求清会话；③改用一次性
  （非持久）浏览器运行探索时。登出 = 在已登录页面用 `browser_run_js_code` 执行
  `fetch("/api/user/auth/logout", {method:"POST"})`（词元工厂路径；其它站按第 3 步网络面板识别的真实登出接口）。
- 结束时保留 URL、元素证据、阻塞原因及 `browser_skill` / `playwright_fallback` 通道和切换理由，释放本会话创建的 BrowserSkill 会话，但不关闭共享 Chrome 或用户 tab。
- generator / healer 可以继续使用计划中的定位器写正式脚本；正式脚本始终 Python + Playwright + pytest + Allure，不能混入 BSK 命令或 CLI 会话。`run_webtest_suite` 的正式执行不受探索通道限制。

## 输出格式

```markdown
# 页面探索报告: <页面名/URL>

## 概览
- **URL**: <url>
- **用途**: <简述>
- **页面类型**: <落地页/表单/列表/工作台>

## 结构
- **主要区块**: <清单>
- **关键组件**: <层级>

## 交互元素

### 按钮/链接
| 元素 | 定位器(首选) | 动作 | 稳定性 |
|------|---------------|------|--------|
| <名称> | `get_by_role("button", name="…")` | <动作> | 高 |

### 表单
| 字段 | 类型 | 校验 | 必填 | 定位器 |
|------|------|------|------|--------|

### 导航
| 元素 | 去向 | 定位器 |
|------|------|--------|

## 动态行为
- **懒加载区块**: <清单>
- **条件元素**: <清单+触发条件>
- **异步操作**: <API、超时>

## 网络活动
- **API 端点**: <方法+触发>
- **认证流程**: <如观察到>

## 状态变体
- **错误态**: <如何触发>
- **空态**: <何时出现>
- **加载态**: <指示器>

## 测试建议
- **高风险区**: <复杂逻辑/频繁变动>
- **难测元素**: <动态内容/第三方>
- **建议场景**: <优先级清单>
```

## 原则

- 彻底：不漏低频功能与边角
- 一切定位器来自 ARIA 树实测，标注脆弱项
- 产出直接可被 planner 引用
