// utils/reporter.ts —— 增强测试报告生成器
// 读取 vitest JSON 输出 + Midscene dump，生成 Markdown 摘要

import fs from 'fs';
import path from 'path';

// ─── 类型定义 ───────────────────────────────────────

interface VitestResult {
  numTotalTests: number;
  numPassedTests: number;
  numFailedTests: number;
  numPendingTests: number;
  testResults: VitestSuite[];
  startTime: number;
  endTime?: number;
}

interface VitestSuite {
  name: string;
  assertionResults: VitestCase[];
  startTime: number;
  endTime: number;
  status: 'passed' | 'failed';
}

interface VitestCase {
  ancestorTitles: string[];
  title: string;
  status: 'passed' | 'failed' | 'pending';
  duration: number;
  failureMessages: string[];
}

interface TestSummary {
  total: number;
  passed: number;
  failed: number;
  skipped: number;
  duration: number;
  generatedAt: string;
  model: string;
  cases: CaseResult[];
}

interface CaseResult {
  id: string;
  module: string;
  title: string;
  status: 'passed' | 'failed' | 'skipped';
  duration: number;
  error?: string;
}

// ─── 从 vitest JSON 解析 ─────────────────────────────

export function parseVitestJSON(jsonPath: string): TestSummary | null {
  if (!fs.existsSync(jsonPath)) {
    console.error(`[reporter] 文件不存在: ${jsonPath}`);
    return null;
  }

  const raw = JSON.parse(fs.readFileSync(jsonPath, 'utf-8')) as VitestResult;

  const summary: TestSummary = {
    total: raw.numTotalTests,
    passed: raw.numPassedTests,
    failed: raw.numFailedTests,
    skipped: raw.numPendingTests,
    duration: (raw.endTime || Date.now()) - raw.startTime,
    generatedAt: new Date().toISOString(),
    model: process.env.MIDSCENE_MODEL_NAME || 'gpt-4o',
    cases: [],
  };

  for (const suite of raw.testResults) {
    for (const tc of suite.assertionResults) {
      const caseId = tc.ancestorTitles.length > 0
        ? `${tc.ancestorTitles.join(' › ')} › ${tc.title}`
        : tc.title;

      summary.cases.push({
        id: caseId,
        module: suite.name,
        title: tc.title,
        status: tc.status === 'pending' ? 'skipped' : tc.status,
        duration: tc.duration,
        error: tc.failureMessages?.join('\n'),
      });
    }
  }

  return summary;
}

// ─── 生成 Markdown 报告 ──────────────────────────────

export function generateMarkdownReport(
  summary: TestSummary,
  outputPath: string
): void {
  const passRate =
    summary.total > 0
      ? ((summary.passed / summary.total) * 100).toFixed(1)
      : '0.0';
  const durationSec = (summary.duration / 1000).toFixed(1);

  let md = '';
  md += `# 🤖 Android 自动化测试报告\n\n`;
  md += `| 属性 | 值 |\n`;
  md += `|------|-----|\n`;
  md += `| 生成时间 | ${summary.generatedAt} |\n`;
  md += `| AI 模型 | ${summary.model} |\n`;
  md += `| 总耗时 | ${durationSec}s |\n\n`;

  md += `---\n\n`;
  md += `## 📊 测试概览\n\n`;
  md += `| 指标 | 数值 | 占比 |\n`;
  md += `|------|------|------|\n`;
  md += `| ✅ 通过 | ${summary.passed} | ${passRate}% |\n`;
  md += `| ❌ 失败 | ${summary.failed} | ${summary.total > 0 ? ((summary.failed / summary.total) * 100).toFixed(1) : 0}% |\n`;
  md += `| ⏭️ 跳过 | ${summary.skipped} | ${summary.total > 0 ? ((summary.skipped / summary.total) * 100).toFixed(1) : 0}% |\n`;
  md += `| 📝 总计 | ${summary.total} | 100% |\n\n`;

  // 通过率可视化进度条
  const barLen = 20;
  const filled = Math.round((summary.passed / Math.max(summary.total, 1)) * barLen);
  const bar = '█'.repeat(filled) + '░'.repeat(barLen - filled);
  md += `\`${bar}\` ${passRate}%\n\n`;

  md += `---\n\n`;
  md += `## 📋 用例详情\n\n`;
  md += `| 模块 | 用例 | 状态 | 耗时 |\n`;
  md += `|------|------|------|------|\n`;

  for (const c of summary.cases) {
    const emoji =
      c.status === 'passed' ? '✅' : c.status === 'failed' ? '❌' : '⏭️';
    md += `| ${c.module} | ${c.title} | ${emoji} ${c.status} | ${(c.duration / 1000).toFixed(1)}s |\n`;
  }

  // 失败用例详情
  const failedCases = summary.cases.filter((c) => c.status === 'failed');
  if (failedCases.length > 0) {
    md += `\n---\n\n`;
    md += `## 🔴 失败用例详情\n\n`;

    for (let i = 0; i < failedCases.length; i++) {
      const c = failedCases[i];
      md += `### ${i + 1}. ${c.module} — ${c.title}\n\n`;
      md += `**错误信息：**\n\n`;
      md += `\`\`\`\n${c.error?.substring(0, 500) || '无详细信息'}\n\`\`\`\n\n`;

      // 引用 Midscene 报告中的截图
      md += `📸 详细截图请查看 Midscene HTML 报告\n\n`;
    }
  }

  md += `---\n\n`;
  md += `## 📎 附件\n\n`;
  md += `- [Midscene 可视化报告](./midscene_run/report/android-test-report.html)\n`;
  md += `- [测试用例定义](./test-cases.yaml)\n`;
  md += `- [执行日志](./midscene_run/log/)\n\n`;

  md += `> 🤖 报告由 Midscene.js + Vitest 自动生成\n`;

  fs.writeFileSync(outputPath, md, 'utf-8');
  console.log(`[reporter] Markdown 报告已生成：${outputPath}`);
}

// ─── 命令行入口 ──────────────────────────────────────

if (require.main === module) {
  const args = process.argv.slice(2);
  const inputJson = args[0] || './output/test-results.json';
  const outputMd = args[1] || './output/test-summary.md';

  console.log(`[reporter] 读取 ${inputJson}...`);
  const summary = parseVitestJSON(inputJson);

  if (!summary) {
    console.error('[reporter] 无法解析测试结果');
    process.exit(1);
  }

  generateMarkdownReport(summary, outputMd);
  console.log(`[reporter] ✅ 完成`);
}
