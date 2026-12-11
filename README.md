# CPI Driver

美國 CPI 物價的細項貢獻度拆解。依 BLS 的 CPI 項目階層逐層展開，每一層都顯示對 CPI 總指數（以及核心 CPI）年增率、月增率的貢獻。權重用 BLS 每年公布的 12 月「相對重要性」表，指數用 BLS API 的 CPI-U 美國城市平均序列。

> 開發中：目前完成樹狀結構、權重檔、抓資料與貢獻度計算（Python）；網站與自動更新尚未完成。

## 計算方法（目前已確定的部分）

- **樹狀結構**：依 BLS 項目代碼表 `cu.item` 的層級，最細到有指數的 item strata，共 272 個節點、182 個最細項目。
- **未抽樣項目（Unsampled）**：BLS 的相對重要性表裡有一些「Unsampled …」項目，有權重但沒有自己的指數。本站把它們的權重按同層有指數項目的權重比例分配。例如「新車與中古車」底下的「Unsampled new and used motor vehicles」權重，依新車、中古車、汽車租賃（長租）、汽車出租（短租）的權重比例分給這四項。在 12 月表上一次分好，之後每個月隨各項目自己的指數推算，等同每個月按同層項目當月權重比例分配。
- **當月權重**：從當年使用的 12 月表（最細項目先正規化成合計 100），用未季調指數推算：`w_i(t) = w_i(12月) × [I_i(t) ÷ I_i(12月)] ÷ [I_總(t) ÷ I_總(12月)]`。對核心 CPI 的貢獻另用核心最細項目正規化成 100 的權重，公式中的總指數改用核心 CPI。
- **月增率貢獻**：季調漲幅 × 上月權重；沒有季調序列的項目（36 個）用未季調漲幅。各項加總和總指數季調月增率的差額列為「季調差異」。
- **年增率貢獻**：用未季調指數，跨 1 月換權重分成兩段計算（去年同月到 12 月用舊權重，12 月到本月用新權重）。
- **沒有資料的月份**：BLS 沒有 2025 年 10 月資料（政府停擺），整月留空，因此 2025/10、2025/11 的月增率與 2026/10 的年增率也是空的。個別項目缺的月份「以上層指數代替」：季調用最近一層有季調序列的上層漲幅；未季調用上層反推（上層的變動扣掉同層其他項目的變動）。資料檔記錄每個項目哪些月份是代替的。
- **驗證**：每次計算都檢查各最細項目貢獻加總 = 總指數變動（對 CPI、對核心 CPI，年增率、月增率），差異超過 0.02 個百分點就失敗，超過 0.005 印警告。
- **商品與服務**：每個最細項目標記為商品或服務，再依所屬分支分成食品、能源、核心商品、核心服務四組。BLS 在更細的層級區分商品與服務，少數項目同時包含兩者（例如「影片購買、訂閱與租借」，本站歸為服務），所以核心商品、核心服務的權重和 BLS 官方數字可能差 0.04 個百分點以內。

## 檔案說明

| 路徑 | 用途 |
|---|---|
| `pipeline/weights/ri_YYYY.csv` | 每年 12 月相對重要性表（2015～2025 年），由 `make_weights.py` 產生 |
| `pipeline/make_weights.py` | 把 BLS 的相對重要性表轉成上面的 CSV |
| `pipeline/structure.json` | CPI 項目的樹狀結構、BLS item code、中英文名稱、商品／服務分類 |
| `pipeline/make_structure.py` | BLS 改項目結構時，重建結構檔 |
| `pipeline/tree.py` | 讀取結構檔與權重、補缺月、推算當月權重、計算貢獻度並驗證 |
| `pipeline/sources.py` | 呼叫 BLS API（檢查回應狀態；只有連線逾時會再試 1 次） |
| `pipeline/build_data.py` | 產生資料檔的主程式：抓資料 → 計算 → 驗證 → 寫出 `data/cpi.json` |
| `data/cpi.json` | 最新資料（之後由排程自動更新） |
| `bls_raw/` | 手動下載的 BLS 原始檔：相對重要性表、`cu.item`、`cu.series`、新聞稿 |

## 每年 2 月：更新相對重要性表

BLS 每年 2 月左右公布前一年 12 月的相對重要性表，1 月 CPI 起改用新權重。下一次是 **2027 年 2 月**（加入 2026 年 12 月表）。BLS 網站會擋程式下載，所以要用瀏覽器手動下載：

1. 到 <https://www.bls.gov/cpi/tables/relative-importance/home.htm>，下載最新一年（December）的 **XLSX**。
2. 檔名改成年份，例如 `2026.xlsx`，上傳到 repository 的 `bls_raw/` 資料夾。
3. 在電腦上執行（只需要 Python 3.9 以上，不用安裝其他套件）：

   ```
   python pipeline/make_weights.py bls_raw/2026.xlsx
   ```

   程式會產生 `pipeline/weights/ri_2026.csv`，並列出和前一年相比新增、消失、改名的項目。
4. 如果程式停下來說有「不認得的項目名稱」，代表 BLS 改了名稱或新增項目：
   - 只是改名：在 `pipeline/make_weights.py` 的 `ALIASES` 加一行「舊名稱 → item code」；
   - 新增或刪除項目：需要重建結構檔（見下一節）。
5. 把 `pipeline/weights/ri_2026.csv` commit。

## BLS 改項目結構時：重建結構檔

1. 到 <https://download.bls.gov/pub/time.series/cu/> 下載最新的 `cu.item`、`cu.series`，放進 `bls_raw/`。
2. 執行：

   ```
   python pipeline/make_structure.py
   ```

   既有的中文名稱與商品／服務分類會保留；新項目暫用英文名稱並列出，需要補上中文名稱，最細項目還要在 `structure.json` 補上 `type`（`c` 商品、`s` 服務）後重跑。
3. 程式會逐年檢查「每個上層權重 = 子項加總」，以及食品、能源、核心商品、核心服務的權重和 BLS 公布的特殊彙總一致；不通過會列出原因。

## 本機測試

需要 BLS API key（到 <https://data.bls.gov/registrationEngine/> 免費申請）。只需要 Python 3.9 以上，不用安裝其他套件。

macOS／Linux：

```
export BLS_API_KEY=你的key
```

Windows PowerShell：

```
$env:BLS_API_KEY="你的key"
```

抓完整資料、計算並寫出資料檔（約 11 次 API 請求；每天上限 500 次）：

```
python pipeline/build_data.py --api --out data/cpi.json
```

其他用法：

- `python pipeline/build_data.py --latest`：只用 1 次請求查 BLS 最新月份。
- `python pipeline/build_data.py --api --save-raw raw.json --out data/cpi.json`：同時把 API 原始回應存下來；之後可用 `--from-raw raw.json` 重算而不再呼叫 API（`raw.json` 不要 commit）。

程式會印出驗證結果；差異超過 0.005 個百分點的月份以 `::warning::` 列出，超過 0.02 或資料有問題時以 `::error::` 列出並停止。
