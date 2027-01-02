# 土石流即時監測系統

[![CI/CD](https://github.com/MaoChen-Yang/debris-flow-monitoring/actions/workflows/ci-cd.yml/badge.svg?branch=main)](https://github.com/MaoChen-Yang/debris-flow-monitoring/actions/workflows/ci-cd.yml)
[![Docker Hub](https://img.shields.io/docker/v/ymc0/debris-flow-monitoring?sort=semver&label=Docker%20Hub)](https://hub.docker.com/r/ymc0/debris-flow-monitoring)
[![Docker Pulls](https://img.shields.io/docker/pulls/ymc0/debris-flow-monitoring)](https://hub.docker.com/r/ymc0/debris-flow-monitoring)
[![GitHub Pages Demo](https://img.shields.io/badge/GitHub%20Pages-Live%20Demo-0284c7)](https://maochen-yang.github.io/debris-flow-monitoring/)

抓取全台土石流觀測站的 CCTV 影像，用 YOLO11-seg 辨識清水、濁水、土石流與大型岩塊，依燈號規則排序後呈現在值班監控台，並提供 Prometheus 指標與告警規則。

- **線上展示（免安裝）**：https://maochen-yang.github.io/debris-flow-monitoring/
  （使用虛構站點與合成影像，不會將任何真實地點標記為發生土石流）
- **真實執行回放**：https://maochen-yang.github.io/debris-flow-monitoring/web_gis/console.html?replay=1
  （2027-01-02 對 63 個公開測站實際執行 10 分鐘的錄影，非即時、非官方警報；[影像來源與授權](web_gis/replay/source.html)：農業部農村發展及水土保持署，政府資料開放授權條款第 1 版）

![值班監控台展示版截圖（使用虛構示範資料與合成影像）](docs/assets/console-demo.png)

*展示版（`web_gis/console.html?demo=1`）實機截圖，上方標示「展示資料 · 非即時監測」，所有測站名稱、位置與畫面皆為虛構。*

---

## 怎麼運作

流程分為三個步驟：

1. **抓圖**：判釋程式平行抓取各站 CCTV 影像（支援 iframe 與 `data:image` base64 來源）。
2. **判釋**：YOLO11-seg 分割模型標註四類目標：`clear_water`（清水）、`muddy_water`（混濁水）、`debris_flow`（土石流）、`large_rock`（大型岩塊），計算畫面占比與信心值。
3. **亮燈與呈現**：依燈號規則判定綠燈／黃燈／紅燈並寫入本機狀態檔；監控台將紅燈與異常站點置頂，記錄值班人員的確認與解除紀錄。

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
| 綠燈 | 有清水，或沒有混濁水也沒有土石流 |
| 黃燈 | 混濁水佔優勢（無清水，或比例／信心值高過清水） |
| 紅燈 | 已處於黃燈時，再偵測到土石流或大型岩塊移動（觸發後維持 24 小時） |

紅燈要求先經過黃燈，用來降低單張雜訊畫面直接鎖定 24 小時的誤報風險。完整門檻常數、岩塊位移追蹤、持久化與離線版差異見 [docs/alert-hysteresis.md](docs/alert-hysteresis.md)。

---

## 快速開始

用內建示範狀態檔在本機啟動網頁監控台與 Prometheus：

```bash
# 1. 準備 state 目錄（既有部署請先看遷移說明）
mkdir -p state && cp camera_status_demo.json state/camera_status.json
# Windows PowerShell：New-Item -ItemType Directory -Force state; Copy-Item camera_status_demo.json state/camera_status.json

# 2. 建置並啟動 web 與 prometheus
docker compose up -d --build

# 3. 檢查容器狀態
docker compose ps
```

| 服務 | 網址 | 用途 |
|---|---|---|
| 值班監控台 | http://localhost:8000/ | 主要網頁介面（展示模式：`/web_gis/console.html?demo=1`） |
| 存活探針 | http://localhost:8000/healthz | 回傳 `ok` |
| Prometheus 指標 | http://localhost:8000/metrics | Prometheus 指標格式 |
| API 文件 | http://localhost:8000/docs | FastAPI Swagger UI |
| Prometheus | http://localhost:9090/ | Targets、查詢與告警狀態（僅綁 `127.0.0.1`） |

停止與清理（移除剛剛複製的暫存 demo 檔）：

```bash
docker compose down
rm -f state/camera_status.json
```

Linux 非 root 權限、舊版單檔掛載遷移、本機免 Docker 開發與 GPU 即時判釋端，見 [docs/deployment-migration.md](docs/deployment-migration.md)。

---

## 測試與 CI

本機執行靜態檢查與測試：

```bash
ruff check server.py alert_logic.py tests yolo11m_seg_detectfromcctv_V3.PY
python -m pytest -v tests/
# 前端互動測試（需另行安裝 requirements-e2e.txt 與 Chromium）：python -m pytest -v tests/e2e/
```

GitHub Actions（[.github/workflows/ci-cd.yml](.github/workflows/ci-cd.yml)）在 PR 與 push `main` 時執行：

- `test`：ruff 檢查、匯入檢查、完整 pytest（`server.py` 覆蓋率門檻 80%）與 `alert_logic.py` 分支覆蓋率 100% 檢查。
- `validate-monitoring`：用 `promtool` 驗證 `monitoring/prometheus.yml` 與 `monitoring/alerts.yml`。
- `trivy-fs-scan`：Trivy 掃描倉庫漏洞與機密。
- `build-and-push`：`docker compose up -d --build` 驗證 `/healthz`、`/metrics`、`/`，再以 Trivy 掃描映像檔；push `main` 時推送至 Docker Hub。

---

## 機密與安全提醒

以下檔案**已列入 `.gitignore` 與 `.dockerignore`，切勿提交至 git**：

| 檔案／目錄 | 內容 | 說明 |
|---|---|---|
| `weights/`、`*.pt` | YOLO11-seg 模型權重 | 檔案過大，僅留存於本機 |
| `cctv.json`、`cctv_full.json` | 攝影機真實清單與來源網址 | 本機敏感資料 |
| `camera_status.json`、`alert_state.json`、`state/` | 執行期狀態與 24 小時紅燈鎖定 | 動態產生，透過目錄掛載 |
| `logs/`、`saved_images/*` | 逐幀紀錄、事件、處置與影像 | 僅保留 `saved_images/demo/` |
| `.env`、`secrets.env` | 環境變數與金鑰 | 改以環境變數或 GitHub Secrets 注入 |

---

## 深入文件

| 文件 | 內容 |
|---|---|
| [docs/alert-hysteresis.md](docs/alert-hysteresis.md) | 類別對應、門檻與遲滯常數、兩段式轉紅、`alert_state.json` 持久化 |
| [docs/deployment-migration.md](docs/deployment-migration.md) | 容器 `uid 10001` 權限、目錄掛載遷移、環境變數表、本機與 GPU 判釋端 |
| [docs/operations.md](docs/operations.md) | 監控台細節、API 端點、日誌與影像保留量、Prometheus 6 項指標與 5 條告警、目錄結構、安全預設 |
| [docs/known-gaps.md](docs/known-gaps.md) | `level` 類別未對應、在線／離線版差異、WMTS 離線退回、解除鎖定範圍、存取限制 |

---

## English Summary

Real-time debris-flow monitoring over Taiwan's CCTV network using YOLO11-seg. A containerized FastAPI backend (`server.py`), operations console (`web_gis/console.html`), and Prometheus metrics and alert rules (`monitoring/`) rank red/yellow/green alerts and record operator acknowledgements.

Try the [live demo](https://maochen-yang.github.io/debris-flow-monitoring/) (fictional stations and synthetic frames only), or run `docker compose up -d --build` after copying `camera_status_demo.json` to `state/camera_status.json`. Details live in [docs/alert-hysteresis.md](docs/alert-hysteresis.md), [docs/deployment-migration.md](docs/deployment-migration.md), [docs/operations.md](docs/operations.md), and [docs/known-gaps.md](docs/known-gaps.md).
