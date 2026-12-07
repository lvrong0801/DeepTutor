import {
  afterAll,
  beforeAll,
  describe,
  expect,
  it,
} from 'vitest';
import {
  AndroidAgent,
  androidDevice,
} from '@midscene/android';

/**
 * token_factory / PR-1 — 登录与核心流程 E2E。
 *
 * 默认：Midscene AndroidAgent 通过 ADB 驱动设备，无需 Appium Server。
 * 可选：设置 APPIUM_SERVER_URL，或 USE_APPIUM=true + APPIUM_SERVER_URL，
 * 同时通过 WebdriverIO 创建 Appium/UiAutomator2 会话，再由 Midscene 执行 AI 视觉步骤。
 * 可选路径首次使用需在工作区安装 webdriverio；动态导入保证默认 ADB 路径不依赖它。
 *
 * 必填：APP_PACKAGE
 * 设备：MIDSCENE_ANDROID_DEVICE_ID（不设置则由 Midscene 自动检测）
 * 有效登录：TEST_USERNAME + TEST_PASSWORD，只使用专用测试账号。
 * 禁止：脚本不读取短信、不绕过验证码，不执行 Token 创建/发行/转账/删除。
 */

const APP_PACKAGE = process.env.APP_PACKAGE?.trim() || '';
const DEVICE_ID = process.env.MIDSCENE_ANDROID_DEVICE_ID?.trim() || undefined;
const TEST_USERNAME = process.env.TEST_USERNAME?.trim() || '';
const TEST_PASSWORD = process.env.TEST_PASSWORD || '';
const HAS_TEST_CREDENTIALS = Boolean(TEST_USERNAME && TEST_PASSWORD);
const APPIUM_SERVER_URL = process.env.APPIUM_SERVER_URL?.trim() || '';
const USE_APPIUM = /^(1|true|yes)$/i.test(process.env.USE_APPIUM || '')
  || Boolean(APPIUM_SERVER_URL);

const INVALID_USERNAME = 'not-a-valid-tokenfactory-user@example.invalid';
const INVALID_PASSWORD = 'DefinitelyWrong-NotARealPassword-2026!';

export const APPIUM_CAPABILITIES: Record<string, unknown> = {
  platformName: 'Android',
  'appium:automationName': 'UiAutomator2',
  'appium:deviceName': DEVICE_ID || 'Android',
  ...(DEVICE_ID ? { 'appium:udid': DEVICE_ID } : {}),
  'appium:appPackage': APP_PACKAGE,
  'appium:noReset': true,
  'appium:newCommandTimeout': 180,
};

type Device = Awaited<ReturnType<typeof androidDevice>>;
type AppiumSession = { deleteSession: () => Promise<unknown> };

let device: Device | undefined;
let agent: AndroidAgent | undefined;
let appiumSession: AppiumSession | undefined;

function requireAgent(): AndroidAgent {
  if (!agent) {
    throw new Error('设备未连接：请修复 adb、连接设备并确认 adb devices 显示 device');
  }
  return agent;
}

function requirePackage(): string {
  if (!APP_PACKAGE) {
    throw new Error('缺少 APP_PACKAGE：请设置真实 App 包名后重新执行；不会使用虚构包名');
  }
  return APP_PACKAGE;
}

async function startOptionalAppiumSession(): Promise<void> {
  if (!USE_APPIUM) return;
  if (!APPIUM_SERVER_URL) {
    throw new Error('USE_APPIUM=true 时必须同时设置 APPIUM_SERVER_URL');
  }
  requirePackage();

  // 使用变量动态导入，默认 Midscene/ADB 路径不要求安装 WebdriverIO。
  const webdriverioPackage = 'webdriverio';
  const { remote } = await import(webdriverioPackage);
  const server = new URL(APPIUM_SERVER_URL);
  appiumSession = await remote({
    protocol: server.protocol.replace(':', ''),
    hostname: server.hostname,
    port: server.port ? Number(server.port) : undefined,
    path: server.pathname || '/',
    connectionRetryCount: 1,
    connectionRetryTimeout: 10000,
    capabilities: APPIUM_CAPABILITIES,
    logLevel: 'warn',
  }) as AppiumSession;
}

async function launchAndStabilize(): Promise<void> {
  const currentDevice = device;
  if (!currentDevice) {
    throw new Error('AndroidDevice 尚未初始化，前置连接失败');
  }

  await currentDevice.launchApp(requirePackage());
  const ai = requireAgent();
  await ai.aiWaitFor(
    '目标 App 已显示稳定界面；没有“停止运行”“无响应”或崩溃错误弹窗',
    { timeoutMs: 15000, checkIntervalMs: 2000 },
  );

  const permissionVisible = await ai.aiBoolean(
    '当前是否显示 Android 系统权限授权弹窗，并且该权限与当前 App 的基本启动功能直接相关',
  );
  if (permissionVisible) {
    await ai.aiAction(
      '仅处理当前与基本启动相关的系统权限弹窗：选择“允许”或“仅在使用中允许”；不要打开其他应用或系统设置',
    );
  }
}

async function loginPageVisible(): Promise<boolean> {
  return requireAgent().aiBoolean(
    '当前是否是登录/注册身份认证页面，且能看到账号、手机号或邮箱输入区域，以及密码输入区域、验证码登录区域或下一步按钮之一',
  );
}

async function loggedIn(): Promise<boolean> {
  return requireAgent().aiBoolean(
    '当前是否明确处于已登录状态：能看到用户资料、昵称、账户详情或登录后的主导航，而不是登录/注册表单',
  );
}

async function ensureNoHumanChallenge(): Promise<void> {
  const needsHuman = await requireAgent().aiBoolean(
    '当前是否要求短信验证码、图形验证码、滑块、人机验证、指纹或人脸识别',
  );
  if (needsHuman) {
    throw new Error('HUMAN_CHALLENGE_REQUIRED：遇到验证码、短信或生物识别，按安全约束停止，不绕过');
  }
}

async function logoutDedicatedTestUser(): Promise<void> {
  if (!HAS_TEST_CREDENTIALS) {
    throw new Error('状态保护：当前已登录，但未提供专用测试账号，脚本不会退出未知用户');
  }
  const ai = requireAgent();
  if (await loginPageVisible()) return;
  await ai.aiAction('点击“我的”“账户”或个人中心入口，进入当前测试账号的账户页面');
  await ai.aiAction('点击“设置”或“退出登录”；只有看到退出登录时才点击');
  await ai.aiAction('如果出现退出登录确认弹窗，确认退出当前专用测试账号');
  await ai.aiWaitFor('登录/注册入口或登录表单重新可见', {
    timeoutMs: 15000,
    checkIntervalMs: 2000,
  });
}

async function openLoginPage(): Promise<void> {
  await launchAndStabilize();
  const ai = requireAgent();
  if (await loginPageVisible()) return;
  if (await loggedIn()) await logoutDedicatedTestUser();
  if (await loginPageVisible()) return;

  await ai.aiAction('点击“我的”“账户”或个人中心标签，打开账户相关页面');
  const directlyVisible = await loginPageVisible();
  if (!directlyVisible) {
    await ai.aiAction('点击“登录”“注册/登录”或等价的登录入口');
  }
  await ai.aiWaitFor(
    '登录页面可见，存在账号/手机号/邮箱输入区域及密码、验证码登录或下一步入口',
    { timeoutMs: 12000, checkIntervalMs: 2000 },
  );
}

async function performDedicatedUserLogin(): Promise<void> {
  if (!HAS_TEST_CREDENTIALS) throw new Error('缺少专用测试账号');
  const ai = requireAgent();
  await ai.aiAction(`在账号、手机号或邮箱输入框输入“${TEST_USERNAME}”`);
  // 仅在此处把环境变量中的专用测试密码交给操作驱动；脚本不主动打印密码。
  await ai.aiAction(`在密码输入框输入“${TEST_PASSWORD}”`);
  await ensureNoHumanChallenge();
  await ai.aiTap('登录按钮或等价的提交按钮');
  await ai.aiWaitFor(
    '登录页已消失，显示用户资料、账户信息或登录后的主页面',
    { timeoutMs: 20000, checkIntervalMs: 2000 },
  );
  await ai.aiAssert('当前已登录，且不再显示登录提交表单');
}

async function ensureDedicatedUserLoggedIn(): Promise<void> {
  await launchAndStabilize();
  if (await loggedIn()) return;
  await openLoginPage();
  await performDedicatedUserLogin();
}

describe.sequential('token_factory 登录与核心流程 E2E', () => {
  beforeAll(async () => {
    // 先连接以暴露真实 ADB/设备错误，再进行包名与会话前置检查。
    device = await androidDevice({ androidId: DEVICE_ID });
    agent = new AndroidAgent(device);
    requirePackage();
    if (!process.env.MIDSCENE_MODEL_API_KEY) {
      throw new Error('缺少 MIDSCENE_MODEL_API_KEY');
    }
    await startOptionalAppiumSession();
  }, 45000);

  afterAll(async () => {
    try {
      if (agent) await agent.destroy();
    } finally {
      if (appiumSession) await appiumSession.deleteSession();
    }
  }, 20000);

  it('TF-ENV-001 - 环境与设备前置检查', { timeout: 30000 }, () => {
    expect(device, 'ADB 设备连接').toBeDefined();
    expect(agent, 'Midscene AndroidAgent').toBeDefined();
    expect(APP_PACKAGE, 'APP_PACKAGE 必须是真实包名').not.toBe('');
    expect(process.env.MIDSCENE_MODEL_API_KEY, '模型 API Key').toBeTruthy();
    if (USE_APPIUM) expect(appiumSession, 'Appium UiAutomator2 会话').toBeDefined();
  });

  it('TF-BOOT-001 - App 启动与首屏冒烟', { timeout: 90000 }, async () => {
    await launchAndStabilize();
    await requireAgent().aiAssert(
      '当前属于目标 App 的稳定首屏，存在可见文本、按钮、图标、列表或导航，且没有崩溃提示',
    );
  });

  it('TF-LOGIN-001 - 未登录用户可以进入登录页', { timeout: 120000 }, async () => {
    await openLoginPage();
    expect(await loginPageVisible()).toBe(true);
  });

  it('TF-LOGIN-002 - 空表单登录校验', { timeout: 120000 }, async () => {
    const ai = requireAgent();
    await openLoginPage();
    await ai.aiAction('清空当前登录页中的账号、手机号、邮箱和密码输入框，不请求验证码');
    await ensureNoHumanChallenge();
    await ai.aiAction('如果登录提交按钮可用则点击一次；如果按钮因空表单而不可用则不要操作其他控件');
    await ai.aiAssert(
      '仍停留在登录流程，且登录按钮不可用，或页面出现账号/手机号/邮箱/密码必填提示',
    );
  });

  it('TF-LOGIN-003 - 明显无效凭据登录校验', { timeout: 120000 }, async () => {
    const ai = requireAgent();
    await openLoginPage();
    await ai.aiAction(`在账号、手机号或邮箱输入框输入“${INVALID_USERNAME}”`);
    await ai.aiAction(`在密码输入框输入“${INVALID_PASSWORD}”`);
    await ensureNoHumanChallenge();
    await ai.aiTap('登录按钮或等价提交按钮');
    await ai.aiWaitFor('无效凭据错误提示已显示，或登录页明确拒绝提交', {
      timeoutMs: 12000,
      checkIntervalMs: 2000,
    });
    await ai.aiAssert(
      '未进入登录成功页面，仍显示登录入口，并出现凭据错误、账号不存在或格式不正确提示',
    );
  });

  it.skipIf(!HAS_TEST_CREDENTIALS)(
    'TF-LOGIN-004 - 专用测试账号有效登录',
    { timeout: 150000 },
    async () => {
      await launchAndStabilize();
      if (await loggedIn()) await logoutDedicatedTestUser();
      await openLoginPage();
      await performDedicatedUserLogin();
    },
  );

  it.skipIf(!HAS_TEST_CREDENTIALS)(
    'TF-CORE-001 - 登录后核心页面与主要导航只读冒烟',
    { timeout: 150000 },
    async () => {
      const ai = requireAgent();
      await ensureDedicatedUserLoggedIn();
      await ai.aiAssert(
        '登录后核心页面至少有一个可见列表、卡片、正文区域或主要导航，不是空白页、崩溃页或错误页',
      );
      await ai.aiAction('查看一个可见的主要标签或导航入口；仅浏览，不点击创建、发行、转账、支付、删除或最终提交');
      await ai.aiAction('返回主页或最初的核心页面，不提交任何业务数据');
      await ai.aiAssert('核心页面恢复正常，App 未崩溃，且未出现业务提交成功提示');
    },
  );

  it.skipIf(!HAS_TEST_CREDENTIALS)(
    'TF-LOGIN-005 - 专用测试账号退出登录',
    { timeout: 150000 },
    async () => {
      await ensureDedicatedUserLoggedIn();
      await logoutDedicatedTestUser();
      await requireAgent().aiAssert('当前处于未登录状态，登录/注册入口可见且用户私有资料已隐藏');
    },
  );
});
