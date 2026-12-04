# Chaotic IoT Toolkit

**English** | [繁體中文](README.zh-TW.md)

A single-file, local-only Web UI (`http://127.0.0.1:8090`) for provisioning, testing, and integrating **Linklemo / XCThings A9 Wi-Fi Cameras (Port 20190)** and **Broadlink IR/RF Remotes (RM4 Pro, etc.)** into **Home Assistant** — with **no vendor apps and no cloud lock-in**.

---

## Features

### 1. A9 Camera Manager (`PPRPC / Port 20190`)
* **Multi-NIC & Cross-VLAN Discovery**: Automatically scans all active network interfaces, or scans specific IPs / CIDR subnets (e.g. `192.168.20.0/24`) to discover multiple cameras at once.
* **AP / STA MAC Prediction**: Displays the AP BSSID and predicts the Station MAC (`last_octet XOR 0x01`) for pre-configuring UniFi Fixed IPs and Internet-blocking firewall rules.
* **Live Video & Audio Preview**: Streams `/stream.mjpg` and 8kHz G.711 A-law `/audio.wav` directly in the browser (no `av` or `numpy` required), with on-demand stream start/stop and IR-Cut night-vision control.
* **Cloud-Free Wi-Fi Provisioning (`WifiSet 2602`)**: Reads saved Windows Wi-Fi profiles locally to auto-fill SSID & password and writes them directly to the camera.
* **Home Assistant YAML Generator**: Outputs ready-to-paste `INO-A9 Local Bridge` add-on YAML for all discovered cameras.

### 2. Broadlink Cloud-Free Provisioner & Remote Studio
* **Cloud-Free AP Setup (UDP Port 80)**: Pure-Python `0x88` + `0xBEAF` provisioning packet bound directly to your Wi-Fi interface — never touches Broadlink cloud servers (no cloud lock).
* **LAN Discovery & Local Auth**: Discovers Broadlink devices on your LAN and verifies unlocked local control.
* **Template-Based Multi-Remote Builder**: Built-in templates for Ceiling Lights, Fans, ACs, TVs, and RF Gates. Click **Learn IR** or **Learn RF** right on any button slot (press `ESC` or Cancel anytime), then click to test-fire immediately.
* **SmartIR Open-Source Code Browser**: Browse **Type → Brand → Model** from [SmartIR](https://github.com/smartHomeHub/SmartIR) and load complete remotes directly into the simulator.
* **Home Assistant YAML Export**: One-click export to HA Dashboard Button Grid YAML or `scripts.yaml`.

---

## Quick Start

### Option A: Windows Single-File EXE (Recommended, No Python Needed)
1. Download `chaotic-iot-toolkit.exe` from the [**Releases**](../../releases) page.
2. Double-click `chaotic-iot-toolkit.exe`. Your browser will automatically open `http://127.0.0.1:8090/`.

### Option B: Run from Source
```bash
git clone https://github.com/ahong717/chaotic-iot-toolkit.git
cd chaotic-iot-toolkit
git clone https://github.com/zkiiito/A9.git A9
python -m pip install -r requirements.txt
python a9_manager.py
```
*(Or double-click `啟動A9管理小工具.bat` on Windows.)*

---

## About `A9_PREKEY` (Required for A9 Cameras)
* **Broadlink features** work 100% out of the box with no extra configuration.
* For **A9 cameras**, the firmware's shared PPRPC encryption secret (`A9_PREKEY`) is intentionally **not** hardcoded in this public repository (following [`zkiiito/A9`](https://github.com/zkiiito/A9) and [`INO-A9 Local Bridge`](https://github.com/IvanFogel/ino-a9-local-bridge)).
* You can find the publicly documented `A9_PREKEY` in [`Yeti47/cheap-shot`](https://github.com/Yeti47/cheap-shot/blob/main/docs/protocol.md) or [FuseTim's write-up](https://fusetim.space/posts/20251005-the-insecurity-camera/).
* **How to set it**:
  * Either paste it into the **🔑 A9_PREKEY** box inside the Web UI (Section 5) and click **Save** (it creates `.env` next to the `.exe` automatically),
  * Or create a `.env` file next to `chaotic-iot-toolkit.exe` (or inside `A9/.env`) containing:
    ```env
    A9_PREKEY=<the_public_pprpc_prekey>
    ```

---

## Credits & References
* [`zkiiito/A9`](https://github.com/zkiiito/A9) — PPRPC protocol & local A9 Python client (MIT License)
* [`IvanFogel/ino-a9-local-bridge`](https://github.com/IvanFogel/ino-a9-local-bridge) — Home Assistant Add-on & integration for A9 cameras
* [`python-broadlink`](https://github.com/mjg59/python-broadlink) — Broadlink local protocol library
* [`smartHomeHub/SmartIR`](https://github.com/smartHomeHub/SmartIR) — Open-source IR/RF remote code database
