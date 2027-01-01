# 🌊 土石流即時監測系統 | Debris Flow Monitoring System

[![CI/CD](https://github.com/MaoChen-Yang/debris-flow-monitoring/actions/workflows/ci-cd.yml/badge.svg?branch=main)](https://github.com/MaoChen-Yang/debris-flow-monitoring/actions/workflows/ci-cd.yml)
[![Docker Hub](https://img.shields.io/docker/v/ymc0/debris-flow-monitoring?sort=semver&label=Docker%20Hub)](https://hub.docker.com/r/ymc0/debris-flow-monitoring)
[![Docker Pulls](https://img.shields.io/docker/pulls/ymc0/debris-flow-monitoring)](https://hub.docker.com/r/ymc0/debris-flow-monitoring)
[![GitHub Pages Demo](https://img.shields.io/badge/GitHub%20Pages-Live%20Demo-0284c7)](https://maochen-yang.github.io/debris-flow-monitoring/)

**自動幫值班人員盯著全台土石流觀測站的 CCTV 畫面，在出現濁流或土石流跡象時主動亮燈排優先序——解決人工無法同時監看上百支即時影像的問題。**

- 🌐 **線上互動展示（免安裝）**：https://maochen-yang.github.io/debris-flow-monitoring/
  （使用虛構站點與合成影像，不會將任何真實地點標記為發生土石流）

![值班監控台展示版截圖（使用虛構示範資料與合成影像）](docs/assets/console-demo.png)

> *圖說：公開展示版（`web_gis/console.html?demo=1`）實機截圖，上方標示「展示資料 · 非即時監測」，所有測站名稱、位置與畫面皆為虛構資料。圖中已切換至內建離線 SVG 台灣地圖。*

---

## 怎麼運作

系統把原本需要人工逐站點開的監看流程，拆成三個自動化步驟：

1. **抓圖（CCTV 抓圖）**：判釋程式平行抓取各觀測站的即時 CCTV 影像（支援 iframe 與 `data:image` base64 來源）。
2. **判釋（YOLO 判釋）**：使用 YOLO11-seg 影像分割模型標註畫面中的四類目標：`清水（clear_water）`、`混濁水（muddy_water）`、`土石流（debris_flow）`、`大型岩塊（large_rock）`，計算占比與信心值。
3. **亮燈與呈現（燈號 → 監控台）**：依下方燈號規則判定綠／黃／紅燈，把結果寫入本機狀態檔；網頁監控台會自動將紅燈與異常站點置頂，並記錄值班人員的確認／解除紀錄。

```mermaid
flowchart LR
    CCTV["全台觀測站 CCTV"] --> DET["1. 抓圖 + 2. YOLO 判釋\nyolo11m_seg_detectfromcctv_V3.PY"]
    DET --> STATE["狀態檔與影像\ncamera_status.json / saved_images/"]
    STATE --> API["3. 網頁服務\nserver.py (FastAPI :8000)"]
    API --> UI["值班監控台\nweb_gis/console.html"]
    API -.-> PROM["Prometheus 監控告警\n(:9090)"]
```

### 燈號規則

| 燈號 | 判定條件 |
|:---:|---|
| 🟢 綠燈 | 有清水，或沒有混濁水也沒有土石流 |
| 🟡 黃燈 | 混濁水佔優勢（比例或信心值高過清水） |
| 🔴 紅燈 | **已經處於黃燈**時，再偵測到土石流或大型岩塊移動（觸發後維持 24 小時） |

> 💡 **為什麼紅燈需要先經過黃燈？** 這是刻意的防誤報遲滯設計，避免單一張雜訊畫面鎖定整天警報。完整的門檻數值、岩塊位移追蹤、狀態持久化與離線版差異，請見 [docs/alert-hysteresis.md](docs/alert-hysteresis.md)。

---

## 快速開始（Docker Compose 三步驟）

想在本機體驗網頁監控台與 Prometheus 監控（使用內建示範狀態檔即可啟動）：

```bash
# 1. 準備 state 目錄（測試用先複製 demo 檔；既有部署請見遷移說明）
mkdir -p state && cp camera_status_demo.json state/camera_status.json
# Windows PowerShell：New-Item -ItemType Directory -Force state; Copy-Item camera_status_demo.json state/camera_status.json

# 2. 建置並啟動 web 與 prometheus
docker compose up -d --build

# 3. 檢查容器健康狀態
docker compose ps
```

| 服務 | 網址 | 用途 |
|---|---|---|
| 值班監控台 | http://localhost:8000/ | 主要網頁介面（可改接 `/web_gis/console.html?demo=1`） |
| 存活探針 | http://localhost:8000/healthz | 回傳 `ok` |
| Prometheus 指標 | http://localhost:8000/metrics | Prometheus text exposition 格式 |
| API 文件 | http://localhost:8000/docs | FastAPI Swagger UI |
| Prometheus | http://localhost:9090/ | Targets、查詢與 Alerts 狀態（僅綁 `127.0.0.1`） |

停止與清理（若剛剛使用暫存 demo 檔，記得一併移除）：

```bash
docker compose down
rm -f state/camera_status.json
```

> 要跑 **Linux 非 root 權限**、**舊版單檔掛載遷移**、**本機免 Docker 開發**、或 **GPU 即時判釋端**？請看 [docs/deployment-migration.md](docs/deployment-migration.md)。

---

## 深入文件（`docs/`）

| 文件 | 內容摘要 |
|---|---|
| [docs/alert-hysteresis.md](docs/alert-hysteresis.md) | 類別對應（`CLASS_MAP`）、門檻與遲滯常數（`HOLD_RED_SEC`、`MOVE_CONSEC`、`MIN_YELLOW_SEC`、`YELLOW_CLEAR_SEC`）、兩段式轉紅設計、`alert_state.json` 持久化 |
| [docs/deployment-migration.md](docs/deployment-migration.md) | 容器 `uid 10001` 權限、目錄掛載遷移、完整環境變數表、本機與 GPU 判釋端安裝、`cctv.json` 格式、Prometheus 檢查與重啟 |
| [docs/known-gaps.md](docs/known-gaps.md) | `level` 類別未對應、在線／離線版差異、WMTS 圖磚離線退回機制、解除鎖定作用範圍、Pages 分支與存取限制 |

---

## 工程細節

### 值班監控台與公開展示版

值班監控台位於 [web_gis/console.html](web_gis/console.html)，無外部字體或 JS CDN 依賴（Leaflet 已 vendor 於 `web_gis/vendor/leaflet/`），並內建台灣離線 SVG 地圖與 115 年度潛勢溪流資料：

- **頂部總覽與資料新鮮度**：顯示測站總數、紅／黃／停更／綠燈數量（點擊即篩選）與新鮮度提示（`資料即時` ≤ 5 分／`資料稍舊` 5–30 分／`超過 30 分未更新` > 30 分）。
- **紅燈置頂與生命週期**：依 `現正紅燈 → 鎖定中紅燈 → 離線/失敗 → 黃燈 → 慢回報 → 綠燈` 排序，透過 `redSince` / `redHoldUntil` 區分「現正發生」與「鎖定中」，降低警報疲勞。
- **事件清單與處置紀錄（ack）**：確認／取消／解除皆需署名與原因，寫入 `logs/acks.jsonl`（只增不刪）。
- **故障偵測**：結合 `download_fail` 與回報間隔倍數判定；超過 90% 測站同時無回報時改提示為偵測程式未運行。
- **公開展示版（`?demo=1`）**：由 [index.html](index.html) 導向 `web_gis/console.html?demo=1`，讀取 [web_gis/demo/demo-data.json](web_gis/demo/demo-data.json) 與 `saved_images/demo/`，完全不呼叫 `/api/*`。

### API 端點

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
| `GET /api/events` | 燈號轉換歷史 + 各站最近一次影像抓取失敗（自 `events.jsonl` 尾端往 `.1`～`.5` 讀取，總預算預設 2 MB） |
| `GET /api/acks` | 各站目前處置狀態 |
| `POST /api/acks` | 記錄確認／取消／解除，需帶 `by`、`reason` 與 `X-API-Key`（`ACK_API_KEY`，未設定時沿用 `SYNC_API_KEY`） |
| `POST /api/sync/status` / `POST /api/sync/image` / `POST /api/cleanup` | 備用同步端點，需 `X-API-Key`（`SYNC_API_KEY`）驗證 |

### 日誌與影像保留量（`logs/`、`saved_images/`）

- **`logs/events.jsonl` 與 `logs/frames.jsonl`**：皆以 `10,000,000` bytes × `5` 份舊檔輪替（上限各約 60 MB，合計 6 檔）。逐幀 `frame` 紀錄已拆至 `frames.jsonl`，`events.jsonl` 僅保留 `alert_change`、抓取失敗、`exception` 與 `driver_rebuild`。`GET /api/events` 在 `tail_bytes`（預設 2 MB）預算內由目前檔往 `.1`～`.5` 讀取，並以 `(st_dev, st_ino)` 去重。
- **`logs/metrics/<站名>.csv`**：單檔達 `5,000,000` bytes（`METRICS_MAX_BYTES`）即輪替為 `.1`（最新）至 `.3`（最舊，共 `METRICS_BACKUP_COUNT = 3` 份舊檔），新檔寫入表頭；輪替失敗會記 warning 並繼續附加到目前檔，不拋出例外。`GET /api/metrics/{站名}` 合併目前檔與 `.1`～`.3`，略過修改時間早於查詢範圍的舊檔，並以 `(st_dev, st_ino)` 去重。
- **`saved_images/`**：上限由 `--max-storage` 控制（預設 100 GiB，不碰 `demo/`）。超標後一次清理最舊檔案至上限的 90%（`STORAGE_TRIM_RATIO = 0.9`），未超標不刪；每次清理只輸出一行摘要 log。若因檔案被鎖定等原因仍未低於目標，會間隔 `STORAGE_RETRY_SEC`（預設 60 秒）再重試。

> 保留時間**不固定**，以下僅為**單次夜間試跑的估算**（63 站約每秒 7.75 筆判釋）：`frame` 紀錄每筆約 148 bytes，過去占 `events.jsonl` 99% 以上（10 MB 約 2.4 小時寫滿，預設讀尾端 2 MB 僅剩約半小時歷史）；拆檔後 `frames.jsonl` 6 檔合計約可覆蓋 ~14.5 小時，`events.jsonl` 則不再被逐幀紀錄擠掉。影像約 3.9 MB/s（約 15 張/秒、平均約 250 KB），約 7.7 小時達 100 GiB 上限（一次清掉約 10 GiB）。CSV 單站上限約 20 MB、63 站上限約 1.26 GB。細節見 [docs/deployment-migration.md](docs/deployment-migration.md)。

### Prometheus 監控與告警

設定檔位於 [monitoring/prometheus.yml](monitoring/prometheus.yml) 與 [monitoring/alerts.yml](monitoring/alerts.yml)，每 `15s` 抓取 `web:8000/metrics`。映像釘版 `prom/prometheus:v3.13.7`，埠僅綁 `127.0.0.1` 且未啟用 `--web.enable-lifecycle`。

#### `/metrics` 指標

| 指標名稱 | 類型 | 標籤 | 說明 |
|---|---|---|---|
| `debris_flow_server_up` | `gauge` | — | 網頁伺服器存活狀態（`1` = up） |
| `debris_flow_cameras_total` | `gauge` | — | `camera_status.json` 中的測站總數 |
| `debris_flow_cameras_stale` | `gauge` | — | 時間戳缺失或超過 `CAMERA_STALE_SECONDS`（預設 `300` 秒）未更新的測站數 |
| `debris_flow_cameras_by_alert` | `gauge` | `alert="green\|yellow\|red"`（異常另有 `"unknown"`） | 各燈號目前的測站數 |
| `debris_flow_last_inference_timestamp_seconds` | `gauge` | — | 全站最新推論 Unix timestamp（無資料時為 `0`） |
| `debris_flow_status_read_errors_total` | `counter` | — | 讀取或解析 `camera_status.json` 失敗累計次數（缺檔不計） |

#### 告警規則（`monitoring/alerts.yml`，共 5 條）

| 告警名稱 | 條件（PromQL） | 持續時間 | 等級 | 說明 |
|---|---|---|---|---|
| `DebrisFlowServerDown` | `up{job="debris-flow-web"} == 0` | `1m` | `critical` | 無法 scrape `web:8000/metrics` |
| `DebrisFlowRedAlert` | `debris_flow_cameras_by_alert{alert="red"} > 0` | `1m` | `critical` | 有測站處於紅燈警報狀態 |
| `DebrisFlowInferenceStale` | `(time() - debris_flow_last_inference_timestamp_seconds) > 1800 and debris_flow_last_inference_timestamp_seconds > 0` | `1m` | `warning` | 最新推論時間戳超過 30 分鐘未更新 |
| `DebrisFlowNoInferenceData` | `debris_flow_last_inference_timestamp_seconds == 0` | `10m` | `warning` | 全新啟動超過 10 分鐘仍未收到有效推論資料 |
| `DebrisFlowHighStaleRatio` | `debris_flow_cameras_total > 0 and (debris_flow_cameras_stale / debris_flow_cameras_total) >= 0.15` | `5m` | `warning` | 停更測站比例達 15% 以上 |

### CI/CD 與 Docker Hub

工作流程定義於 [.github/workflows/ci-cd.yml](.github/workflows/ci-cd.yml)：

1. **Pull Request 與 Push `main`**：
   - `test` job：Python 3.11 安裝 `requirements.txt` → `import server` → `python -m pytest -v tests/test_server.py`。
   - `build-and-push` job：透過 `docker compose up -d --build` 啟動 `web` 與 `prometheus`，驗證 `/healthz`、`/metrics` 與 `/`。
2. **僅 Push `main` 時**：
   - 使用 GitHub Secrets（`DOCKERHUB_USERNAME`、`DOCKERHUB_TOKEN`）登入 Docker Hub，推送至 [`ymc0/debris-flow-monitoring`](https://hub.docker.com/r/ymc0/debris-flow-monitoring)（標籤 `latest` 與 `sha-<commit>`）。

### 目錄結構

```text
.
├── .github/workflows/ci-cd.yml        # GitHub Actions CI/CD 流程
├── Dockerfile                         # 僅打包 server.py 網頁服務（不含 YOLO 與權重）
├── .dockerignore                      # 排除權重、機密、判釋腳本與執行期檔案
├── compose.yaml                       # web (:8000) + prometheus (:9090)
├── docs/                              # 深入設計、部署遷移、已知事項與展示截圖
│   ├── alert-hysteresis.md
│   ├── deployment-migration.md
│   ├── known-gaps.md
│   └── assets/console-demo.png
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
├── tests/test_server.py               # server.py 單元與煙霧測試
├── requirements.txt                   # 網頁服務相依套件
└── requirements-detector.txt          # 本機判釋端相依套件（YOLO、Selenium 等）
```

### 安全與機密提醒

以下檔案**已列入 `.gitignore` / `.dockerignore`，切勿提交至 git**：

| 檔案／目錄 | 內容 | 說明 |
|---|---|---|
| `weights/`、`*.pt` | YOLO11-seg 模型權重 | 檔案過大，僅留存於本機 |
| `cctv.json`、`cctv_full.json` | 攝影機真實清單與來源網址 | 屬本機敏感資料 |
| `camera_status.json`、`alert_state.json`、`state/` | 執行期狀態與 24 小時紅燈鎖定 | 由主程式動態產生，透過目錄掛載 |
| `logs/`、`saved_images/*` | 逐幀紀錄、事件、處置與影像 | 僅保留 `saved_images/demo/` |
| `.env`、`secrets.env` | 環境變數與金鑰 | 請改以環境變數或 GitHub Secrets 注入 |

關鍵安全預設：`/api/cctv` 預設遮蔽影像網址、CORS 預設停用、判釋端預設啟用 TLS 驗證（`DETECTOR_TLS_VERIFY=1`）、Prometheus 僅綁 `127.0.0.1`。完整環境變數清單請見 [docs/deployment-migration.md](docs/deployment-migration.md)。

---

## English Summary

Real-time debris-flow monitoring over Taiwan's CCTV network using **YOLO11-seg**, built so duty operators don't have to watch hundreds of live feeds manually. A containerized **FastAPI** backend (`server.py`), operations console (`web_gis/console.html`), and **Prometheus** alerting stack (`monitoring/`) surface red/yellow/green alerts and audit acknowledgements.

- **Live demo**: https://maochen-yang.github.io/debris-flow-monitoring/ (`?demo=1`, fictional stations and synthetic frames only).
- **Quick start**: Copy `camera_status_demo.json` to `state/camera_status.json`, run `docker compose up -d --build`, then open `http://localhost:8000/`.
- **Deep dives**: [alert-hysteresis.md](docs/alert-hysteresis.md) (intentional two-step red alert and hysteresis constants) · [deployment-migration.md](docs/deployment-migration.md) (uid 10001, directory mount migration, env vars, local/GPU detector) · [known-gaps.md](docs/known-gaps.md) (unmapped `level` class, WMTS offline fallback, scope limits).
