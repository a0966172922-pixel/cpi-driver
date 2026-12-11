"""
CPI 項目樹狀結構與權重。

目前只有讀取結構檔、權重 CSV，以及把沒有指數的項目權重分給同層項目；
貢獻度計算與驗證在下一個步驟加入。

樹狀結構（pipeline/structure.json，由 make_structure.py 產生）：
  依 BLS cu.item 的層級建立，最細到有指數的 item strata。

沒有指數的項目（12 月相對重要性表上的 Unsampled …、以及 NO_INDEX 列出的項目）：
  權重按同層有指數項目的權重比例分配；同層再往下有子項時，依各最細項目的權重比例分。
  在 12 月表上一次分好，之後各月份隨各項目自己的指數推算，等同每個月按同層項目當月權重比例分配。
  所屬上層如果完全沒有其他有指數的子項，上層本身就是最細項目，表上的上層權重已經包含這一塊。
"""
import csv
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
STRUCTURE = os.path.join(HERE, "structure.json")
WEIGHTS_DIR = os.path.join(HERE, "weights")
ROOT_CODE = "SA0"


def load_structure():
    with open(STRUCTURE, encoding="utf-8") as f:
        return json.load(f)


def weight_years():
    ys = []
    for n in os.listdir(WEIGHTS_DIR):
        if n.startswith("ri_") and n.endswith(".csv") and n[3:7].isdigit():
            ys.append(int(n[3:7]))
    return sorted(ys)


def load_weights(year):
    """讀 pipeline/weights/ri_YYYY.csv，只回傳支出分類（expenditure）的列。"""
    path = os.path.join(WEIGHTS_DIR, f"ri_{year}.csv")
    if not os.path.exists(path):
        raise FileNotFoundError(f"找不到 {year} 年 12 月的相對重要性表（{os.path.relpath(path, os.path.dirname(HERE))}），"
                                f"請下載 BLS 的表後執行 pipeline/make_weights.py")
    with open(path, encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    for r in rows:
        r["weight"] = float(r["weight"])
    return rows


def load_special(year):
    path = os.path.join(WEIGHTS_DIR, f"ri_{year}.csv")
    with open(path, encoding="utf-8", newline="") as f:
        return {r["code"]: float(r["weight"]) for r in csv.DictReader(f) if r["section"] == "special" and r["code"]}


def children_map(struct):
    kids = {}
    for n in struct:
        if n["parent"]:
            kids.setdefault(n["parent"], []).append(n["code"])
    return kids


def leaf_weights(struct, rows):
    """12 月表 → 各最細項目的權重（%），已含分配進來的沒有指數項目，尚未正規化。"""
    kids = children_map(struct)
    leaves = [n["code"] for n in struct if n["leaf"]]
    w = {r["code"]: r["weight"] for r in rows if r["kind"] == "item"}
    missing = [c for c in leaves if c not in w]
    if missing:
        raise ValueError(f"相對重要性表缺少這些最細項目：{missing}")

    def leaves_under(c):
        return [c] if c not in kids else [x for k in kids[c] for x in leaves_under(k)]

    out = {c: w[c] for c in leaves}
    for r in rows:
        if r["kind"] not in ("unsampled", "noindex") or r["weight"] == 0:
            continue
        p = r["parent"]
        if p not in kids:            # 上層本身是最細項目：表上的上層權重已包含這一塊
            if p not in out:
                raise ValueError(f"「{r['name']}」的上層 {p} 不在樹狀結構裡")
            continue
        under = leaves_under(p)
        base = sum(w[c] for c in under)
        if base <= 0:
            raise ValueError(f"「{r['name']}」的同層項目權重合計為 0，無法分配")
        for c in under:
            out[c] += r["weight"] * w[c] / base
    return out
