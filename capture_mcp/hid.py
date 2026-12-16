"""ESP32-S2 USB-HID bridge client: physical keyboard and mouse control of the other computer.

Talks to the firmware in ``esp32-hid/firmware`` over its LAN HTTP API and finds the device
with a UDP broadcast probe (port 4210 by default). The MCP tools live in ``server.py``.

Endpoint resolution (same rules as the ESP32 side):
  1. ``ESP32_HID_HOST`` (``host``, ``host:port`` or ``http://host:port``) - fixed, no discovery
  2. cached endpoint, confirmed with a quick ``GET /api/status``
  3. UDP discovery, then probe every reply with ``GET /api/status``; cache the first healthy one

Only the Python standard library is used (no extra dependency for the HID tools).
"""

from __future__ import annotations

import ipaddress
import json
import logging
import os
import select
import socket
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass

log = logging.getLogger(__name__)

DISCOVERY_MAGIC = b"ESP32HID_DISCOVER"
DISCOVERY_DEVICE_TYPE = "esp32-hid"
DISCOVERY_WAIT_S = 1.25
CACHE_HEALTH_TIMEOUT_S = 1.5
CANDIDATE_PROBE_TIMEOUT_S = 1.5
# The firmware retries a Wi-Fi join up to 3 x 10 s before replying.
WIFI_CONNECT_MIN_TIMEOUT_S = 60.0
MAX_TEXT_LENGTH = 1024
MAX_KEYS = 8

BUTTONS = ("left", "right", "middle")

# Let urllib ignore HTTP(S)_PROXY: the bridge is on the local network and a proxy would break it.
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class HidError(RuntimeError):
    """Validation / device / transport error meant to be shown to the model."""


class NetworkError(HidError):
    """The ESP32 could not be reached (timeout, connection refused, ...)."""


# ---------------------------------------------------------------- configuration

def _env_int(name: str, default: int, lo: int, hi: int) -> int:
    raw = os.environ.get(name, "").strip()
    try:
        value = int(raw) if raw else default
    except ValueError:
        return default
    return value if lo <= value <= hi else default


@dataclass
class HidConfig:
    host: str = ""              # fixed endpoint override; empty = UDP discovery
    port: int = 80              # HTTP port (also default port for ESP32_HID_HOST without :port)
    token: str = ""             # sent as X-HID-Token when set
    discovery_port: int = 4210  # UDP port for ESP32HID_DISCOVER probes
    timeout_s: float = 4.0      # default HTTP timeout
    debug: bool = False

    @classmethod
    def from_env(cls) -> "HidConfig":
        return cls(
            host=os.environ.get("ESP32_HID_HOST", "").strip(),
            port=_env_int("ESP32_HID_PORT", 80, 1, 65535),
            token=os.environ.get("ESP32_HID_TOKEN", ""),
            discovery_port=_env_int("ESP32_HID_DISCOVERY_PORT", 4210, 1, 65535),
            timeout_s=_env_int("ESP32_HID_TIMEOUT_MS", 4000, 1, 600000) / 1000.0,
            debug=os.environ.get("ESP32_HID_DEBUG") == "1",
        )


@dataclass
class Endpoint:
    host: str
    port: int
    source: str  # "env" | "cache" | "discovered"


# ---------------------------------------------------------------- discovery

def local_ipv4_addresses() -> list[str]:
    """Best-effort local IPv4 addresses (used to derive directed broadcast targets)."""
    ips: set[str] = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("192.0.2.1", 9))  # UDP connect sends nothing; picks the default-route IP
            ips.add(s.getsockname()[0])
        finally:
            s.close()
    except OSError:
        pass
    return sorted(ip for ip in ips if not ip.startswith("127.") and ip != "0.0.0.0")


def discovery_targets() -> list[str]:
    """255.255.255.255 plus the /24 broadcast of every local IPv4 address (typical LAN mask)."""
    targets = ["255.255.255.255"]
    for ip in local_ipv4_addresses():
        try:
            bcast = str(ipaddress.IPv4Network(f"{ip}/24", strict=False).broadcast_address)
        except ValueError:
            continue
        if bcast not in targets:
            targets.append(bcast)
    return targets


def normalize_discovery_reply(reply, addr) -> dict | None:
    if not isinstance(reply, dict) or reply.get("type") != DISCOVERY_DEVICE_TYPE:
        return None
    host = reply.get("ip") if isinstance(reply.get("ip"), str) else ""
    host = host.strip() or (addr[0] if addr else "")
    if not host:
        return None
    try:
        port = int(reply.get("port", 80))
    except (TypeError, ValueError):
        port = 80
    if not 1 <= port <= 65535:
        port = 80

    def text(key: str) -> str:
        return reply.get(key) if isinstance(reply.get(key), str) else ""

    return {
        "type": DISCOVERY_DEVICE_TYPE,
        "name": text("name") or "esp32-hid",
        "version": text("version"),
        "ip": host,
        "port": port,
        "mac": text("mac"),
        "mode": text("mode"),
        "ssid": text("ssid"),
    }


def discover_devices(cfg: HidConfig, wait_s: float = DISCOVERY_WAIT_S,
                     targets: list[str] | None = None) -> list[dict]:
    """Broadcast ESP32HID_DISCOVER on the UDP discovery port and collect replies."""
    dests = list(targets) if targets is not None else discovery_targets()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.bind(("", 0))
        sent = 0
        for target in dests:
            try:
                sock.sendto(DISCOVERY_MAGIC, (target, cfg.discovery_port))
                sent += 1
            except OSError as e:
                log.debug("discovery probe to %s:%s failed: %s", target, cfg.discovery_port, e)
        if sent == 0:
            raise HidError(f"UDP discovery could not send any probe on port {cfg.discovery_port}. "
                           "Check local firewall/network settings.")
        log.debug("discovery probe %s -> %s:%s", DISCOVERY_MAGIC.decode(),
                  ",".join(dests), cfg.discovery_port)

        devices: list[dict] = []
        seen: set[tuple[str, int]] = set()
        deadline = time.monotonic() + wait_s
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                ready, _, _ = select.select([sock], [], [], remaining)
            except (OSError, ValueError):
                break
            if not ready:
                break
            try:
                msg, addr = sock.recvfrom(4096)
            except OSError:
                break
            try:
                reply = json.loads(msg.decode("utf-8", errors="replace"))
            except ValueError:
                log.debug("ignoring non-JSON discovery reply from %s", addr[0] if addr else "?")
                continue
            device = normalize_discovery_reply(reply, addr)
            if device is None:
                continue
            key = (device["ip"], device["port"])
            if key in seen:
                continue
            seen.add(key)
            devices.append(device)
            log.debug("discovery reply from %s -> %s:%s", addr[0], device["ip"], device["port"])
        return devices
    finally:
        sock.close()


# ---------------------------------------------------------------- HTTP client

def _format_host_for_url(host: str) -> str:
    return f"[{host}]" if ":" in host and not host.startswith("[") else host


def _endpoint_url(endpoint: Endpoint, path: str) -> str:
    return f"http://{_format_host_for_url(endpoint.host)}:{endpoint.port}{path}"


def _parse_port(text: str, original: str) -> int:
    if not text.isdigit() or not 1 <= int(text) <= 65535:
        raise HidError(f'Invalid ESP32_HID_HOST "{original}": port must be an integer from 1 to 65535.')
    return int(text)


def parse_host_override(raw: str, default_port: int = 80) -> Endpoint:
    """Parse "host", "host:port", "[v6]:port" or "http://host:port/" into an Endpoint."""
    original = str(raw).strip()
    value = original
    if value.lower().startswith(("http://", "https://")):
        value = value.split("://", 1)[1]
    value = value.split("/", 1)[0]
    if not value:
        raise HidError(f'Invalid ESP32_HID_HOST "{original}": expected "host" or "host:port" '
                       "(for example 192.168.4.1).")

    host = value
    port = default_port
    if value.startswith("["):
        close = value.find("]")
        if close == -1:
            raise HidError(f'Invalid ESP32_HID_HOST "{original}": missing closing "]" for the bracketed IPv6 host.')
        host = value[1:close]
        rest = value[close + 1:]
        if rest:
            if not rest.startswith(":"):
                raise HidError(f'Invalid ESP32_HID_HOST "{original}": unexpected text after "]". Expected "host:port".')
            if rest[1:]:
                port = _parse_port(rest[1:], original)
    elif value.count(":") == 1:
        host, port_text = value.split(":", 1)
        if port_text:
            port = _parse_port(port_text, original)
    if not host or any(ch.isspace() for ch in host):
        raise HidError(f'Invalid ESP32_HID_HOST "{original}": expected "host" or "host:port" '
                       "(for example 192.168.4.1).")
    return Endpoint(host, port, "env")


def _snippet(text: str, max_len: int = 320) -> str:
    compact = " ".join(str(text).split())
    return compact if len(compact) <= max_len else compact[:max_len] + "..."


def _describe_url_error(reason) -> str:
    if reason is None:
        return "unknown network error"
    return str(reason) or type(reason).__name__


def _request_json(cfg: HidConfig, endpoint: Endpoint, method: str, path: str,
                  body=None, timeout_s: float | None = None):
    timeout = timeout_s if timeout_s and timeout_s > 0 else cfg.timeout_s
    url = _endpoint_url(endpoint, path)
    headers = {"Accept": "application/json"}
    if cfg.token:
        headers["X-HID-Token"] = cfg.token
    data = None
    if method not in ("GET", "HEAD"):
        headers["Content-Type"] = "application/json"
        data = json.dumps({} if body is None else body).encode("utf-8")
    request = urllib.request.Request(url, data=data, headers=headers, method=method)

    if endpoint.source == "env":
        note = (f' The endpoint is fixed by ESP32_HID_HOST="{cfg.host}"; '
                "verify that host/port and that the device is reachable.")
    else:
        note = " Make sure the device is powered and on the same Wi-Fi network; its IP address may have changed."

    def net_error(detail: str, timed_out: bool) -> NetworkError:
        if timed_out:
            return NetworkError(f"Request to ESP32 timed out after {timeout * 1000:.0f} ms: "
                                f"{method} {url}.{note}")
        return NetworkError(f"Could not reach ESP32 at {url} ({method} {path}): {detail}.{note}")

    try:
        with _OPENER.open(request, timeout=timeout) as resp:
            status = resp.status
            raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        try:
            raw = e.read().decode("utf-8", errors="replace")
        except Exception:  # noqa: BLE001 - body is only for diagnostics
            raw = ""
        data_obj = None
        try:
            data_obj = json.loads(raw) if raw.strip() else None
        except ValueError:
            pass
        device_error = ""
        if isinstance(data_obj, dict) and isinstance(data_obj.get("error"), str):
            device_error = data_obj["error"]
        status_text = f"HTTP {e.code}" + (f" {e.reason}" if e.reason else "")
        body_part = f" Response body: {_snippet(raw)}" if raw.strip() else " Response body: (empty)"
        raise HidError(f"ESP32 request failed: {status_text} for {method} {path}"
                       f"{' - ' + device_error if device_error else ''}.{body_part}") from None
    except urllib.error.URLError as e:
        reason = e.reason
        timed_out = isinstance(reason, (socket.timeout, TimeoutError)) or "timed out" in str(reason).lower()
        raise net_error(_describe_url_error(reason), timed_out) from None
    except (socket.timeout, TimeoutError):
        raise net_error(f"timed out after {timeout * 1000:.0f} ms", True) from None
    except OSError as e:
        raise net_error(str(e) or type(e).__name__, False) from None

    if not 200 <= status < 300:  # urllib already raises HTTPError for these; kept for safety
        raise HidError(f"ESP32 request failed: HTTP {status} for {method} {path}.")
    if not raw.strip():
        return {}
    try:
        result = json.loads(raw)
    except ValueError:
        raise HidError(f"ESP32 returned a non-JSON response for {method} {path} "
                       f"(HTTP {status}): {_snippet(raw)}") from None
    if isinstance(result, dict) and result.get("ok") is False:
        err = result.get("error") if isinstance(result.get("error"), str) else _snippet(raw)
        raise HidError(f"ESP32 reported an error for {method} {path}: {err}")
    return {} if result is None else result


# ---------------------------------------------------------------- argument parsing (lenient, for small models)

def as_int(value, name: str, *, default: int | None = None,
           lo: int | None = None, hi: int | None = None) -> int:
    if value is None:
        if default is None:
            raise HidError(f'Missing required integer argument "{name}".')
        return default
    if isinstance(value, bool):
        raise HidError(f'Argument "{name}" must be an integer (got {value!r}).')
    number: int | None = None
    if isinstance(value, int):
        number = value
    elif isinstance(value, float) and value.is_integer():
        number = int(value)
    elif isinstance(value, str):
        text = value.strip()
        try:
            number = int(text, 10)
        except ValueError:
            try:
                f = float(text)
                if f.is_integer():
                    number = int(f)
            except ValueError:
                number = None
    if number is None:
        raise HidError(f'Argument "{name}" must be an integer (got {value!r}).')
    if (lo is not None and number < lo) or (hi is not None and number > hi):
        if lo is not None and hi is not None:
            where = f"between {lo} and {hi}"
        elif lo is not None:
            where = f"at least {lo}"
        else:
            where = f"at most {hi}"
        raise HidError(f'Argument "{name}" must be {where} (got {number}).')
    return number


def as_text(value, name: str, *, default: str | None = None, min_len: int = 1,
            max_len: int | None = None) -> str:
    if value is None:
        if default is None:
            raise HidError(f'Missing required argument "{name}" (string).')
        value = default
    elif isinstance(value, bool):
        raise HidError(f'Argument "{name}" must be a string (got {value!r}).')
    elif isinstance(value, (int, float)):
        value = str(value)
    if not isinstance(value, str):
        raise HidError(f'Argument "{name}" must be a string (got {value!r}).')
    if len(value) < min_len:
        raise HidError(f'Argument "{name}" must be a non-empty string.')
    if max_len is not None and len(value) > max_len:
        raise HidError(f'Argument "{name}" must be at most {max_len} characters (got {len(value)}).')
    return value


def as_button(value, default: str | None = None, *, required: bool = False) -> str:
    if value is None:
        if required:
            raise HidError('Missing required argument "button" (one of "left", "right", "middle").')
        value = default
    if isinstance(value, str):
        name = value.strip().lower()
        name = {"l": "left", "r": "right", "m": "middle", "center": "middle"}.get(name, name)
        if name in BUTTONS:
            return name
    raise HidError(f'Argument "button" must be one of "left", "right", "middle" (got {value!r}).')


def as_action(value) -> str:
    if isinstance(value, str):
        name = value.strip().lower()
        if name in ("down", "press", "hold"):
            return "down"
        if name in ("up", "release"):
            return "up"
    raise HidError(f'Argument "action" must be "down" or "up" (got {value!r}).')


# ---------------------------------------------------------------- keyboard key names

LETTER_KEYS = list("ABCDEFGHIJKLMNOPQRSTUVWXYZ")
DIGIT_KEYS = list("0123456789")
FUNCTION_KEYS = [f"F{i}" for i in range(1, 25)]
NAMED_KEYS = [
    # modifiers
    "CTRL", "CONTROL", "LCTRL", "SHIFT", "LSHIFT", "ALT", "LALT", "GUI", "LGUI",
    "RCTRL", "RIGHT_CTRL", "RSHIFT", "RIGHT_SHIFT", "RALT", "ALTGR", "RIGHT_ALT",
    "RGUI", "RWIN", "RIGHT_GUI",
    # editing / navigation
    "ENTER", "RETURN", "ESC", "ESCAPE", "TAB", "SPACE", "BACKSPACE", "BKSP",
    "CAPSLOCK", "CAPS_LOCK", "PRINTSCREEN", "PSCREEN", "PRTSC", "SCROLLLOCK",
    "PAUSE", "BREAK", "INSERT", "INS", "HOME", "PAGEUP", "PGUP", "DELETE", "DEL",
    "END", "PAGEDOWN", "PGDN", "UP", "UP_ARROW", "DOWN", "DOWN_ARROW",
    "LEFT", "LEFT_ARROW", "RIGHT", "RIGHT_ARROW", "NUMLOCK", "NUM_LOCK",
    "MENU", "APP", "APPLICATION",
    # punctuation keys by name (physical keys, no shift)
    "PLUS", "MINUS", "EQUALS", "EQUAL", "LBRACKET", "RBRACKET", "BACKSLASH",
    "SEMICOLON", "QUOTE", "GRAVE", "COMMA", "PERIOD", "SLASH",
]
SINGLE_CHAR_KEYS = set("-=[]\\;'`,./")
VALID_KEYS = set(LETTER_KEYS + DIGIT_KEYS + FUNCTION_KEYS + NAMED_KEYS)
KEY_ALIASES = {
    "WIN": "GUI", "WINDOWS": "GUI", "META": "GUI", "CMD": "GUI", "COMMAND": "GUI",
    "SUPER": "GUI",
}
KEY_NAMES_TEXT = (
    "letters A-Z; digits 0-9; modifiers CTRL, SHIFT, ALT, GUI (aliases WIN, WINDOWS, META, CMD, "
    "COMMAND, SUPER, LGUI), right-side RCTRL, RSHIFT, RALT/ALTGR, RGUI; ENTER, ESC, TAB, SPACE, "
    "BACKSPACE, DELETE, INSERT, HOME, END, PAGEUP, PAGEDOWN, UP, DOWN, LEFT, RIGHT; F1-F24; "
    "CAPSLOCK, NUMLOCK, PRINTSCREEN, PAUSE, MENU; PLUS, MINUS, EQUALS, LBRACKET, RBRACKET, "
    "BACKSLASH, SEMICOLON, QUOTE, GRAVE, COMMA, PERIOD, SLASH; single characters like - = [ ] \\ ; ' ` , . /"
)


def normalize_key_name(raw) -> str:
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        raw = str(raw)
    if not isinstance(raw, str):
        raise HidError(f"Key names must be strings (got {raw!r}).")
    if raw == " ":
        return "SPACE"
    trimmed = raw.strip()
    if not trimmed:
        raise HidError("Key names cannot be empty.")
    upper = trimmed.upper()
    canonical = KEY_ALIASES.get(upper, upper)
    if canonical in VALID_KEYS or trimmed in SINGLE_CHAR_KEYS or upper in SINGLE_CHAR_KEYS:
        return canonical
    raise HidError(f'Unknown key name "{trimmed}". Valid key names: {KEY_NAMES_TEXT}.')


def parse_keys(keys, combo) -> list[str]:
    """Accept keys as a list or a combo string, and combo as a string or a list (small models)."""
    has_keys = keys is not None
    has_combo = combo is not None
    if not has_keys and not has_combo:
        raise HidError('Provide "keys" (a list of 1-8 key names, e.g. ["CTRL","C"]) '
                       'or "combo" (e.g. "ctrl+c").')
    if has_keys:
        if isinstance(keys, str):
            raw_items: list = keys.split("+") if "+" in keys and keys.strip() != "+" else [keys]
        elif isinstance(keys, (list, tuple)):
            raw_items = list(keys)
        else:
            raise HidError('Argument "keys" must be a list of 1-8 key names (e.g. ["CTRL","C"]) '
                           f'(got {keys!r}).')
    else:
        if isinstance(combo, str):
            raw_items = [part for part in combo.split("+") if part.strip()]
        elif isinstance(combo, (list, tuple)):
            raw_items = list(combo)
        else:
            raise HidError('Argument "combo" must be a string such as "ctrl+shift+esc" '
                           f'(got {combo!r}).')
    if not 1 <= len(raw_items) <= MAX_KEYS:
        raise HidError(f'Need between 1 and {MAX_KEYS} key names per call (got {len(raw_items)}).')
    return [normalize_key_name(k) for k in raw_items]


def pretty(value) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2)


# ---------------------------------------------------------------- bridge client

NO_DEVICE_GUIDANCE = (
    "Make sure the ESP32 is powered on and connected to the same Wi-Fi network as this computer. "
    'If the device is in AP config mode, connect this computer to Wi-Fi "ESP32-HID-Setup" '
    "(the device is at 192.168.4.1) and/or set ESP32_HID_HOST=192.168.4.1, then try again."
)


def no_device_message(detail: str, discovery_port: int) -> str:
    extra = f" {detail}" if detail else ""
    return (f"No ESP32-HID device found.{extra} {NO_DEVICE_GUIDANCE} "
            f"UDP discovery was sent on port {discovery_port}.")


class HidBridge:
    """Caches the discovered device endpoint and serializes tool calls (one at a time)."""

    def __init__(self, cfg: HidConfig | None = None):
        self.cfg = cfg or HidConfig.from_env()
        self._cache: Endpoint | None = None
        self._lock = threading.Lock()

    # endpoint resolution ------------------------------------------------
    def _is_healthy(self, endpoint: Endpoint, timeout_s: float) -> bool:
        try:
            data = _request_json(self.cfg, endpoint, "GET", "/api/status", timeout_s=timeout_s)
            return isinstance(data, dict) and data.get("ok") is True
        except HidError as e:
            log.debug("health check %s:%s failed: %s", endpoint.host, endpoint.port, e)
            return False

    def _invalidate(self, endpoint: Endpoint | None) -> None:
        if self._cache and endpoint and (self._cache.host, self._cache.port) == (endpoint.host, endpoint.port):
            self._cache = None
            log.debug("cleared cached endpoint %s:%s", endpoint.host, endpoint.port)

    def resolve_endpoint(self, force_rediscover: bool = False) -> Endpoint:
        if self.cfg.host:
            parsed = parse_host_override(self.cfg.host, self.cfg.port)
            return Endpoint(parsed.host, parsed.port, "env")
        if not force_rediscover and self._cache is not None:
            candidate = self._cache
            if self._is_healthy(candidate, CACHE_HEALTH_TIMEOUT_S):
                return Endpoint(candidate.host, candidate.port, "cache")
            self._cache = None
        devices = discover_devices(self.cfg)
        for device in devices:
            candidate = Endpoint(device["ip"], device["port"], "discovered")
            if self._is_healthy(candidate, CANDIDATE_PROBE_TIMEOUT_S):
                self._cache = Endpoint(candidate.host, candidate.port, "discovered")
                log.debug("resolved ESP32 at %s:%s via UDP discovery", candidate.host, candidate.port)
                return candidate
            log.debug("discovery candidate %s:%s failed /api/status probe", candidate.host, candidate.port)
        detail = (f"{len(devices)} device(s) replied to UDP discovery but none answered GET /api/status."
                  if devices else "")
        raise HidError(no_device_message(detail, self.cfg.discovery_port))

    def _call_api(self, method: str, path: str, body=None, timeout_s: float | None = None,
                  endpoint: Endpoint | None = None):
        ep = endpoint or self.resolve_endpoint()
        try:
            data = _request_json(self.cfg, ep, method, path, body, timeout_s=timeout_s)
        except NetworkError:
            if ep.source != "env":
                self._invalidate(ep)
            raise
        return data, ep

    # discovery / status --------------------------------------------------
    def discover(self) -> str:
        with self._lock:
            devices = discover_devices(self.cfg)
            count = len(devices)
            headline = f"Discovered {count} ESP32-HID device{'' if count == 1 else 's'}."
            if count == 0:
                headline += (f" No device replied to UDP discovery on port {self.cfg.discovery_port}. "
                             f"{NO_DEVICE_GUIDANCE}")
            return f"{headline}\n{pretty(devices)}"

    def status(self) -> str:
        with self._lock:
            data, _ = self._call_api("GET", "/api/status")
            return pretty(data)

    # keyboard ------------------------------------------------------------
    def keyboard_type(self, text) -> str:
        with self._lock:
            text = as_text(text, "text", min_len=1, max_len=MAX_TEXT_LENGTH)
            timeout = max(self.cfg.timeout_s, 5.0 + 0.015 * len(text))
            data, _ = self._call_api("POST", "/api/keyboard/type", {"text": text}, timeout_s=timeout)
            return pretty(data)

    def keyboard_key(self, keys=None, combo=None) -> str:
        with self._lock:
            normalized = parse_keys(keys, combo)
            data, _ = self._call_api("POST", "/api/keyboard/key", {"keys": normalized})
            return pretty(data)

    def keyboard_release(self) -> str:
        with self._lock:
            data, _ = self._call_api("POST", "/api/keyboard/release", {})
            return pretty(data)

    # mouse ---------------------------------------------------------------
    def mouse_move(self, dx, dy) -> str:
        with self._lock:
            dx, dy = as_int(dx, "dx"), as_int(dy, "dy")
            data, _ = self._call_api("POST", "/api/mouse/move", {"dx": dx, "dy": dy})
            return pretty(data)

    def mouse_click(self, button="left", count=1) -> str:
        with self._lock:
            button = as_button(button, "left")
            count = as_int(count, "count", default=1, lo=1, hi=5)
            data, _ = self._call_api("POST", "/api/mouse/click", {"button": button, "count": count})
            return pretty(data)

    def mouse_drag(self, dx, dy, button="left") -> str:
        with self._lock:
            dx, dy = as_int(dx, "dx"), as_int(dy, "dy")
            button = as_button(button, "left")
            endpoint = self.resolve_endpoint()
            errors: list[str] = []
            steps: dict = {}

            def step(name: str, path: str, body) -> bool:
                try:
                    steps[name] = _request_json(self.cfg, endpoint, "POST", path, body)
                    return True
                except NetworkError as e:
                    if endpoint.source != "env":
                        self._invalidate(endpoint)
                    errors.append(f"{name} failed: {e}")
                except HidError as e:
                    errors.append(f"{name} failed: {e}")
                return False

            down_ok = step("down", "/api/mouse/down", {"button": button})
            if down_ok:
                step("move", "/api/mouse/move", {"dx": dx, "dy": dy})
            # Always attempt the release, even when down or move failed.
            up_ok = step("up", "/api/mouse/up", {"button": button})
            if errors:
                if up_ok:
                    release_note = f'The mouse button "{button}" was released (up succeeded).'
                else:
                    release_note = (f'WARNING: releasing mouse button "{button}" also failed; the button may '
                                    'still be held. Call hid_release_all or retry mouse_button with action "up".')
                raise HidError(f"mouse_drag failed: {'; '.join(errors)}. {release_note}")
            return pretty({"ok": True, "button": button, "dx": dx, "dy": dy, "steps": steps})

    def mouse_scroll(self, dy, dx=0) -> str:
        with self._lock:
            dy = as_int(dy, "dy")
            dx = as_int(dx, "dx", default=0)
            data, _ = self._call_api("POST", "/api/mouse/scroll", {"dy": dy, "dx": dx})
            return pretty(data)

    def mouse_button(self, button, action) -> str:
        with self._lock:
            button = as_button(button, required=True)
            action = as_action(action)
            path = "/api/mouse/down" if action == "down" else "/api/mouse/up"
            data, _ = self._call_api("POST", path, {"button": button})
            return pretty(data)

    def release_all(self) -> str:
        with self._lock:
            data, _ = self._call_api("POST", "/api/hid/release", {})
            return pretty(data)

    # Wi-Fi provisioning --------------------------------------------------
    def wifi_scan(self) -> str:
        with self._lock:
            data, _ = self._call_api("GET", "/api/wifi/scan")
            return pretty(data)

    def wifi_connect(self, ssid, password="") -> str:
        with self._lock:
            ssid = as_text(ssid, "ssid", min_len=1)
            password = as_text(password, "password", default="", min_len=0)
            timeout = max(WIFI_CONNECT_MIN_TIMEOUT_S, self.cfg.timeout_s)
            try:
                data, endpoint = self._call_api("POST", "/api/wifi/connect",
                                                {"ssid": ssid, "password": password}, timeout_s=timeout)
            finally:
                # The device IP (and possibly its mode) is changing; never keep the old endpoint.
                self._cache = None
            response = data if isinstance(data, dict) else {}
            connected = response.get("connected") is True
            device_ip = response.get("ip") if isinstance(response.get("ip"), str) else ""
            if connected:
                if self.cfg.host:
                    note = (f"The device reports connected with IP {device_ip or 'unknown'}. "
                            f"ESP32_HID_HOST is set, so the server keeps using {endpoint.host}:{endpoint.port}; "
                            "update ESP32_HID_HOST if that address changed.")
                else:
                    rediscovered = None
                    try:
                        rediscovered = self.resolve_endpoint(force_rediscover=True)
                    except HidError as e:
                        log.debug("post-connect rediscovery failed: %s", e)
                    if rediscovered:
                        note = (f'The device joined "{ssid}" with IP {device_ip or rediscovered.host}. '
                                f"Rediscovered the ESP32 at {rediscovered.host}:{rediscovered.port} "
                                "and cached that endpoint.")
                    else:
                        note = (f'The device joined "{ssid}" with IP {device_ip or "unknown"}, but automatic '
                                "rediscovery did not find it. The cached endpoint was cleared. If this computer "
                                "was connected to the ESP32-HID-Setup Wi-Fi, reconnect it to the new network; "
                                f"otherwise set ESP32_HID_HOST={device_ip or '<new-device-ip>'} or call "
                                "hid_discover again in a moment.")
            else:
                message = response.get("message")
                detail = f" Device message: {message}" if isinstance(message, str) and message else ""
                note = (f'The device did not join "{ssid}" and remains in {response.get("mode") or "AP"} mode'
                        f'{f" at {device_ip}" if device_ip else ""}. '
                        f"The cached endpoint was cleared; the next call will rediscover the device.{detail}")
            return pretty({**response, "note": note})

    def wifi_forget(self) -> str:
        with self._lock:
            try:
                data, _ = self._call_api("POST", "/api/wifi/forget", {})
            finally:
                self._cache = None
            return pretty(data)
