# TikTok 短剧下载器

[English](README.md)

一款桌面 GUI 工具，支持 Windows / macOS / Linux。粘贴 TikTok 短剧链接 + 集数表达式，自动下载整部剧到本地文件夹，文件以剧名命名。

## 功能特性

- 从任意单集链接自动识别整部短剧
- 可选择指定集数（`1-5`、`1,3,5`、`1-3,7,9-12`）或下载整部短剧
- 每集保存到以剧名命名的文件夹中
- 两步音频合并，修复 TikTok 的 hevc 无声视频问题
- **浏览器支持**：Firefox（默认）或 Chrome — 在界面中选择
- **Cookie 文件模式**（Chrome）：使用 Netscape 格式的 cookies.txt 文件，代替自动从浏览器提取
- 通过 Headless 浏览器拦截 API（TikTok 短剧集数列表接口需要浏览器生成的 X-Bogus 签名）
- 跨平台：通过 GitHub Actions 自动构建 Windows（.exe）和 macOS（.app）

## 环境要求

| 需求 | 用途 | Windows | macOS |
|------|------|---------|-------|
| Google Chrome **或** Firefox | 登录态 + API 签名 | https://google.com/chrome 或 https://mozilla.org/firefox | 同左 |
| ffmpeg / ffprobe | 音频合并 | https://www.gyan.dev/ffmpeg/builds/（将 `bin\` 加入 PATH） | `brew install ffmpeg` |
| 网络 | 下载 | - | - |

中国大陆用户需要本地代理 `127.0.0.1:7890`（ClashX 默认端口）。其他地区可留空代理设置。

## 快速开始

### 方式一：源码运行（任意系统）

```bash
git clone https://github.com/coldwater2000/tiktok-drama-downloader.git
cd tiktok-drama-downloader
python -m pip install -r requirements.txt
python downloader.py
```

### 方式二：本地构建独立应用

**Windows** — 双击 `build.bat`：
- 生成 `dist\TikTokDramaDownloader.exe`（单文件约 120MB）

**macOS** — 运行 `build_mac.sh`：
```bash
chmod +x build_mac.sh
./build_mac.sh
```
- 生成 `dist/TikTokDramaDownloader.app` + `dist/TikTokDramaDownloader-macos.zip`

### 方式三：通过 GitHub Actions 自动构建（无需本地环境）

项目内置 `.github/workflows/build.yml` 工作流，推送代码即可在云端自动构建 Windows 和 macOS 双平台。

**触发方式：**

| 触发方式 | 执行动作 |
|---------|---------|
| 推送到 `main` 分支 | 构建三个目标 → 上传为可下载的 **artifacts**（保留 30 天） |
| 推送 tag（如 `v1.0.0`） | 构建三个目标 → 创建**草稿版 GitHub Release**，自动附上所有产物 |
| 手动触发：Actions 标签页 → "Run workflow" | 同推送到 main |

**下载构建产物：**

1. 进入仓库的 **Actions** 标签页 → 点击最新一次运行 → 滚动到底部 **Artifacts**：
   - `TikTokDramaDownloader-windows` — Windows .exe
   - `TikTokDramaDownloader-macos-arm` — macOS Apple Silicon（M1/M2/M3/M4）
   - `TikTokDramaDownloader-macos-intel` — macOS Intel（x86_64）

   Release 版本：进入 **Releases** 页面 → 找到对应草稿 → 检查文件齐全后点击发布。

**发布新版本：**

```bash
git tag v1.1.0
git push origin v1.1.0
```

GitHub Actions 会自动构建三个平台并创建草稿 Release，审核后发布即可。

## 构建体积说明

PyInstaller 的 `--onefile` 模式将 Python 解释器和所有依赖打包成单个文件，启动时会解压到临时目录（约 3 秒延迟）。预期体积：Windows 100-150MB / macOS 80-120MB。如需更快的启动速度，可去掉 `--onefile` 改为多文件构建。

## 使用流程

### 浏览器选择

1. **Firefox**（默认）：自动使用 Firefox 的 TikTok 登录态，需要安装 Firefox。
   - Firefox 暂不支持 cookie 文件模式。

2. **Chrome**：自动使用你 Chrome 的 TikTok 登录态
   - **自动提取**：从 Chrome profile 读取 cookies（默认，推荐）
   - **使用 cookie 文件**：提供一个 `cookies.txt`（Netscape 格式）文件 — yt-dlp 和 Selenium 都使用它

### 步骤

1. 打开 Chrome 或 Firefox，登录 TikTok（登录态会共享给本工具）
2. 运行 `TikTokDramaDownloader.exe`（Windows）或 `TikTokDramaDownloader.app`（macOS）
3. 默认选择 Firefox 和下载整部短剧；如有需要，可在界面中修改
4. 只需输入短剧 ID，或粘贴完整短剧链接：
   ```
   xxxxxxxxxxxxxxxxxxxxxxxx
   ```
   同时兼容：
   ```
   https://www.tiktok.com/shortdrama/episode/xxxxxxxxxxxxxxxxxxxxxxxx/1
   ```
4. 选择**指定集数**或**整部短剧**。指定集数时可填写：
   - `1-5` — 下载第 1 到第 5 集
   - `1,3,5` — 下载第 1、3、5 集
   - `1-3,7,9-12` — 混合范围和单集
5. 如果在中国大陆，代理保持 `http://127.0.0.1:7890`；其他地区留空
6. 选择输出文件夹
7. 点击 **下载**，会自动创建以剧名命名的文件夹，每集保存为一个 MP4

## 工作原理

```
GUI -> Selenium 启动 Chrome（复用 Chrome 的 TikTok 登录态）
     -> 访问短剧链接
     -> 读取页面内嵌的 dramaInfo JSON，获取 dramaID 和剧名
     -> 重新加载页面，通过 fetch/XHR hook 拦截 /api/drama/episode/item_list/ 响应
     -> 解析所有集数的视频 ID 和时长

然后对每个选中的集数：
     yt-dlp -J（获取格式列表 JSON）
     选择最高分辨率的无水印格式
     下载视频
     ffprobe 检测 -> 无音频？额外下载 h264 变体，用 ffmpeg 合并音轨

最终输出 -> <输出目录>/<剧名>/<集数>.mp4
```

## Headless Chrome 说明

本工具以 `--headless=new` 模式启动 Chrome，仍会复用你的 Chrome 配置（cookies、登录态）。首次运行前，**请关闭所有 Chrome 窗口**，避免 Selenium 启动的 Chrome 与你的 Chrome 在 profile 锁上冲突。

如果 Headless 模式遇到问题（某些 TikTok 变体会拦截 Headless），可将 `downloader.py` 中的 `headless: bool = True` 改为 `False`，以可见 Chrome 窗口运行。

## 常见问题

| 症状 | 解决方案 |
|------|---------|
| "无法从页面提取 dramaID" | 在 Chrome 中登录 TikTok（需要登录态），然后重试 |
| "No episodes captured" | 某些 TikTok 变体会拦截 Headless。将代码中 `headless=False` |
| Firefox 提示 `proxyConnectFailure` | 清空 downloader 的 Proxy 栏以禁用已保存的代理，或启动代理服务并确认端口正确 |
| 所有下载都报认证错误 | Chrome cookies 过期 — 重新登录并关闭所有 Chrome 窗口 |
| 找不到 `ffmpeg` / `ffprobe` | 安装 ffmpeg（Windows: 加入 PATH / macOS: `brew install ffmpeg`） |
| Firefox 启动时提示 GitHub API 速率限制 | 等 GitHub 限流重置后重试，或安装 `geckodriver` 并将其加入 `PATH`。Firefox 版本不变时，驱动缓存会保留一年。 |
| `.exe` / `.app` 启动慢 | 正常现象 — `--onefile` 每次启动都会解压到临时目录。去掉 `--onefile` 可秒开 |
| 首次启动下载 ChromeDriver 失败 | 首次运行需要联网。下载后会缓存。也可直接用 Python 源码运行 |
| macOS 提示 "TikTokDramaDownloader.app 已损坏" | 这是 Gatekeeper 隔离策略。运行：`xattr -cr /path/to/TikTokDramaDownloader.app` |
| macOS 提示 "未识别的开发者" | 右键点击 .app → **打开** → **仍要打开**。或用上述 `xattr -cr` 命令 |

## 项目结构

```
tiktok-drama-downloader/
+-- downloader.py          主 GUI 脚本（跨平台）
+-- requirements.txt       Python 依赖
+-- extension/             Firefox WebExtension（manifest.json + content.js）
+-- tests/                 单元测试（cookie 解析器）
+-- build.bat              Windows .exe 构建脚本（PyInstaller）
+-- build_mac.sh           macOS .app 构建脚本（PyInstaller）
+-- .github/workflows/
|   +-- build.yml          GitHub Actions：自动构建 Windows + macOS（Intel & ARM）
+-- README.md              英文说明
+-- README_CN.md           中文说明（本文件）
```

## 法律声明

仅下载你有权下载的内容。TikTok 短剧受版权保护，请尊重创作者权益。
