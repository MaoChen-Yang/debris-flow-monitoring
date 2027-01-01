# 判釋與遲滯參數設計

本文件說明線上即時判釋端 [`yolo11m_seg_detectfromcctv_V3.PY`](../yolo11m_seg_detectfromcctv_V3.PY)（判定常數、岩塊位移追蹤與燈號遲滯已抽至同目錄的 [`alert_logic.py`](../alert_logic.py)）的類別對應、門檻常數、兩段式紅燈遲滯防護，以及狀態持久化機制。

> **重要原則**：線上版與離線版 `debris_offline_inference.py` 的轉紅策略不同，屬**已知且刻意的設計**，請勿為了「兩邊一致」而修改其中一邊。

---

## 1. 類別對應（`CLASS_MAP`）

系統燈號判釋內部使用四類目標，並透過 `CLASS_MAP` 兼容舊模型標籤名稱：

| 模型原始標籤（含舊名） | 系統類別代碼 | 中文名稱 | 說明 |
|---|---|---|---|
| `clear_water`、`river`、`riverbond` | `clear_water` | 清水 | 正常水流 |
| `muddy_water`、`muddy` | `muddy_water` | 混濁水 | 濁流、含砂量升高 |
| `debris_flow`、`debris-flow` | `debris_flow` | 土石流 | 土石流主體 |
| `large_rock`、`rock` | `large_rock` | 大型岩塊 | 大型岩塊及其移動徵兆 |

- 目前實際使用的權重 `weights/yolo11m-seg.pt` 會輸出 5 類：`debris-flow`、`level`、`muddy`、`riverbond`、`rock`。
- 其中 **`level` 尚未納入 `CLASS_MAP`，推論時會被略過**（詳見 [已知事項與設計限制](known-gaps.md)）。

---

## 2. 判定門檻與遲滯常數

以下數值定義於 [`alert_logic.py`](../alert_logic.py) 的同名常數（並由 `yolo11m_seg_detectfromcctv_V3.PY` 匯入沿用）：

| 常數 | 預設值 | 用途 |
|---|---|---|
| `BASE_CONF` | `0.539` | 單一類別視為「出現」的基礎信心門檻 |
| `MIN_PROP` | `0.0008`（0.08%） | 單一類別視為「出現」的最小畫面占比門檻 |
| `IOU_TH_ROCK` | `0.30` | 大型岩塊前後幀配對的 IoU 門檻（低於此值視為發生位移） |
| `MOVE_CONSEC` | `3` | 連續幾幀判定岩塊位移才認定 `rock_moved = True` |
| `MIN_YELLOW_SEC` | `8` 秒 | 進入黃燈後至少維持的最短秒數，避免黃／綠頻繁跳動 |
| `YELLOW_CLEAR_SEC` | `90` 秒 | 保留的退場條件：黃燈期間超過此秒數未見混濁水即判為綠燈。現行規則下不影響結果，見「黃燈退場」 |
| `HOLD_RED_SEC` | `86400` 秒（24 小時） | 紅燈觸發後的鎖定時間，期間不會被後續一般判定覆蓋 |

### 類別出現條件

對任一類別 `lbl`，只要滿足**其一**即視為該類別存在：

```python
prop_now[lbl] >= MIN_PROP or conf_now[lbl] >= BASE_CONF
```

### 清水與混濁水同時出現時

- 若偵測結果標記清水與混濁水遮罩重疊（`overlap_mc`），比較兩者的**信心值**（`clear_water >= muddy_water` 則綠燈，否則黃燈）。
- 若無重疊，比較兩者的**畫面占比**（`clear_water >= muddy_water` 則綠燈，否則黃燈）。

### 黃燈退場

黃燈期間若本輪判定為綠燈，且沒有觸發轉紅，從進入黃燈起滿 `MIN_YELLOW_SEC`（8 秒）後就會退回綠燈，**不會等待 90 秒**。

`YELLOW_CLEAR_SEC` 的條件仍保留在程式中，但目前不會改變結果：看不到混濁水時，若也沒有土石流，該輪本來就判為綠燈；若有土石流，則會直接轉紅。

### 動態偵測間隔

紅／黃燈測站會自動提高抓圖與推論頻率（對應 `yolo11m_seg_detectfromcctv_V3.PY` 的 `INTERVAL_GREEN`、`INTERVAL_YELLOW`、`INTERVAL_RED` 與 `_desired_interval_for`，可透過 CLI 參數覆寫，最小下限 `0.2` 秒）：

| 當前燈號 | 參數 | 預設行為 |
|---|---|---|
| 綠燈 | `--interval-green` | 等同 `--interval` |
| 黃燈 | `--interval-yellow` | `INTERVAL_SEC * 0.75` |
| 紅燈 | `--interval-red` | `INTERVAL_SEC * 0.50` |

---

## 3. 刻意設計的「兩段式」轉紅

在線上即時判釋端中，**紅燈只會從「已經是黃燈」的狀態往上升級**：

```python
go_red = (cur == 'yellow') and (has_debris or rock_moved)
```

- **從綠燈直接看到 `debris_flow` 時**：該輪只會先進入**黃燈**；需在下一輪仍符合條件，才會升級為**紅燈**。
- **設計目的**：避免單一張雜訊畫面、光線驟變或瞬間誤判，就直接鎖定長達 24 小時（`HOLD_RED_SEC`）的紅燈警報。
- **整體遲滯防護**：兩段式轉紅與 `MOVE_CONSEC=3`、`MIN_YELLOW_SEC=8` 共同構成防抖動（debounce）機制。
- **與離線版的差異**：離線版 `debris_offline_inference.py` 的判定器採「一偵測到即轉紅」。兩者適用場景不同，請保留此差異，**勿逕自改成一致**。

---

## 4. 紅燈鎖定持久化（`alert_state.json`）

- 線上判釋端會將 `alert_state` 以原子置換（先寫 `.tmp`，再 `os.replace`）寫入與 `camera_status.json` 同目錄的 `alert_state.json`。
- 程序重啟後會讀回仍處於鎖定期間內的紅燈狀態，避免 24 小時 hold 遺失。
- 由於到期時間 `exp = start + HOLD_RED_SEC`，若重啟後記憶體中沒有 `red_since_ts`，程式會以 `exp - HOLD_RED_SEC` **精確反推**事件起始時間 `redSince`。

---

## 5. 值班台「解除鎖定」的作用範圍

值班監控台提供的處置動作（`POST /api/acks`：`ack` / `unack` / `clear_red`）會附加寫入 `logs/acks.jsonl`（只增不刪）。

- **「解除鎖定（`clear_red`）」只影響網頁呈現與留下處置紀錄，不會解除判釋端本地的 24 小時 `HOLD_RED_SEC` 鎖定。**
- 實際解除偵測端鎖定需待 `HOLD_RED_SEC` 到期，或由維運人員在判釋端停機處理 `alert_state.json`。
