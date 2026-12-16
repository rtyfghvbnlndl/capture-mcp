# capture-mcp

把 USB HDMI 采集卡变成 AI 的"眼睛"，再配上一块 ESP32 USB-HID 桥接器当"手"：通过同一个 MCP 服务，模型既能查看另一台电脑的屏幕，也能在那台电脑上真实地打字、移动鼠标和点击。

- **看图**：截取整屏（叠加 A1–H5 网格）、放大局部读小字、等待画面变化；被看的电脑不需要安装任何软件。
- **读字**：`read_screen` 用 OCR 把屏幕读成保留排版的纯文本，不返回图片，省 token、速度快。
- **物理键鼠（可选）**：插上刷好固件的 ESP32-S2，通过 Wi-Fi 提供 14 个键盘/鼠标工具：文本输入、组合键、移动、点击、拖动、滚轮、一键松开全部键鼠、Wi-Fi 配网。
- **单服务闭环**：看图、读屏、键鼠控制都在 `capture-card` 这一个 MCP 服务里，模型可以"截图 → 操作 → 再看一眼确认"。

为本地（尤其是端侧量化）多模态模型做了取舍：参数宽松、报错自带示例；黑屏或无信号时只返回文字提示，不把黑图交给模型编故事。

## 工作原理

```
被看的电脑 ──HDMI──▶ USB HDMI 采集卡 ──USB──▶ 运行 capture-mcp 的电脑 ──stdio──▶ MCP 客户端 / 模型
    ▲                                                    ▲
    └── USB 口 ◀── ESP32-S2 USB-HID ◀── 2.4GHz Wi-Fi ─────┘   （可选，用于物理键鼠控制）
```

采集卡在运行 capture-mcp 的电脑上就是一个摄像头设备；MCP 服务器读取画面，再以图片或 OCR 文本交给模型。ESP32-S2 插在被控电脑的 USB 口上，枚举为真实的 USB 键盘和鼠标，运行 capture-mcp 的电脑通过局域网 HTTP 控制它。

## 环境要求

- Python 3.10 及以上
- USB HDMI 采集卡（UVC 免驱；常见 MS2109/MS2130 芯片，设备名可能显示为 `USB Video`）
- 被看的电脑有 HDMI 输出；建议分辨率 16:9（如 1920×1080），显示模式设为"复制"
- Windows 10/11、Linux 或 macOS
- 可选（键鼠控制）：ESP32-S2 开发板（如 LOLIN S2 Mini，4MB Flash），固件源码在 [`esp32-hid/`](esp32-hid/README.md)，编译刷写方法见该目录的 README
- **Windows 注意**：虚拟环境路径尽量短（如 `C:\venvs\capmcp`）。路径过长时 OpenCV 会报 `DLL load failed: 文件名或扩展名太长`

## 安装

### 方式一：安装脚本（推荐）

Windows：

```powershell
git clone https://github.com/rtyfghvbnlndl/capture-mcp
cd capture-mcp
powershell -ExecutionPolicy Bypass -File .\install.ps1 -Ocr
```

Linux / macOS：

```sh
git clone https://github.com/rtyfghvbnlndl/capture-mcp
cd capture-mcp
sh ./install.sh --ocr
```

脚本会创建 `~/.capture-mcp/venv`、安装依赖、列出视频设备、运行 OCR 自检，并在同目录生成可直接粘贴的 `mcp-config.json`。

- 加 `-Ocr`（Windows）或 `--ocr`（Linux/macOS）安装 OCR 读屏工具 `read_screen`；不加时只有截图类工具。
- 模型**不支持图片输入**时用 `-TextOnly` / `--text-only`：自动安装 OCR 并启用纯文字模式。
- 键鼠控制工具只依赖 Python 标准库，默认包含在服务里，不需要额外安装 Python 包。
- 也可以先下载源码压缩包解压，再运行 `install.ps1` / `install.sh`。

### 方式二：用 pip 安装

```bash
python -m venv ~/.capture-mcp/venv
~/.capture-mcp/venv/bin/python -m pip install "capture-mcp[enum,ocr] @ git+https://github.com/rtyfghvbnlndl/capture-mcp"
```

Windows 上把 `bin/python` 换成 `Scripts\python.exe`，命令同样适用于 PowerShell。

可选组件：

| extra | 内容 | 何时需要 |
|---|---|---|
| `enum` | `cv2-enumerate-cameras` | 读取设备名称（强烈建议，否则只能按序号猜） |
| `ocr` | Windows：系统 OCR 绑定（pywinrt）+ Pillow；其他系统：RapidOCR + onnxruntime | 需要 `read_screen` |
| `ocr-rapid` | RapidOCR + onnxruntime，任何平台 | Windows 上想用 RapidOCR 提高准确率 |
| `dev` | pytest | 运行测试 |

**Windows 需要 OCR 语言包**：设置 → 时间和语言 → 语言和区域 → 中文(简体，中国) 或 English → 语言选项 → 安装"光学字符识别"。
Linux / macOS 装好 `ocr` 即可；RapidOCR 首次使用会自动下载约 5 MB 的检测模型。

## 快速开始

1. **接好采集卡**：采集卡插到运行 capture-mcp 的电脑，另一台电脑的 HDMI 输出接采集卡输入。被看的电脑按 `Win+P` 选"复制"，分辨率设为 16:9，并关闭睡眠和屏保。
2. **（可选）接好 ESP32 键鼠桥接器**：把刷好 `esp32-hid/` 固件的 ESP32-S2 插到被控电脑的 USB 口，并让它连上 2.4GHz Wi-Fi（首次配网：连接开放热点 `ESP32-HID-Setup`，打开 `http://192.168.4.1/` 选择网络；或使用 MCP 的 `wifi_connect`）。capture-mcp 会自动发现它，不需要手动填 IP。
3. **自检**（可选，但建议第一次运行时做）：

   ```bash
   # <venv python>：Windows 为 C:\Users\<用户名>\.capture-mcp\venv\Scripts\python.exe
   #               Linux/macOS 为 ~/.capture-mcp/venv/bin/python
   <venv python> -m capture_mcp --list          # 列出视频设备，说明会用哪个、为什么
   <venv python> -m capture_mcp --ocr-test      # 不用采集卡，测试 OCR 引擎和速度
   <venv python> -m capture_mcp --probe         # 抓一帧保存为 probe.jpg / probe_grid.jpg
   <venv python> -m capture_mcp --probe --ocr   # 再打印这一帧的 read_screen 识别结果
   ```

   确认选中的是采集卡而不是笔记本摄像头，`probe.jpg` 里是另一台电脑的画面。
   `--probe` 会短暂占用采集卡；如果 MCP 服务已在运行，先停掉它再测。

4. **配置 MCP 客户端**，然后重启客户端。ESP32 键鼠不需要单独再配一个 MCP 服务，重启后在同一个 `capture-card` 服务里会看到 `hid_status`、`mouse_move`、`keyboard_type` 等工具。

## 接入 MCP 客户端

大多数客户端（LM Studio、Claude Desktop、Cherry Studio 等）使用 `mcpServers` 格式：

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

`command` 填 venv 里 python 的绝对路径（Linux/macOS 为 `~/.capture-mcp/venv/bin/python`）。

- `env` 可以留空：采集卡由模型通过 `list_devices` / `select_device` 选择并记住；ESP32 通过 UDP 广播自动发现。
- 想固定采集卡，设置 `CAPTURE_DEVICE`（序号或名称片段）；想固定 ESP32 或处于 AP 配网模式，设置 `ESP32_HID_HOST`（如 `192.168.4.1`）。
- 纯文字模式：设置 `"CAPTURE_TEXT_ONLY": "1"`。
- 不需要键鼠工具时：设置 `"CAPTURE_HID": "0"`。
- 完整环境变量见[配置](#配置环境变量)。

各客户端配置位置：

| 客户端 | 怎么配 |
|---|---|
| Claude Code | `claude mcp add capture-card -- <venv python> -m capture_mcp` |
| LM Studio | Program → Install → Edit `mcp.json` |
| Cherry Studio | 设置 → MCP 服务器 → 添加，类型选 `stdio` |
| OpenCode | `opencode.json` 的 `mcp` 字段（见下方示例） |
| 其他 | 填进该客户端的 `mcpServers` 配置 |

OpenCode 示例：

```json
{
  "mcp": {
    "capture-card": {
      "type": "local",
      "command": ["C:\\Users\\<user>\\.capture-mcp\\venv\\Scripts\\python.exe", "-m", "capture_mcp"],
      "enabled": true
    }
  }
}
```

之前单独配置过 `esp32-hid` MCP 的，可以直接删掉那一条；键鼠工具已经合并到 `capture-card` 里。

调试 MCP 服务器可以用 MCP Inspector：

```bash
npx @modelcontextprotocol/inspector <venv python> -m capture_mcp
```

## 工具

### 屏幕查看与设备选择

| 工具 | 作用 | 参数（均可选） |
|---|---|---|
| `screenshot` | 整屏截图，叠加网格 | `detail`: `low` / `normal` / `high`；`grid`: `true` / `false` |
| `zoom` | 放大局部读小字（小区域最多放大 3 倍，不画网格） | `region`，`detail`（默认 `high`） |
| `wait_for_change` | 等画面或指定区域变化后再返回，并告知变化在哪几格 | `timeout_s`（1–60），`region`，`threshold`，`return_image` |
| `read_screen` | OCR 读屏，返回带排版的文字，不返回图片（需安装 OCR） | `region`，`changes_only` |
| `list_devices` | 列出视频设备：类型猜测、有无画面、分辨率/编码、当前和记住的设备 | `preview`: `true` 时附设备缩略图拼图（会短暂打开摄像头） |
| `select_device` | 切换设备并记住；`"auto"` 恢复自动选择 | `device`（序号/名称片段/`auto`），`remember`（默认 `true`） |

`region` 统一使用相对整屏的网格坐标，不随图像缩放变化：

- `"C3"`：单个网格
- `"B2:D4"`：网格区域
- `"100,200,500,600"`：`x1,y1,x2,y2`，归一化到 0–1000
- `""`：整屏

也接受 `"c 3"`、`"B2-D4"`、`"B2 to D4"`、`[100,200,500,600]`、`{"x1":..}` 和 0–1 的小数。

**没配设备？** 不用手动配置。选择顺序为：本次运行中 `select_device` 的选择 → 环境变量 `CAPTURE_DEVICE` → 上次记住的设备（保存在 `~/.capture-mcp/settings.json`，按设备路径和 VID/PID 匹配）→ 自动（优先名字像采集卡的设备，跳过笔记本摄像头；有多块采集卡时选有画面的那块）。

### 物理键鼠控制（ESP32-HID 桥接器）

默认全部注册；设 `CAPTURE_HID=0` 可关闭。设备通过 UDP 广播（端口 4210）自动发现并缓存，也可以用 `ESP32_HID_HOST` 固定地址。

| 工具 | 作用 | 参数 |
|---|---|---|
| `hid_discover` | UDP 广播发现设备，返回设备列表 JSON | 无 |
| `hid_status` | 读取设备状态（模式、IP、SSID、`hid_ready` 等） | 无 |
| `keyboard_type` | 输入字面文本（ASCII 可打印字符 + `\n` `\r` `\t`，非 ASCII 会被跳过，≤1024 字符） | `text` |
| `keyboard_key` | 单键或组合键 | `keys`（如 `["CTRL","C"]`）或 `combo`（如 `"ctrl+c"`、`"win+r"`） |
| `keyboard_release` | 松开全部键盘键 | 无 |
| `mouse_move` | 相对移动指针（`dx` 正向右、`dy` 正向下，单次每轴 ±5000 像素） | `dx`, `dy` |
| `mouse_click` | 在当前指针位置点击 | `button`（默认 `left`），`count`（1–5，默认 1） |
| `mouse_drag` | 按住 → 相对移动 → 松开（移动失败也会松开） | `dx`, `dy`, `button` |
| `mouse_scroll` | 滚动滚轮（正 `dy` 向上） | `dy`, `dx`（默认 0） |
| `mouse_button` | 单独按下或松开鼠标键 | `button`, `action`: `down` / `up` |
| `hid_release_all` | 松开全部键盘键和鼠标键（应急） | 无 |
| `wifi_scan` | 扫描附近 2.4GHz Wi-Fi | 无 |
| `wifi_connect` | 让 ESP32 连接 Wi-Fi（尝试 3 次，失败回退到配网热点） | `ssid`, `password`（可空） |
| `wifi_forget` | 清除保存的 Wi-Fi 并重启到 AP 配网模式 | 无 |

参数做了宽松解析：数字可以是字符串（`"10"`），键名不区分大小写，`keys` 也可以是 `"ctrl+c"` 这样的字符串，`combo` 也可以是数组。

## OCR 读屏（read_screen）

一张 1280×720 的截图通常要占上千个 token，在低功耗 CPU 上过视觉编码器也很慢。`read_screen` 直接把屏幕变成**带排版的文字**：

```text
SCREEN TEXT (OCR, no image) of full screen | screen 1920x1080 | captured 14:32:05.120 (age 60 ms) | OCR 0.06s (windows)
Legend: ── pane X ── = a separate column/window area; ▶ ...[selected] = selected row; [red]/[green]/[blue] = text color.
── pane A1:A2 ──
▶ 收件箱（12）[selected]
已发送
垃圾邮件
── pane B1:D2 ──
发票确认 Invoice #2041
附件是十月份的发票，金额为 12800.00 元。
付款已逾期 3 天[red]

Non-text areas (images/graphics, OCR cannot read them): F1:H2
```

**保留的版面信息**

| 屏幕上的内容 | 文字里的表示 |
|---|---|
| 侧边栏 / 主内容 / 多栏 | `── pane B1:D4 ──` 分栏标题（网格范围可用作 `region`） |
| 表格（列对齐的多行） | `── table ──`，每行一条，单元格用 ` \| ` 分隔，表头会并入表格 |
| 段落、区块间距 | 空行 |
| 同一行里隔得较开的内容（菜单、工具栏） | 三个空格 |
| 选中的列表项 | `▶ ...[selected]` |
| 按钮、标签块 | `[button]` |
| 红 / 绿 / 蓝字 | `[red]` `[green]` `[blue]` |
| 灰字（禁用、占位提示） | `[dim]` |
| 识别不确定（RapidOCR 有置信度） | `(?)` |
| 图片、图表等没有文字的区域 | 末尾 `Non-text areas: C2:D3` |

**为什么快**

- 画面没变时直接返回上次结果（毫秒级）；只变了一部分时只重新识别变化的区域。
- 服务启动时后台预热 OCR 引擎。
- `read_screen(changes_only=true)` 只返回相比上次新增（`+`）或消失（`-`）的行，适合反复轮询。
- RapidOCR 检测时把画面缩到长边 960 像素，识别仍用原图，速度约快一倍，准确率不变。

**两个 OCR 引擎**

| 引擎 | 何时使用 | 文字段完全正确率 | 首次整屏 | 画面不变 | 适合 |
|---|---|---|---|---|---|
| Windows 自带 OCR | Windows 默认 | ~77% | ~0.07 秒 | ~7 毫秒 | 速度优先；中文为主 |
| RapidOCR | 其他系统默认；Windows 可手动启用 | ~98% | ~1.2 秒 | ~14 毫秒 | 准确优先；中英文、数字混排 |

数据来自 4 种合成的 1080p 中英文界面，测试机为 Intel Ultra 5 125H；低压 4 核大约再慢 2–3 倍。

Windows 中文识别器认英文和数字较弱（如 `Invoice`→`lnvoice`、`xlsx`→`又sx`），项目已做常见纠错（全角标点、`1乙800`→`12800`、`tO`→`to` 等）。需要更高准确率时，在 Windows 上安装 `ocr-rapid` 并设置 `CAPTURE_OCR_ENGINE=rapid`。

**纯文字模式**（`CAPTURE_TEXT_ONLY=1`，或安装时用 `-TextOnly` / `--text-only`）：

- 不注册 `screenshot` / `zoom`；
- `wait_for_change` 改为等待文字变化，并直接返回变化的行；
- 服务端说明也换成纯文字版；
- 键鼠工具照常可用，模型可以"读屏 → 操作 → 再读屏"。

不支持图片的模型应该用这个模式。

**局限**：OCR 会认错字（尤其中文识别器认英文和数字），也看不到图标和图片内容；Windows 自带 OCR 需要对应语言包。需要逐字准确的内容，多模态模型可以再用 `zoom` 核对。

## 物理键鼠控制（ESP32-HID）

采集卡负责"看"，ESP32-S2 负责"动手"：板子插在被控电脑的 USB 口上，被系统识别为真实的 USB 键盘和鼠标；运行 capture-mcp 的电脑通过 2.4GHz Wi-Fi 用 HTTP API 驱动它。

**准备**

1. 按 [`esp32-hid/README.md`](esp32-hid/README.md) 编译并刷写固件（Arduino ESP32 core 4.0.0 + ArduinoJson 6.21.3）。
2. 首次使用先配网：设备没有保存的 Wi-Fi 时会开开放热点 `ESP32-HID-Setup`，本机连上后访问 `http://192.168.4.1/`，在网页里选择 2.4GHz 网络并填密码。也可以把 `ESP32_HID_HOST` 设为 `192.168.4.1`，用 `wifi_scan` / `wifi_connect` 配网。
3. 配网成功后设备加入局域网，工具会自动发现它。调用 `hid_status` 确认 `hid_ready: true`。

**模型怎么操作**

- 鼠标只有**相对位移**：`mouse_move` 的 `dx/dy` 是像素偏移，不是屏幕绝对坐标。系统指针加速会让实际移动距离和数值略有差异，所以用小步移动：`screenshot` → `mouse_move` → `screenshot` 确认位置 → `mouse_click`。
- `keyboard_type` 适合输文本、网址、密码（只支持 ASCII；中文会被设备跳过）；快捷键用 `keyboard_key`，如 `combo="ctrl+c"`、`"alt+tab"`、`"win+r"`，或 `keys=["CTRL","SHIFT","ESC"]`。
- 每次输入后重新截图或 `read_screen` 验证结果；任何键或鼠标按钮可能卡住时调用 `hid_release_all`。
- 完整操作指引和系统提示词见 [`SYSTEM_PROMPT.md`](SYSTEM_PROMPT.md)，面向 agent 的步骤见 [`AGENTS.md`](AGENTS.md)。

**安全提醒**：ESP32-HID 等价于远程键鼠，默认没有鉴权，只用于可信局域网，不要把设备和端口暴露到公网。设备插在哪台电脑上，键鼠就作用于哪台电脑——调试时注意目标电脑的前台窗口，重要操作前让模型先确认目标。

## 配置（环境变量）

在 MCP 客户端配置的 `env` 里设置，或直接作为进程环境变量。

**采集与设备**

| 变量 | 默认 | 说明 |
|---|---|---|
| `CAPTURE_DEVICE` | 空 | 强制使用某设备（序号或名称片段），优先级高于记住的选择 |
| `CAPTURE_SETTINGS_FILE` | `~/.capture-mcp/settings.json` | 记住的设备保存位置 |
| `CAPTURE_BACKEND` | `auto` | Windows 默认 `dshow`（MJPG 可靠、打开快），可选 `msmf`；Linux `v4l2`；macOS `avfoundation` |
| `CAPTURE_WIDTH/HEIGHT/FPS` | `1920/1080/30` | 向采集卡请求的格式，实际值见 `list_devices` |
| `CAPTURE_FOURCC` | `MJPG` | 很多廉价卡在 YUY2 下 1080p 只有 5fps 或打不开；设为空则用驱动默认 |
| `CAPTURE_AUTOCROP` | `1` | 自动裁掉左右/上下对称的黑边 |
| `CAPTURE_IDLE_RELEASE_S` | `0` | 空闲 N 秒后释放设备，`0` = 从不释放。**采集卡保持 0**：释放后另一台电脑可能以为显示器被拔掉而反复调整显示；只在用普通摄像头或想让 OBS 接手设备时才设置 |

**画面**

| 变量 | 默认 | 说明 |
|---|---|---|
| `CAPTURE_MAX_SIDE` | `1280` | `detail=normal` 时长边像素；`low`=768，`high`=1920 |
| `CAPTURE_JPEG_QUALITY` | `80` | 30–95 |
| `CAPTURE_GRID` | `8x5` | 网格列×行（列用字母，最多 26） |
| `CAPTURE_SAVE_DIR` | 空 | 把每张返回给模型的图存到这里，便于排查"模型到底看到了什么" |

**OCR 与文字模式**

| 变量 | 默认 | 说明 |
|---|---|---|
| `CAPTURE_TEXT_ONLY` | `0` | `1` = 纯文字模式：不提供看图工具，给不支持图片的模型用 |
| `CAPTURE_OCR_ENGINE` | `auto` | `auto`（Windows 用系统 OCR，否则 RapidOCR）/ `windows` / `rapid` / `none` |
| `CAPTURE_OCR_LANG` | 空 | Windows OCR 语言，如 `zh-Hans-CN`、`en-US`；空 = 已安装的中文优先 |
| `CAPTURE_OCR_SCALE` | `1.25` | Windows OCR 识别前放大倍数 |
| `CAPTURE_OCR_THREADS` | `min(4, 核数)` | RapidOCR 线程数 |
| `CAPTURE_OCR_DET_SIZE` | `960` | RapidOCR 检测文字时把画面缩到的长边像素（`0` = 原图） |
| `CAPTURE_OCR_GRAPHICS` | `1` | 是否报告没有文字的图片/图形区域 |
| `CAPTURE_TEXT_MAX_CHARS` | `8000` | `read_screen` 输出上限，超出会截断并提示用 `region` |

**ESP32 键鼠桥接器**

| 变量 | 默认 | 说明 |
|---|---|---|
| `CAPTURE_HID` | `1` | 是否注册 ESP32 键鼠工具；`0` = 不提供 |
| `ESP32_HID_HOST` | 空 | 固定设备地址：`host`、`host:port` 或 `http://host:port`；设置后跳过 UDP 发现。AP 配网模式可设为 `192.168.4.1` |
| `ESP32_HID_PORT` | `80` | 设备 HTTP 端口（`ESP32_HID_HOST` 没写端口时使用） |
| `ESP32_HID_TOKEN` | 空 | 设置后每个请求带 `X-HID-Token` 请求头 |
| `ESP32_HID_DISCOVERY_PORT` | `4210` | UDP 发现端口 |
| `ESP32_HID_TIMEOUT_MS` | `4000` | 默认 HTTP 超时（毫秒）；`keyboard_type` 和 `wifi_connect` 会按需放宽 |
| `ESP32_HID_DEBUG` | 空 | 设为 `1` 时把调试日志写到 stderr |

## 常见问题

- **打不开采集卡 / 有画面但读不到帧**：设备被 OBS、相机应用、浏览器标签页或另一个 MCP 实例占用（UVC 设备通常独占）。关掉后再试。
- **选错采集卡**：让模型调用 `list_devices` / `select_device`；或者在客户端配置里写死 `CAPTURE_DEVICE`。
- **采集画面很卡**：确认 `list_devices` 里编码是 MJPG；不是的话换 `CAPTURE_BACKEND=msmf` 或降低分辨率。
- **黑屏 / 无信号**：检查另一台电脑是否开机、休眠，HDMI 线是否插紧；工具会返回 `NO IMAGE: screen is completely black`。
- **画面四周有黑边 / 坐标偏**：确认 `CAPTURE_AUTOCROP=1`，或把源电脑分辨率设为和采集分辨率同比例（16:9）。
- **首次调用慢**：首次调用才打开设备（Windows 上 1–6 秒），之后设备保持打开；使用期间截图很快。
- **read_screen 认错字**：OCR 的局限。先用 `--ocr-test` 看引擎效果；Windows 上可试 `CAPTURE_OCR_SCALE=1.5`，或安装 `ocr-rapid` 并设 `CAPTURE_OCR_ENGINE=rapid`。
- **read_screen 提示 OCR 不可用**：Windows 上安装 `ocr` 并确认已装 OCR 语言包；其他系统安装 `ocr`（RapidOCR）。
- **模型说看不到图**：客户端可能没把工具返回的图片交给模型。设置 `CAPTURE_SAVE_DIR` 保存图片排查。
- **找不到 ESP32 设备（`No ESP32-HID device found`）**：确认板子已通电、插好，并和本机在同一个 2.4GHz Wi-Fi。设备处于 AP 配网模式时，让本机连上热点 `ESP32-HID-Setup` 并设置 `ESP32_HID_HOST=192.168.4.1`，或调用 `hid_discover` 查看；检查本机防火墙是否允许 UDP 4210 和到设备的 HTTP 访问。
- **鼠标点不准 / 移动距离和预期不同**：鼠标是相对位移且系统有指针加速；小步移动并截图确认位置后再点击。
- **打不出中文**：ESP32 按 US 布局发送按键，只支持 ASCII，中文和 emoji 会被跳过（返回的 `skipped` 会计数）。
- **按键或鼠标卡住**：调用 `hid_release_all`；网页控制台顶栏也有"松开全部按键"按钮。
- **ESP32 连不上 Wi-Fi**：ESP32-S2 只支持 2.4GHz；先用 `wifi_scan` 确认能看到目标 SSID，再检查密码。

更多排错（含代理、权限、Linux 设备访问等）见 [AGENTS.md](AGENTS.md)。

## 更多文档

- [AGENTS.md](AGENTS.md)：给 AI agent / 开发者的安装、接入、验证步骤、操作规范与完整排错表
- [SYSTEM_PROMPT.md](SYSTEM_PROMPT.md)：给模型的系统提示词（中英文，含纯文字模式）
- [esp32-hid/README.md](esp32-hid/README.md)：ESP32-S2 USB-HID 桥接器的硬件、固件编译刷写、HTTP API 与安全说明
- 运行测试：`pip install -e ".[ocr,dev]" && pytest`
- 许可证：[MIT](LICENSE)
