#!/usr/bin/env bash
# install.sh —— 一键安装 Midscene Android 测试环境
set -euo pipefail

SKILL_DIR="$(cd "$(dirname "$0")/.." && pwd)"
PROJECT_DIR="${1:-$PWD}"

echo "========================================="
echo " Midscene Android 测试环境安装"
echo "========================================="
echo "安装目录: $PROJECT_DIR"
echo ""

# 检查 Node.js
if ! command -v node &>/dev/null; then
  echo "❌ 未找到 Node.js，请先安装 Node.js ≥ 18"
  exit 1
fi

NODE_VERSION=$(node -v | sed 's/v//' | cut -d. -f1)
if [ "$NODE_VERSION" -lt 18 ]; then
  echo "❌ Node.js 版本过低：$(node -v)，需要 ≥ 18"
  exit 1
fi
echo "✅ Node.js $(node -v)"

# 检查 ADB
if ! command -v adb &>/dev/null; then
  echo "❌ 未找到 adb，请先安装 Android SDK Platform Tools"
  exit 1
fi
echo "✅ adb $(adb --version 2>/dev/null | head -1)"

# 检查设备连接
DEVICE_COUNT=$(adb devices | grep -v "List" | grep -c "device$" || true)
if [ "$DEVICE_COUNT" -eq 0 ]; then
  echo "⚠️  未检测到已连接的 Android 设备"
  echo "   请通过 USB 连接设备或启动模拟器，并确保 adb devices 能看到设备"
else
  echo "✅ 已连接 $DEVICE_COUNT 台设备"
fi

# 创建项目目录
mkdir -p "$PROJECT_DIR/tests" "$PROJECT_DIR/output" "$PROJECT_DIR/utils"

# 初始化 package.json
if [ ! -f "$PROJECT_DIR/package.json" ]; then
  echo "📦 初始化 package.json..."
  cd "$PROJECT_DIR"
  npm init -y > /dev/null 2>&1
fi

# 安装依赖
echo "📥 安装依赖..."
cd "$PROJECT_DIR"
npm install --save \
  @midscene/android \
  @midscene/core \
  vitest \
  typescript \
  tsx \
  @types/node \
  2>&1 | tail -5

# 复制模板文件
echo "📋 复制模板..."
cp -n "$SKILL_DIR/templates/helpers.ts" "$PROJECT_DIR/tests/" 2>/dev/null || true
cp -n "$SKILL_DIR/templates/vitest.config.ts" "$PROJECT_DIR/" 2>/dev/null || true
cp -n "$SKILL_DIR/templates/midscene.config.ts" "$PROJECT_DIR/" 2>/dev/null || true
cp -n "$SKILL_DIR/templates/test-cases-template.yaml" "$PROJECT_DIR/test-cases.yaml" 2>/dev/null || true

# 生成 tsconfig.json
if [ ! -f "$PROJECT_DIR/tsconfig.json" ]; then
  cat > "$PROJECT_DIR/tsconfig.json" << 'EOF'
{
  "compilerOptions": {
    "target": "ES2022",
    "module": "ESNext",
    "moduleResolution": "bundler",
    "esModuleInterop": true,
    "strict": true,
    "skipLibCheck": true,
    "outDir": "./dist",
    "rootDir": ".",
    "resolveJsonModule": true
  },
  "include": ["tests/**/*.ts", "utils/**/*.ts"]
}
EOF
fi

echo ""
echo "========================================="
echo " ✅ 安装完成！"
echo "========================================="
echo ""
echo "下一步："
echo "  1. 设置 API Key： export MIDSCENE_MODEL_API_KEY='sk-xxx'"
echo "  2. 编辑用例：     vim test-cases.yaml"
echo "  3. 运行测试：     npx vitest run"
echo ""
