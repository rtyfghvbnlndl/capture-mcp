#!/usr/bin/env python3
"""Build the ESP32 HID bridge firmware.

Steps:
  1. Embed web/index.html into firmware/esp32_hid_bridge/web_ui.h
  2. Compile with arduino-cli for the ESP32-S2 (no PSRAM, CDC on boot, no OTA)
Outputs land in build/firmware/ and are consumed by scripts/flash.py.
"""
from pathlib import Path
import os
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parent.parent
SKETCH = ROOT / "firmware" / "esp32_hid_bridge"
BUILD = ROOT / "build" / "firmware"


def find_arduino_cli() -> Path | None:
    """Locate arduino-cli: $ARDUINO_CLI, then .tools/ next to this folder, then PATH."""
    env = os.environ.get("ARDUINO_CLI", "").strip()
    if env and Path(env).exists():
        return Path(env)
    for name in ("arduino-cli.exe", "arduino-cli"):
        candidate = ROOT / ".tools" / name
        if candidate.exists():
            return candidate
    found = shutil.which("arduino-cli")
    return Path(found) if found else None

# ESP32S2 Dev Module: native USB TinyUSB, CDC on boot DISABLED (the sketch registers
# CDC + HID itself and calls USB.begin() once; with CDCOnBoot=enabled core 4.x starts
# USB before setup() and HID devices cannot be added), PSRAM disabled, 4MB flash
# DIO/80MHz, 2MB app partition (no OTA).
FQBN = (
    "esp32:esp32:esp32s2:"
    "CDCOnBoot=default,"
    "PSRAM=disabled,"
    "PartitionScheme=no_ota,"
    "FlashMode=dio,"
    "FlashFreq=80,"
    "FlashSize=4M"
)


def main() -> int:
    cli = find_arduino_cli()
    if cli is None:
        print("arduino-cli not found. Install it and put it on PATH, or set ARDUINO_CLI to its path, "
              f"or place it at {ROOT / '.tools' / 'arduino-cli.exe'}.", file=sys.stderr)
        print("Required: ESP32 Arduino core 4.0.0 (esp32:esp32) and the ArduinoJson 6.21.3 library.", file=sys.stderr)
        return 1
    subprocess.run([sys.executable, str(ROOT / "scripts" / "embed_web.py")], check=True)
    cmd = [
        str(cli), "compile",
        "--fqbn", FQBN,
        "--build-path", str(BUILD),
        "--warnings", "default",
        str(SKETCH),
    ]
    print("+", " ".join(cmd))
    return subprocess.run(cmd).returncode


if __name__ == "__main__":
    raise SystemExit(main())
