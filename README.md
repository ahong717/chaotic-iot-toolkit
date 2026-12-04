# A9 & Broadlink 本地免雲端管理與配網小工具

本工具提供單一網頁介面（`http://127.0.0.1:8090`），用來協助 **Linklemo / XCThings A9 攝影機（Port 20190）** 與 **Broadlink（RM4 Pro 等）** 完成純本地端初始化、串流測試、學碼與 Home Assistant YAML 匯出，全程不需安裝廠商雲端 App。

## 功能特色

### 📷 A9 攝影機管理（PPRPC / Port 20190）
* **多網卡與跨網段探索**：支援同網段自動廣播、指定 IP 或跨 VLAN 子網段掃描（如 `192.168.20.0/24`），一次列出多台攝影機。
* **AP / STA MAC 判讀**：在 AP 模式自動顯示 BSSID 並預判連上路由器後的 STA MAC（`XOR 0x01`），方便在 UniFi 預先設定固定 IP 與斷外網。
* **即時串流預覽與控制**：免裝 `av`/`numpy` 即可直接觀看 `/stream.mjpg` 畫面與收聽 8kHz G.711 A-law 音訊，並支援隨時開關串流與夜視切換。
* **免 App 寫入 Wi-Fi（Cmd 2602）**：自動讀取 Windows 本機已儲存的 Wi-Fi 設定檔帶入 SSID 與密碼。
* **一鍵匯出 Home Assistant YAML**：直接產生 [`INO-A9 Local Bridge`](https://github.com/IvanFogel/ino-a9-local-bridge) Add-on 用的 `cameras:` 設定。

### 🔌 Broadlink 免雲端配網與遙控器工作台
* **免雲端 AP 配網（UDP Port 80）**：純 Python 實作 `0x88` + `0xBEAF` 配網封包，綁定 Wi-Fi 網卡送出，不經 Broadlink 雲端伺服器、不鎖機。
* **內網掃描與本地認證**：自動探索區網內的 Broadlink 設備並驗證本地存取狀態。
* **多遙控器模板與點按學碼**：內建吸頂燈、電風扇、冷氣、電視、鐵捲門模板，支援 **IR 紅外線** 與 **RF 射頻掃頻** 學碼，並支援 **`ESC` / 按鈕即時取消**。
* **SmartIR 開源碼庫瀏覽**：支援依「類型 → 品牌 → 型號」瀏覽並下載 [SmartIR](https://github.com/smartHomeHub/SmartIR) Broadlink 碼庫模擬遙控器。
* **一鍵匯出 HA YAML**：產生 Home Assistant 儀表板遙控器卡片 YAML 與 `scripts.yaml`。

## 安裝與使用

1. **相依套件與前置專案**
   ```bash
   git clone https://github.com/zkiiito/A9.git A9
   python -m pip install -r requirements.txt
   ```
   *(若需使用 A9 解密功能，請依 `A9/README.md` 說明在 `A9/.env` 設定 `A9_PREKEY=`。)*

2. **啟動工具**
   * Windows 可直接雙擊 `啟動A9管理小工具.bat`
   * 或執行：
     ```bash
     python a9_manager.py
     ```
   瀏覽器會自動開啟 `http://127.0.0.1:8090/`。
