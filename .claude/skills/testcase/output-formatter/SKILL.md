---
name: output-formatter
description: 控制测试用例的最终输出格式与规范。确保所有生成的测试用例符合企业级测试管理工具（Jira Xray、TestRail、禅道、Tapd）的导入格式要求，同时提供Markdown、CSV/Excel、JSON等多种格式。当用户要求特定格式输出或导出测试用例时激活。
---

# 测试用例输出格式规范 Skill

## 激活场景
- 生成最终测试用例前，确定输出格式
- 用户要求导出特定格式（Excel/CSV/JSON/Markdown）
- 需要将测试用例导入测试管理工具
- 需要格式化已有的测试用例

---

## 用例编号命名规范

```
格式：TC-模块缩写-三位序号

模块缩写：2-4 位大写字母
  中文模块取拼音首字母：管理后台→GLHT、账户管理→ZHGL、模型广场→MXGC
  英文模块取词首字母：API Key→AK、User Center→UC
序号：3 位数字，从 001 开始，同一模块内连续；不同模块各自从 001 起

示例：
TC-GLHT-001   → 管理后台第 1 条
TC-GLHT-012   → 管理后台第 12 条
TC-ZHGL-005   → 账户管理第 5 条
```

同一模块在全项目内必须沿用同一个缩写，不得中途换写法。表头、列顺序、每列写法以 `case-template` 规范为准。

---

## 输出格式一：标准Markdown格式（默认）

每个测试用例使用以下Markdown模板输出：

```markdown
---

### TC-[模块缩写]-[NNN]：验证[对象][场景]（测试目的，即 Excel G 列）

> **模块**：[所属模块名] ｜ **优先级**：[P0/P1/P2/P3] ｜ **类型**：[用例类型] ｜ **方法**：[设计方法]

**前置条件**：
- [条件1，具体且可验证]
- [条件2]

**测试步骤**：

| 步骤 | 操作描述 | 操作对象 |
|------|---------|---------|
| 1 | [具体操作，使用主动动词：输入/点击/选择/上传] | [操作的UI元素或接口] |
| 2 | [具体操作] | [操作对象] |
| N | [具体操作] | [操作对象] |

**测试数据**：
```
[字段名]: [具体值]     # [说明]
[字段名]: [具体值]
```

**预期结果**：
1. ✅ [UI层：页面/组件的状态变化，精确描述]
2. ✅ [接口层：HTTP状态码、响应体中的关键字段]
3. ✅ [数据层：数据库/缓存中的状态变化]
4. ✅ [日志层：关键操作日志记录（如需）]

**备注**：关联需求 `REQ-[ID]` | 风险级别：[高/中/低]
```

---

## 输出格式二：表格汇总格式（全模块概览）

生成完所有用例后，提供汇总表格供快速审查：

```markdown
## 测试用例汇总表

| 用例编号 | 测试目的 | 模块 | 优先级 | 类型 | 设计方法 | 前置条件 | 预期结果摘要 |
|---------|---------|------|--------|------|---------|---------|------------|
| TC-GLHT-001 | 验证运营仪表盘展示 | 管理后台 | P2 | 功能/界面 | 场景法 | 管理员已登录 | 展示算力利用率与负载趋势 |
| TC-GLHT-002 | 验证添加平台管理员 | 管理后台 | P0 | 功能/正常 | 场景法 | 超级管理员登录 | 创建成功且可登录 |

**统计摘要**：
| 维度 | 数量 |
|------|------|
| 总用例数 | N |
| P0用例数 | N |
| P1用例数 | N |
| P2用例数 | N |
| P3用例数 | N |
| 功能测试 | N |
| 接口测试 | N |
| 安全测试 | N |
```

---

## 输出格式三：CSV格式（Excel/测试管理工具导入）

14 列固定表头，与团队用例表一致：

```csv
用例编号,所属模块,二级菜单,功能点,用例类型,优先级,测试目的,前置条件,测试步骤,预期结果,测试数据,关联接口/依赖,备注,执行结果
TC-GLHT-005,管理后台,用户管理,用户管理模块功能,功能/正常,P0,验证添加平台管理员,"1.超级管理员登录","1.点击运营后台
2.点击用户管理
3.点击添加用户
4.填写信息
5.点击保存
6.验证登录",显示平台管理员创建成功并且可以登录成功,"1.角色选择平台管理员
2.登录用户名:test-1
3.密码:test123456
4.状态:启用",用户管理接口、RBAC,,
```

---

## 输出格式四：Excel格式（推荐导出）

当用户要求导出 Excel 文件时，使用 `export_test_cases_to_excel` 工具生成 `.xlsx` 文件。
当用户要求导出 CSV 文件时，使用 `export_test_cases_to_csv` 工具生成 `.csv` 文件（UTF-8 BOM，兼容 Excel 直接打开）。

### Excel 文件结构（团队模板 14 列，顺序固定）

| 列 | 列名 | 对应字段 | 说明 |
|----|------|---------|------|
| A | 用例编号 | `case_no` / `id` | TC-模块缩写-三位序号 |
| B | 所属模块 | `module` | 一级模块名 |
| C | 二级菜单 | `sub_module` | 无二级结构留空 |
| D | 功能点 | `feature_point` | 本行实际被测功能 |
| E | 用例类型 | `test_category` + `case_type` | 显示「大类/子类型」，如 功能/边界 |
| F | 优先级 | `priority` | P0 / P1 / P2 / P3 |
| G | 测试目的 | `title` | 「验证……」一句话 |
| H | 前置条件 | `preconditions` | 换行编号 `1.xxx` |
| I | 测试步骤 | `steps` | 输出 `1.动作` 换行，序号后不留空格 |
| J | 预期结果 | `expected_result` / `expected_results` | 与步骤按序号对齐 |
| K | 测试数据 | `test_data` | 项号与步骤对齐 |
| L | 关联接口/依赖 | `related_interface` | 多个用 `、` 连接 |
| M | 备注 | `remarks` | 只写产品待确认项/风险 |
| N | 执行结果 | `execution_result` | 生成时留空 |

### 样式规范

- 首行为深蓝色（#17365D）表头，白色粗体，字号 10，水平居中
- 不带合并单元格、不插空行，一行一条用例
- 文本列自动换行、垂直顶端对齐
- 列宽（Excel 字符宽）：A12 B12 C12 D22 E12 F8 G23 H30 I39 J45 K33 L24 M16 N21
- 文件保存路径由调用方指定，建议存放于 `./exports/测试用例_YYYYMMDD.xlsx`

### 调用方式

`export_test_cases_to_excel` / `export_test_cases_to_csv` 是**平台挂载的工具**，直接以工具调用方式使用，**不要写 `import` / `from ... import` 语句**（平台无 `app.tools.excel_exporter` 模块）。工具签名：

```
export_test_cases_to_excel(test_cases, output_path, sheet_name="测试用例") -> 文件绝对路径
export_test_cases_to_csv(test_cases, output_path) -> 文件绝对路径
```

`test_cases` 元素字段（中英文键名均可）：`case_no`/`id`（用例编号）、`module`（所属模块）、`sub_module`（二级菜单）、`feature_point`（功能点）、`test_category`（大类）+`case_type`/`type`（子类型，也可直接给「功能/正常」这种组合值）、`priority`（优先级）、`title`/`测试目的`（测试目的，**注意不是「用例标题」**）、`preconditions`（前置条件，字符串或数组）、`steps`（**测试步骤，对象数组**，元素含 `seq`/`action`/`expected`）、`expected_result`/`expected_results`（预期结果，字符串或数组）、`test_data`（字符串或对象）、`related_interface`（关联接口/依赖）、`remarks`（备注）、`execution_result`（执行结果，生成时留空）。

调用示例：

```json
{
  "tool": "export_test_cases_to_excel",
  "arguments": {
    "output_path": "./exports/管理后台用户管理用例.xlsx",
    "test_cases": [
      {
        "case_no": "TC-GLHT-005",
        "module": "管理后台",
        "sub_module": "用户管理",
        "feature_point": "用户管理模块功能",
        "test_category": "functional",
        "case_type": "functional",
        "priority": "P0",
        "title": "验证添加平台管理员",
        "preconditions": "1.超级管理员登录",
        "steps": [
          {"seq": 1, "action": "点击运营后台", "expected": "进入运营后台"},
          {"seq": 2, "action": "点击用户管理", "expected": "打开用户管理页"},
          {"seq": 3, "action": "点击添加用户", "expected": "弹出新增用户表单"},
          {"seq": 4, "action": "填写信息", "expected": "表单校验通过"},
          {"seq": 5, "action": "点击保存", "expected": "提示创建成功"},
          {"seq": 6, "action": "验证登录", "expected": "新账号可登录"}
        ],
        "expected_result": "显示平台管理员创建成功，并且可以登录成功",
        "test_data": "1.角色选择平台管理员\n2.登录用户名:test-1\n3.显示名称:京算-platform\n4.密码:test123456\n5.状态:启用",
        "related_interface": "用户管理接口、RBAC",
        "remarks": "",
        "execution_result": ""
      }
    ]
  }
}
```

---

## 输出格式五：JSON格式（程序化处理）

```json
{
  "test_suite": {
    "project": "[项目名称]",
    "module": "[模块名称]",
    "generated_at": "2024-01-01T00:00:00Z",
    "total_count": 1,
    "test_cases": [
      {
        "case_no": "TC-GLHT-005",
        "title": "验证添加平台管理员",
        "module": "管理后台",
        "sub_module": "用户管理",
        "feature_point": "用户管理模块功能",
        "test_category": "functional",
        "case_type": "functional",
        "priority": "P0",
        "design_method": "equivalence_partitioning",
        "preconditions": ["1.超级管理员登录"],
        "steps": [
          {"seq": 1, "action": "点击运营后台", "expected": "进入运营后台"},
          {"seq": 2, "action": "点击用户管理", "expected": "打开用户管理页"}
        ],
        "test_data": "1.角色选择平台管理员\n2.登录用户名:test-1",
        "expected_results": [
          "显示平台管理员创建成功，并且可以登录成功"
        ],
        "related_interface": "用户管理接口、RBAC",
        "remarks": "",
        "execution_result": "",
        "requirements": ["REQ-LOGIN-001"],
        "risk_level": "high"
      }
    ]
  }
}
```

---

## 输出格式六：Gherkin / BDD 格式（feature 文件）

当团队接入 BDD 流水线（Cucumber / SpecFlow / Reqnroll / pytest-bdd）或用户明确要求「Given/When/Then」时，输出 `.feature` 文件格式。

### 生成规则

1. **一个业务场景一个 Scenario**：对应一条手工用例；Scenario Outline + Examples 用于同一规则的多个数据集（等价类/边界值天然适配）
2. **步骤约束**：Given 只写前置（状态/数据准备，不含操作）；When 只写触发动作（原子操作）；Then 只写可机器判定的断言（沿用强断言标准，禁止"操作成功"）
3. **追溯与分级**：用 `@REQ-XXX` 标签回挂需求编号，`@P0/@P1/@P2/@P3` 标优先级；Feature 描述里写模块归属
4. **语言**：中文团队用 `# language: zh-CN` 头部 + 中文关键词（功能/场景/假如/当/那么），海外团队用英文

### 模板

```gherkin
# language: zh-CN
@module-LOGIN
功能: 用户登录
  模块: 用户认证
  需求追溯: REQ-LOGIN-001, REQ-LOGIN-002

  背景:
    假如 已存在注册用户，用户名为 "test001"，密码为 "Test@123"

  @P0 @REQ-LOGIN-001
  场景: 正确账号密码登录成功
    假如 用户位于登录页面
    当 用户名输入框输入 "test001"
    并且 密码输入框输入 "Test@123"
    并且 点击登录按钮
    那么 页面跳转到 "/dashboard"
    并且 页面显示用户名 "test001"
    并且 数据库 login_log 表新增一条 user_id 对应该用户的记录

  @P1 @REQ-LOGIN-002
  场景大纲: 登录失败不允许进入系统
    当 用户名输入框输入 "<用户名>"
    并且 密码输入框输入 "<密码>"
    并且 点击登录按钮
    那么 页面停留在登录页
    并且 页面提示 "账号或密码错误"

    例子:
      | 用户名   | 密码      | 场景说明   |
      | test001 | WrongPass | 密码错误   |
      | ghost   | Test@123  | 用户不存在 |
```

### 交付方式

多场景时按模块聚合为单个 `.feature` 内容块输出（代码块围栏注明 `gherkin`），并在末尾附「场景 ↔ 用例编号 ↔ REQ 编号」对照表。用户要求落盘时用文件工具写入 `.feature` 文件并告知绝对路径。

---

## 格式选择建议

| 用途 | 推荐格式 |
|------|---------|
| 与用户对话/审查 | Markdown详细格式 |
| 快速全量概览 | Markdown表格汇总格式 |
| 导入禅道/Tapd/TestRail | CSV格式 / Excel格式 |
| 导入Jira Xray | JSON格式 |
| 自动化脚本生成 | JSON格式 |
| BDD 流水线（Cucumber/SpecFlow/pytest-bdd） | Gherkin feature 格式 |
| 需要精美排版、直接发给业务方审阅 | Excel格式 |

> 💡 **默认行为**：未指定格式时，优先输出「Markdown详细格式」，每个模块完成后附带「表格汇总格式」
> 💡 **导出行为**：当用户明确说"导出Excel"时，调用 `export_test_cases_to_excel` 生成文件；当用户明确说"导出CSV"时，调用 `export_test_cases_to_csv` 生成文件。不要在对话中内嵌 CSV/Excel 原始文本。

---

## 版本控制规范

企业级测试资产必须进行版本管理，确保可追溯和可审计。

### 用例版本号规则

```
格式：V[主版本].[次版本].[修订号]

主版本（Major）：需求发生结构性变更时递增
  示例：V1.0.0 → V2.0.0（业务流程重构）

次版本（Minor）：新增功能模块或大规模补充用例时递增
  示例：V1.0.0 → V1.1.0（新增支付模块用例）

修订号（Patch）：用例修正、优化、数据更新时递增
  示例：V1.0.0 → V1.0.1（修复预期结果描述）
```

### 变更追踪规范

每条用例必须记录完整的变更历史：

```markdown
### 变更历史

| 版本 | 变更时间 | 变更人 | 变更类型 | 变更内容 |
|------|---------|--------|---------|---------|
| V1.0.0 | 2024-01-15 | AI Agent | 创建 | 初始版本 |
| V1.0.1 | 2024-01-20 | AI Agent | 修正 | 修正 TC-XXX-001 预期结果描述 |
| V1.1.0 | 2024-02-01 | AI Agent | 新增 | 新增忘记密码功能用例 3 条 |

变更类型：创建 / 修正 / 新增 / 删除 / 合并 / 拆分
```

### 变更影响标记

当用例发生变更时，标注影响范围：

```
[无影响]：仅文字描述优化，不影响执行逻辑
[低风险]：预期结果微调，测试数据不变
[中风险]：测试步骤或数据变更，需重新验证
[高风险]：前置条件或核心步骤变更，需重新执行全量验证
```

---

## 测试管理工具字段映射详表

### 禅道（Zentao）导入字段映射

| 禅道字段 | 本系统字段 | 映射规则 | 必填 |
|---------|-----------|---------|------|
| 用例编号 | `id` | 直接映射 | 是 |
| 用例标题 | `title` | 直接映射 | 是 |
| 所属模块 | `module` | 直接映射 | 是 |
| 用例类型 | `type` | 功能→功能测试，接口→接口测试 | 是 |
| 优先级 | `priority` | P0→1, P1→2, P2→3, P3→4 | 是 |
| 前置条件 | `preconditions` | 列表用换行符连接 | 否 |
| 步骤 | `steps` | 格式化为 `步骤N: 操作 [对象]` | 是 |
| 预期 | `expected_results` | 列表用换行符连接 | 是 |
| 关键词 | `design_method` | 映射为关键词标签 | 否 |
| 需求ID | `requirements` | 直接映射 | 否 |

### TestRail 导入字段映射

| TestRail字段 | 本系统字段 | 映射规则 | 必填 |
|-------------|-----------|---------|------|
| Title | `title` | 直接映射 | 是 |
| Section | `module` | 映射为 Section | 是 |
| Template | - | 固定为 "Test Case (Text)" | - |
| Type | `type` | 直接映射 | 否 |
| Priority | `priority` | P0→Critical, P1→High, P2→Medium, P3→Low | 是 |
| Preconditions | `preconditions` | 直接映射 | 否 |
| Steps | `steps` | 每条步骤单独一行，格式为 `Step N: action` | 是 |
| Expected Result | `expected_results` | 直接映射 | 是 |
| References | `requirements` | 直接映射 | 否 |

### Jira Xray 导入字段映射（JSON格式）

```json
{
  "tests": [
    {
      "testKey": "",
      "testType": "Manual",
      "fields": {
        "summary": "{title}",
        "description": "{preconditions}",
        "priority": {
          "name": "{priority映射值}"
        },
        "labels": ["{module}", "{design_method}"]
      },
      "steps": [
        {
          "action": "{step.action}",
          "data": "{step.data}",
          "result": "{expected_result}"
        }
      ]
    }
  ]
}
```

---

## 多语言输出规范

当测试团队需要中英双语用例时，遵循以下规范：

### 双语用例模板

```markdown
### TC-[PROJECT]-[MODULE]-[NNN]：[中文标题] / [English Title]

| 字段 | 中文 | English |
|------|------|---------|
| **用例编号** | TC-XXX | TC-XXX |
| **用例标题** | [中文标题] | [English Title] |
| **所属模块** | [中文模块名] | [English Module Name] |
| **优先级** | P0 / P1 / P2 / P3 | P0 / P1 / P2 / P3 |

**前置条件 / Preconditions**：
- [中文前置条件]
- [English preconditions]

**测试步骤 / Test Steps**：

| 步骤 | 操作描述 (CN) | Operation (EN) | 操作对象 |
|------|-------------|---------------|---------|
| 1 | [中文操作] | [English action] | [对象] |

**预期结果 / Expected Results**：
1. [中文预期结果] / [English expected result]
2. [中文预期结果] / [English expected result]
```

### 语言输出策略

| 场景 | 输出语言 | 说明 |
|------|---------|------|
| 国内团队内部使用 | 纯中文 | 默认策略 |
| 有海外团队参与 | 中英双语 | 用户明确指定时 |
| 外资企业/海外项目 | 纯英文 | 用户明确指定时 |
| 与海外供应商对接 | 中英双语 | 接口测试用例优先双语 |
