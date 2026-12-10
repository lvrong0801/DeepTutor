// helpers.ts —— Midscene Android 测试公共辅助函数
// 将此文件复制到你的测试项目 tests/ 目录下

import { AndroidAgent, AndroidDevice, androidDevice } from '@midscene/android';
import type { AIConfig } from '@midscene/core';

let device: AndroidDevice;
let agent: AndroidAgent;

/**
 * 初始化设备连接和 Agent
 * @param deviceId - ADB 设备串号，留空则自动检测或使用环境变量
 * @param aiConfig - 可选的 AI 配置覆盖（模型、baseURL 等）
 */
export async function setupDevice(
  deviceId?: string,
  aiConfig?: Partial<AIConfig>
): Promise<void> {
  const effectiveId =
    deviceId || process.env.MIDSCENE_ANDROID_DEVICE_ID || undefined;

  console.log(`[setup] 连接设备：${effectiveId || '自动检测'}`);
  device = await androidDevice({
    androidId: effectiveId,
  });

  agent = new AndroidAgent(device, {
    ...(aiConfig && { aiConfig }),
  });

  console.log('[setup] Agent 初始化完成');
}

/**
 * 启动 App
 * @param packageName - App 包名
 */
export async function launchApp(packageName: string): Promise<void> {
  console.log(`[launch] 启动 ${packageName}`);
  await device.launchApp(packageName);
}

/**
 * 获取 Agent 实例
 */
export function getAgent(): AndroidAgent {
  if (!agent) {
    throw new Error('[ERROR] Agent 未初始化，请先调用 setupDevice()');
  }
  return agent;
}

/**
 * 获取 Device 实例
 */
export function getDevice(): AndroidDevice {
  if (!device) {
    throw new Error('[ERROR] Device 未初始化，请先调用 setupDevice()');
  }
  return device;
}

// ─── 操作辅助函数 ───────────────────────────────────────

/** 点击指定元素（即时操作，快且可靠） */
export async function tap(label: string): Promise<void> {
  console.log(`[tap] ${label}`);
  await getAgent().aiTap(label);
}

/** 在指定输入框输入文字 */
export async function inputField(fieldDesc: string, text: string): Promise<void> {
  console.log(`[input] ${fieldDesc} ← "${text}"`);
  await getAgent().aiAction(`在${fieldDesc}输入"${text}"`);
}

/** 向下滚动 */
export async function scrollDown(): Promise<void> {
  await getAgent().aiScroll({ direction: 'down' });
}

/** 向上滚动 */
export async function scrollUp(): Promise<void> {
  await getAgent().aiScroll({ direction: 'up' });
}

/** 从 A 滑动到 B */
export async function swipe(from: string, to: string): Promise<void> {
  await getAgent().aiSwipe(from, to);
}

/** 长按 */
export async function longPress(label: string): Promise<void> {
  await getAgent().aiLongPress(label);
}

/** 按返回键 */
export async function goBack(): Promise<void> {
  await getAgent().aiAction('按返回键');
}

/** 按 Home 键 */
export async function goHome(): Promise<void> {
  await getAgent().aiAction('按 Home 键');
}

// ─── 断言辅助函数 ───────────────────────────────────────

/** 断言页面上显示指定文字 */
export async function assertVisible(
  text: string,
  errorMsg?: string
): Promise<void> {
  console.log(`[assert] 检查可见: "${text}"`);
  await getAgent().aiAssert(
    `页面上显示"${text}"`,
    errorMsg || `断言失败：未找到 "${text}"`
  );
}

/** 断言页面上不显示指定文字 */
export async function assertNotVisible(text: string): Promise<void> {
  console.log(`[assert] 检查不可见: "${text}"`);
  await getAgent().aiAssert(
    `页面上没有显示"${text}"`,
    `断言失败：意外出现了 "${text}"`
  );
}

/** 断言某个元素处于可用/启用状态 */
export async function assertEnabled(label: string): Promise<void> {
  console.log(`[assert] 检查启用: "${label}"`);
  await getAgent().aiAssert(
    `"${label}"按钮处于可用状态（不是灰色/禁用）`,
    `断言失败："${label}"按钮不可用`
  );
}

// ─── 等待辅助函数 ───────────────────────────────────────

/** 等待条件达成 */
export async function waitFor(
  condition: string,
  timeoutMs = 10000,
  checkIntervalMs = 2000
): Promise<void> {
  console.log(`[wait] ${condition}（最长 ${timeoutMs}ms）`);
  await getAgent().aiWaitFor(condition, { timeoutMs, checkIntervalMs });
}

/** 等待页面稳定（简单延迟） */
export async function waitStable(ms = 1000): Promise<void> {
  await new Promise((resolve) => setTimeout(resolve, ms));
}

// ─── 查询辅助函数 ───────────────────────────────────────

/** 查询文本信息 */
export async function ask(question: string): Promise<string> {
  console.log(`[query] ${question}`);
  return getAgent().aiString(question);
}

/** 查询布尔值 */
export async function askBoolean(question: string): Promise<boolean> {
  return getAgent().aiBoolean(question);
}

/** 查询数字 */
export async function askNumber(question: string): Promise<number> {
  return getAgent().aiNumber(question);
}

/** 查询结构化数据 */
export async function query<T>(
  dataDemand: string | object
): Promise<T> {
  return getAgent().aiQuery<T>(dataDemand);
}

/** 定位元素坐标 */
export async function locate(desc: string) {
  return getAgent().aiLocate(desc);
}

// ─── 生命周期 ───────────────────────────────────────

/** 销毁 Agent，释放资源 */
export async function teardown(): Promise<void> {
  if (agent) {
    console.log('[teardown] 释放 Agent 资源...');
    await agent.destroy();
  }
}
