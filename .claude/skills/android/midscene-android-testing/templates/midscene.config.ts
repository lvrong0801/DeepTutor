// midscene.config.ts —— Midscene 全局配置

export default {
  // ═══ AI 模型配置 ═══
  aiConfig: {
    openai: {
      apiKey: process.env.MIDSCENE_MODEL_API_KEY || '',
      baseURL:
        process.env.MIDSCENE_MODEL_BASE_URL || 'https://api.openai.com/v1',
      model: process.env.MIDSCENE_MODEL_NAME || 'gpt-4o',
    },
    // 也可使用其他兼容接口：
    // azure: { ... },
    // anthropic: { ... },
  },

  // ═══ 报告配置 ═══
  // 是否生成 HTML 报告
  generateReport: true,
  // 是否额外 dump JSON（含每步详情，用于后处理）
  persistExecutionDump: true,
  // 报告文件名前缀
  reportFileName: 'android-test-report',
  // 报告输出格式：single-html（默认）或 separate-files
  // outputFormat: 'single-html',

  // ═══ 执行配置 ═══
  // 每次操作后的等待时间（毫秒），让 UI 稳定
  waitAfterAction: 500,
  // aiAct 最大重新规划次数
  replanningCycleLimit: 20,
  // 操作超时（毫秒）
  actionTimeout: 30000,

  // ═══ 缓存配置 ═══
  // 是否启用 AI 规划缓存（开发阶段建议开启，CI 阶段建议关闭）
  // cache: true,
  // cacheId: 'android-tests',

  // ═══ 日志配置 ═══
  // logLevel: 'info', // 'debug' | 'info' | 'warn' | 'error'

  // ═══ 截图配置 ═══
  // 截图质量 (1-100)
  // screenshotQuality: 80,
};
