// vitest.config.ts —— Midscene Android 测试配置

import { defineConfig } from 'vitest/config';
import path from 'path';

export default defineConfig({
  test: {
    // 测试超时：AI 操作比传统自动化慢，建议 60-120s
    testTimeout: 90000,

    // hook 超时：beforeAll/afterAll 给设备连接预留时间
    hookTimeout: 30000,

    // 重试次数：AI 存在偶发判断偏差，建议重试 1 次
    retry: 1,

    // 并行：多设备时可开启
    // pool: 'forks',
    // fileParallelism: true,
    // maxConcurrency: 3,

    // 报告
    reporters: ['default', 'json'],
    outputFile: {
      json: './output/test-results.json',
    },

    // 全局 setup/teardown（可选）
    // globalSetup: './tests/global-setup.ts',
    // globalTeardown: './tests/global-teardown.ts',

    // 环境变量传递给测试
    env: {
      MIDSCENE_MODEL_NAME: process.env.MIDSCENE_MODEL_NAME || 'gpt-4o',
      MIDSCENE_ANDROID_DEVICE_ID: process.env.MIDSCENE_ANDROID_DEVICE_ID || '',
    },
  },

  // 路径别名
  resolve: {
    alias: {
      '@': path.resolve(__dirname, './tests'),
      '@utils': path.resolve(__dirname, './utils'),
    },
  },
});
