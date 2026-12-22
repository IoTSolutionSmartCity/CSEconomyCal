# CS 對面經濟小螢幕

公開原始碼：電腦端 CS2 Game State Integration 程式，以及 ESP32-S3 小螢幕韌體。

電腦端接收 CS2 Game State Integration，計算對面隊伍獎勵與個人經濟，ESP32-S3 小螢幕即時顯示。

- 觀戰 / GOTV / demo：有 `allplayers` 時顯示真實金錢，畫面標 `LIVE`
- 自己打比賽：GSI 不提供對面金錢，改用回合獎勵與常見買槍估算，畫面標 `EST`
- 比賽中鎖定 CS 頁；沒有比賽時回到原本時鐘、天氣、巴士等頁面

## 電腦端

在跑 CS2 的 Windows 電腦上：

1. 安裝 Python 3
2. 雙擊 `pc/start_windows.bat`
3. 程式會自動尋找 Steam / CS2，安裝 GSI cfg，並顯示這台電腦的區網 IP
4. 若是第一次安裝 cfg，重開 CS2
5. 若小螢幕連不上，允許 Python 通過 Windows 防火牆的 8765 埠

Mac 開發可用 `pc/start_mac.sh`。服務位置：

- CS2 GSI：`http://127.0.0.1:3000`
- 小螢幕：`http://<電腦區網IP>:8765/api/cs`
- 閒置 PC 負載：`http://<電腦區網IP>:8765/api/pc`

本機可先看 `http://127.0.0.1:8765/`。

測試：

```
cd pc
python3 test_economy.py
```

## 另一台電腦下載

```
git clone https://github.com/IoTSolutionSmartCity/CSEconomyCal.git
cd CSEconomyCal/pc
```

Windows 執行 `start_windows.bat`。Mac 執行 `start_mac.sh`。

## 小螢幕

韌體在 `firmware/esp32s3_screenbox`。

1. 用 ESP-IDF 5.5 編譯並刷入 ESP32-S3
2. 第一次開機會顯示設定 QR，連上家裡 Wi-Fi
3. 設定頁填電腦的區網 IP
4. 進入 CS2 後螢幕會自動切到對面經濟

畫面重點：

- 頂列：地圖、比分、回合、phase、`LIVE` 或 `EST`
- 左側：對面 loss bonus、勝場獎勵、隊伍經濟、買槍判斷
- 右側：五名對手的金錢、存活、武器或裝備價值

自己打時看不到對面名字，會顯示 `E1`–`E5` 的均分估算。
