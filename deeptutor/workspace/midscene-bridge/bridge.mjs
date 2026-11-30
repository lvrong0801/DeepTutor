// DeepTutor midscene 桥:@midscene/web PlaywrightAgent 驱动
// 用法: node bridge.mjs <act|assert> --url <url> --task <自然语言> [--screenshot <path>] [--headed]
// 约定: 进程输出最后一行必须是单行 JSON { success, mode, result | error },宿主(midscene_service)解析它。
// 模型凭证由宿主注入 OPENAI_API_KEY / OPENAI_BASE_URL / MIDSCENE_MODEL_NAME(@midscene 自身读取)。
import { chromium } from 'playwright';
import { PlaywrightAgent } from '@midscene/web/playwright';

function opt(name) {
  const i = process.argv.indexOf(name);
  return i > 0 && i + 1 < process.argv.length ? process.argv[i + 1] : undefined;
}

const mode = process.argv[2];
const url = opt('--url');
const task = opt('--task');
const shot = opt('--screenshot');
const headed = process.argv.includes('--headed');

const emit = (payload) => console.log(JSON.stringify(payload));

if (!['act', 'assert'].includes(mode)) {
  emit({ success: false, error: `不支持的 mode: ${mode}(仅 act/assert)` });
  process.exit(1);
}
if (!url || !task) {
  emit({ success: false, error: '缺 --url 或 --task' });
  process.exit(1);
}

let browser;
try {
  browser = await chromium.launch({ headless: !headed });
  const page = await browser.newPage();
  await page.goto(url, { waitUntil: 'domcontentloaded', timeout: 60000 });
  const agent = new PlaywrightAgent(page);

  let result;
  if (mode === 'act') {
    result = await agent.aiAction(task);
  } else {
    try {
      result = await agent.aiAssert(task);
    } catch (e) {
      // aiAssert 断言失败会抛错,按取证的语义写成结构化失败而不是进程级失败
      result = { pass: false, thought: String((e && e.message) || e) };
    }
  }
  if (shot) {
    try {
      await page.screenshot({ path: shot, fullPage: true });
    } catch (e) {
      // 截图失败不掩盖主结果
    }
  }
  await browser.close();
  emit({ success: true, mode, result: result ?? null });
} catch (e) {
  try { if (browser) await browser.close(); } catch (_) {}
  emit({ success: false, mode, error: String((e && e.message) || e) });
  process.exit(1);
}
