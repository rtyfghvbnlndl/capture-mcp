# ESP32-S2 USB-HID 桥接器（capture-mcp 的可选物理键鼠）

把一块 ESP32-S2 开发板变成 **Wi-Fi 无线 USB 键盘 + 鼠标**：插在被控制电脑的 USB 口上，运行 capture-mcp 的电脑通过局域网 HTTP 调用它，就能对另一台设备进行真实的 USB HID 键鼠操作。capture-mcp 的 Python 服务已经内置了对应的 14 个 MCP 工具（见主 [README](../README.md)），不需要再单独运行 Node 服务。

```
被看的 / 被控的电脑
  ├─ HDMI 输出 ──▶ USB HDMI 采集卡 ──▶ 运行 capture-mcp 的电脑（截图、OCR）
  └─ USB 口   ◀── ESP32-S2 USB-HID ◀── Wi-Fi / HTTP ◀── 同一台运行 capture-mcp 的电脑
```

## 硬件

- 推荐板卡：**WEMOS LOLIN S2 Mini**（ESP32-S2，4MB Flash，原生 USB OTG，无 PSRAM 也可）
- Wi-Fi 仅支持 2.4GHz；ESP32-S2 没有蓝牙
- 固件把板子枚举为 USB 复合设备：`HID Keyboard Device` + `HID-compliant mouse` + 一个 CDC 调试串口
- 支持：文本输入（ASCII 可打印字符 + `\n` `\r` `\t`，带 Shift 的字符自动处理）、单键/组合键、鼠标相对移动、单击/多击、按下/松开、拖动、上下左右滚轮，以及一键松开全部键鼠

## 目录

```
esp32-hid/
├─ firmware/esp32_hid_bridge/
│  ├─ esp32_hid_bridge.ino   # 固件主程序（USB HID/CDC、Wi-Fi、HTTP API、UDP 发现）
│  ├─ config.h               # 版本、重试策略、引脚、日志开关
│  └─ web_ui.h               # 由 scripts/embed_web.py 自动生成，勿手改
├─ web/index.html            # 网页控制台源码（单文件、离线、中文）
├─ scripts/
│  ├─ embed_web.py           # 把 web/index.html 嵌入 web_ui.h
│  ├─ build.py               # 编译固件到 build/firmware/
│  └─ flash.py               # 自动进下载模式并刷机（Windows）
└─ README.md
```

## 编译与刷机

需要：

- [arduino-cli](https://arduino.github.io/arduino-cli/)（在 `PATH` 里、通过 `ARDUINO_CLI` 指定，或放在 `esp32-hid/.tools/`）
- ESP32 Arduino core **4.0.0**：`arduino-cli core install esp32:esp32@4.0.0`
- ArduinoJson **6.21.3**：`arduino-cli lib install ArduinoJson@6.21.3`
- `esptool`（刷机）：`pip install esptool`

```powershell
# 编译（会先重新嵌入网页）
python scripts\build.py

# 刷机：板子在运行固件且 USB 可用时全自动（default-reset 进 ROM -> 写入 -> watchdog 复位）
python scripts\flash.py

# 板子没枚举 USB 时：按住 BOOT -> 点按 RESET -> 松开 BOOT，再指定端口刷机
python scripts\flash.py --port COM8
```

FQBN：

```
esp32:esp32:esp32s2:CDCOnBoot=default,PSRAM=disabled,PartitionScheme=no_ota,FlashMode=dio,FlashFreq=80,FlashSize=4M
```

写入地址（`no_ota` 分区）：`0x1000` bootloader、`0x8000` partitions、`0xe000` boot_app0、`0x10000` app。非 Windows 系统可按这些偏移用 `python -m esptool write-flash` 手动刷写。

**实现要点**

1. `CDCOnBoot` 必须是 `default`（Disabled）：core 4.x 在 `CDCOnBoot=Enabled` 时会先自动 `USB.begin()` 导致描述符冻结，固件自己再注册 HID 会枚举异常。
2. 启动顺序必须是：Wi-Fi（STA 或 AP）→ `server.begin()` → `udp.begin()` → mDNS，否则 core 4.x 会 panic。
3. 刷机后用 `--after watchdog-reset` 复位比较稳定；`flash.py` 固定使用它。

## 首次配网

1. 设备开机后若没有保存的 Wi-Fi（或连接失败），会开启开放热点 **`ESP32-HID-Setup`**。
2. 用手机或电脑连这个热点，打开 `http://192.168.4.1/`，在 Wi-Fi 页选择 2.4GHz 网络并填密码。
3. 连接成功后设备加入局域网并关闭热点；之后可以访问 `http://<设备IP>/` 或 `http://esp32-hid.local/`，capture-mcp 也可以通过 UDP 广播（端口 4210）自动发现它。
4. 也可以通过 MCP 工具配网：在 AP 模式下把 `ESP32_HID_HOST` 设为 `192.168.4.1`，或先让本机连上热点，再调用 `wifi_scan` / `wifi_connect`。

Wi-Fi 重试策略：开机、`wifi_connect` 和运行中断线重连都最多尝试 3 次（每次 10 秒）；全部失败会自动开启 `ESP32-HID-Setup` 热点，不会失联。

> ESP32-S2 只支持 2.4GHz Wi-Fi。AP+STA 同时工作时单射频需要分时扫描/关联，连接热点上的客户端可能短暂掉线。

## 通过 capture-mcp MCP 使用

不需要单独启动本目录的服务；`capture-mcp` 会自动发现并缓存设备（或读取环境变量 `ESP32_HID_HOST`）。可用工具：

| 工具 | 作用 |
|---|---|
| `hid_discover` | UDP 广播发现设备，返回设备 JSON 列表 |
| `hid_status` | 读取设备状态（mode/ip/ssid/rssi/hid_ready/uptime 等） |
| `keyboard_type` | 输入文本（ASCII + `\n` `\r` `\t`，最多 1024 字符，其他字符被跳过） |
| `keyboard_key` | 单键或组合键：`keys:["CTRL","C"]` 或 `combo:"ctrl+c"`（最多 8 键） |
| `keyboard_release` | 松开全部键盘键 |
| `mouse_move` | 相对移动 `{dx, dy}`（每轴单次 ±5000px，固件自动分片） |
| `mouse_click` | 点击 `{button?, count?}`，默认左键 1 次，count 1–5 |
| `mouse_drag` | 按住 → 相对移动 `{dx, dy}` → 松开（移动失败也会尝试松开） |
| `mouse_scroll` | 滚轮 `{dy, dx?}`，正 dy 向上、正 dx 向右 |
| `mouse_button` | 按下或松开某个鼠标键：`{button, action:"down"|"up"}` |
| `hid_release_all` | 松开全部键盘键和鼠标键（安全操作） |
| `wifi_scan` | 扫描附近 2.4GHz Wi-Fi |
| `wifi_connect` | 连接 Wi-Fi `{ssid, password?}`，最长等待约 60 秒；成功后自动重新发现新 IP |
| `wifi_forget` | 忘记已保存的 Wi-Fi 并重启到 AP 配网模式 |

环境变量（可选）：`ESP32_HID_HOST`（固定 `host` / `host:port`，跳过发现，AP 模式下可设 `192.168.4.1`）、`ESP32_HID_PORT`（默认 80）、`ESP32_HID_TOKEN`（设置后每个请求带 `X-HID-Token` 头）、`ESP32_HID_DISCOVERY_PORT`（默认 4210）、`ESP32_HID_TIMEOUT_MS`（默认 4000）、`ESP32_HID_DEBUG=1`（stderr 调试日志）。

## 网页控制台与 HTTP API

浏览器打开 `http://<设备IP>/` 或 `http://esp32-hid.local/`：包含 **键盘**（文本、组合键、特殊键）、**鼠标**（触控板、灵敏度、左右中键/双击、拖拽锁、滚轮）、**Wi-Fi**（扫描/连接/忘记）和 **设备**（状态/重启）四个标签页，顶栏有常驻的“松开全部按键”按钮。

HTTP API（基地址 `http://<ip>:80`，POST 请求体为 JSON，响应 `{"ok":true,...}` 或 `{"ok":false,"error":"..."}`）：

| 方法与路径 | 请求体 | 说明 |
|---|---|---|
| `GET /api/status` | – | 设备状态（mode/ip/ssid/rssi/hid_ready/uptime_ms 等） |
| `GET /api/wifi/scan` | – | 扫描附近 2.4GHz 网络 |
| `POST /api/wifi/connect` | `{ssid, password?}` | 最多尝试 3 次；失败自动回退 AP |
| `POST /api/wifi/forget` | `{}` | 清除凭据并重启到 AP |
| `POST /api/system/reboot` | `{}` | 重启设备 |
| `POST /api/keyboard/type` | `{text}` | 输入文本（≤1024 字符），返回 `{ok, typed, skipped}` |
| `POST /api/keyboard/key` | `{keys:[...]}` | 组合键（修饰键先按、普通键后按，反序释放） |
| `POST /api/keyboard/release` | `{}` | 松开全部键盘键 |
| `POST /api/mouse/move` | `{dx, dy}` | 相对移动 |
| `POST /api/mouse/click` | `{button?, count?}` | 点击（count 1–5） |
| `POST /api/mouse/down` / `up` | `{button?}` | 按下 / 松开鼠标键 |
| `POST /api/mouse/scroll` | `{dy, dx?}` | 滚轮（±100） |
| `POST /api/hid/release` | `{}` | 松开全部键盘键和鼠标键 |

键名：字母 `A`–`Z`、数字 `0`–`9`（不隐式加 Shift）；修饰键 `CTRL` / `SHIFT` / `ALT` / `GUI`（别名 `WIN`、`WINDOWS`、`META`、`CMD`、`COMMAND`、`SUPER`、`LGUI`），以及 `RCTRL`、`RSHIFT`、`RALT`/`ALTGR`、`RGUI`/`RWIN`；`ENTER`/`RETURN`、`ESC`/`ESCAPE`、`TAB`、`SPACE`、`BACKSPACE`/`BKSP`、`DELETE`/`DEL`、`INSERT`、`HOME`、`END`、`PAGEUP`/`PGUP`、`PAGEDOWN`/`PGDN`、`UP`/`DOWN`/`LEFT`/`RIGHT`、`CAPSLOCK`、`NUMLOCK`、`SCROLLLOCK`、`PRINTSCREEN`、`PAUSE`、`MENU`/`APP`、`F1`–`F24`；标点名 `PLUS`、`MINUS`、`EQUALS`、`LBRACKET`、`RBRACKET`、`BACKSLASH`、`SEMICOLON`、`QUOTE`、`GRAVE`、`COMMA`、`PERIOD`、`SLASH`，以及单字符 `- = [ ] \ ; ' , . /`（反引号用键名 `GRAVE`）。

## 安全与限制

- 这是**远程 HID 输入设备**，等价于远程键鼠控制。默认没有鉴权（仅靠局域网隔离），**只用于可信网络，不要把端口转发到公网**。
- AP 配网热点 `ESP32-HID-Setup` 是开放的，配网完成后会自动关闭。
- 板子插在哪台电脑上，键鼠就作用于哪台电脑；调试时注意当前焦点窗口，避免误输入或误点击。
- 键盘按 **US 布局**发送；目标机在中文输入法下请先切到英文。中文、emoji 等非 ASCII 字符会被跳过。
- 鼠标只有**相对位移**，没有绝对坐标。按坐标点击需要配合截图做“移动 → 截图 → 修正 → 点击”的闭环（capture-mcp 已把看图工具和键鼠工具放在同一个服务里）。
- 网页服务为单连接（WebServer 默认 backlog 1），偶发 5 秒空响应时重试即可。
- 不是 NKRO；需要 USB HID 认证的游戏机等设备不保证可用；目标 USB 口需要能提供足够供电。
