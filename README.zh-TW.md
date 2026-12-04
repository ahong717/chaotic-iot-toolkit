# Chaotic IoT Toolkit（本地 IoT 免雲端管理與配網小工具）

[English](README.md) | **繁體中文**

一個單一網頁介面（`http://127.0.0.1:8090`）的純本地端工具，用來協助 **Linklemo / XCThings A9 攝影機（Port 20190）** 與 **Broadlink 萬用遙控器（RM4 Pro 等）** 完成免 App、免雲端配網、即時測試與 **Home Assistant** YAML 匯出。

---

## 功能特色

### 1. A9 攝影機管理（PPRPC / Port 20190）
* **多網卡與跨網段探索**：支援同網段自動廣播、指定 IP 或跨 VLAN 子網段掃描（如 `192.168.20.0/24`），一次列出多台攝影機。
* **AP / STA MAC 判讀**：在 AP 模式自動顯示 BSSID 並預判連上路由器後的 STA MAC（`最後一碼 XOR 0x01`），方便在 UniFi 預先設定固定 IP 與斷外網規則。
* **即時串流預覽與控制**：免裝 `av`/`numpy` 即可直接觀看 `/stream.mjpg` 畫面與收聽 8kHz G.711 A-law 音訊，支援隨時開關串流與夜視切換。
* **免 App 寫入 Wi-Fi（Cmd 2602）**：自動讀取 Windows 本機已儲存的 Wi-Fi 設定檔帶入 SSID 與密碼。
* **一鍵匯出 HA YAML**：直接產生 [`INO-A9 Local Bridge`](https://github.com/IvanFogel/ino-a9-local-bridge) Add-on 用的 `cameras:` 設定。

### 2. Broadlink 免雲端配網與遙控器工作台
* **免雲端 AP 配網（UDP Port 80）**：純 Python 實作 `0x88` + `0xBEAF` 配網封包，綁定 Wi-Fi 網卡送出，不經 Broadlink 雲端伺服器、不鎖機。
* **內網掃描與本地認證**：自動探索區網內的 Broadlink 設備並驗證本地存取狀態。
* **多遙控器模板與點按學碼**：內建吸頂燈、電風扇、冷氣、電視、鐵捲門模板，支援 **IR 紅外線** 與 **RF 射頻掃頻** 學碼，並支援 **`ESC` / 按鈕即時取消**。
* **SmartIR 開源碼庫瀏覽**：支援依「類型 → 品牌 → 型號」瀏覽並下載 [SmartIR](https://github.com/smartHomeHub/SmartIR) 碼庫模擬遙控器。
* **一鍵匯出 HA YAML**：產生 Home Assistant 儀表板遙控器卡片 YAML 與 `scripts.yaml`。

---

## 快速開始

### 方式 A：下載 Windows 單一執行檔（最推薦，免裝 Python）
1. 前往本專案的 [**Releases**](../../releases) 頁面下載 `chaotic-iot-toolkit.exe`。
2. 直接雙擊執行，瀏覽器會自動打開 `http://127.0.0.1:8090/`。

### 方式 B：從原始碼執行
```bash
git clone https://github.com/ahong717/chaotic-iot-toolkit.git
cd chaotic-iot-toolkit
git clone https://github.com/zkiiito/A9.git A9
python -m pip install -r requirements.txt
python a9_manager.py
```
*(Windows 也可直接雙擊 `啟動A9管理小工具.bat`。)*

---

## 關於 `A9_PREKEY` 設定（使用 A9 功能必看）
* **Broadlink 所有功能** 皆可直接使用，不需任何額外金鑰。
* **A9 攝影機功能** 需要原廠韌體共用的解密金鑰 `A9_PREKEY`。基於開源合規原則（比照 `zkiiito/A9` 與 `INO-A9 Local Bridge`），公開原始碼與 `.exe` 預設不包含此字串。
* 金鑰可於公開技術分析文件 [`Yeti47/cheap-shot`](https://github.com/Yeti47/cheap-shot/blob/main/docs/protocol.md) 或 [FuseTim 文章](https://fusetim.space/posts/20251005-the-insecurity-camera/) 取得。
* **設定方法（二擇一）**：
  1. 打開網頁後，在 A9 分頁右下角「**5. 標準作業流程與急救恢復指南**」的 **`🔑 關於 A9_PREKEY 設定`** 輸入框直接貼上並按「💾 儲存金鑰」（會自動寫入本機 `.env`）。
  2. 或自行在 `.exe` 同資料夾建立 `.env` 文字檔，內容寫：
     ```env
     A9_PREKEY=<填入公開的 PPRPC Prekey>
     ```

---

## 致謝與參考專案
* [`zkiiito/A9`](https://github.com/zkiiito/A9)（MIT License）
* [`IvanFogel/ino-a9-local-bridge`](https://github.com/IvanFogel/ino-a9-local-bridge)
* [`python-broadlink`](https://github.com/mjg59/python-broadlink)
* [`smartHomeHub/SmartIR`](https://github.com/smartHomeHub/SmartIR)
