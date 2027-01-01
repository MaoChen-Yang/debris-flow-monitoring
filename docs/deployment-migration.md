# 部署、遷移與執行期設定

本文件整理 Docker Compose 部署的權限與掛載遷移注意事項、完整環境變數、本機開發（含 GPU 判釋端）與 Prometheus 維運指令。

---

## 1. 容器權限（非 root uid 10001）

`web` 容器以非 root 使用者 `appuser`（`uid 10001`）執行。

- 在 Linux 主機上，掛載到容器內的 `./saved_images`、`./logs`（以及需要寫入時的 `./state`）需確保 `uid 10001` 具有讀寫權限，例如：

  ```bash
  chown -R 10001:10001 state saved_images logs
  ```

- Windows Docker Desktop 通常不受此權限問題影響。

---

## 2. `camera_status.json` 單檔掛載遷移至目錄掛載

判釋端以 `os.replace` 原子置換 `camera_status.json`，寫入新檔時會**更換 inode**。

- 在 Linux 上，舊版「單檔 bind mount」會持續指向舊 inode，導致容器內網頁服務永遠讀到舊資料。
- 新版改採**目錄掛載**：`./state:/app/state`，並於 `compose.yaml` 設定 `CAMERA_STATUS_FILE=/app/state/camera_status.json`。

### 既有部署遷移步驟

1. 建立 `state/` 目錄，並將主機上既有的 `camera_status.json`（及 `alert_state.json`，若有）移入 `state/`。
2. 判釋端啟動時加上 `--status-json state/camera_status.json` 指向新位置。
3. 確認 `compose.yaml` 使用 `./state:/app/state` 目錄掛載後重新啟動服務：`docker compose up -d --build`。

---

## 3. CCTV 網址遮蔽與 CORS 預設

- `GET /api/cctv` 與 `GET /cctv.json` **預設不回傳攝影機來源網址**（僅回傳站名、縣市、行政區、架設地點與經緯度）。
- 監控台即時畫面讀取 `camera_status.json` 中的相對路徑，不受影響。
- 若部署環境確需回傳完整欄位，設定環境變數 `EXPOSE_CCTV_URLS=1`。
- **CORS 預設停用**（同源存取不需 CORS）；僅在需要跨來源呼叫 API 時，設定 `CORS_ORIGINS` 為逗號分隔的白名單。

---

## 4. 完整環境變數表

| 變數名稱 | 預設值 | 適用服務 | 用途 |
|---|---|---|---|
| `PORT` | `8000` | `web` / `server.py` | 對外服務埠號 |
| `PROMETHEUS_PORT` | `9090` | `prometheus` | Compose 映射到本機 `127.0.0.1` 的埠號 |
| `TZ` | `Asia/Taipei` | `web` | 容器時區（對應判釋端本地時間字串） |
| `CAMERA_STATUS_FILE` | `camera_status.json`（Compose 為 `/app/state/camera_status.json`） | `server.py` | 測站即時狀態檔路徑 |
| `CAMERA_STALE_SECONDS` | `300` | `server.py` | Prometheus `debris_flow_cameras_stale` 判定單站停更的秒數門檻 |
| `EXPOSE_CCTV_URLS` | 未設定（遮蔽） | `server.py` | 設為 `1` 才在 `/api/cctv`、`/cctv.json` 回傳 `影像連結網址` |
| `CORS_ORIGINS` | 空字串（停用） | `server.py` | 跨來源白名單（逗號分隔） |
| `SYNC_API_KEY` | 空字串 | `server.py` | `POST /api/sync/*` 與 `/api/cleanup` 的 `X-API-Key` 驗證 |
| `ACK_API_KEY` | 空字串 | `server.py` | `POST /api/acks` 的 `X-API-Key` 驗證；未設定時沿用 `SYNC_API_KEY`，兩者皆未設定回 `500` |
| `DETECTOR_TLS_VERIFY` | `1` | 判釋端 | 下載 CCTV 影像時的 TLS 憑證驗證；僅在來源憑證有問題時才設 `0`（有中間人攻擊風險） |
| `DETECTOR_MAX_IMAGE_BYTES` | `20971520`（20 MiB） | 判釋端 | 單張影像下載大小上限，超過即放棄該幀 |
| `DETECTOR_DRIVER_FAIL_THRESHOLD` | `5` | 判釋端 | 單條 worker 連續非致命抓頁失敗達此門檻即重建 Selenium Driver |

---

## 5. 本機開發（不使用 Docker）

### 網頁儀表板與測試

```bash
pip install -r requirements.txt
python server.py
# 開啟 http://localhost:8000/ （展示模式：http://localhost:8000/web_gis/console.html?demo=1）
```

執行單元與煙霧測試（需另裝 `pytest`、`httpx`）：

```bash
pip install pytest httpx
python -m pytest -v tests/test_server.py
```

Windows 使用者也可參考根目錄的 `start-local.ps1` 與 `stop-local.ps1`。

### 本機 YOLO 判釋端（建議使用 GPU）

```bash
pip install -r requirements-detector.txt
```

> **注意**：請手動安裝對應 CUDA 版本的 PyTorch，避免 pip 順手安裝 PyPI 的 CPU-only 版本覆蓋原有 GPU 環境，導致 `torch.cuda.is_available()` 為 `False`。

```bash
pip install torch torchvision --index-url https://download.pytorch.org/whl/cu121
python -c "import torch; print(torch.__version__, torch.cuda.is_available())"
```

啟動判釋程式（需自備 `weights/yolo11m-seg.pt` 與 `cctv.json`，且 `alert_logic.py` 必須與 `yolo11m_seg_detectfromcctv_V3.PY` 放在同一資料夾）：

```bash
python yolo11m_seg_detectfromcctv_V3.PY                          # 預設啟動
python yolo11m_seg_detectfromcctv_V3.PY --status-json state/camera_status.json
python yolo11m_seg_detectfromcctv_V3.PY --focus 集來下游攝影機   # 只看特定測站
python yolo11m_seg_detectfromcctv_V3.PY --threads 8              # 調整並行數
python yolo11m_seg_detectfromcctv_V3.PY --interval 2.0           # 調整偵測間隔
python yolo11m_seg_detectfromcctv_V3.PY --conf 0.6               # 調整信心門檻
```

**ChromeDriver 說明**：專案未內建 `chromedriver`，`create_driver()` 會交給 Selenium Manager（`selenium >= 4.6`）自動抓取對應版本並快取；若自行放置於 `chromedriver-win64/chromedriver.exe` 則會優先採用。

---

## 6. `cctv.json` 格式範例

此檔案含真實來源網址，已列入 `.gitignore` / `.dockerignore`，**切勿提交至 git**。

```json
[
  {
    "攝影機名稱": "範例攝影機",
    "縣市": "南投縣",
    "行政區": "信義鄉",
    "架設或拍攝地點": "某某溪上游",
    "影像連結網址": "https://example.com/cam.jpg",
    "經度": 120.9,
    "緯度": 23.7
  }
]
```

---

## 7. Prometheus 檢查與重啟套用

Compose 中的 Prometheus 映像釘版為 `prom/prometheus:v3.13.7`，埠僅綁 `127.0.0.1:${PROMETHEUS_PORT:-9090}`，且未啟用 `--web.enable-lifecycle`。需遠端存取時請另以反向代理加上認證。

```bash
# 檢查設定檔與告警規則語法
docker compose exec prometheus promtool check config /etc/prometheus/prometheus.yml
docker compose exec prometheus promtool check rules /etc/prometheus/alerts.yml

# 修改 monitoring/*.yml 後重啟套用
docker compose restart prometheus
```

---

## 8. `logs/metrics/*.csv` 輪替與磁碟容量

判釋端寫入逐站 CSV（`logs/metrics/<站名>.csv`）前，於 `metrics_lock` 內檢查目前檔案大小：

- **輪替參數**：單檔上限 `METRICS_MAX_BYTES = 5,000,000` bytes（約 5 MB），保留 `METRICS_BACKUP_COUNT = 3` 份舊檔（`<站名>.csv.1` 最新到 `.3` 最舊），輪替後新檔寫入表頭。
- **不需遷移**：既有的大型 CSV 會直接沿用，於下一次寫入時觸發輪替。
- **失敗處理與重試安全**：輪替時從 `.1` 往後找第一個空缺 `k`（皆滿時 `k = 3`），只位移 `k-1 → k … 1 → 2` 再搬移目前檔到 `.1`。若發生 `OSError`（例如 Windows 讀取端正開啟檔案引發 `PermissionError`），僅記 warning 並繼續附加至目前檔，絕不拋出例外，重試也不會逐步位移並吃掉既有舊檔。
- **讀取合併（`GET /api/metrics/{站名}`）**：後端依「目前檔 → `.1` → `.2` → `.3`」開啟，修改時間早於 `cutoff` 的舊檔整份略過不開，並以 `fstat` 的 `(st_dev, st_ino)` 去除重複後合併成時間由舊到新。單一舊檔讀取失敗會記 log 並略過；目前檔讀取失敗維持 `500`。

### 容量與假設估算

- 前提：實測每列約 **63 bytes**（依欄位實際長度浮動）。
- 單站上限：目前檔 + 3 份舊檔共 4 檔 ≈ **20 MB**（`4 × 5,000,000` bytes；輪替於寫入前檢查，目前檔最多可能超出單列長度）。
- 63 站上限：`63 × 20 MB =` **1.26 GB**（十進位；約 1.17 GiB）。
- 保留時間**並非固定值**，以下僅為標示假設的估算範例：以每列 63 bytes 計，20 MB 約可容納 `317,460` 列；若假設某站平均每 10 秒寫 1 列（8,640 列/日），約可保留 36.7 天；若平均每 1 秒寫 1 列（86,400 列/日），約可保留 3.7 天。

---

## 9. `events.jsonl`、`frames.jsonl` 與 `saved_images/` 保留量

- **逐幀與事件分離**：判釋端改以 `log_frame()` 將 `frame` 紀錄寫入 `logs/frames.jsonl`（`FRAMES_MAX_BYTES = 10,000,000` bytes、`FRAMES_BACKUP_COUNT = 5`，上限約 60 MB，使用獨立鎖 `frames_lock`）。`logs/events.jsonl`（`10,000,000` bytes × `5` 份舊檔，上限約 60 MB）之後只留 `alert_change`、抓取失敗、`exception` 與 `driver_rebuild`。
- **跨檔讀取（`GET /api/events`）**：在 `tail_bytes`（預設 2 MB、上限 10 MB）預算內由目前檔往 `.1`～`.5` 讀取，以 `(st_dev, st_ino)` 去重並避免在檔案中間切出半行（剛好切在行首時不丟第一行）；同時涵蓋升級前仍混有 `frame` 的舊檔。`truncated` 僅在仍有更舊未讀資料時為 `true`。
- **影像批次清理（`keep_under`）**：以 `--max-storage`（預設 100 GiB）為上限，未超標不刪；超標時以 `os.scandir` 遞迴掃描（不跟隨符號連結或目錄連結、不碰 `saved_images/demo/`），一次刪除最舊檔案直到上限的 90%（`STORAGE_TRIM_RATIO = 0.9`），每次清理只記一行摘要 log（刪除數、釋放量、剩餘量；若有失敗另附失敗數與第一個錯誤類型）。掃描期間其他 worker 寫入的位元組會加回快取總量；清理後若仍高於目標，至少間隔 `STORAGE_RETRY_SEC`（60 秒）再重試。

### 單次夜間試跑估算（非固定保留天數）

- 試跑條件：63 站約每秒 **7.75 筆判釋**（單次夜間試跑量測）。
- `frame` 事件：每筆約 **148 bytes**（約 1,147 bytes/s），舊版占 `events.jsonl` 99% 以上，10 MB 約 **2.4 小時**寫滿，`/api/events` 預設讀最後 2 MB 僅剩約半小時歷史；分檔後 `frames.jsonl` 6 檔合計約可容納 **14.5 小時**（實際隨站數與頻率變動）。
- 影像儲存：約 **3.9 MB/s**（每秒約 15 張、平均約 250 KB），約 **7.7 小時**達 100 GiB 上限；超標時一次清理約 10 GiB。
- 以上皆為單次試跑估算，實際保留時間會隨站數、偵測間隔、影像解析度與告警／失敗事件頻率浮動，**不保證固定保留天數**。
