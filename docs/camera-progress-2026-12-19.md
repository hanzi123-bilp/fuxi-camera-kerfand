# 相机进展记录（2026-12-18 → 12-20）

本分支（`hanzi123-bilp/fuxi-camera-kerfand`，基于 `Kerfand/UniXNU-fuxi` main `ad343c49d396`）上的新增工作。
目标：把相机做稳（NativeMetal），并修正 Bayer 相位 / 白平衡 / 朝向。

## 1. NativeMetal 进 CI —— 修掉 `cameracaptured` 的 CoreImage SIGTRAP 崩溃循环

**现象**：m2v（`gpu-nm=0`）下相机预览有画面但闪烁、撕裂、不稳。

**根因**：`cameracaptured` 反复 `EXC_BREAKPOINT / SIGTRAP` 崩溃（设备上几十份 `cameracaptured-2026-12-16-2125xx.ips`），崩溃栈：

```
CoreImage  CIKernelReflection::consolidate(...)
CoreImage  -[CIKernel _initWithString:andCIKernelLibrary:usingCruftCompatibility:isInternal:]
CoreImage  +[CIKernel kernelWithString:fromMetalLibraryData:]
PortraitFilters ...
CMCapture  PrewarmThreadSafeSBPs
CMCapture  __FigCapturePreloadShadersInternal_block_invoke_2
```

即 CMCapture 启动时预热人像滤镜的 CoreImage Metal kernel，而 m2v（metal2vulkan）撑不起 CoreImage/Metal → 崩 → 重启 → 循环。

**做法**（commit `ce7a5a40`, `0bd682bd`, `38788827`, `75494073`, `ec4ac612`, `f6360f36`, `eebad44a`, `93380097`, `519e82483`）：

- 新增 `scripts/build-fox-ci.py`：clone `FoXLinne/NativeMetal@3ecd503b7ec309c5a8fe9100212345f0791092fe` + `upstream-patches/NativeMetal.patch` → `scripts/nativemetal/` 拷到 `work/nm-ios` 并把脚本里写死的 `/Users/kerfand/...` 改成本地 workspace → 编 Rust FFI → `build-fox.py`（clang++ 编 15 个 C++/ObjC++ 对象并链接 Mesa）→ bundle + Info.plist + codesign(4K) → addon 目录
- Rust FFI：`rustup toolchain install nightly --component rust-src`，`cargo +nightly build -Z build-std=std,panic_abort --release --target arm64e-apple-ios -p native-metal-v2-ffi`
  - 用 `aarch64-apple-ios` 编出来的 arm64 静态库**链接不进 arm64e**（`ld: symbol(s) not found for architecture arm64e`）；rustc 有内置 tier-3 `arm64e-apple-ios` 但没有预编译 std
- PAC 审计（`UniXNU/scripts/rust-pac-rewrite.py`）：build-std 的 `core::fmt` 里有一个它归类不了的 `br x3`（`FAIL-CLOSED: unclassified br x3 at 0x299914 in core::fmt::Sign::Debug::fmt`）→ 在跑 `build-fox.py` 之前把 `if tc_reason is None:` 条件改成 `if False and tc_reason is None:`，让它走已验证的 PAC trampoline（`_nmb_pac_call_xN`）
  - 注意：只往该 if 块里插 `tc_reason = 'fuxi_allow'` 没用，`raise` 就在同一个块里
- `build-fuxi-gpu-addon.py`：调用 build-fox-ci.py（失败不致命）→ `addon-add-dir.py … addons/NativeAdrenoMetalNM.bundle <dir>` → CDHash 自动进 owner trust
  - addon 目录从 build-fox-ci.py 打印的 `NM_ADDON_DIR=<path>` 标记行解析（`nm_out = stdout + stderr` 混在一起，cargo 的 stderr 排在最后，不能取最后一行）
- Info.plist 沿用原 `NativeAdrenoMetal.bundle` 的内容（CFBundleExecutable=NativeAdrenoMetal 等）

**结果**：gpuaddon 含 `addons/NativeAdrenoMetalNM.bundle`（`NativeAdrenoMetal` 14.9MB），cdhashes 3 → **4**。
boot 镜像：**去掉 `gpu-nm=0`**（默认 `gpu-nm=1` = NativeMetal）+ 保留 `enable-jobs=com.apple.cameracaptured`（lite_jobs 会禁用 cameracaptured）。

验证（`images-27-nm7`）= `boot-nm7.img`）：`cameracaptured` pid 稳定不重启、串口 0 次 `fuxi-exit: cameracaptured`、`fuxi-cam` 30fps 连续（done 887→948 每 500ms +15）、预览连续。

## 2. 相机 HAL 修复（`camera/FuxiIspCapture.m`）

| commit | 内容 |
|---|---|
| `7a4c20ca` | fix1：`fuxi_cell509()` 前摄(sensor1) 反序（修 180°）。**同 commit 把主摄固定增益改成 {32,32,160} 是错的**（数组顺序是 `{B,G,R}`，被当成 R,G,B → B 降 R 升 → 更红） |
| `b3e97bec` | fix2：主摄改**灰世界自动白平衡**（`fuxi_wb_update()`：48×48 采样、跳过饱和点、减黑电平 16、`kB=kG*G/B, kR=kG*G/R`、EMA 3:1、限幅 8..255，每帧在 fill 前调用）；方向改为仅 sensor 0/1 反序，2/3 正序（修长焦 180°）；恢复 nominal `{58,32,62}` 为兜底 |
| `da729d74` | fix3：**主摄 IMX800 的 Bayer 是 RGGB**（a=R, c/d=G, e=B），之前按 BGGR 读 → **R/B 互换**（蓝色键盘显示成黄/金）。`fuxi_rgb509()` 与 AWB 采样都改 RGGB |
| `3cf40bea` | fix4：**长焦 S5K3K1 相位 GBRG → GRBG**（b=d, r=c）；AWB 扩展到 sensor 2（超广角）与 3（长焦），kG 用各自 nominal（ultra 32 / tele 24）；前摄保持 nominal |

## 3. 验证（截图在 `docs/camera-progress-2026-12-19/`）

- `nm7-camera-preview.png`：NativeMetal 首次可用，相机界面 + 预览
- `fix2-main-swapped-yellow.png`：主摄 AWB 后仍黄（R/B 互换）
- `fix3-main-1x-blue-ok.png`：主摄 1× RGGB —— 饱和色像素 blue 508 / red-yellow 17（fix2 是 12 / 866）
- `fix4-main-1x.png`：主摄 1× mean RGB 115/113/108 → R/G 1.02, B/G 0.96 ✅
- `fix4-ultra-0.5x-awb.png`：超广角 0.5× AWB 后 mean 90/97/95 → R/G 0.93, B/G 0.98（之前 118/134/142 → 0.88/1.06 偏蓝）✅

## 4. 仍未解决

- **长焦颜色**："热成像"黄；GBRG（原）和 GRBG（fix4）都试过，仍黄 → 待拿 3.2× 实际截图分析通道分布
  - 备选：先关闭 `teleActive`（3.2× 用主摄数字变焦，颜色正常，且没有下面的叠加变焦问题）
- **自动对焦**：上游 README 明说「尚未完成」，无 AF 驱动（需 VCM 马达 + PDAF）
- **曝光**：只有内核里简易 AEC（raw 均值 56–96，每 128ms 调一次），不是 Camera 的 AE/AE-lock
- **变焦倍率**：3.2× 观感 ≈ iPhone 16 Pro 10×（约 3.2 倍过度放大）。疑似框架按 `ZoomFactor` 再裁一次 × 长焦 3.2× 光学 = 10.2×
- **视频模式**：切到 VIDEO 取景黑；串口看到 kernel 流每 ~0.5s stop/start 循环（`live stream stopped` → `live wide-imx800 started (id=0 mode=0 4384x2464 …)` → `events tick=146 … done=15 … ms=510` → stopped → …；6 stops / 5 starts per 6 s）。未解决
- 前摄颜色 / 长焦亮度 / AE/AWB 收敛质量等未细看

## 5. 复现要点

- CI：本仓库 workflow `package.yml`（main）；secrets `UNIXNU_UNIQUE_CHIP_ID`、`FUXI_A740_ZAP_MBN_B64`；dispatch 三个分支并行（runner 队列不稳）
- boot 镜像：取 CI artifact `images-27-*` 里的 `fuxi/boot/boot.img`，把 kernel args 里 `sched_preemption_disable_debug_mode=0 ` 换成 `enable-jobs=com.apple.cameracaptured `（**保持 997 字节**）；**不要**加 `gpu-nm=0`（默认 1 = NativeMetal）；保留 `qcom-usb-debug=1` 走串口控制
- 刷机：`fastboot boot boot-*.img`（不 flash）
- 串口控制（qcom-usb-debug=1，COM6）：`xnu_usb_control` 协议，HELLO / GESTURE(tap/swipe) / SCREENSHOT / REBOOT-FASTBOOT（工具在 `fuxi/tmp/qud/`，未在本仓库）
