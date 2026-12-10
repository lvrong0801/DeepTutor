---
name: midscene-android-testing
description: Midscene.js 驱动的 Android 全流程自动化测试 —— 从计划设计到报告输出的完整流水线。AI 视觉驱动，自然语言交互，无需编写元素定位器。
category: app-testing
required_commands:
  - node
  - npm
  - adb
required_environment_variables:
  - MIDSCENE_MODEL_API_KEY
setup_needed: true
---

# Midscene.js Android 全流程自动化测试

基于 [Midscene.js](https://midscenejs.com/) 的 AI 视觉驱动 Android 自动化测试框架。通过自然语言描述即可完成测试，无需 XPath、ID 等传统定位器。

## 核心理念

Midscene 用 **视觉 AI 模型** "看懂" 屏幕截图 + 可访问性树，你用自然语言描述操作和断言，它来执行。这彻底改变了测试编写方式 —— 从"找元素 → 操作"变为"描述意图 → AI 执行"。

## 全流程概览

```
用户需求 → [阶段1: 计划设计] → [阶段2: 用例设计] → [阶段3: 脚本生成] → [阶段4: 脚本执行] → [阶段5: 报告输出]
```

---

## 环境安装

### 1. 前置条件

```bash
# Node.js ≥ 18
node --version

# ADB（Android Debug Bridge）
adb --version

# 设备已连接
adb devices
```

### 2. 安装 Midscene

```bash
cd ~/.hermes/skills/app-testing/midscene-android-testing
npm init -y
npm install @midscene/android @midscene/core vitest typescript tsx --save
```

### 3. 创建配置文件

在项目根目录创建 `midscene.config.ts`：

```typescript
export default {
  // AI 模型配置
  aiConfig: {
    // 使用 OpenAI（也可用其他兼容接口）
    openai: {
      apiKey: process.env.MIDSCENE_MODEL_API_KEY || '',
      baseURL: process.env.MIDSCENE_MODEL_BASE_URL || 'https://api.openai.com/v1',
      model: process.env.MIDSCENE_MODEL_NAME || 'gpt-4o',
    },
  },
  // 全局配置
  generateReport: true,
  persistExecutionDump: true,
  reportFileName: 'android-test-report',
  waitAfterAction: 500, // 每次操作后等待毫秒数
  replanningCycleLimit: 20,
};
```

### 4. 环境变量

```bash
export MIDSCENE_MODEL_API_KEY="sk-xxx"
export MIDSCENE_MODEL_BASE_URL="https://api.openai.com/v1"  # 可选
export MIDSCENE_MODEL_NAME="gpt-4o"                          # 可选
export MIDSCENE_ANDROID_DEVICE_ID=""                         # 可选，自动检测
```

---

## 核心 API 速查

### AndroidAgent 方法

| 方法 | 签名 | 用途 |
|------|------|------|
| `aiAct()`/`ai()` | `(prompt: string) => Promise<void>` | **自动规划** — AI 自主拆解步骤执行复杂任务 |
| `aiAction()` | `(prompt: string) => Promise<void>` | 执行自然语言描述的操作 |
| `aiQuery<T>()` | `(dataDemand: string\|Object) => Promise<T>` | 从 UI 提取结构化数据 |
| `aiAssert()` | `(assertion: string, errorMsg?: string) => Promise<void>` | 断言条件是否满足 |
| `aiWaitFor()` | `(assertion: string, opts?: {timeoutMs, checkIntervalMs}) => Promise<void>` | 等待条件达成 |
| `aiLocate()` | `(locate: string) => Promise<{rect, center, dpr}>` | 定位元素坐标 |
| `aiAsk()`/`aiString()` | `(prompt: string) => Promise<string>` | 向 AI 提问获取字符串 |
| `aiBoolean()` | `(prompt: string) => Promise<boolean>` | 提取布尔值 |
| `aiNumber()` | `(prompt: string) => Promise<number>` | 提取数字 |
| `aiTap()` | `(locate: string) => Promise<void>` | **即时操作** — 直接点击 |
| `aiInput()` | `(locate: string, text: string) => Promise<void>` | 直接输入文本 |
| `aiScroll()` | `(direction?: 'up'\|'down') => Promise<void>` | 滚动 |
| `aiSwipe()` | `(from: string, to: string) => Promise<void>` | 滑动 |
| `aiLongPress()` | `(locate: string) => Promise<void>` | 长按 |
| `aiPinch()` | `(...) => Promise<void>` | 双指缩放 |
| `destroy()` | `() => Promise<void>` | 释放资源 |

### AndroidDevice 方法

| 方法 | 用途 |
|------|------|
| `androidDevice({androidId})` | 通过 ADB 串号连接设备 |
| `device.launchApp(packageName)` | 启动应用 |
| `device.screenshot()` | 截图 |

### 关键区别：aiAct vs aiAction

- **`aiAct()`**（自动规划）：你描述目标，AI 自主拆解为多步操作并执行。适合复杂流程。
- **`aiAction()`**（单步操作）：你描述一个具体操作，AI 执行。更快更可靠。
- **即时操作**（`aiTap`, `aiInput` 等）：你指定操作类型，AI 只负责定位。最快最可靠。

---

## 阶段 1：计划设计

### 输入
用户提供的测试需求描述（App 名称、功能模块、测试目标、覆盖范围等）。

### 输出
一份 Markdown 格式的 **测试计划书**，包含：

```markdown
# 测试计划：[App 名称 / 功能模块]

## 1. 测试目标
- 验证 XX 功能的核心流程是否正常
- 确保边界场景和异常场景的正确处理
- ...

## 2. 测试环境
- 设备：Android [版本]，型号 [XXX]
- App 包名：com.example.app
- APK 路径或安装方式：[描述]

## 3. 测试范围
- 包含：[功能模块列表]
- 不包含：[排除项]

## 4. 测试策略
- **冒烟测试**：覆盖核心 happy path
- **功能测试**：覆盖每个功能的正向/反向/边界
- **回归测试**：覆盖已有功能不受影响
- **探索测试**：利用 aiAct 自由探索未知路径

## 5. 测试优先级
| 优先级 | 模块 | 理由 |
|--------|------|------|
| P0 | 登录 | 阻断性功能 |
| P1 | 首页 | 核心体验 |
| ... | ... | ... |

## 6. 风险与约束
- 验证码/生物识别等无法自动化
- 网络依赖功能需要 mock 或稳定环境
- ...

## 7. 预期产出
- 测试用例 YAML/JSON 文件
- 可执行测试脚本（TypeScript）
- HTML 测试报告（含截图）
- 缺陷清单（如有）
```

### 工作流程

1. **询问用户**：App 包名、设备串号、测试重点
2. **分析需求**：拆解功能模块，确定优先级
3. **编写计划**：生成上述 Markdown 计划书
4. **确认**：与用户确认计划后再进入下一阶段

---

## 阶段 2：用例设计

### 输入
阶段 1 确认的测试计划。

### 输出
一份结构化的 **测试用例文件**（YAML 格式），作为脚本生成的中间产物。

```yaml
# test-cases.yaml
app:
  package: com.example.app
  name: 示例应用
  launchActivity: .MainActivity

device:
  id: emulator-5554  # 或通过环境变量

cases:
  - id: TC001
    title: 登录 - 正确账号密码登录
    priority: P0
    type: functional
    tags: [login, smoke, happy-path]
    steps:
      - action: 启动应用并等待首页加载
        type: setup
      - action: 点击"我的"标签进入个人页
      - action: 点击"登录/注册"按钮
      - action: 在手机号输入框输入 "13800138000"
      - assert: 手机号输入框显示 "13800138000"
      - action: 点击"获取验证码"
      - action: 在验证码输入框输入 "123456"
      - action: 点击"登录"按钮
      - wait: 页面跳转到个人中心，显示用户昵称
        timeoutMs: 10000
      - assert: 页面上显示"登录成功"或用户昵称

  - id: TC002
    title: 登录 - 错误验证码提示
    priority: P1
    type: functional
    tags: [login, negative]
    steps:
      - action: 启动应用
      - action: 进入登录页
      - action: 输入手机号 "13800138000"
      - action: 输入错误验证码 "000000"
      - action: 点击登录
      - assert: 页面显示"验证码错误"或类似错误提示

  - id: TC003
    title: 首页 - 下拉刷新
    priority: P1
    type: functional
    tags: [home, refresh]
    steps:
      - action: 启动应用并等待首页加载
      - action: 在列表顶部向下滑动以触发刷新
      - wait: 刷新完成，列表内容更新
        timeoutMs: 15000
      - assert: 刷新后的内容与之前不同

  - id: TC004
    title: 搜索 - 关键词搜索
    priority: P1
    type: functional
    tags: [search]
    steps:
      - action: 启动应用
      - action: 点击搜索图标或搜索栏
      - action: 在搜索框输入 "关键词文本"
      - action: 点击搜索按钮
      - wait: 搜索结果列表加载完成
        timeoutMs: 10000
      - query: 搜索结果列表中有多少条结果
        varName: resultCount
      - assert: 搜索结果数量大于 0
```

### 设计原则

1. **每个用例有单一明确的验证目标**
2. **步骤用自然语言描述**，不要用技术术语（XPath、ID 等）
3. **区分 setup/action/assert/wait/query 类型**
4. **标注优先级 (P0/P1/P2)** 决定执行顺序
5. **使用 tags** 支持按标签筛选执行
6. **设置合理 timeout**（UI 操作默认给 30s，网络请求给 15s，动画过渡给 3s）

### 常用步骤模板

```yaml
# 操作类
- action: 点击"按钮文字"
- action: 在"输入框描述"输入 "内容"
- action: 向下滑动页面
- action: 从"起点元素"滑动到"终点元素"
- action: 长按"目标元素"
- action: 按返回键

# 断言类
- assert: 页面上显示"预期文字"
- assert: "按钮文字"按钮处于可用状态
- assert: 列表不为空

# 等待类
- wait: 页面加载完成，显示"目标内容"
  timeoutMs: 10000

# 查询类
- query: 页面上显示的价格是多少
  varName: price
- query: 列表中第一个商品的名称
  varName: productName
```

---

## 阶段 3：脚本生成

### 输入
阶段 2 的测试用例 YAML 文件。

### 输出
一个完整的 TypeScript 测试项目，可直接用 Vitest 运行：

```
test-project/
├── package.json
├── midscene.config.ts
├── vitest.config.ts
├── tsconfig.json
├── test-cases.yaml          # 用例定义
├── tests/
│   ├── helpers.ts            # 公共辅助函数
│   ├── login.test.ts         # 登录模块测试
│   ├── home.test.ts          # 首页模块测试
│   └── search.test.ts        # 搜索模块测试
└── utils/
    ├── case-runner.ts        # 用例执行引擎
    └── reporter.ts           # 自定义报告生成
```

### 生成的测试脚本模板

```typescript
// tests/helpers.ts —— 公共辅助函数
import { AndroidAgent, AndroidDevice, androidDevice } from '@midscene/android';

let device: AndroidDevice;
let agent: AndroidAgent;

// 全局 setup：连接设备
export async function setupDevice(deviceId?: string): Promise<void> {
  device = await androidDevice({
    androidId: deviceId || process.env.MIDSCENE_ANDROID_DEVICE_ID || undefined,
  });
  agent = new AndroidAgent(device);
}

// 启动应用
export async function launchApp(packageName: string): Promise<void> {
  await device.launchApp(packageName);
}

// 获取 agent 实例
export function getAgent(): AndroidAgent {
  if (!agent) throw new Error('Agent not initialized. Call setupDevice() first.');
  return agent;
}

// 获取 device 实例
export function getDevice(): AndroidDevice {
  if (!device) throw new Error('Device not initialized. Call setupDevice() first.');
  return device;
}

// 操作辅助：点击
export async function tap(label: string): Promise<void> {
  await agent.aiTap(`点击${label}`);
}

// 操作辅助：输入
export async function inputText(field: string, text: string): Promise<void> {
  await agent.aiAction(`在${field}输入"${text}"`);
}

// 断言辅助：可见性
export async function assertVisible(text: string, errorMsg?: string): Promise<void> {
  await agent.aiAssert(`页面上显示"${text}"`, errorMsg);
}

// 等待辅助
export async function waitFor(condition: string, timeoutMs = 10000): Promise<void> {
  await agent.aiWaitFor(condition, { timeoutMs, checkIntervalMs: 2000 });
}

// 查询辅助
export async function query<T>(question: string): Promise<T> {
  return agent.aiQuery<T>(question);
}

// 全局 teardown
export async function teardown(): Promise<void> {
  if (agent) await agent.destroy();
}

// 截图（用于手动调试）
export async function screenshot(): Promise<void> {
  await device.screenshot();
}
```

```typescript
// tests/login.test.ts —— 登录模块测试
import { describe, it, beforeAll, afterAll } from 'vitest';
import {
  setupDevice, launchApp, getAgent, getDevice,
  tap, inputText, assertVisible, waitFor, teardown,
} from './helpers';

const APP_PACKAGE = 'com.example.app';

describe('登录模块', () => {
  beforeAll(async () => {
    await setupDevice();
    await launchApp(APP_PACKAGE);
    // 等待首页加载
    await waitFor('应用首页加载完成', 15000);
  }, 30000);

  afterAll(async () => {
    await teardown();
  }, 10000);

  // TC001: 正确账号密码登录
  it('TC001 - 正确手机号验证码登录', { timeout: 60000 }, async () => {
    const agent = getAgent();

    // 进入登录页
    await agent.aiAction('点击"我的"标签');
    await agent.aiAction('点击"登录/注册"按钮');

    // 输入手机号
    await agent.aiAction('在手机号输入框输入"13800138000"');
    await agent.aiAssert('手机号输入框显示"13800138000"');

    // 获取验证码并输入
    await agent.aiAction('点击"获取验证码"');
    await agent.aiAction('在验证码输入框输入"123456"');

    // 点击登录
    await agent.aiAction('点击"登录"按钮');

    // 验证登录成功
    await waitFor('页面显示用户昵称或"登录成功"', 15000);
  });

  // TC002: 错误验证码
  it('TC002 - 错误验证码提示', { timeout: 60000 }, async () => {
    const agent = getAgent();

    // 重新进入登录页（假设已登出）
    await agent.aiAction('点击"我的"标签');

    // 如果是已登录状态，先退出
    const isLoggedIn = await agent.aiBoolean('当前是否已登录（显示用户信息而非登录按钮）');
    if (isLoggedIn) {
      await agent.aiAction('退出登录');
    }

    await agent.aiAction('点击"登录/注册"按钮');
    await agent.aiAction('在手机号输入框输入"13800138000"');
    await agent.aiAction('在验证码输入框输入"000000"');
    await agent.aiAction('点击"登录"按钮');

    // 断言错误提示
    await agent.aiAssert(
      '页面显示"验证码错误"、"验证码不正确"或类似的错误提示信息',
      '期望看到验证码错误提示但未找到'
    );
  });
});
```

### 生成原则

1. **每个用例文件对应一个功能模块**
2. **beforeAll 中做全局 setup，afterAll 中清理**
3. **每个 it 块独立可运行**（不要依赖前一个用例的状态）
4. **错误信息使用中文**，便于报告阅读
5. **超时设置宽松**（AI 操作比传统自动化慢）

---

## 阶段 4：脚本执行

### 执行方式

```bash
# 运行所有测试
npx vitest run

# 运行指定模块
npx vitest run tests/login.test.ts

# 运行指定用例（按名称匹配）
npx vitest run -t "TC001"

# 带详细输出
npx vitest run --reporter=verbose

# 生成 JSON 报告用于后处理
npx vitest run --reporter=json > test-results.json
```

### 执行前检查清单

```bash
# 1. 环境变量
echo $MIDSCENE_MODEL_API_KEY   # 必须设置

# 2. 设备连接
adb devices                     # 至少一台设备 listed

# 3. 依赖安装
npm ls @midscene/android        # 已安装

# 4. 配置文件
ls midscene.config.ts           # 存在
```

### 常见问题处理

| 问题 | 原因 | 解决 |
|------|------|------|
| `ECONNREFUSED` | ADB 未连接 | `adb kill-server && adb start-server` |
| AI 操作超时 | 页面状态异常 | 在操作前加 `aiWaitFor` 确保页面稳定 |
| 断言失败 | AI 判断偏差 | 调整断言文案更精确，避免歧义 |
| 模型调用失败 | API Key 或网络 | 检查环境变量和网络连通性 |
| 设备断开 | USB/网络不稳 | `adb reconnect` 或重启 ADB |

### 并行执行

Midscene 支持多设备并行，在 vitest 中配置：

```typescript
// vitest.config.ts
import { defineConfig } from 'vitest/config';

export default defineConfig({
  test: {
    // 按设备 pool 并行
    pool: 'forks',
    poolOptions: {
      forks: {
        singleFork: false,
      },
    },
    // 不并行执行同设备用例（避免竞态）
    fileParallelism: true,
    maxConcurrency: 3,
  },
});
```

---

## 阶段 5：报告输出

### Midscene 自动报告

Midscene 自动在 `midscene_run/report/` 生成 HTML 报告，包含：

- 每步操作的截图
- AI 模型的分析过程
- 元素定位的可视化标注
- 执行时间线

```bash
# 报告位置
ls midscene_run/report/

# 用浏览器打开
# 本地：open midscene_run/report/android-test-report.html
# 远程：用 Python HTTP server
python3 -m http.server 8899 --directory midscene_run/report/
```

### 增强报告生成

除了 Midscene 原生报告，还可以生成结构化摘要：

```typescript
// utils/reporter.ts
import fs from 'fs';
import path from 'path';

interface TestSummary {
  total: number;
  passed: number;
  failed: number;
  skipped: number;
  duration: number;
  cases: CaseResult[];
}

interface CaseResult {
  id: string;
  title: string;
  status: 'passed' | 'failed' | 'skipped';
  duration: number;
  error?: string;
  screenshots: string[];
}

export function generateMarkdownReport(summary: TestSummary, outputPath: string): void {
  const passRate = ((summary.passed / summary.total) * 100).toFixed(1);

  let md = `# Android 自动化测试报告\n\n`;
  md += `> 生成时间：${new Date().toISOString()}\n\n`;
  md += `## 概览\n\n`;
  md += `| 指标 | 数值 |\n`;
  md += `|------|------|\n`;
  md += `| 总计 | ${summary.total} |\n`;
  md += `| 通过 | ${summary.passed} |\n`;
  md += `| 失败 | ${summary.failed} |\n`;
  md += `| 跳过 | ${summary.skipped} |\n`;
  md += `| 通过率 | ${passRate}% |\n`;
  md += `| 耗时 | ${(summary.duration / 1000).toFixed(1)}s |\n\n`;

  md += `## 用例详情\n\n`;
  md += `| ID | 标题 | 状态 | 耗时 | 备注 |\n`;
  md += `|----|------|------|------|------|\n`;

  for (const c of summary.cases) {
    const statusEmoji = c.status === 'passed' ? '✅' : c.status === 'failed' ? '❌' : '⏭️';
    const errNote = c.error ? c.error.substring(0, 60) : '-';
    md += `| ${c.id} | ${c.title} | ${statusEmoji} ${c.status} | ${(c.duration / 1000).toFixed(1)}s | ${errNote} |\n`;
  }

  // 失败详情
  const failed = summary.cases.filter(c => c.status === 'failed');
  if (failed.length > 0) {
    md += `\n## 失败用例详情\n\n`;
    for (const c of failed) {
      md += `### ${c.id} - ${c.title}\n\n`;
      md += `\`\`\`\n${c.error}\n\`\`\`\n\n`;
      if (c.screenshots.length > 0) {
        md += `截图：${c.screenshots.map(s => `![](${s})`).join(' ')}\n\n`;
      }
    }
  }

  fs.writeFileSync(outputPath, md, 'utf-8');
  console.log(`Markdown 报告已生成：${outputPath}`);
}
```

### 报告输出物清单

每次完整测试产出：

```
output/
├── android-test-report.html          # Midscene 原生可视化报告
├── android-test-report.json          # JSON dump（含所有步骤详情）
├── test-summary.md                   # Markdown 摘要（通过率、失败详情）
├── test-summary.json                 # 结构化数据（可接入 CI/CD）
├── screenshots/                      # 关键步骤截图
│   ├── TC001_step1_login.png
│   └── ...
└── midscene_run/                     # Midscene 运行产物
    └── report/
```

---

## 完整工作流示例

以测试"微信登录功能"为例：

### Step 1: 理解需求 → 输出计划

```
用户：帮我测试微信的登录功能

Agent 分析：
- App: 微信 (com.tencent.mm)
- 模块: 登录
- 场景: 手机号登录、账号密码登录、登录失败处理
- 输出: test-plan-wechat-login.md
```

### Step 2: 设计用例 → 输出 YAML

```yaml
cases:
  - id: WX-LOGIN-001
    title: 微信 - 手机号验证码登录
    steps:
      - action: 启动微信
      - action: 点击"用手机号登录"
      - action: 输入手机号 "13800138000"
      - action: 点击"下一步"
      ...
```

### Step 3: 生成脚本

```bash
# 自动生成完整的 TypeScript 测试项目
# 包含 helpers.ts, login.test.ts, vitest.config.ts 等
```

### Step 4: 执行

```bash
npx vitest run tests/wechat-login.test.ts
```

### Step 5: 查看报告

```bash
# 打开 HTML 报告
open midscene_run/report/index.html
# 查看 Markdown 摘要
cat output/test-summary.md
```

---

## 注意事项 / Pitfalls

1. **AI 模型成本**：每次操作/断言大约消耗 500-2000 tokens。复杂流程可能数十次调用。建议先用 `aiAct` 跑通 happy path，再用即时操作 `aiTap`/`aiInput` 优化关键路径。

2. **操作稳定性**：AI 视觉判断可能不稳定（比如中文 UI 文字识别偏差）。遇到断言失败时，先检查截图确认是否是 AI 误判，再调整提示词。

3. **操作速度**：受 AI 推理延迟影响，单次操作可能 3-10 秒。不要设太短的超时。

4. **缓存**：Midscene 有内置缓存机制，相同页面相同操作第二次会更快。开发阶段用缓存加速迭代，CI 阶段禁用缓存保证一致性。

5. **Android 权限**：首次运行可能弹出权限对话框（存储、电话等），AI 会自动处理但可能不完美。建议手动授权后开始测试。

6. **系统弹窗**：低电量、系统更新等系统级弹窗可能干扰测试。测试前关闭非必要系统通知。

7. **验证码/生物识别**：Midscene 无法绕过验证码和指纹/面部识别。登录测试需要后端配合（固定验证码、测试账号免验证码）。

8. **设备状态**：确保测试设备屏幕常亮、不锁屏。在开发者选项中启用"不锁定屏幕"。

9. **中文提示词**：Midscene 的中文支持较好，推荐用中文描述操作。但某些特定 UI 元素（纯图标按钮）可能需要英文辅助描述。
