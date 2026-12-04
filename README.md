# Chaotic IoT Toolkit

**English** | [繁體中文](README.zh-TW.md)

**Set up cheap A9 Wi-Fi cameras and Broadlink IR/RF remotes locally on your PC — no vendor apps, no cloud accounts, and ready-to-paste Home Assistant YAML.**

---

## Which Device Do You Have?

| Device | How to Recognize It | What This Tool Does |
| :--- | :--- | :--- |
| **A9 Mini Wi-Fi Camera** *(Linklemo / XCThings)* | Powered on in factory mode, it broadcasts a Wi-Fi hotspot starting with **`LLM_`** (uses the "Linklemo / 聯了麼" app). | 1. Live video & audio preview in browser<br>2. Predicts router MAC (`XOR 0x01`) for firewall blocking<br>3. Sends your 2.4GHz Wi-Fi credentials without the app<br>4. Generates `INO-A9 Local Bridge` Home Assistant YAML |
| **Broadlink Remote** *(RM4 Pro, RM4 Mini, RM3, etc.)* | Hold Reset until LED flashes slowly and it broadcasts **`BroadLink_WiFi_Device`**. | 1. Sends home Wi-Fi locally (no cloud lock)<br>2. Scans LAN devices & checks local auth<br>3. Template remotes + click-to-learn **IR / RF** (press `ESC` to cancel)<br>4. Downloads [SmartIR](https://github.com/smartHomeHub/SmartIR) codes & exports HA Dashboard YAML |

> **Note**: Both A9 cameras and Broadlink remotes **only support 2.4GHz Wi-Fi** (5GHz will fail).

---

## Quick Start (Choose Either Way)

### Option A: Single-File `.exe` (Windows — Easiest, No Python Needed)
1. Go to [**Releases**](../../releases) and download **`chaotic-iot-toolkit.exe`**.
2. Double-click `chaotic-iot-toolkit.exe`. Your browser will automatically open **`http://127.0.0.1:8090/`**.
   *(If Windows SmartScreen warns about an unrecognized app, click **More info → Run anyway**.)*

### Option B: Run Without `.exe` (From Source — Windows / macOS / Linux)
If you prefer not to run `.exe` binaries (or you're on macOS/Linux):
* **Windows**: Download/clone this repo and double-click **`啟動A9管理小工具.bat`** (auto-checks Python, downloads `A9`, and installs `broadlink`).
* **macOS / Linux / Manual**:
  ```bash
  git clone https://github.com/ahong717/chaotic-iot-toolkit.git
  cd chaotic-iot-toolkit
  git clone https://github.com/zkiiito/A9.git A9
  python -m pip install -r requirements.txt
  python a9_manager.py
  ```

---

## Step-by-Step Guide

### A. Setting Up an A9 Camera (`LLM_...`)

#### Step 0 (One-Time): Set `A9_PREKEY`
Broadlink tools work immediately with zero setup. For A9 cameras, the shared firmware decryption key (`A9_PREKEY`) is not hardcoded in this public repo:
1. Open [`Yeti47/cheap-shot` protocol.md](https://github.com/Yeti47/cheap-shot/blob/main/docs/protocol.md).
2. Press `Ctrl+F` and search for **`PREKEY =`**.
3. Copy that 24-character key string.
4. In the Web UI (**Section 5 → `🔑 關於 A9_PREKEY 設定`**), paste it and click **Save** (it saves `.env` next to the `.exe` automatically).

#### Step 1–4: Connect & Export to Home Assistant
1. **Connect PC Wi-Fi** to the camera's `LLM_...` hotspot (e.g. `LLM_Y0A9_1E0822`).
2. Click **🔍 Detect** in Section 1. You'll see its **IP**, **DID**, **Secret**, and **Predicted STA MAC** (use this MAC in your router to assign a Fixed IP and block its Internet access).
3. *(Optional)* Click **▶ Start Stream** to test live video & microphone audio, then click **⏹ Stop Stream** before changing Wi-Fi.
4. In Section 2, pick or type your **2.4GHz Wi-Fi SSID & password** and click **📡 Write Wi-Fi**.
5. Reconnect your PC to your home network, scan the camera's new IP (or subnet like `192.168.20.0/24`), and copy the **Section 3 YAML** into Home Assistant's [`INO-A9 Local Bridge`](https://github.com/IvanFogel/ino-a9-local-bridge) Add-on.

### B. Setting Up Broadlink (`BroadLink_WiFi_Device`)
1. Switch to the **🔌 Broadlink** tab at the top.
2. Put Broadlink in AP mode (`BroadLink_WiFi_Device`), connect your PC Wi-Fi to it, and click **Refresh Wi-Fi NIC**.
3. Select your **2.4GHz home Wi-Fi** and click **Send Broadlink Setup Packet**. Once the hotspot disappears, reconnect PC to home Wi-Fi.
4. Click **🔍 Scan Broadlink** to find it on your LAN.
5. Pick a **Remote Template** (Ceiling Light, Fan, AC, TV, Gate) or download one from **SmartIR**, click **Learn IR / RF** on any empty button (`ESC` cancels anytime), test-fire it, and copy the **HA Dashboard YAML**.

---

## FAQ / Troubleshooting

* **How do I reset the A9 camera back to `LLM_...` AP mode if I typed the wrong Wi-Fi password?**
  Keep the camera powered on, press and hold the **`MODE` button for 10–15 seconds** until the LED flashes/reboots, then wait ~30 seconds.
* **Why does streaming fail even though the camera was detected?**
  The A9 only allows **one** active TCP Port `20190` connection at a time. If Home Assistant (`INO-A9 Local Bridge`) or the Linklemo phone app is already connected, stop it first before testing in this tool.
* **Why does auto-scan miss my camera on another VLAN (e.g. PC on `.10`, camera on `.20`)?**
  Routers do not forward UDP broadcasts across VLANs. Type `192.168.20.0/24` (or `192.168.10.0/24, 192.168.20.0/24`) in the input box — the tool remembers your last input automatically.

---

## Credits
* [`zkiiito/A9`](https://github.com/zkiiito/A9) (MIT) · [`IvanFogel/ino-a9-local-bridge`](https://github.com/IvanFogel/ino-a9-local-bridge) (0BSD) · [`python-broadlink`](https://github.com/mjg59/python-broadlink) · [`SmartIR`](https://github.com/smartHomeHub/SmartIR)
