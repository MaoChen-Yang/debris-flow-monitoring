# 已知事項與設計限制

本文件列出目前版本的已知缺口、刻意保留的差異，以及部署／瀏覽時需留意的限制。

---

## 1. 模型輸出類別 `level` 尚未對應

`weights/yolo11m-seg.pt` 實際輸出 5 個類別：`debris-flow`、`level`、`muddy`、`riverbond`、`rock`。

- 目前 `CLASS_MAP` 只對應了其中 4 類到系統內部的 `debris_flow`、`muddy_water`、`clear_water`、`large_rock`。
- **`level` 目前沒有對應，推論時會被略過。**
- 若未來需要將 `level` 納入燈號判釋邏輯，需另行評估並規劃門檻與測試，不應直接在文件或小修中變更。

---

## 2. 線上版與離線版轉紅邏輯不同（刻意設計）

- **線上即時版**（`yolo11m_seg_detectfromcctv_V3.PY`）：採兩段式轉紅，綠燈看到土石流時先進黃燈，下一輪仍符合才轉紅。
- **離線版**（`debris_offline_inference.py`）：採一偵測到即轉紅。
- 這是為了避免即時串流的單一雜訊幀鎖定 24 小時紅燈警報所做的刻意差異，詳見 [判釋與遲滯參數設計](alert-hysteresis.md)。

---

## 3. 監控台地圖底圖的離線退回機制

- [`web_gis/console.html`](../web_gis/console.html) **沒有外部字體或 JavaScript CDN 依賴**（Leaflet 已收錄於 `web_gis/vendor/leaflet/`），並內建台灣輪廓離線 SVG 地圖與潛勢溪流資料（`web_gis/data/debris_streams_115.geojson`）。
- 不過地圖底圖預設仍會嘗試連線內政部國土測繪中心 WMTS（`wmts.nlsc.gov.tw`）的「電子地圖」／「正射影像」圖磚。
- 在離線或防火牆環境下，若 WMTS 載入失敗達 4 次，頁面會自動退回內建離線 SVG 地圖並顯示提示；使用者亦可直接點擊地圖右上角的「離線」按鈕切換。

---

## 4. 網頁端「解除鎖定」不會解除判釋端 hold

- 在監控台執行「解除鎖定」只會寫入 `logs/acks.jsonl` 並改變網頁端的呈現狀態。
- 它**不會**通知或修改本機判釋端的 `alert_state.json`，24 小時 `HOLD_RED_SEC` 鎖定仍持續有效。

---

## 5. GitHub Pages 公開展示版來源分支設定

- 公開展示版透過根目錄 `index.html` 導向 `web_gis/console.html?demo=1`，使用 `web_gis/demo/demo-data.json` 與 `saved_images/demo/`。
- 請確認 GitHub repo 的 **Settings → Pages → Source** 已指向 `main`（`/`），確保公開展示頁面與最新版本同步。

---

## 6. 即時判釋與權重檔不包含於 repo / Docker 映像

- `Dockerfile` 只打包 `server.py` 網頁服務、監控台與示範資料，不包含 YOLO 套件與模型權重。
- 執行完整即時 CCTV 判釋時，需另於具備 GPU 的主機準備 `weights/yolo11m-seg.pt` 與真實 `cctv.json`，並參考 [部署、遷移與執行期設定](deployment-migration.md)。

---

## 7. Prometheus 存取與熱重載限制

- `compose.yaml` 中 Prometheus 預設僅綁定 `127.0.0.1`，且未內建登入驗證與 `--web.enable-lifecycle` 端點。
- 若需讓其他主機或團隊遠端存取 Prometheus UI，請在前面自行加裝具認證能力的反向代理。
