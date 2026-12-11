# CPI Driver

美國 CPI 物價的細項貢獻度拆解。依 BLS 的 CPI 項目階層逐層展開，每一層都顯示對 CPI 總指數（以及核心 CPI）年增率、月增率的貢獻。權重用 BLS 每年公布的 12 月「相對重要性」表，指數用 BLS API 的 CPI-U 美國城市平均序列。

> 開發中：目前完成樹狀結構與權重檔，網站、計算與自動更新尚未完成。

## 計算方法（目前已確定的部分）

- **樹狀結構**：依 BLS 項目代碼表 `cu.item` 的層級，最細到有指數的 item strata，共 272 個節點、182 個最細項目。
- **未抽樣項目（Unsampled）**：BLS 的相對重要性表裡有一些「Unsampled …」項目，有權重但沒有自己的指數。本站把它們的權重按同層有指數項目的權重比例分配。例如「新車與中古車」底下的「Unsampled new and used motor vehicles」權重，依新車、中古車、汽車租賃（長租）、汽車出租（短租）的權重比例分給這四項。在 12 月表上一次分好，之後每個月隨各項目自己的指數推算，等同每個月按同層項目當月權重比例分配。
- **商品與服務**：每個最細項目標記為商品或服務，再依所屬分支分成食品、能源、核心商品、核心服務四組。BLS 在更細的層級區分商品與服務，少數項目同時包含兩者（例如「影片購買、訂閱與租借」，本站歸為服務），所以核心商品、核心服務的權重和 BLS 官方數字可能差 0.04 個百分點以內。

## 檔案說明

| 路徑 | 用途 |
|---|---|
| `pipeline/weights/ri_YYYY.csv` | 每年 12 月相對重要性表（2015～2025 年），由 `make_weights.py` 產生 |
| `pipeline/make_weights.py` | 把 BLS 的相對重要性表轉成上面的 CSV |
| `pipeline/structure.json` | CPI 項目的樹狀結構、BLS item code、中英文名稱、商品／服務分類 |
| `pipeline/make_structure.py` | BLS 改項目結構時，重建結構檔 |
| `pipeline/tree.py` | 讀取結構檔與權重（之後加入貢獻度計算） |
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
