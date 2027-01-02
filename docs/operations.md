# 系統維運與工程細節

本文件承接自 README 移出的工程細節，整理監控台機制、API 端點、日誌與影像保留量、Prometheus 指標與告警、CI/CD 流程、目錄結構與安全預設。

---

## 1. 值班監控台與公開展示版

值班監控台位於 [web_gis/console.html](../web_gis/console.html)，沒有外部字體或 JavaScript CDN 依賴（Leaflet 收錄於 `web_gis/vendor/leaflet/`），內建台灣離線 SVG 地圖與 115 年度潛勢溪流資料：

- **版面**：寬螢幕三欄（警報佇列／地圖／單站詳情）；641–1099px 為左側佇列、右側上地圖下詳情；640px 以下改為「警報／地圖／詳情」三個頁籤。首次開啟會自動選取最急的一站，之後的更新不會搶走目前選取。預設淺色，可在設定切換深色。
- **頂部總覽與連線狀態**：顯示紅燈／黃燈／失聯／正常數量（點擊即可篩選）與連線狀態。最新一筆資料超過 5 分標示「資料稍舊」，超過 30 分標示資料停滯（與 Prometheus `DebrisFlowInferenceStale` 同一門檻）；連不上伺服器、部分資料讀不到時，頂部橫條會說明原因、倒數重試時間，並可立即重試。
- **黃燈聚合**：短時間內多站轉黃燈時合併成一則提示、只響一次，可靜音黃燈 10 分鐘；紅燈一律逐站通知，不受影響。
- **紅燈置頂與生命週期**：依 `現正紅燈 → 鎖定中紅燈 → 離線／失敗 → 黃燈 → 慢回報 → 綠燈` 排序，透過 `redSince` 與 `redHoldUntil` 區分現正發生與鎖定中。
- **單站詳情固定處置區**：單站詳情頂部的狀態卡與主要處置按鈕（確認警報／解除鎖定／取消處置）固定於詳情捲動區頂端，捲動檢視影像或趨勢圖時仍可直接操作；影像的標註／原始切換在影像下方，地圖定位與開啟站台留在詳情區最下方。
- **失聯站顯示**：連線狀態為無回報或影像抓取失敗、且非紅燈的測站，在佇列列、影像牆、詳情狀態卡與地圖標記一律改以灰色呈現，主徽章顯示「無回報」或「影像抓取失敗」並標示「最後燈號：...，N 分前」；紅燈站即使失聯仍維持紅色與原分組，另標示無回報。回報變慢（slow）維持原燈號顯示。頂部數字、篩選、排序與匯出 CSV 邏輯不變。
- **警報提示與音效狀態**：
  - 正式模式（非 demo）若音效未開，頂部列下方會顯示不遮擋操作的提示列，提供「開啟音效」與「本次保持靜音」（僅存於 `sessionStorage`，分頁期間有效，且頂部鈴鐺旁持續顯示「靜音」文字）。若設定已開啟音效但瀏覽器尚未解鎖音訊，則提示「點一下啟用音效」。展示版不顯示此提示列。
  - 紅燈提示不自動消失，直到該站確認／解除或燈號不再是紅燈才移除；點擊提示會選取該站但不會先移除。黃燈提示維持 15 秒。畫面最多同時顯示 4 則（紅燈優先、較新在前），超出時於下方顯示「另有 N 站警報」，點擊套用對應篩選並捲到佇列頂端。
  - 提示區另備 `aria-live="assertive"`（紅燈）與 `aria-live="polite"`（黃燈）無障礙播報區，同一站同一事件不重複朗讀。首次載入時既有的警報維持現行行為，不補發提示與音效；僅針對載入後新升等的事件觸發。
- **事件清單與處置紀錄（ack）**：確認、取消與解除皆需填寫處理人員與原因，附加寫入 `logs/acks.jsonl`（只增不刪）。確認彈窗使用原生 `<dialog>` 模態視窗，支援 Esc 關閉、焦點鎖定於彈窗內、關閉後還原焦點、防止重複送出；彈窗開啟期間背景輪詢不會變更處置目標或清空已輸入內容。
- **鍵盤操作與快捷鍵**：測站列、分組標題、事件列、影像牆磚與警報提示皆為 `<button>`，可透過 Tab 與 Enter 操作，重繪或重排時保留焦點與捲動位置。快捷鍵：`1`/`2`/`3` 切換模式、`/` 搜尋、`j`/`k` 上下選站、`n` 跳至下一警報、`a` 開啟確認彈窗、`m` 切換音效、`f` 切換全螢幕、`←`/`→` 切換影像。按住 Ctrl／Meta／Alt 時不觸發快捷鍵；彈窗或設定選單開啟時停用全域快捷鍵（Esc 可關閉並還原焦點）。
- **故障偵測**：結合 `download_fail` 與回報間隔倍數判定；超過 90% 測站同時無回報時改提示為偵測程式未運行。
- **公開展示版（`?demo=1`）**：由 [index.html](../index.html) 導向 `web_gis/console.html?demo=1`，讀取 [web_gis/demo/demo-data.json](../web_gis/demo/demo-data.json) 與 `saved_images/demo/`，不呼叫任何 `/api/*`。
- **真實執行回放（`?replay=1`）**：讀取 `web_gis/replay/replay.json` 與 `web_gis/replay/img/`，同樣不呼叫 `/api/*`。頁面時鐘從錄影開始後 3 分鐘起以原速前進，到結尾停住並提供重新播放；失聯判定、事件與趨勢沿用正式模式的邏輯。影像下緣印有「非官方警報」、來源與擷取時間，來源聲明在 [source.html](../web_gis/replay/source.html)。回放檔只隨 GitHub Pages 發布，不放進 Docker 映像。
- **重錄回放**：執行判釋程式，同時每約 10 秒把 `camera_status.json` 複製成 `<錄影資料夾>/snap/<epoch>.json`，並保留 `saved_images/`；再執行 `python tools/build_replay.py <錄影資料夾> --stations <開放資料集.json> --start "YYYY-MM-DD HH:MM:SS" --commit <判釋程式 commit>`（需要 Pillow）。測站清單使用公開資料集，不使用 `cctv.json`。

---

## 2. API 端點

| 端點 | 用途 |
|---|---|
| `GET /` | 提供值班監控台（`web_gis/console.html`） |
| `GET /healthz` | 輕量存活探針，回傳 `ok` |
| `GET /metrics` | Prometheus 指標（`text/plain; version=0.0.4; charset=utf-8`） |
| `GET /api/health` | 伺服器詳細健康狀態（JSON） |
| `GET /api/stats` | 上傳與同步統計 |
| `GET /camera_status.json` / `GET /api/status` | 各站即時狀態（缺檔時退回 `camera_status_demo.json`） |
| `GET /cctv.json` / `GET /api/cctv` | 攝影機清單，預設不含影像連結網址（設 `EXPOSE_CCTV_URLS=1` 才回完整欄位；缺檔退回 `cctv_demo.json`） |
| `GET /api/metrics/{站名}` | 該站歷史逐幀紀錄（合併目前檔與 `.1`～`.3` 輪替舊檔，依時間由舊到新；超量自動降採樣並保留燈號轉換點） |
| `GET /api/events` | 燈號轉換歷史與各站最近一次影像抓取失敗（自 `events.jsonl` 尾端往 `.1`～`.5` 讀取，總預算預設 2 MB） |
| `GET /api/acks` | 各站目前處置狀態 |
| `POST /api/acks` | 記錄確認／取消／解除，需帶 `by`、`reason` 與 `X-API-Key`（`ACK_API_KEY`，未設定時沿用 `SYNC_API_KEY`） |
| `POST /api/sync/status` / `POST /api/sync/image` / `POST /api/cleanup` | 備用同步端點，需 `X-API-Key`（`SYNC_API_KEY`）驗證 |

---

## 3. 日誌與影像保留量（`logs/`、`saved_images/`）

- **`logs/events.jsonl` 與 `logs/frames.jsonl`**：皆以 `10,000,000` bytes × `5` 份舊檔輪替（上限各約 60 MB，合計 6 檔）。逐幀 `frame` 紀錄已拆至 `frames.jsonl`，`events.jsonl` 僅保留 `alert_change`、抓取失敗、`exception` 與 `driver_rebuild`。`GET /api/events` 在 `tail_bytes`（預設 2 MB）預算內由目前檔往 `.1`～`.5` 讀取，並以 `(st_dev, st_ino)` 去重。
- **`logs/metrics/<站名>.csv`**：單檔達 `5,000,000` bytes（`METRICS_MAX_BYTES`）即輪替為 `.1`（最新）至 `.3`（最舊，共 `METRICS_BACKUP_COUNT = 3` 份舊檔），新檔寫入表頭；輪替失敗會記 warning 並繼續附加到目前檔，不拋出例外。`GET /api/metrics/{站名}` 合併目前檔與 `.1`～`.3`，略過修改時間早於查詢範圍的舊檔，並以 `(st_dev, st_ino)` 去重。
- **`saved_images/`**：上限由 `--max-storage` 控制（預設 100 GiB，不碰 `demo/`）。超標後一次清理最舊檔案至上限的 90%（`STORAGE_TRIM_RATIO = 0.9`），未超標不刪；每次清理只輸出一行摘要 log。若因檔案被鎖定等原因仍未低於目標，會間隔 `STORAGE_RETRY_SEC`（預設 60 秒）再重試。

> 保留時間**不固定**，以下僅為**單次夜間試跑的估算**（63 站約每秒 7.75 筆判釋）：`frame` 紀錄每筆約 148 bytes，過去占 `events.jsonl` 99% 以上（10 MB 約 2.4 小時寫滿，預設讀尾端 2 MB 僅剩約半小時歷史）；拆檔後 `frames.jsonl` 6 檔合計約可覆蓋 ~14.5 小時，`events.jsonl` 不再被逐幀紀錄擠掉。影像約 3.9 MB/s（約 15 張/秒、平均約 250 KB），約 7.7 小時達 100 GiB 上限（一次清掉約 10 GiB）。CSV 單站上限約 20 MB、63 站上限約 1.26 GB。細節見 [部署、遷移與執行期設定](deployment-migration.md)。

---

## 4. Prometheus 監控與告警

設定檔位於 [monitoring/prometheus.yml](../monitoring/prometheus.yml) 與 [monitoring/alerts.yml](../monitoring/alerts.yml)，每 `15s` 抓取 `web:8000/metrics`。映像釘版 `prom/prometheus:v3.13.7`，埠僅綁 `127.0.0.1` 且未啟用 `--web.enable-lifecycle`。

### `/metrics` 指標

| 指標名稱 | 類型 | 標籤 | 說明 |
|---|---|---|---|
| `debris_flow_server_up` | `gauge` | — | 網頁伺服器存活狀態（`1` = up） |
| `debris_flow_cameras_total` | `gauge` | — | `camera_status.json` 中的測站總數 |
| `debris_flow_cameras_stale` | `gauge` | — | 時間戳缺失或超過 `CAMERA_STALE_SECONDS`（預設 `300` 秒）未更新的測站數 |
| `debris_flow_cameras_by_alert` | `gauge` | `alert="green\|yellow\|red"`（異常另有 `"unknown"`） | 各燈號目前的測站數 |
| `debris_flow_last_inference_timestamp_seconds` | `gauge` | — | 全站最新推論 Unix timestamp（無資料時為 `0`） |
| `debris_flow_status_read_errors_total` | `counter` | — | 讀取或解析 `camera_status.json` 失敗累計次數（缺檔不計） |

### 告警規則（`monitoring/alerts.yml`，共 5 條）

| 告警名稱 | 條件（PromQL） | 持續時間 | 等級 | 說明 |
|---|---|---|---|---|
| `DebrisFlowServerDown` | `up{job="debris-flow-web"} == 0` | `1m` | `critical` | 無法 scrape `web:8000/metrics` |
| `DebrisFlowRedAlert` | `debris_flow_cameras_by_alert{alert="red"} > 0` | `1m` | `critical` | 有測站處於紅燈警報狀態 |
| `DebrisFlowInferenceStale` | `(time() - debris_flow_last_inference_timestamp_seconds) > 1800 and debris_flow_last_inference_timestamp_seconds > 0` | `1m` | `warning` | 最新推論時間戳超過 30 分鐘未更新 |
| `DebrisFlowNoInferenceData` | `debris_flow_last_inference_timestamp_seconds == 0` | `10m` | `warning` | 全新啟動超過 10 分鐘仍未收到有效推論資料 |
| `DebrisFlowHighStaleRatio` | `debris_flow_cameras_total > 0 and (debris_flow_cameras_stale / debris_flow_cameras_total) >= 0.15` | `5m` | `warning` | 停更測站比例達 15% 以上 |

---

## 5. CI/CD 與 Docker Hub

工作流程定義於 [.github/workflows/ci-cd.yml](../.github/workflows/ci-cd.yml)：

1. **Pull Request 與 Push `main`**：
   - `test`：Python 3.11 安裝依賴 → `ruff check server.py alert_logic.py tests yolo11m_seg_detectfromcctv_V3.PY` → `import server` / `import alert_logic` → `python -m pytest -v --cov=server --cov-report=term-missing --cov-fail-under=80 tests/` → `alert_logic.py` 分支覆蓋率 100% 檢查（`tests/test_alert_logic.py` 與 `tests/test_detector_behavior.py`）。
   - `validate-monitoring`：使用 `compose.yaml` 釘版的 Prometheus 映像執行 `promtool check config /etc/prometheus/prometheus.yml`（含 `alerts.yml`）。
   - `trivy-fs-scan`：Trivy 檔案系統漏洞與機密掃描（`CRITICAL,HIGH`、`ignore-unfixed`）。
   - `build-and-push`：透過 `docker compose up -d --build` 啟動 `web` 與 `prometheus`，驗證 `/healthz`、`/metrics` 與 `/`，再以 Trivy 掃描建置出的映像檔。
2. **僅 Push `main` 時**：
   - 使用 GitHub Secrets（`DOCKERHUB_USERNAME`、`DOCKERHUB_TOKEN`）登入 Docker Hub，推送至 [`ymc0/debris-flow-monitoring`](https://hub.docker.com/r/ymc0/debris-flow-monitoring)（標籤 `latest` 與 `sha-<commit>`）。

---

## 6. 目錄結構

```text
.
├── .github/workflows/ci-cd.yml        # GitHub Actions CI/CD 流程
├── Dockerfile                         # 僅打包 server.py 網頁服務（不含 YOLO 與權重）
├── .dockerignore                      # 排除權重、機密、判釋腳本與執行期檔案
├── compose.yaml                       # web (:8000) + prometheus (:9090)
├── docs/                              # 深入設計、部署遷移、維運細節、已知事項與截圖
│   ├── alert-hysteresis.md
│   ├── deployment-migration.md
│   ├── known-gaps.md
│   ├── operations.md
│   └── assets/
│       ├── console-demo.png
│       └── social-preview.png
├── monitoring/
│   ├── prometheus.yml                 # Scrape 設定（web:8000/metrics，15s）
│   └── alerts.yml                     # 5 條 Prometheus 告警規則
├── server.py                          # FastAPI 伺服器、/healthz、/metrics 與 API
├── yolo11m_seg_detectfromcctv_V3.PY   # 本機即時 CCTV YOLO11-seg 判釋主程式
├── alert_logic.py                     # 判釋端純函式判定常數、岩塊追蹤與燈號邏輯（須與判釋主程式同資料夾）
├── index.html                         # GitHub Pages 入口（導向 demo 監控台）
├── web_gis/
│   ├── console.html                   # 值班監控台
│   ├── data/debris_streams_115.geojson
│   ├── demo/demo-data.json            # 公開展示版虛構資料
│   └── vendor/leaflet/                # 本地收錄的 Leaflet
├── saved_images/demo/                 # 公開展示版合成影像
├── camera_status_demo.json            # 示範用測站狀態檔
├── cctv_demo.json                     # 示範用攝影機清單
├── start-local.ps1 / stop-local.ps1   # Windows 本機啟動／停止腳本
├── tests/                             # server.py、alert_logic、判釋與靜態檢查測試
├── requirements.txt                   # 網頁服務相依套件
└── requirements-detector.txt          # 本機判釋端相依套件（YOLO、Selenium 等）
```

---

## 7. 安全預設

- `/api/cctv` 與 `/cctv.json` 預設遮蔽 `影像連結網址`（需設 `EXPOSE_CCTV_URLS=1` 才回傳）。
- CORS 預設停用（同源不需開啟）。
- 判釋端預設啟用 TLS 驗證（`DETECTOR_TLS_VERIFY=1`）。
- Prometheus 僅綁定 `127.0.0.1`，未啟用 `--web.enable-lifecycle`。
- 完整環境變數表見 [部署、遷移與執行期設定](deployment-migration.md)。
