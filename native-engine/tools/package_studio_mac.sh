#!/usr/bin/env bash
# 把 AI Game Studio（egui 桌面端）+ 引擎 打包成 macOS .app + .dmg
# 双击 Studio.app → 说一句话生成游戏 → 点「试玩」直接开原生游戏窗口。
# 用法: bash tools/package_studio_mac.sh
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

NAME="AI Game Studio"
APPNAME="AIGameStudio"
BUNDLE_ID="com.aiengine.studio"
APP="$ROOT/dist/${APPNAME}.app"
DMG="$ROOT/dist/${APPNAME}.dmg"
VERSION="0.0.1"

echo "==> 1/5 编译 release (studio + engine + agxc)"
cargo build --release -p studio -p agxc
cargo build --release --bin native-engine

echo "==> 2/5 创建 app bundle"
# 旧产物移到时间戳备份目录，不删除——既能回滚，也不撞批量删除的安全拦截
if [ -e "$APP" ] || [ -e "$DMG" ]; then
  BACKUP="$ROOT/dist/_backup_$(date +%Y%m%d_%H%M%S)"
  mkdir -p "$BACKUP"
  [ -e "$APP" ] && mv "$APP" "$BACKUP/"
  [ -e "$DMG" ] && mv "$DMG" "$BACKUP/"
  echo "  旧产物备份到 $BACKUP"
fi
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources/bin"

cp "$ROOT/target/release/studio"        "$APP/Contents/MacOS/studio"
cp "$ROOT/target/release/native-engine" "$APP/Contents/Resources/bin/native-engine"
cp "$ROOT/target/release/agxc"          "$APP/Contents/Resources/bin/agxc"

echo "==> 3/5 复制资源（场景/音效/模型/游戏模板）"
[ -d "$ROOT/scenes" ]  && cp -R "$ROOT/scenes"  "$APP/Contents/Resources/"
[ -d "$ROOT/assets" ]  && cp -R "$ROOT/assets"  "$APP/Contents/Resources/"
[ -d "$ROOT/games" ]   && cp -R "$ROOT/games"   "$APP/Contents/Resources/"

cat > "$APP/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
	<key>CFBundleExecutable</key><string>studio</string>
	<key>CFBundleIdentifier</key><string>${BUNDLE_ID}</string>
	<key>CFBundleName</key><string>${NAME}</string>
	<key>CFBundleDisplayName</key><string>${NAME}</string>
	<key>CFBundleVersion</key><string>${VERSION}</string>
	<key>CFBundleShortVersionString</key><string>${VERSION}</string>
	<key>CFBundlePackageType</key><string>APPL</string>
	<key>LSMinimumSystemVersion</key><string>11.0</string>
	<key>NSHighResolutionCapable</key><true/>
</dict>
</plist>
EOF

echo "==> 4/5 ad-hoc 签名"
codesign --force --deep --sign - "$APP" 2>/dev/null || echo "  (签名跳过)"

echo "==> 5/5 生成 dmg"
hdiutil create -volname "$NAME" -srcfolder "$APP" -ov -format UDZO "$DMG" >/dev/null

echo "完成:"
echo "  app: $APP"
echo "  dmg: $DMG ($(du -h "$DMG" | cut -f1))"
echo ""
echo "使用：双击 Studio → 填 API 配置（或演示模式）→ 说游戏需求 → 编译/VM/预览 → 试玩"
echo "生成的 .agx 在 ~/Library/Application Support/AI Game Studio/work/"
