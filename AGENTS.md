# capture-mcp：给 AI agent 的安装、接入与使用指南

本包是一个 MCP server（stdio）。它从 USB HDMI 采集卡读取画面（采集卡在系统里被识别成摄像头），采集卡接的是另一台电脑的 HDMI 输出。多模态模型通过它查看那台电脑的屏幕；只读，不能控制键鼠。

按下面的步骤做，每一步都有验证方法。面向人类的介绍见 `README.md`。

## 0. 工具一览

| 工具 | 作用 | 关键参数 |
|---|---|---|
| `screenshot` | 整屏截图，叠加 A1..H5 网格 | `detail`: low/normal/high，`grid`: true/false |
| `zoom` | 放大局部读小字（不画网格） | `region`，`detail`（默认 high） |
| `wait_for_change` | 等画面/区域变化再返回 | `timeout_s`(1-60)，`region`，`threshold`，`return_image` |
| `read_screen` | OCR 读屏，返回带排版的文字，不返回图片（需安装 OCR） | `region`，`changes_only` |
| `list_devices` | 列出视频设备、类型猜测、信号状态、当前设备 | `preview`（true 时附缩略图拼图） |
| `select_device` | 切换设备并记住；`"auto"` 恢复自动选择 | `device`（序号/名称片段/auto），`remember` |

- `region` 写法：`"C3"`、`"B2:D4"`、`"100,200,500,600"`（0–1000 归一化）、`""`=整屏。
- 纯文字模式（`CAPTURE_TEXT_ONLY=1`）下不注册 `screenshot` 和 `zoom`，`wait_for_change` 改为等待文字变化并返回变化的行。

## 1. 安装

前提：Python 3.10 或更高版本。

**方式 A：克隆仓库或解压源码包后运行安装脚本（推荐）**

```powershell
# Windows（-Ocr 安装 read_screen；模型不支持图片时用 -TextOnly 代替 -Ocr）
powershell -ExecutionPolicy Bypass -File .\install.ps1 -Ocr
```

```sh
# Linux / macOS（--ocr 安装 read_screen；模型不支持图片时用 --text-only）
sh ./install.sh --ocr
```

源码压缩包（如 `capture_mcp-0.1.5.tar.gz`）先解压再运行脚本：

```sh
tar -xzf capture_mcp-0.1.5.tar.gz && cd capture_mcp-0.1.5
```

- 安装位置：venv 默认建在 `~/.capture-mcp/venv`。
- 脚本做的事：安装依赖，检查导入，列出视频设备，装了 OCR 时运行 `--ocr-test`，最后把客户端配置写进同目录的 `mcp-config.json`。
- 不加 `-Ocr` / `--ocr` 时不会安装 OCR，客户端里没有 `read_screen`。

**方式 B：用 pip 安装（GitHub 或本地目录）**

```sh
git clone https://github.com/rtyfghvbnlndl/capture-mcp
python -m venv ~/.capture-mcp/venv
~/.capture-mcp/venv/bin/python -m pip install "capture-mcp[enum,ocr] @ git+https://github.com/rtyfghvbnlndl/capture-mcp"
```

或从本地目录安装：`<venv python> -m pip install "C:\path\to\capture-mcp[enum,ocr]"`。

Windows 上把 `bin/python` 换成 `Scripts\python.exe`。

可选 extras：

- `enum`：`cv2-enumerate-cameras`，用于拿到设备名称（强烈建议，否则只能按索引猜）。
- `ocr`：Windows 用系统自带 OCR（pywinrt 绑定），其他系统用 RapidOCR；同时安装 Pillow（`--ocr-test` 需要）。Windows 上也需要在系统设置里给中文/英文安装"光学字符识别"语言组件。
- `ocr-rapid`：任何平台都装 RapidOCR + onnxruntime。Windows 上想用 RapidOCR 提高准确率时安装，并设 `CAPTURE_OCR_ENGINE=rapid`。
- `dev`：pytest。

**Windows 注意**：venv 路径要短。路径太深时，OpenCV 会报 `DLL load failed ... 文件名或扩展名太长`。

**验证安装**：

```sh
<venv python> -m capture_mcp --list        # 列出视频设备，并说明会用哪个设备、为什么
<venv python> -m capture_mcp --ocr-test    # 不用采集卡，检查 OCR 引擎、耗时和识别结果
<venv python> -m capture_mcp --probe       # 抓一帧保存 probe.jpg / probe_grid.jpg，打印诊断
<venv python> -m capture_mcp --probe --ocr # 额外打印这一帧的 read_screen 文本
```

`--probe` 会打开采集卡；如果 MCP 服务正在运行并占用设备，先停掉它。

## 2. 接入 MCP 客户端

客户端配置用 `mcpServers` 格式，`command` 填 **venv 里 python 的绝对路径**：

```json
{
  "mcpServers": {
    "capture-card": {
      "command": "C:\\Users\\<user>\\.capture-mcp\\venv\\Scripts\\python.exe",
      "args": ["-m", "capture_mcp"],
      "env": {}
    }
  }
}
```

- `env` 留空即可：设备由模型通过 `list_devices` 和 `select_device` 自己找，选过的设备会被记住。
- 只有想强制固定设备时才设置 `CAPTURE_DEVICE`（序号或名称片段）。
- 纯文字模式：`"env": {"CAPTURE_TEXT_ONLY": "1"}`。
- 其他环境变量见 `README.md` 的"配置（环境变量）"一节。

各客户端在哪里填这份配置：

| 客户端 | 位置 |
|---|---|
| Claude Code | `claude mcp add capture-card -- <venv python> -m capture_mcp` |
| LM Studio | Program → Install → Edit `mcp.json` |
| Cherry Studio | 设置 → MCP 服务器 → 添加，类型选 stdio |
| OpenCode | `opencode.json` 的 `mcp` 字段：`{"capture-card": {"type": "local", "command": ["<venv python>", "-m", "capture_mcp"], "enabled": true}}` |
| 其他 | 填进该客户端的 `mcpServers` 配置 |

**验证接入**：客户端里应该出现 `screenshot`、`zoom`、`wait_for_change`、`list_devices`、`select_device`；装了 OCR 的话还有 `read_screen`。纯文字模式下没有 `screenshot` 和 `zoom`。

## 3. 让模型用得好

1. 把 `SYSTEM_PROMPT.md` 里的提示词放进客户端的 system prompt（有中英文版本，以及纯文字模式版本）。
2. 模型必须同时支持**图片输入**和**工具调用**；不支持图片的模型用纯文字模式。
3. 客户端如果有"只保留最近 N 张图片"这类设置，建议打开，能避免截图把上下文撑爆。
4. 需要读大段文字或精确文字时优先用 `read_screen`；位置不确定或需要核对时再用 `zoom`。

## 4. 首次使用检查清单

1. 采集卡插到本机，另一台电脑的 HDMI 线插进采集卡。
2. 另一台电脑：按 `Win+P` 选"复制"，分辨率设为 16:9（如 1920×1080），关闭睡眠。
3. 调用 `list_devices`。采集卡应显示为 `capture card (likely) | picture OK`。
   - 看不出哪个是采集卡时，调用 `list_devices(preview=true)` 看缩略图。
4. 如果当前用的不是采集卡，调用 `select_device(device="<序号>")`。这个选择会被记住。
5. 调用 `screenshot`，确认图里是另一台电脑的屏幕。
6. 装了 OCR 时调用 `read_screen`，确认能读到屏幕文字。

## 5. 常见错误

| 现象 | 处理 |
|---|---|
| `Cannot open video device` / `delivers no frames` | 设备被 OBS、相机应用或浏览器占用了。关掉这些程序再试 |
| `No capture card recognized` | 采集卡没插好，或者驱动没把它识别成采集卡。用 `list_devices(preview=true)` 看画面，再用 `select_device` 手动选 |
| `NO IMAGE: screen is completely black` | 另一台电脑没信号、在睡眠，或 HDMI 没插好 |
| 选错了设备 | 调用 `list_devices` / `select_device`，或在客户端配置里写死 `CAPTURE_DEVICE` |
| 1080p 很卡 | 看 `list_devices` 里的编码，应为 MJPG；如果不是，设置 `CAPTURE_BACKEND=msmf` 或降低 `CAPTURE_WIDTH/HEIGHT` |
| 画面四周有黑边 / 坐标偏 | 确认 `CAPTURE_AUTOCROP=1`；或把源电脑分辨率设为与采集分辨率同比例（16:9） |
| 首次调用慢 | 首次调用才打开设备（Windows 上 1–6 秒），之后设备保持打开 |
| 模型说看不到图 | 客户端可能没把工具返回的图片交给模型。设置 `CAPTURE_SAVE_DIR` 把图存下来排查 |
| 安装时 pip 报 `SSLEOFError` / `UNEXPECTED_EOF_WHILE_READING` | 本机代理（`HTTPS_PROXY`）和 Python 的 TLS 不兼容。安装时临时清空代理：PowerShell 里先执行 `$env:HTTPS_PROXY=""; $env:HTTP_PROXY=""` 再运行安装脚本 |
| 清空代理后 pip 装 `git+https://github.com/...` 报 `Failed to connect to github.com` | 只让 git 走代理、pip 不走：`$env:HTTPS_PROXY=""; $env:GIT_CONFIG_COUNT="1"; $env:GIT_CONFIG_KEY_0="http.proxy"; $env:GIT_CONFIG_VALUE_0="http://127.0.0.1:<代理端口>"`，再执行 pip install |
| 摄像头/采集卡打开了但始终全黑 | Windows 设置 → 隐私和安全性 → 摄像头 → 允许桌面应用访问摄像头；笔记本摄像头还要检查物理遮挡片 |
| `read_screen` 报 OCR 不可用 | Windows：装 `.[ocr]`，并在 设置 → 时间和语言 → 语言 里给中文/英文装上"光学字符识别"；Linux：装 `.[ocr]`（RapidOCR + onnxruntime） |
| `read_screen` 错字多 | 运行 `<venv python> -m capture_mcp --probe --ocr` 看真实画面的识别结果；Windows 可试 `CAPTURE_OCR_SCALE=1.5` 或改用 RapidOCR（`.[ocr-rapid]` + `CAPTURE_OCR_ENGINE=rapid`） |
| Linux 上没有设备 | 当前用户需要有 `/dev/video*` 的访问权限，一般加入 `video` 组即可 |

## 6. 设计说明（修改代码前读）

代码结构：

| 文件 | 职责 |
|---|---|
| `capture_mcp/server.py` | MCP 工具定义、参数解析、`read_screen` 输出格式、纯文字模式 |
| `capture_mcp/camera.py` | 采集卡打开、后台读取线程、新帧等待、断线重连、空闲释放 |
| `capture_mcp/devices.py` | 视频设备枚举、采集卡/摄像头猜测、设备选择与记忆匹配 |
| `capture_mcp/ocr.py` | OCR 引擎（Windows 系统 OCR / RapidOCR）、`ScreenReader` 缓存与增量识别 |
| `capture_mcp/layout.py` | XY-cut 版面分析、表格、标注（选中/按钮/颜色）、文本渲染与 diff |
| `capture_mcp/imaging.py` | 网格与坐标、区域解析、黑边裁剪、变化检测、非文字区域检测、JPEG 编码 |
| `capture_mcp/config.py` | 环境变量配置 |
| `capture_mcp/__main__.py` | 程序入口与 `--list` / `--probe` / `--ocr-test` 诊断 |
| `tests/` | 纯函数单测、OCR 版面与缓存测试（无 OCR 引擎时自动跳过） |

针对小模型的取舍：

| 问题 | 处理 |
|---|---|
| 1080p 被视觉编码器缩小后小字糊掉；或者动态分辨率模型 token 爆炸 | 默认长边 1280；`detail` 是枚举而非数字；`zoom` 放大局部 |
| 像素坐标理解差，缩放后对不上 | 带标签网格 + 0–1000 归一化坐标，永远相对整屏 |
| 4bit 模型 tool call 参数类型/大小写/格式出错 | schema 只用 string/number/bool；服务端宽松解析（`"10"`、`"true"`、列表、大小写都可）；错误带示例 |
| 每张图都留在上下文里，几轮就超长 | 每次只回 1 张图；`wait_for_change` 默认只回文字；若客户端支持，设置"只保留最近 N 张图" |
| 对黑屏/无信号画面编故事 | 纯色画面（含采集卡蓝屏）只返回文字 `NO IMAGE: ...`；刚打开设备的黑帧会自动重试 2.5 秒 |
| 读到旧画面 | 使用期间后台线程按帧率持续读帧（DirectShow 会扣住上次读取后的第一帧，只在请求时读就会拿到旧画面）；空闲后再请求时，丢弃立即返回的缓冲帧，只接受真正等到的新帧（文字里有 age） |
| 网格标签挡住文字 | 标签半透明；`zoom` 输出不画网格 |
| 有的客户端不把工具返回的图片传给模型 | 每次都附文字元信息；用 `CAPTURE_SAVE_DIR` 排查 |
| 端侧小模型看截图的视觉编码开销大 | `read_screen` 返回保留版面的 OCR 文本；不变画面走缓存，局部变化只重识别变化区域 |
