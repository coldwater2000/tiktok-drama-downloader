# Firefox 浏览器支持设计

**日期**: 2026-07-28
**状态**: 已批准（用户确认 2026-07-28）
**关联项目**: tiktok-drama-downloader

## 1. 目标

为 TikTok 短剧下载器新增 Firefox 浏览器支持，与现有 Chrome 并存。用户在 GUI 中选择浏览器，默认 Chrome（向后兼容，老用户无感）。

## 2. 背景

当前程序仅支持 Chrome，Selenium + ChromeDriverManager 启动 Chrome，通过 CDP（Chrome DevTools Protocol）的 `Page.addScriptToEvaluateOnNewDocument` 注入持久的 fetch hook，捕获 TikTok 短剧集数列表 API 响应。

Firefox 不支持 CDP（使用 Marionette 协议），因此 hook 注入必须换一条路。这是整个改动的技术命门。

## 3. 架构：BrowserBackend 适配层

抽出一个抽象基类，统一浏览器相关接口，Chrome 和 Firefox 各实现一份。

```
BrowserBackend (抽象基类)
├── launch() → driver              启动浏览器，返回 webdriver 实例
├── resolve_profile() → (path,     解析 profile：返回 (路径, 是否用户主profile, cookies是否已复制)
│     is_user_profile, cookies_copied)
├── copy_cookies(dedicated_dir)     复制登录 cookies 到独立 profile → bool
├── is_running() → bool             检测目标浏览器进程是否在运行
├── build_options(path) → opts     构建浏览器启动参数
├── get_driver_path() → path       通过 driver manager 获取/下载 driver
└── inject_hook(driver)            注入 fetch hook（Chrome=CDP / Firefox=WebExtension）

ChromeBackend   ← 现有逻辑原样搬入，行为不变
FirefoxBackend  ← 新写
```

`DramaFetcher.find_drama()` 改为调用 `self.backend.xxx()`，不再直接 import Chrome 相关模块。GUI（`App` 类）新增浏览器选择下拉框，构造 `DramaFetcher` 时传入选定的 backend。

## 4. WebExtension 注入方案（Firefox 的命门）

### 4.1 为什么需要 WebExtension

Firefox 不支持 CDP。现有 fallback（`execute_script` + `refresh`）在 Chrome 上验证过不可靠——页面刷新后 hook 丢失，抓不到剧集。Firefox 必须用等价于 CDP 的"持久注入"机制。WebExtension 的 content script 在 `document_start` 阶段执行，是 Firefox 上最可靠的等价方案。

### 4.2 扩展结构

打包一个极简扩展，通过 Firefox profile 的 `extensions/` 目录自动加载（Firefox 对 profile 内的扩展免签名校验）。

```
extension/
├── manifest.json   声明 content_scripts
└── content.js      hook 注入逻辑
```

**`manifest.json`**:
```json
{
  "manifest_version": 2,
  "name": "TikTok Drama Hook",
  "version": "1.0",
  "content_scripts": [
    {
      "matches": ["*://*.tiktok.com/*"],
      "js": ["content.js"],
      "run_at": "document_start",
      "all_frames": false
    }
  ]
}
```

**`content.js` 关键逻辑**：
- content script 与页面脚本隔离，不能直接 `window.fetch` 被页面调用
- 必须创建一个 `<script>` 元素，`textContent` = hook 代码，插入到 `document.documentElement`
- 注入的 `<script>` 在**页面主上下文**执行，能 hook 住页面真正的 `window.fetch`，写 `window.__captured_bodies` / `window.__api_urls`
- 之后 Selenium 的 `execute_script("return window.__captured_bodies")` 在页面上下文执行，能直接读到——**与现有 Chrome 读取逻辑完全兼容**

### 4.3 hook 脚本复用

现有 `_fetch_hook_script()` 的 JS 内容（hook `fetch` + `XMLHttpRequest`，捕获 `/api/drama/episode/item_list/` 响应）基本原样复用，只是载体从 CDP 换成 `<script>` 注入。content.js 在 `document_start` 构造 `<script>` 元素并插入，确保在页面任何 fetch 调用之前完成 hook。

## 5. Cookies & Profile（Firefox）

### 5.1 Firefox cookies（比 Chrome 简单）

- Firefox 的 `cookies.sqlite` 在 profile 目录，`moz_cookies` 表**明文存储**（不像 Chrome 用 Keychain/DPAPI 加密）
- 复制 sqlite 文件到独立 profile 即可直接读取，无需解密
- 注意：Firefox 运行时 `cookies.sqlite` 被锁，复制需用 sqlite backup API 或提示关闭 Firefox

### 5.2 Firefox profile 路径

Firefox profile 路径不固定，需扫描 `profiles.ini` 找到默认 profile：
- Windows: `%APPDATA%\Mozilla\Firefox\profiles.ini`，profile 在 `%APPDATA%\Mozilla\Firefox\Profiles\*.default*`
- macOS: `~/Library/Application Support/Firefox/profiles.ini`，profile 在 `~/Library/Application Support/Firefox/Profiles/*.default*`

### 5.3 独立 profile

- 路径：`~/.tiktok-drama-downloader/firefox-data/`
- 结构与 Chrome 的 `chrome-data/` 对等
- Firefox 同时运行时不允许复用 profile（类似 Chrome 的 SingletonLock，Firefox 用 `lock` 文件）
- 浏览器运行时 → 用独立 profile + 复制 cookies

## 6. 构建打包

- PyInstaller：`--collect-all selenium` 已有；新增扩展文件 `--add-data "extension;extension"`（Windows 用 `;`，macOS 用 `:`）
- Firefox 不需要额外 collect（geckodriver 由 `GeckoDriverManager` 运行时下载，与 `ChromeDriverManager` 行为一致）
- 三处构建配置同步：`build.bat` / `build_mac.sh` / `.github/workflows/build.yml`

## 7. GUI 改动

- 新增浏览器选择下拉框（或单选按钮）：`Chrome` / `Firefox`
- 默认 `Chrome`（向后兼容）
- 选择 Firefox 但本机未安装 Firefox 时，启动时报明确错误：「未检测到 Firefox，请安装或改用 Chrome」
- Chrome 选中时显示 cookie 来源单选组（自动提取 / 使用 cookie 文件 + 文件选择框），详见 §10

## 8. 涉及文件

| 文件 | 改动类型 | 说明 |
|------|---------|------|
| `downloader.py` | 重构 + 新增 | 抽象 `BrowserBackend` + `ChromeBackend` + `FirefoxBackend` + `Downloader` 支持 cookie_file 模式 + GUI 加浏览器/cookie 来源选择 |
| `extension/manifest.json` | 新增 | WebExtension 清单 |
| `extension/content.js` | 新增 | hook 注入逻辑 |
| `requirements.txt` | 无需改 | webdriver_manager 已含 firefox 模块 |
| `build.bat` | 改 | 加 `--add-data "extension;extension"` |
| `build_mac.sh` | 改 | 加 `--add-data "extension:extension"` |
| `.github/workflows/build.yml` | 改 | 同步加 `--add-data`（按平台区分分隔符） |
| `README.md` / `README_CN.md` | 改 | 补 Firefox 使用说明 |

## 9. 风险与验证策略

### 9.1 实现前先做冒烟测试（优先级最高）

在全面铺开前，先做一次最小验证：用 Firefox 手动跑通 fetch hook 注入，确认能抓到剧集。这是整个 Firefox 支持可行性的前提。如果 Firefox headless 下 TikTok 根本不让抓，则 Firefox 支持无意义，需重新评估。

冒烟测试步骤：
1. 写最小的 `extension/` 扩展
2. 用 Firefox（headless）+ Selenium 启动，访问一个已知 TikTok 短剧链接
3. 验证 `window.__captured_bodies` 是否有 `/api/drama/episode/item_list/` 响应
4. 验证能解析出剧集列表

### 9.2 风险矩阵

| 风险 | 概率 | 应对 |
|------|------|------|
| Firefox profile 路径不固定 | 高 | 扫 `profiles.ini`，取 `Default=1` 的 profile |
| Firefox 运行时 cookies.sqlite 被锁 | 中 | 复制用 sqlite backup API 或提示关闭 Firefox |
| WebExtension 注入 `<script>` 时机 | 中 | `document_start` + 同步插入，保证在页面 fetch 之前 |
| Firefox headless 下 TikTok 反爬 | 高（未知） | 冒烟测试先行，不通过则调整策略 |
| 用户机器没装 Firefox | 低 | 启动时明确报错引导 |

## 10. Chrome Cookie 来源选项

### 10.1 需求

Chrome 模式下，新增 cookie 来源选项，二选一：

| 选项 | Selenium 抓剧集列表的登录态 | yt-dlp 下载参数 |
|------|----------------------------|-----------------|
| **自动提取**（默认，现状） | 复制 Chrome profile 的 SQLite cookies | `cookiesfrombrowser=("chrome",)` |
| **使用 cookie 文件** | 解析 cookies.txt，用 `driver.add_cookie()` 注入 | `cookiefile="<路径>"` |

选"使用 cookie 文件"时，用户通过文件选择框指定一个 Netscape 格式的 `cookies.txt`。

### 10.2 为什么 cookie 文件模式需要注入 Selenium

用户只提了 yt-dlp 参数的替换（`--cookies-from-browser chrome` → `-cookies cookies.txt`），但抓剧集列表这一步**也依赖登录态**——TikTok 的 `/api/drama/episode/item_list/` 需要 `sessionid` 等 cookie 才会返回数据。现状靠复制 Chrome SQLite cookies 实现。

改用 cookie 文件后，Chrome 用独立 profile（不含登录态），启动后需先把 cookies.txt 的内容注入到浏览器，否则抓不到剧集。所以 cookie 文件模式下：

- Chrome 启动用**独立 profile**（不复制 Chrome 的 SQLite cookies，因为登录态来自文件）
- 启动后先导航到 `https://www.tiktok.com/`
- 解析 Netscape cookies.txt，对 TikTok 域的 cookie 逐个 `driver.add_cookie()`
- 然后再访问短剧链接、注入 fetch hook 抓剧集列表

### 10.3 Netscape cookies.txt 解析

cookies.txt 是 Netscape 格式，每行一条 cookie，字段以 tab 分隔：
```
#Domain   IncludeSubdomain   Path   Secure   Expiry   Name   Value
.tiktok.com   TRUE   /   TRUE   1735689600   sessionid   xxx
```
解析逻辑简单（跳过 `#` 注释行 + 按 tab split）。yt-dlp 自身也能读这个格式（`cookiefile` 参数），无需额外转换。

### 10.4 Downloader 类改动

`Downloader.__init__` 现有签名：
```python
def __init__(self, log, proxy=None, cookies_from_browser="chrome"):
```

改为支持两种模式：
```python
def __init__(self, log, proxy=None,
             cookies_from_browser=None,   # 自动提取模式用，如 "chrome"
             cookie_file=None):           # cookie 文件模式用，如 "path/cookies.txt"
```

`_list_formats` / `_download_one` 里：
```python
if self.cookie_file:
    opts["cookiefile"] = self.cookie_file          # 等价 -cookies cookies.txt
elif self.cookies_from_browser:
    opts["cookiesfrombrowser"] = (self.cookies_from_browser,)  # 等价 --cookies-from-browser chrome
```

二者互斥：传了 cookie_file 就用文件，否则回退到浏览器提取。

### 10.5 GUI 改动（补充 §7）

Chrome 选中时，显示 cookie 来源单选组：
- 「自动从浏览器提取」（默认）
- 「使用 cookie 文件」+ 文件选择按钮

选 Firefox 时此选项隐藏（Firefox 的 cookie 注入走 §5 的 SQLite 复制，后续可扩展 cookie 文件支持）。

构造 `DramaFetcher` 和 `Downloader` 时，根据选择传递 `cookies_from_browser` 或 `cookie_file`。

### 10.6 Firefox 不支持 cookie 文件模式吗？

本 spec 只给 Chrome 加 cookie 文件选项（按用户要求）。Firefox 同样适用该模式（cookies.txt 是通用格式，`driver.add_cookie` 在 Firefox 也支持），但留作后续扩展，避免扩大本次改动范围。

## 11. 非目标（YAGNI）

- 不支持 Linux 专属打包（现仍只构建 Windows + macOS）
- 不支持 Edge / Safari 等其他浏览器
- 不做浏览器自动检测（用户手动选）
- 不做 Firefox cookies 的 Keychain 等价物（Firefox 本就明文，无需）
- 不做 Firefox 的 cookie 文件模式（仅 Chrome，Firefox 留作后续扩展）
