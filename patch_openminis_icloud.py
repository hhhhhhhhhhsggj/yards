#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
patch_openminis_icloud.py — 给 OpenMinis 源码打「禁用 iCloud 同步」补丁

问题
----
自签（企业签 / 共享证书 / 免费 Apple ID）时，描述文件里通常没有
`com.apple.developer.icloud-container-identifiers`。而 App 里有两处在启动链上
无条件构造 CloudKit 容器：

    CloudSyncEngine.swift:235    private lazy var container = CKContainer(identifier: "iCloud.com.openminis.app")
    ICloudSharedZoneTransport    self.container = CKContainer(identifier: "iCloud.com.openminis.app")

CloudKit 发现该容器不在 entitlements 里 → 进程 trap（EXC_BREAKPOINT / SIGTRAP），
表现就是点图标白屏一下直接回桌面。

本脚本改 4 个文件（改动都带 [selfsign] 注释，便于回退）：
  1. src/ios/Minis.entitlements                删掉 3 个 iCloud entitlement
  2. src/ios/MinisApp.swift                    启动时不再拉起同步引擎
  3. src/ios/Agent/Sync/CloudSyncEngine.swift  v1 引擎 start() 直接短路
  4. src/ios/Agent/Sync/V2/SyncV2Bootstrap.swift  v2 开关恒为 false

用法
----
    git clone --recurse-submodules https://github.com/OpenMinis/OpenMinis.git
    cd OpenMinis
    python3 patch_openminis_icloud.py .            # 打补丁（先做 .bak 备份）
    python3 patch_openminis_icloud.py . --check    # 只检查不改文件
    python3 patch_openminis_icloud.py . --revert   # 从 .bak 还原

幂等：重复执行不会重复插入。
"""

import argparse
import os
import re

MARK = "[selfsign]"

REL = {
    "ent": "src/ios/Minis.entitlements",
    "app": "src/ios/MinisApp.swift",
    "v1": "src/ios/Agent/Sync/CloudSyncEngine.swift",
    "v2": "src/ios/Agent/Sync/V2/SyncV2Bootstrap.swift",
}


def read(p):
    with open(p, "r", encoding="utf-8") as f:
        return f.read()


def write(p, t):
    with open(p, "w", encoding="utf-8") as f:
        f.write(t)


def backup(p):
    b = p + ".bak"
    if not os.path.exists(b):
        write(b, read(p))


def apply_edits(text, label, edits):
    """edits: [(anchor, snippet, 'after'|'before', desc)]；命中即跳过。"""
    for anchor, snippet, pos, desc in edits:
        if snippet in text or (desc in text):
            print(f"  = 已打过：{desc}")
            continue
        n = text.count(anchor)
        if n != 1:
            raise SystemExit(
                f"  ! 锚点出现 {n} 次（期望 1 次）：{desc}\n"
                f"    锚点：{anchor[:90]!r}\n"
                f"    可能上游代码改了，请按 README 手工改这一处。"
            )
        i = text.index(anchor)
        text = (text[: i + len(anchor)] + snippet + text[i + len(anchor):]) if pos == "after" \
            else (text[:i] + snippet + text[i:])
        print(f"  + {desc}")
    return text


# ---------------------------------------------------------------- 1. entitlements

ICLOUD_KEYS = [
    "com.apple.developer.icloud-container-identifiers",
    "com.apple.developer.icloud-services",
    "com.apple.developer.ubiquity-container-identifiers",
]


def patch_entitlements(text):
    hit = []
    for key in ICLOUD_KEYS:
        pat = re.compile(
            r"[ \t]*<key>" + re.escape(key) + r"</key>\s*"
            r"(?:<true\s*/>|<false\s*/>|<string>[^<]*</string>|<array>.*?</array>)\s*",
            re.S,
        )
        text, cnt = pat.subn("", text, count=1)
        if cnt:
            hit.append(key)
    print(f"  + 删除 entitlement：{', '.join(hit)}" if hit else "  = 已打过：entitlements 无 iCloud 键")
    return text


# ---------------------------------------------------------------- 2. MinisApp

def patch_app(text):
    return apply_edits(text, "MinisApp.swift", [
        (
            "    /// [T-ios-reboot-keychain-identity-rotation] The sync bootstrap, factored out\n",
            f"    /// {MARK} 自签包没有 iCloud 容器权限，启动期不拉起同步引擎。\n"
            f"    static let selfSignNoICloud = true\n\n",
            "before",
            "MinisApp 增加 selfSignNoICloud 开关",
        ),
        (
            "    private static func startSyncEngines() async {\n",
            f"        // {MARK} 自签构建：整条 iCloud 同步链在启动入口短路。\n"
            f"        // 本地会话、导出/导入、WebDAV 均不受影响。\n"
            f"        if Self.selfSignNoICloud {{ return }}\n",
            "after",
            "MinisApp.startSyncEngines() 短路",
        ),
    ])


# ---------------------------------------------------------------- 3. v1 引擎

def patch_v1(text):
    return apply_edits(text, "CloudSyncEngine.swift", [
        (
            "    private lazy var container = CKContainer(identifier: \"iCloud.com.openminis.app\")\n",
            f"\n    /// {MARK} 自签包严禁触碰 CloudKit 容器（无 entitlement 会 trap）。\n"
            f"    static let selfSignNoICloud = true\n\n",
            "after",
            "CloudSyncEngine 增加 selfSignNoICloud 开关",
        ),
        (
            "    func start() async {\n",
            f"        // {MARK} 自签构建：设置页误开开关也不会真的启动引擎。\n"
            f"        guard !Self.selfSignNoICloud else {{\n"
            f"            syncStatus = .disabled\n"
            f"            return\n"
            f"        }}\n",
            "after",
            "CloudSyncEngine.start() 短路",
        ),
    ])


# ---------------------------------------------------------------- 4. v2 引导

def patch_v2(text):
    return apply_edits(text, "SyncV2Bootstrap.swift", [
        (
            "enum SyncV2Bootstrap {\n",
            f"\n    /// {MARK} 自签包无 iCloud 容器权限，v2 永不启用。\n"
            f"    static let selfSignNoICloud = true\n",
            "after",
            "SyncV2Bootstrap 增加 selfSignNoICloud 开关",
        ),
        (
            "    static var isEnabled: Bool {\n",
            f"        // {MARK} 恒为关闭：启用后 bootstrap 会 new ICloudSharedZoneTransport()，\n"
            f"        // 它的 init 直接构造 CKContainer，正是闪退点。\n"
            f"        if Self.selfSignNoICloud {{ return false }}\n",
            "after",
            "SyncV2Bootstrap.isEnabled 恒为 false",
        ),
    ])


# ---------------------------------------------------------------- 回退

def revert(root):
    n = 0
    for rel in REL.values():
        p, b = os.path.join(root, rel), os.path.join(root, rel + ".bak")
        if os.path.exists(b):
            write(p, read(b))
            os.remove(b)
            print(f"  还原 {rel}")
            n += 1
    print("  没有 .bak 备份，无需还原" if not n else f"  共还原 {n} 个文件")


# ---------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser(description="给 OpenMinis 打自签用「禁用 iCloud」补丁")
    ap.add_argument("repo", nargs="?", default=".", help="OpenMinis 仓库根目录")
    ap.add_argument("--check", action="store_true", help="只检查，不写文件")
    ap.add_argument("--revert", action="store_true", help="从 .bak 还原")
    a = ap.parse_args()

    root = os.path.abspath(a.repo)
    print(f"仓库：{root}\n")

    if a.revert:
        revert(root)
        return

    missing = [r for r in REL.values() if not os.path.exists(os.path.join(root, r))]
    if missing:
        raise SystemExit(
            "找不到下列文件，请确认参数是 OpenMinis 仓库根目录：\n  " + "\n  ".join(missing)
        )

    steps = [
        ("entitlements", REL["ent"], lambda t: patch_entitlements(t)),
        ("MinisApp.swift", REL["app"], patch_app),
        ("CloudSyncEngine.swift (v1)", REL["v1"], patch_v1),
        ("SyncV2Bootstrap.swift (v2)", REL["v2"], patch_v2),
    ]

    for i, (name, rel, fn) in enumerate(steps, 1):
        path = os.path.join(root, rel)
        print(f"[{i}/{len(steps)}] {name}")
        old = read(path)
        new = fn(old)
        if new == old:
            continue
        if a.check:
            print("  (--check：未写入)")
        else:
            backup(path)
            write(path, new)

    print("\n完成。" + ("（--check 模式，未写文件）" if a.check else ""))
    if not a.check:
        print(
            "\n下一步：\n"
            "  1. 语法自检：plutil -lint src/ios/Minis.entitlements\n"
            "  2. 编译（需 macOS + Xcode 26.x）：open src/ios/Minis.xcodeproj\n"
            "  3. 签名时不要再勾任何 iCloud / CloudKit 能力\n"
            "  4. 装之前先彻底删除旧 App，装完重启一次手机\n"
            "  5. 想回到原版：python3 patch_openminis_icloud.py . --revert\n"
        )


if __name__ == "__main__":
    main()
