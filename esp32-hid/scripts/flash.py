#!/usr/bin/env python3
"""Flash the built firmware to the ESP32-S2 over its native USB.

Usage:
  python scripts/flash.py            # auto-detect / auto-reset the board
  python scripts/flash.py --port COM8

How it works:
  * If the board is already in ROM download mode (USB VID 303A PID 0002 with the
    DFU MI_02 interface, product string "ESP32-S2") it flashes directly.
  * If the board is running the bridge firmware (same VID/PID, product string
    "ESP32S2_DEV", CDC COM port), it asks esptool to reset it into download mode
    (--before default-reset), waits for re-enumeration, then flashes.
  * If nothing is found, put the board into download mode manually:
    hold BOOT, tap RESET, release RESET, release BOOT.

After flashing, the board is restarted with a watchdog reset. If the USB device
does not come back within a few seconds, press the board's RESET button once.
"""
from pathlib import Path
import argparse
import re
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / "build" / "firmware"

IMAGES = [
    ("0x1000", "esp32_hid_bridge.ino.bootloader.bin"),
    ("0x8000", "esp32_hid_bridge.ino.partitions.bin"),
    ("0xe000", "boot_app0.bin"),
    ("0x10000", "esp32_hid_bridge.ino.bin"),
]


def list_esp_devices() -> list[dict]:
    """Return present PnP devices matching Espressif VID 303A."""
    ps = (
        "$ErrorActionPreference='SilentlyContinue'; "
        "Get-PnpDevice -PresentOnly | Where-Object { $_.InstanceId -match 'VID_303A' } | "
        "ForEach-Object { $_.Status + '|' + $_.Class + '|' + $_.FriendlyName + '|' + $_.InstanceId }"
    )
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps],
            capture_output=True, text=True, timeout=25,
        ).stdout
    except Exception as exc:  # pragma: no cover
        print(f"(could not query devices: {exc})", file=sys.stderr)
        return []
    devices = []
    for line in out.splitlines():
        parts = line.strip().split("|", 3)
        if len(parts) == 4:
            devices.append(
                {"status": parts[0], "class": parts[1], "name": parts[2], "id": parts[3]}
            )
    return devices


def describe(devices: list[dict]) -> str:
    if not devices:
        return "  (no Espressif USB device present)"
    return "\n".join(f"  [{d['status']}] {d['id']}" for d in devices)


def find_com(devices: list[dict]) -> str | None:
    for d in devices:
        if "VID_303A&PID_0002" in d["id"] and "&MI_00" in d["id"] or "VID_303A&PID_80C2" in d["id"] and "&MI_00" in d["id"]:
            m = re.search(r"COM\d+", d["name"] + " " + d["id"])
            if m:
                return m.group(0)
    # Fallback: query Win32_PnPEntity names for any Espressif COM port
    # (composite layout may put HID on MI_00 and CDC on MI_01)
    ps = (
        "$ErrorActionPreference='SilentlyContinue'; "
        "Get-CimInstance Win32_PnPEntity | Where-Object { $_.PNPDeviceID -match 'VID_303A' -and $_.Name -match 'COM\\d+' } | "
        "ForEach-Object { $_.Name }"
    )
    out = subprocess.run(
        ["powershell", "-NoProfile", "-Command", ps],
        capture_output=True, text=True, timeout=25,
    ).stdout
    m = re.search(r"COM\d+", out)
    return m.group(0) if m else None


def is_rom_mode(devices: list[dict]) -> bool:
    # ROM download mode additionally exposes the DFU interface (MI_02).
    return any("VID_303A&PID_0002" in d["id"] and "&MI_02" in d["id"] for d in devices)


def trigger_rom_from_app(port: str) -> bool:
    """Ask esptool to reset the running app into download mode (may error during re-enumeration)."""
    print(f"Board is running an app on {port}; requesting download mode via default-reset ...")
    subprocess.run(
        [sys.executable, "-m", "esptool", "--port", port, "--before", "default-reset",
         "--connect-attempts", "1", "flash-id"],
        capture_output=True, text=True, timeout=60,
    )
    for _ in range(10):
        time.sleep(0.6)
        devices = list_esp_devices()
        if is_rom_mode(devices):
            return True
    return False


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", default=None, help="COM port of the ESP32-S2 (app CDC or ROM bootloader)")
    args = ap.parse_args()

    missing = [f for _, f in IMAGES if not (BUILD / f).exists()]
    if missing:
        print(f"missing build artifacts in {BUILD}: {missing}. Run scripts/build.py first.", file=sys.stderr)
        return 1

    devices = list_esp_devices()
    port = args.port or find_com(devices)
    if not port:
        print("ESP32-S2 not found on USB. Present Espressif devices:", file=sys.stderr)
        print(describe(devices), file=sys.stderr)
        print("\nPut the board into download mode:\n"
              "  1. hold BOOT\n  2. tap RESET and release it\n  3. release BOOT\n"
              "Then run this script again.", file=sys.stderr)
        return 2

    if not is_rom_mode(devices):
        if not trigger_rom_from_app(port):
            print("Failed to reset the board into download mode automatically.", file=sys.stderr)
            print(describe(list_esp_devices()), file=sys.stderr)
            print("Please hold BOOT, tap RESET, release RESET and BOOT, then run again.", file=sys.stderr)
            return 3
        devices = list_esp_devices()
        port = find_com(devices) or port
        print(f"Board is now in ROM download mode on {port}.")

    print(f"Flashing via {port} ...")
    cmd = [
        sys.executable, "-m", "esptool",
        "--port", port,
        "--before", "no-reset",
        "--after", "watchdog-reset",
        "write-flash",
        "--flash-mode", "dio", "--flash-freq", "80m", "--flash-size", "4MB",
    ]
    for offset, name in IMAGES:
        cmd += [offset, str(BUILD / name)]
    rc = subprocess.run(cmd).returncode
    if rc != 0:
        return rc

    print("Flash complete. Waiting for the device to re-enumerate as app ...")
    for _ in range(12):
        time.sleep(0.6)
        devices = list_esp_devices()
        if devices and not is_rom_mode(devices):
            print("Device is back on USB:")
            print(describe(devices))
            return 0
    print("Device did not re-enumerate automatically; press the board's RESET button once.")
    print(describe(list_esp_devices()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
