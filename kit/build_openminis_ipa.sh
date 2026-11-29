#!/bin/bash
# ==============================================================================
# build_openminis_ipa.sh — 一条命令产出「禁用了 iCloud 同步」的未签名 IPA
#
# 适用：macOS（Apple Silicon 推荐）+ Xcode 26.x
#
# 用法：
#   chmod +x build_openminis_ipa.sh
#   ./build_openminis_ipa.sh                    # 全新拉源码 → 编译 → 出 IPA
#   ./build_openminis_ipa.sh --dir ~/OpenMinis  # 指定已 clone 的仓库目录
#   ./build_openminis_ipa.sh --reuse-deps       # 原生依赖已编过，跳过（省 40 分钟）
#   ./build_openminis_ipa.sh --skip-patch       # 不打补丁（原版，iCloud 会崩）
#
# 产物：./dist/Minis-unsigned.ipa
# 后续：用轻松签 / ESign / Sideloadly 在自己手机上签名安装
# ==============================================================================
set -euo pipefail

UPSTREAM="https://github.com/OpenMinis/OpenMinis.git"
DIR="$(pwd)/OpenMinis"
REUSE_DEPS=0
DO_PATCH=1
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PATCHER="$SCRIPT_DIR/patch_openminis_icloud.py"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dir)        DIR="$2"; shift 2 ;;
    --reuse-deps) REUSE_DEPS=1; shift ;;
    --skip-patch) DO_PATCH=0; shift ;;
    -h|--help)    sed -n '2,20p' "$0"; exit 0 ;;
    *) echo "未知参数：$1"; exit 1 ;;
  esac
done

say()  { printf "\n\033[1;36m==> %s\033[0m\n" "$*"; }
warn() { printf "\033[1;33m[!] %s\033[0m\n" "$*"; }
die()  { printf "\033[1;31m[x] %s\033[0m\n" "$*"; exit 1; }

# ---------------------------------------------------------------- 0. 环境检查
say "检查构建环境"
[[ "$(uname -s)" == "Darwin" ]] || die "这个脚本只能在 macOS 上跑。Windows/Linux 请用 build-ios-unsigned.yml（GitHub Actions 云编译）。"
command -v xcodebuild >/dev/null || die "找不到 xcodebuild，请先装 Xcode 并执行 sudo xcode-select -s /Applications/Xcode.app"
xcodebuild -version

SDK_VER="$(xcrun --sdk iphoneos --show-sdk-version)"
echo "iOS SDK: $SDK_VER"
# 项目目标 iOS 26.2；SDK 低于 26 会在编译期报 SDK 不匹配
if [[ "$(printf '%s\n26.0\n' "$SDK_VER" | sort -V | head -1)" != "26.0" ]]; then
  warn "iOS SDK 是 $SDK_VER，低于项目要求的 26.x。装 Xcode 26 再试，否则大概率编译失败。"
fi

MISSING=()
for pkg in ninja llvm libarchive pkg-config go python3; do
  command -v "$pkg" >/dev/null || MISSING+=("$pkg")
done
if [[ ${#MISSING[@]} -gt 0 ]]; then
  warn "缺少：${MISSING[*]}"
  echo "    执行：brew install ninja llvm libarchive pkg-config go python3 && pip3 install meson"
  exit 1
fi
command -v meson >/dev/null || die "缺少 meson：pip3 install meson"

say "下载 Metal 工具链（FFmpeg 的 metal 编译器是独立组件）"
xcodebuild -downloadComponent MetalToolchain 2>/dev/null || warn "MetalToolchain 下载失败，FFmpeg 会静默丢掉 yadif_videotoolbox（不影响运行）"

# ---------------------------------------------------------------- 1. 源码
if [[ -d "$DIR/.git" ]]; then
  say "复用已有仓库：$DIR"
  git -C "$DIR" submodule update --init --recursive
else
  say "克隆源码（含 iSH / proot 两个 submodule，约 60MB+）"
  git clone --recurse-submodules --depth 1 "$UPSTREAM" "$DIR"
fi

cd "$DIR"

# ---------------------------------------------------------------- 2. 打补丁
if [[ "$DO_PATCH" == "1" ]]; then
  say "打「禁用 iCloud 同步」补丁"
  [[ -f "$PATCHER" ]] || die "找不到 $PATCHER，请把它和本脚本放在同一目录"
  python3 "$PATCHER" "$DIR"

  plutil -lint src/ios/Minis.entitlements
  grep -q "selfSignNoICloud" src/ios/MinisApp.swift || die "补丁未生效：MinisApp.swift"
  echo "补丁校验通过"
else
  warn "跳过补丁：产物仍会因 CKContainer 无容器权限而闪退"
fi

# ---------------------------------------------------------------- 3. 构建期配置
say "补齐构建期配置模板"
cp -n src/ios/Configs/ProviderCustomization.xcconfig.example \
      src/ios/Configs/ProviderCustomization.xcconfig 2>/dev/null || true

# ---------------------------------------------------------------- 4. 原生依赖
build_deps() {
  say "编译 LAME（FFmpeg 依赖它，顺序不能换）"
  ./deps/build_lame.sh
  say "编译 FFmpeg"
  ./deps/build_ffmpeg.sh
  say "编译 iSH 内核"
  ./deps/build_ish.sh
  say "准备 Alpine rootfs"
  ./deps/prepare_alpine_rootfs.sh
  say "编译 rclone（备份用，需要 Go）"
  ./deps/build_rclone_ios.sh
}

if [[ "$REUSE_DEPS" == "1" ]] && [[ -f deps/resources/alpine-rootfs.zip ]] && [[ -d deps/frameworks ]]; then
  say "跳过原生依赖编译（--reuse-deps）"
else
  build_deps
fi

# ---------------------------------------------------------------- 5. 编译 App
say "编译 Minis（Release / 不签名）"
xcodebuild \
  -project src/ios/Minis.xcodeproj \
  -scheme Minis \
  -configuration Release \
  -destination 'generic/platform=iOS' \
  -derivedDataPath build \
  CODE_SIGNING_ALLOWED=NO \
  CODE_SIGNING_REQUIRED=NO \
  CODE_SIGN_IDENTITY="" \
  build 2>&1 | tee /tmp/minis-build.log | grep -E "(error:|warning: .*deprecated|BUILD SUCCEEDED|BUILD FAILED)" || true

grep -q "BUILD SUCCEEDED" /tmp/minis-build.log || {
  echo
  die "编译失败。完整日志：/tmp/minis-build.log
    只看错误：grep -n 'error:' /tmp/minis-build.log | head -30"
}

# ---------------------------------------------------------------- 6. 打包 IPA
say "打包未签名 IPA"
APP_PATH="$(find build/Build/Products/Release-iphoneos -maxdepth 1 -name '*.app' | head -1)"
[[ -n "$APP_PATH" ]] || die "没找到 .app，检查 build/Build/Products/Release-iphoneos"

OUT="$SCRIPT_DIR/dist"
rm -rf "$OUT" && mkdir -p "$OUT/Payload"
cp -R "$APP_PATH" "$OUT/Payload/"
# 清掉可能残留的签名，避免自签工具误判
rm -rf "$OUT/Payload/$(basename "$APP_PATH")/_CodeSignature" 2>/dev/null || true
( cd "$OUT" && zip -qry Minis-unsigned.ipa Payload )

say "完成"
echo "IPA : $OUT/Minis-unsigned.ipa"
echo "大小: $(du -h "$OUT/Minis-unsigned.ipa" | cut -f1)"
echo
echo "下一步：把 IPA 传到手机，用轻松签 / ESign / Sideloadly 签名安装。"
echo "签名时注意："
echo "  1. 不要勾任何 iCloud / CloudKit 能力（描述文件里没有，勾了反而崩）"
echo "  2. get-task-allow 保持不勾"
echo "  3. 装之前先彻底删除旧 App，装完重启一次手机"
