"""ESP32-HID bridge client tests against a local mock (HTTP API + UDP discovery), no hardware needed."""

from __future__ import annotations

import asyncio
import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from capture_mcp import hid


def _free_port(kind: int) -> int:
    s = socket.socket(socket.AF_INET, kind)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class MockESP32:
    """Records every HTTP request and returns canned JSON responses."""

    def __init__(self):
        self.requests: list[tuple[str, str, object, dict]] = []
        self.responses: dict[tuple[str, str], object] = {}
        self.failures: dict[tuple[str, str], tuple[int, object]] = {}
        self.delays: dict[tuple[str, str], float] = {}
        mock = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):  # keep test output quiet
                pass

            def _handle(self):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                body = None
                if raw:
                    try:
                        body = json.loads(raw.decode("utf-8"))
                    except ValueError:
                        body = raw.decode("utf-8", errors="replace")
                mock.requests.append((self.command, self.path, body, dict(self.headers)))
                key = (self.command, self.path)
                if key in mock.delays:
                    time.sleep(mock.delays[key])
                status, payload = 200, mock.responses.get(key)
                if key in mock.failures:
                    status, payload = mock.failures[key]
                elif payload is None:
                    payload = {"ok": True, "mode": "sta", "ip": "127.0.0.1", "hid_ready": True}
                if not isinstance(payload, (str, bytes)):
                    payload = json.dumps(payload)
                data = payload.encode("utf-8") if isinstance(payload, str) else payload
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except OSError:
                    pass  # client timed out and closed the socket

            do_GET = _handle
            do_POST = _handle

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self._thread.start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


class UDPMock:
    """Answers ESP32HID_DISCOVER probes on an ephemeral loopback UDP port."""

    def __init__(self, reply: dict):
        self.reply = reply
        self.probes: list[bytes] = []
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.settimeout(0.1)
        self.port = self.sock.getsockname()[1]
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        while not self._stop.is_set():
            try:
                data, addr = self.sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            self.probes.append(data)
            if data == hid.DISCOVERY_MAGIC:
                try:
                    self.sock.sendto(json.dumps(self.reply).encode("utf-8"), addr)
                except OSError:
                    pass

    def close(self):
        self._stop.set()
        self.sock.close()
        self._thread.join(1.0)


@pytest.fixture
def mock():
    m = MockESP32()
    yield m
    m.stop()


def bridge_for(mock: MockESP32, **kwargs) -> hid.HidBridge:
    cfg = hid.HidConfig(host=f"127.0.0.1:{mock.port}", timeout_s=1.0, **kwargs)
    return hid.HidBridge(cfg)


# ---------------------------------------------------------------- discovery / endpoint

def test_discovery_caches_endpoint_and_uses_it(mock, monkeypatch):
    udp = UDPMock({"type": "esp32-hid", "name": "esp32-hid", "version": "0.1.0", "ip": "127.0.0.1",
                   "port": mock.port, "mac": "", "mode": "sta", "ssid": "TestWifi"})
    try:
        monkeypatch.setattr(hid, "discovery_targets", lambda: ["127.0.0.1"])
        bridge = hid.HidBridge(hid.HidConfig(discovery_port=udp.port, timeout_s=1.0))
        assert json.loads(bridge.status())["hid_ready"] is True
        assert [(m, p) for m, p, _, _ in mock.requests] == [("GET", "/api/status"), ("GET", "/api/status")]
        assert udp.probes == [hid.DISCOVERY_MAGIC]
        assert bridge._cache is not None and bridge._cache.port == mock.port

        assert json.loads(bridge.mouse_move(10, -5))["ok"] is True
        # the cached endpoint is health-checked before the action
        assert [(m, p) for m, p, _, _ in mock.requests[-2:]] == [
            ("GET", "/api/status"), ("POST", "/api/mouse/move")]
        assert mock.requests[-1][2] == {"dx": 10, "dy": -5}
    finally:
        udp.close()


def test_stale_cache_is_rediscovered(mock, monkeypatch):
    udp = UDPMock({"type": "esp32-hid", "ip": "127.0.0.1", "port": mock.port, "mode": "sta"})
    try:
        monkeypatch.setattr(hid, "discovery_targets", lambda: ["127.0.0.1"])
        bridge = hid.HidBridge(hid.HidConfig(discovery_port=udp.port, timeout_s=0.4))
        bridge._cache = hid.Endpoint("127.0.0.1", _free_port(socket.SOCK_STREAM), "discovered")
        assert json.loads(bridge.status())["ok"] is True
        assert bridge._cache == hid.Endpoint("127.0.0.1", mock.port, "discovered")
    finally:
        udp.close()


def test_discover_tool_lists_devices(mock, monkeypatch):
    udp = UDPMock({"type": "esp32-hid", "name": "board-1", "version": "0.1.0", "ip": "127.0.0.1",
                   "port": mock.port, "mac": "AA:BB:CC:DD:EE:FF", "mode": "sta", "ssid": "Lab"})
    try:
        monkeypatch.setattr(hid, "discovery_targets", lambda: ["127.0.0.1"])
        bridge = hid.HidBridge(hid.HidConfig(discovery_port=udp.port, timeout_s=0.4))
        out = bridge.discover()
        headline, payload = out.split("\n", 1)
        assert headline == "Discovered 1 ESP32-HID device."
        devices = json.loads(payload)
        assert devices == [{"type": "esp32-hid", "name": "board-1", "version": "0.1.0", "ip": "127.0.0.1",
                            "port": mock.port, "mac": "AA:BB:CC:DD:EE:FF", "mode": "sta", "ssid": "Lab"}]
        # discover does not probe HTTP or populate the cache
        assert mock.requests == [] and bridge._cache is None
    finally:
        udp.close()


def test_discover_no_device(monkeypatch):
    monkeypatch.setattr(hid, "discovery_targets", lambda: ["127.0.0.1"])
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    try:
        bridge = hid.HidBridge(hid.HidConfig(discovery_port=port, timeout_s=0.3))
        with pytest.raises(hid.HidError, match="No ESP32-HID device found"):
            bridge.status()
    finally:
        sock.close()


def test_parse_host_override():
    assert hid.parse_host_override("192.168.4.1", 80) == hid.Endpoint("192.168.4.1", 80, "env")
    assert hid.parse_host_override("http://host:8080/path", 80) == hid.Endpoint("host", 8080, "env")
    assert hid.parse_host_override("host", 81) == hid.Endpoint("host", 81, "env")
    assert hid.parse_host_override("[::1]:9000", 80) == hid.Endpoint("::1", 9000, "env")
    for bad in ("host:0", "host:70000", "host:abc", "[::1", ""):
        with pytest.raises(hid.HidError):
            hid.parse_host_override(bad, 80)


# ---------------------------------------------------------------- HTTP requests / args

def test_host_override_sends_token_and_defaults(mock):
    bridge = bridge_for(mock, token="secret-token")
    bridge.mouse_click()
    method, path, body, headers = mock.requests[-1]
    assert (method, path) == ("POST", "/api/mouse/click")
    assert body == {"button": "left", "count": 1}
    assert {k.lower(): v for k, v in headers.items()}.get("x-hid-token") == "secret-token"
    # fixed endpoint: no discovery, no health-check request before the action
    assert len(mock.requests) == 1


def test_keyboard_key_normalization(mock):
    bridge = bridge_for(mock)
    bridge.keyboard_key(combo="win+r")
    assert mock.requests[-1][2] == {"keys": ["GUI", "R"]}
    bridge.keyboard_key(keys=["ctrl", "shift", "esc"], combo="ignored+x")
    assert mock.requests[-1][2] == {"keys": ["CTRL", "SHIFT", "ESC"]}
    bridge.keyboard_key(keys="alt+tab")
    assert mock.requests[-1][2] == {"keys": ["ALT", "TAB"]}
    bridge.keyboard_key(keys=["a", "1", "f12", "pgdn", " ", ";"])
    assert mock.requests[-1][2] == {"keys": ["A", "1", "F12", "PGDN", "SPACE", ";"]}
    bridge.keyboard_key(combo=["CTRL", "C"])
    assert mock.requests[-1][2] == {"keys": ["CTRL", "C"]}
    bridge.keyboard_key(keys=["win", "r"])
    assert mock.requests[-1][2] == {"keys": ["GUI", "R"]}
    n = len(mock.requests)
    with pytest.raises(hid.HidError, match="Unknown key name"):
        bridge.keyboard_key(combo="ctrl+bogus")
    with pytest.raises(hid.HidError, match="between 1 and 8"):
        bridge.keyboard_key(combo="ctrl+a+b+c+d+e+f+g+h+i")
    with pytest.raises(hid.HidError, match="Provide"):
        bridge.keyboard_key()
    assert len(mock.requests) == n  # validation happens before any HTTP call


def test_keyboard_type_body_and_limits(mock):
    bridge = bridge_for(mock)
    bridge.keyboard_type("hello\nworld")
    assert mock.requests[-1][:3] == ("POST", "/api/keyboard/type", {"text": "hello\nworld"})
    bridge.keyboard_type(123)
    assert mock.requests[-1][2] == {"text": "123"}
    with pytest.raises(hid.HidError, match="at most 1024"):
        bridge.keyboard_type("x" * 1025)
    with pytest.raises(hid.HidError, match="non-empty"):
        bridge.keyboard_type("")


def test_mouse_and_release_calls(mock):
    bridge = bridge_for(mock)
    bridge.mouse_click("Right", "2")
    assert mock.requests[-1][:3] == ("POST", "/api/mouse/click", {"button": "right", "count": 2})
    bridge.mouse_scroll(-3)
    assert mock.requests[-1][:3] == ("POST", "/api/mouse/scroll", {"dy": -3, "dx": 0})
    bridge.mouse_scroll("4", dx="1")
    assert mock.requests[-1][:3] == ("POST", "/api/mouse/scroll", {"dy": 4, "dx": 1})
    bridge.mouse_button("middle", "press")
    assert mock.requests[-1][:3] == ("POST", "/api/mouse/down", {"button": "middle"})
    bridge.mouse_button("middle", "up")
    assert mock.requests[-1][:3] == ("POST", "/api/mouse/up", {"button": "middle"})
    bridge.keyboard_release()
    assert mock.requests[-1][:3] == ("POST", "/api/keyboard/release", {})
    bridge.release_all()
    assert mock.requests[-1][:3] == ("POST", "/api/hid/release", {})
    bridge.mouse_move("10", 20.0)
    assert mock.requests[-1][:3] == ("POST", "/api/mouse/move", {"dx": 10, "dy": 20})

    n = len(mock.requests)
    with pytest.raises(hid.HidError, match="between 1 and 5"):
        bridge.mouse_click("left", 9)
    with pytest.raises(hid.HidError, match="Missing required"):
        bridge.mouse_scroll(None)
    with pytest.raises(hid.HidError, match="integer"):
        bridge.mouse_move("abc", 0)
    with pytest.raises(hid.HidError, match="button"):
        bridge.mouse_click("sideways")
    with pytest.raises(hid.HidError, match="action"):
        bridge.mouse_button("left", "sideways")
    assert len(mock.requests) == n


def test_mouse_drag_releases_even_when_move_fails(mock):
    bridge = bridge_for(mock)
    mock.failures[("POST", "/api/mouse/move")] = (500, {"ok": False, "error": "boom"})
    with pytest.raises(hid.HidError) as ei:
        bridge.mouse_drag(50, 0)
    msg = str(ei.value)
    assert "move failed" in msg and "was released (up succeeded)" in msg
    assert [(m, p) for m, p, _, _ in mock.requests] == [
        ("POST", "/api/mouse/down"), ("POST", "/api/mouse/move"), ("POST", "/api/mouse/up")]

    mock.requests.clear()
    mock.failures = {("POST", "/api/mouse/down"): (500, {"ok": False, "error": "no"}),
                     ("POST", "/api/mouse/up"): (500, {"ok": False, "error": "no"})}
    with pytest.raises(hid.HidError, match="WARNING"):
        bridge.mouse_drag(1, 2)
    # move is skipped when down fails, but the release is still attempted
    assert [(m, p) for m, p, _, _ in mock.requests] == [("POST", "/api/mouse/down"), ("POST", "/api/mouse/up")]


# ---------------------------------------------------------------- Wi-Fi provisioning

def test_wifi_connect_rediscovers_after_success(mock, monkeypatch):
    udp = UDPMock({"type": "esp32-hid", "ip": "127.0.0.1", "port": mock.port, "mode": "sta", "ssid": "Lab"})
    try:
        monkeypatch.setattr(hid, "discovery_targets", lambda: ["127.0.0.1"])
        mock.responses[("POST", "/api/wifi/connect")] = {"ok": True, "connected": True, "ip": "127.0.0.1",
                                                         "mode": "sta", "message": "ok"}
        bridge = hid.HidBridge(hid.HidConfig(discovery_port=udp.port, timeout_s=1.0))
        bridge.status()
        out = json.loads(bridge.wifi_connect("Lab", "pw"))
        posts = [r for r in mock.requests if r[:2] == ("POST", "/api/wifi/connect")]
        assert len(posts) == 1 and posts[0][2] == {"ssid": "Lab", "password": "pw"}
        assert out["connected"] is True
        assert "Rediscovered the ESP32 at 127.0.0.1" in out["note"]
        assert bridge._cache == hid.Endpoint("127.0.0.1", mock.port, "discovered")
        assert len(udp.probes) == 2  # initial discovery + post-connect rediscovery
    finally:
        udp.close()


def test_wifi_connect_fallback_note_and_host_override_note(mock):
    bridge = bridge_for(mock)
    mock.responses[("POST", "/api/wifi/connect")] = {"ok": True, "connected": False, "ip": "192.168.4.1",
                                                     "mode": "ap", "message": "连接失败"}
    out = json.loads(bridge.wifi_connect("Nope"))
    assert "did not join" in out["note"] and "ap mode" in out["note"].lower() and "连接失败" in out["note"]
    assert out["message"] == "连接失败"

    mock.responses[("POST", "/api/wifi/connect")] = {"ok": True, "connected": True, "ip": "10.1.2.3"}
    out = json.loads(bridge.wifi_connect("Other"))
    assert "ESP32_HID_HOST is set" in out["note"] and "10.1.2.3" in out["note"]

    mock.responses[("POST", "/api/wifi/forget")] = {"ok": True}
    assert json.loads(bridge.wifi_forget())["ok"] is True
    bridge._cache = hid.Endpoint("127.0.0.1", mock.port, "discovered")
    bridge.wifi_forget()
    assert bridge._cache is None


# ---------------------------------------------------------------- errors

def test_http_error_and_non_json(mock):
    bridge = bridge_for(mock)
    mock.failures[("POST", "/api/keyboard/type")] = (400, {"ok": False, "error": "text too long"})
    with pytest.raises(hid.HidError) as ei:
        bridge.keyboard_type("a")
    assert "HTTP 400" in str(ei.value) and "text too long" in str(ei.value)

    mock.failures.clear()
    mock.responses[("POST", "/api/keyboard/type")] = "not json"
    with pytest.raises(hid.HidError, match="non-JSON"):
        bridge.keyboard_type("a")


def test_unreachable_and_timeout(mock, monkeypatch):
    dead = _free_port(socket.SOCK_STREAM)
    bridge = hid.HidBridge(hid.HidConfig(host=f"127.0.0.1:{dead}", timeout_s=0.3))
    with pytest.raises(hid.HidError) as ei:
        bridge.status()
    # Windows retries a refused localhost connection until the timeout; Linux fails fast with "Could not reach".
    msg = str(ei.value)
    assert ("Could not reach ESP32 at" in msg or "timed out" in msg) and "ESP32_HID_HOST" in msg

    slow = bridge_for(mock)
    slow.cfg.timeout_s = 0.2
    mock.delays[("GET", "/api/status")] = 0.6
    with pytest.raises(hid.HidError, match="timed out"):
        slow.status()


# ---------------------------------------------------------------- MCP registration

def test_server_registers_hid_tools():
    pytest.importorskip("mcp")
    from capture_mcp import server

    names = {t.name for t in asyncio.run(server.mcp.list_tools())}
    expected = {
        "hid_discover", "hid_status", "keyboard_type", "keyboard_key", "keyboard_release",
        "mouse_move", "mouse_click", "mouse_drag", "mouse_scroll", "mouse_button",
        "hid_release_all", "wifi_scan", "wifi_connect", "wifi_forget",
    }
    assert expected <= names
