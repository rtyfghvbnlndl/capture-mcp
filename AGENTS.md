# capture-mcp：给 AI agent 的安装、接入与使用指南

本包是一个 MCP server（stdio）。它从 USB HDMI 采集卡读取另一台电脑的画面（采集卡在系统里被识别成摄像头），并且可以通过可选的 ESP32-S2 USB-HID 桥接器（插在被控电脑的 USB 口上）物理地操作那台电脑的键盘和鼠标。

- 屏幕查看工具是只读的；ESP32 键鼠工具会产生**真实的键盘/鼠标输入**，使用前确认目标电脑和前台窗口。
- 按下面的步骤做，每一步都有验证方法。面向人类的介绍见 `README.md`，ESP32 固件和硬件说明见 `esp32-hid/README.md`。

## 0. 工具一览

**屏幕与设备**

| 工具 | 作用 | 关键参数 |
|---|---|---|
| `screenshot` | 整屏截图，叠加 A1..H5 网格 | `detail`: low/normal/high，`grid`: true/false |
| `zoom` | 放大局部读小字（不画网格） | `region`，`detail`（默认 high） |
| `wait_for_change` | 等画面/区域变化再返回 | `timeout_s`(1-60)，`region`，`threshold`，`return_image` |
| `read_screen` | OCR 读屏，返回带排版的文字，不返回图片（需安装 OCR） | `region`，`changes_only` |
| `list_devices` | 列出视频设备、类型猜测、信号状态、当前设备 | `preview`（true 时附缩略图拼图） |
| `select_device` | 切换设备并记住；`"auto"` 恢复自动选择 | `device`（序号/名称片段/auto），`remember` |

**物理键鼠（ESP32-HID 桥接器，默认启用；`CAPTURE_HID=0` 可关闭）**

| 工具 | 作用 | 关键参数 |
|---|---|---|
| `hid_discover` | UDP 广播发现设备，返回设备列表 JSON | 无 |
| `hid_status` | 读取设备状态（mode/ip/ssid/rssi/hid_ready…） | 无 |
| `keyboard_type` | 输入 ASCII 文本（≤1024 字符，非 ASCII 被跳过） | `text` |
| `keyboard_key` | 单键或组合键 | `keys`（1–8 个键名）或 `combo`（`"ctrl+c"`） |
| `keyboard_release` | 松开全部键盘键 | 无 |
| `mouse_move` | 相对移动指针（`+dx` 右，`+dy` 下，单次每轴 ±5000） | `dx`, `dy` |
| `mouse_click` | 在当前指针位置点击 | `button`（默认 left），`count`（1–5） |
| `mouse_drag` | 按住 → 相对移动 → 松开（失败也会尝试松开） | `dx`, `dy`, `button` |
| `mouse_scroll` | 滚轮（正 `dy` 向上） | `dy`, `dx` |
| `mouse_button` | 单独按下或松开鼠标键 | `button`, `action`（down/up） |
| `hid_release_all` | 松开全部键盘键和鼠标键（应急） | 无 |
| `wifi_scan` | 扫描附近 2.4GHz Wi-Fi | 无 |
| `wifi_connect` | 让 ESP32 连接 Wi-Fi（3 次重试，失败回退配网热点） | `ssid`, `password` |
| `wifi_forget` | 清除已保存 Wi-Fi 并重启到 AP 配网模式 | 无 |

- `region` 写法：`"C3"`、`"B2:D4"`、`"100,200,500,600"`（0–1000 归一化）、`""`=整屏。
- 纯文字模式（`CAPTURE_TEXT_ONLY=1`）下不注册 `screenshot` 和 `zoom`，`wait_for_change` 改为等待文字变化并返回变化的行；键鼠工具照常可用。

## 1. 安装

前提：Python 3.10 或更高版本。键鼠工具只用 Python 标准库，不需要额外依赖。

**方式 A：克隆仓库或解压源码包后运行安装脚本（推荐）**

```powershell
# Windows（-Ocr 安装 read_screen；模型不支持图片时用 -TextOnly 代替 -Ocr）
powershell -ExecutionPolicy Bypass -File .\install.ps1 -Ocr
```

```sh
# Linux / macOS（--ocr 安装 read_screen；模型不支持图片时用 --text-only）
sh ./install.sh --ocr
```

源码压缩包（如 `capture_mcp-0.2.0.tar.gz`）先解压再运行脚本：

```sh
tar -xzf capture_mcp-0.2.0.tar.gz && cd capture_mcp-0.2.0
```

- 安装位置：venv 默认建在 `~/.capture-mcp/venv`。
- 脚本做的事：安装依赖，检查导入，列出视频设备，装了 OCR 时运行 `--ocr-test`，最后把客户端配置写进同目录的 `mcp-config.json`。
- 不加 `-Ocr` / `--ocr` 时不会安装 OCR，客户端里没有 `read_screen`。
- 键鼠工具不需要在安装阶段做任何事；固件（`esp32-hid/`）需要单独编译刷写（见第 5 节）。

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

- `env` 留空即可：采集卡由模型通过 `list_devices` / `select_device` 自己找，选过的设备会被记住；ESP32 通过 UDP 广播（端口 4210）自动发现。
- 想强制固定采集卡时才设置 `CAPTURE_DEVICE`（序号或名称片段）。
- 想固定 ESP32 地址或使用 AP 配网模式时设置 `ESP32_HID_HOST`（如 `192.168.4.1`）；其他 `ESP32_HID_*` 变量见 `README.md` 的环境变量表。
- 不需要键鼠工具时设置 `CAPTURE_HID=0`。
- 纯文字模式：`"env": {"CAPTURE_TEXT_ONLY": "1"}`。
- 之前单独配置过 `esp32-hid` MCP 的，可以删除该条目；键鼠工具已合并到 `capture-card`。

各客户端在哪里填这份配置：

| 客户端 | 位置 |
|---|---|
| Claude Code | `claude mcp add capture-card -- <venv python> -m capture_mcp` |
| LM Studio | Program → Install → Edit `mcp.json` |
| Cherry Studio | 设置 → MCP 服务器 → 添加，类型选 stdio |
| OpenCode | `opencode.json` 的 `mcp` 字段：`{"capture-card": {"type": "local", "command": ["<venv python>", "-m", "capture_mcp"], "enabled": true}}` |
| 其他 | 填进该客户端的 `mcpServers` 配置 |

**验证接入**：客户端里应该出现 `screenshot`、`zoom`、`wait_for_change`、`list_devices`、`select_device`；装了 OCR 还有 `read_screen`；键鼠工具应包含 `hid_discover`、`hid_status`、`keyboard_type`、`keyboard_key`、`keyboard_release`、`mouse_move`、`mouse_click`、`mouse_drag`、`mouse_scroll`、`mouse_button`、`hid_release_all`、`wifi_scan`、`wifi_connect`、`wifi_forget`。纯文字模式下没有 `screenshot` 和 `zoom`。

## 3. 让模型用得好

1. 把 `SYSTEM_PROMPT.md` 里的提示词放进客户端的 system prompt（有中英文版本，以及纯文字模式版本）。
2. 模型必须同时支持**图片输入**和**工具调用**；不支持图片的模型用纯文字模式。
3. 客户端如果有"只保留最近 N 张图片"这类设置，建议打开，能避免截图把上下文撑爆。
4. 需要读大段文字或精确文字时优先用 `read_screen`；位置不确定或需要核对时再用 `zoom`。
5. 操作另一台电脑时用"看 → 动 → 看"闭环：
   - 先 `screenshot` / `read_screen` 确认目标控件和当前画面，再执行输入。
   - `mouse_move` 是相对位移（不是绝对坐标），且目标机可能有指针加速：小步移动后重新截图确认位置，再 `mouse_click`。
   - `keyboard_type` 只支持 ASCII（中文、emoji 会被设备跳过）；快捷键和特殊键用 `keyboard_key`。
   - 每次输入后重新截图/读屏确认结果；遇到按键或鼠标可能卡住时调用 `hid_release_all`。
   - 删除文件、关机、发送消息等不可逆操作前先向用户确认，并确认操作的是目标电脑而不是本机。

## 4. 首次使用检查清单

1. 采集卡插到本机，另一台电脑的 HDMI 线插进采集卡。
2. 另一台电脑：按 `Win+P` 选"复制"，分辨率设为 16:9（如 1920×1080），关闭睡眠。
3. 调用 `list_devices`。采集卡应显示为 `capture card (likely) | picture OK`。
   - 看不出哪个是采集卡时，调用 `list_devices(preview=true)` 看缩略图。
4. 如果当前用的不是采集卡，调用 `select_device(device="<序号>")`。这个选择会被记住。
5. 调用 `screenshot`，确认图里是另一台电脑的屏幕。
6. 装了 OCR 时调用 `read_screen`，确认能读到屏幕文字。
7. 用键鼠时：ESP32-S2 已刷好 `esp32-hid/` 固件并插在**被控电脑**的 USB 口上；调用 `hid_discover` / `hid_status`，确认设备在线且 `hid_ready: true`。首次配网时连接热点 `ESP32-HID-Setup` 并访问 `http://192.168.4.1/`（或设置 `ESP32_HID_HOST=192.168.4.1` 后用 `wifi_scan` / `wifi_connect`）。
8. 在目标电脑打开一个安全窗口（如记事本）验证：`keyboard_type("hello")`、`mouse_move(20, 0)`、`screenshot` 确认指针位置、`hid_release_all`。

## 5. ESP32-HID 固件与排错

固件源码和编译刷写说明在 `esp32-hid/README.md`。核心步骤：

```sh
cd esp32-hid
python scripts/build.py        # 需要 arduino-cli、esp32:esp32@4.0.0、ArduinoJson@6.21.3
python scripts/flash.py        # Windows 自动复位进下载模式并刷写；可加 --port COM8
```

常见错误：

| 现象 | 处理 |
|---|---|
| `Cannot open video device` / `delivers no frames` | 设备被 OBS、相机应用或浏览器占用了。关掉这些程序再试 |
| `No capture card recognized` | 采集卡没插好，或者驱动没把它识别成采集卡。用 `list_devices(preview=true)` 看画面，再用 `select_device` 手动选 |
| `NO IMAGE: screen is completely black` | 另一台电脑没信号、在睡眠，或 HDMI 没插好 |
| 选错了采集卡 | 调用 `list_devices` / `select_device`，或在客户端配置里写死 `CAPTURE_DEVICE` |
| 采集画面很卡 | 看 `list_devices` 里的编码，应为 MJPG；如果不是，设置 `CAPTURE_BACKEND=msmf` 或降低 `CAPTURE_WIDTH/HEIGHT` |
| 画面四周有黑边 / 坐标偏 | 确认 `CAPTURE_AUTOCROP=1`；或把源电脑分辨率设为与采集分辨率同比例（16:9） |
| 首次调用慢 | 首次调用才打开设备（Windows 上 1–6 秒），之后设备保持打开 |
| 模型说看不到图 | 客户端可能没把工具返回的图片交给模型。设置 `CAPTURE_SAVE_DIR` 把图存下来排查 |
| 安装时 pip 报 `SSLEOFError` / `UNEXPECTED_EOF_WHILE_READING` | 本机代理（`HTTPS_PROXY`）和 Python 的 TLS 不兼容。安装时临时清空代理：PowerShell 里先执行 `$env:HTTPS_PROXY=""; $env:HTTP_PROXY=""` 再运行安装脚本 |
| 清空代理后 pip 装 `git+https://github.com/...` 报 `Failed to connect to github.com` | 只让 git 走代理、pip 不走：`$env:HTTPS_PROXY=""; $env:GIT_CONFIG_COUNT="1"; $env:GIT_CONFIG_KEY_0="http.proxy"; $env:GIT_CONFIG_VALUE_0="http://127.0.0.1:<代理端口>"`，再执行 pip install |
| 摄像头/采集卡打开了但始终全黑 | Windows 设置 → 隐私和安全性 → 摄像头 → 允许桌面应用访问摄像头；笔记本摄像头还要检查物理遮挡片 |
| `read_screen` 报 OCR 不可用 | Windows：装 `.[ocr]`，并在 设置 → 时间和语言 → 语言 里给中文/英文装上"光学字符识别"；Linux：装 `.[ocr]`（RapidOCR + onnxruntime） |
| `read_screen` 错字多 | 运行 `<venv python> -m capture_mcp --probe --ocr` 看真实画面的识别结果；Windows 可试 `CAPTURE_OCR_SCALE=1.5` 或改用 RapidOCR（`.[ocr-rapid]` + `CAPTURE_OCR_ENGINE=rapid`） |
| Linux 上没有视频设备 | 当前用户需要有 `/dev/video*` 的访问权限，一般加入 `video` 组即可 |
| `No ESP32-HID device found` | ESP32 没通电、不在同一 2.4GHz Wi-Fi，或本机防火墙拦了 UDP 4210。处于 AP 配网模式时连热点 `ESP32-HID-Setup` 并设 `ESP32_HID_HOST=192.168.4.1`，再调用 `hid_discover` 或 `hid_status` |
| ESP32 请求超时 / 拒绝连接 | 设备 IP 变了或掉线：调用 `hid_discover`；用 `ESP32_HID_HOST` 固定地址时检查地址和端口。注意本机 HTTP 代理不影响键鼠工具（客户端已绕过代理） |
| `wifi_connect` 返回 `connected:false` / 回退到 AP | 设备 3 次连接失败，仍在 `ESP32-HID-Setup`（`192.168.4.1`）。先用 `wifi_scan` 确认 SSID 是 2.4GHz 且信号可见，再重试；成功后重新连接本机网络 |
| 鼠标点不准 / 移动距离不对 | 鼠标是相对位移，且系统有指针加速。小步 `mouse_move` → `screenshot` 确认位置 → 再点击 |
| 键盘打不出中文 | 固件按 US 布局发送，只支持 ASCII；非 ASCII 字符会被跳过并计入返回的 `skipped` |
| 键或鼠标按钮卡住 | 调用 `hid_release_all`（松开全部键鼠）或 `keyboard_release`；网页控制台顶栏也有应急按钮 |
| 板子刷机后不枚举或找不到串口 | 按住 BOOT → 点按 RESET → 松开 BOOT 进下载模式，再运行 `python scripts/flash.py --port COMx`。固件必须用 `CDCOnBoot=default`（Disabled）编译 |

## 6. 设计说明（修改代码前读）

代码结构：

| 文件 | 职责 |
|---|---|
| `capture_mcp/server.py` | MCP 工具定义、参数解析、`read_screen` 输出格式、纯文字模式、键鼠工具注册 |
| `capture_mcp/hid.py` | ESP32-HID HTTP 客户端、UDP 发现、端点缓存、键鼠/键名解析、Wi-Fi 配网逻辑（仅标准库） |
| `capture_mcp/camera.py` | 采集卡打开、后台读取线程、新帧等待、断线重连、空闲释放 |
| `capture_mcp/devices.py` | 视频设备枚举、采集卡/摄像头猜测、设备选择与记忆匹配 |
| `capture_mcp/ocr.py` | OCR 引擎（Windows 系统 OCR / RapidOCR）、`ScreenReader` 缓存与增量识别 |
| `capture_mcp/layout.py` | XY-cut 版面分析、表格、标注（选中/按钮/颜色）、文本渲染与 diff |
| `capture_mcp/imaging.py` | 网格与坐标、区域解析、黑边裁剪、变化检测、非文字区域检测、JPEG 编码 |
| `capture_mcp/config.py` | 环境变量配置 |
| `capture_mcp/__main__.py` | 程序入口与 `--list` / `--probe` / `--ocr-test` 诊断 |
| `esp32-hid/` | ESP32-S2 USB-HID 固件、网页控制台、编译/刷机脚本和硬件说明 |
| `tests/` | 纯函数单测、OCR 版面与缓存测试、HID 客户端 mock 测试（无硬件也能跑） |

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
| 鼠标只有相对位移，模型不知道指针坐标 | 键鼠工具和看图工具在同一个服务里，模型按"截图 → 小步移动 → 截图确认 → 点击"的闭环操作 |
| ESP32 WebServer 单连接、并发请求可能打架 | 客户端把所有键鼠请求加锁串行化；发现/健康检查与工具调用使用同一把锁 |
