# Chaotic IoT Toolkit（本地 IoT 免雲端管理與配網小工具）

[English](README.md) | **繁體中文**

**免裝廠商 App、不連外部雲端伺服器！在自己電腦打開單一網頁，就能完成「A9 迷你攝影機」與「Broadlink 萬用遙控器」的配網、測試、學碼，並一鍵產出 Home Assistant 設定檔。**

---

## 這個工具支援哪兩種裝置？

| 你的裝置 | 外觀／熱點特徵 | 這個工具能幫你做什麼？ |
| :--- | :--- | :--- |
| **A9 迷你 Wi-Fi 攝影機** *(聯了麼 / Linklemo 方案)* | 插電開機後會發出 **`LLM_`** 開頭的 Wi-Fi 熱點（原本需搭「聯了麼」App）。 | 1. 電腦瀏覽器直接看即時畫面＋聽聲音<br>2. 自動預判連上路由器後的 MAC（方便在 UniFi 斷外網＋綁固定 IP）<br>3. 免開 App 直接把家裡 2.4GHz Wi-Fi 寫進攝影機<br>4. 一鍵產生 `INO-A9 Local Bridge` 的 Home Assistant YAML |
| **Broadlink 萬用遙控器** *(RM4 Pro / RM4 Mini / RM3 等)* | 長按 Reset 到燈號慢閃，出現 **`BroadLink_WiFi_Device`** 熱點。 | 1. 免 App 本地送出 Wi-Fi 配網（不鎖雲端）<br>2. 掃描內網設備、確認未鎖定<br>3. 內建燈具/電扇/冷氣/電視/鐵捲門模板，點哪鍵學哪鍵（支援 IR/RF、`ESC` 取消）<br>4. 瀏覽下載 [SmartIR](https://github.com/smartHomeHub/SmartIR) 開源碼庫＋匯出 HA 遙控器卡片 YAML |

> **新手提醒**：這兩種設備都**只支援 2.4GHz Wi-Fi**（不支援 5GHz），設定時請務必選擇家裡的 2.4GHz SSID。

---

## 快速開始（兩種方式任選）

### 方式 A：下載單一 `.exe`（Windows 最簡單，免裝 Python）
1. 前往右側 [**Releases**](../../releases) 頁面，下載 **`chaotic-iot-toolkit.exe`**。
2. 直接雙擊執行 `chaotic-iot-toolkit.exe`，瀏覽器會自動打開 **`http://127.0.0.1:8090/`**。
   *(若 Windows 跳出「已保護您的電腦」藍框，點「詳細資訊 → 仍要執行」即可。)*

### 方式 B：不下載 `.exe`，直接用原始碼執行（Windows / macOS / Linux 皆可）
如果你不想執行陌生 `.exe` 檔案，或使用 Mac / Linux 電腦：
* **Windows**：下載本專案後，直接雙擊 **`啟動A9管理小工具.bat`**（會自動檢查 Python、下載 `A9` 模組並安裝 `broadlink`）。
* **macOS / Linux / 手動執行**：
  ```bash
  git clone https://github.com/ahong717/chaotic-iot-toolkit.git
  cd chaotic-iot-toolkit
  git clone https://github.com/zkiiito/A9.git A9
  python -m pip install -r requirements.txt
  python a9_manager.py
  ```

---

## 新手一步一步操作指南

### 一、 設定 A9 攝影機（`LLM_...`）

#### 步驟 0（第一次使用才需要）：設定 `A9_PREKEY`
*(Broadlink 功能完全不用設這個，下載 `.exe` 直接就能用。)*  
A9 攝影機的區域網路封包有加密，基於開源規範，公開版程式不含原廠共用金鑰 `A9_PREKEY`。設定只要 10 秒：
1. 打開 [`Yeti47/cheap-shot` 協定文件](https://github.com/Yeti47/cheap-shot/blob/main/docs/protocol.md)。
2. 按 `Ctrl+F` 搜尋 **`PREKEY =`**，複製那串 **24 字元的金鑰**。
3. 在本工具網頁的 **「5. 標準作業流程 → 🔑 關於 A9_PREKEY 設定」** 貼上並按 **「💾 儲存金鑰」**（程式會自動幫你在 `.exe` 旁建好 `.env`）。

#### 步驟 1～4：配對進家裡網路並匯出 HA 設定
1. **電腦 Wi-Fi 連上攝影機熱點**：插電後連上 `LLM_...`（例如 `LLM_Y0A9_1E0822`）。
2. **按「🔍 偵測 / 連線」**：會抓出 IP、DID、Secret 與 **預判 STA MAC**（可先拿去 UniFi 設固定 IP 與封鎖外網）。
3. **測試畫面（選用）**：按 **「▶ 開啟串流」** 確認畫面與麥克風正常；要寫入 Wi-Fi 前請先按 **「⏹ 關閉串流」**。
4. **寫入家裡 Wi-Fi**：在「2. 設定 A9 連上家裡 Wi-Fi」選取電腦已存的 **2.4GHz Wi-Fi**（會自動帶入密碼），按 **「📡 寫入 Wi-Fi 設定」**。
5. **內網驗證與貼進 HA**：電腦切回自己家網路，在輸入框填新 IP（或網段如 `192.168.20.0/24`）再按偵測，複製「3. HA YAML」貼進 N100 HAOS 的 [`INO-A9 Local Bridge`](https://github.com/IvanFogel/ino-a9-local-bridge) Add-on 即可。

---

### 二、 設定 Broadlink 萬用遙控器（`BroadLink_WiFi_Device`）

1. 點擊網頁最上方的 **「🔌 Broadlink 免雲端配網」** 分頁。
2. 讓 Broadlink 進入 AP 模式（出現 `BroadLink_WiFi_Device` 熱點），電腦 Wi-Fi 連上它，按 **「🔄 重新整理 Wi-Fi 網卡狀態」**。
3. 從下拉選單選取家裡 **2.4GHz Wi-Fi**，按 **「📡 送出 Broadlink 免雲端配網封包」**；熱點消失後把電腦切回自己家網路。
4. 按 **「🔍 掃描 Broadlink」** 找到內網設備並確認「已認證（未鎖定）」。
5. 建立遙控器（可套用 **吸頂燈 / 電風扇 / 冷氣 / 電視 / 鐵捲門** 模板，或從 **SmartIR** 下載碼庫），直接點按鍵上的 **「學 IR / 學 RF」** 學碼（按 `ESC` 可隨時取消），學完點按就能測試，最後一鍵複製 **HA 儀表板遙控器卡片 YAML** 貼進 Home Assistant！

---

## 常見問題排除 (FAQ)

* **Wi-Fi 密碼打錯或連不上路由器，怎麼退回原本的 `LLM_...` 熱點？**
  保持攝影機插電開機，用迴紋針或手指**長按機身 `MODE` 鍵 10～15 秒**直到指示燈閃爍／重啟，等約 30 秒就會重新出現 `LLM_` 熱點。
* **為什麼掃描得到攝影機，但按「開啟串流」卻連不上？**
  A9 同一時間**只允許 1 個裝置**連線它的 Port `20190`。如果 Home Assistant（`INO-A9 Local Bridge`）或手機「聯了麼」App 正在連線中，請先暫停那邊的連線再來小工具測試。
* **為什麼電腦在 `.10` 網段、攝影機在 `.20` 網段時，留空掃描不到？**
  路由器預設不會跨 VLAN 轉發廣播封包。請直接在輸入框填 `192.168.20.0/24`（多網段可用逗號隔開：`192.168.10.0/24, 192.168.20.0/24`），工具會自動記住你上次輸入的網段。

---

## 致謝與參考專案
* [`zkiiito/A9`](https://github.com/zkiiito/A9) (MIT) · [`IvanFogel/ino-a9-local-bridge`](https://github.com/IvanFogel/ino-a9-local-bridge) (0BSD) · [`python-broadlink`](https://github.com/mjg59/python-broadlink) · [`SmartIR`](https://github.com/smartHomeHub/SmartIR)
