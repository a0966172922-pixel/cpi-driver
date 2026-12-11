"""
用 BLS 的項目代碼表（cu.item）、序列清單（cu.series）與 pipeline/weights/ 的相對重要性表，
產生 pipeline/structure.json。只有在 BLS 新增、刪除或搬動項目時才需要重跑；
既有的中文名稱（zh）與商品／服務分類（type）會保留，新項目暫用英文名稱並列出。

    python pipeline/make_structure.py
    python pipeline/make_structure.py --items bls_raw/cu.item --series bls_raw/cu.series.txt

只用 Python 標準函式庫。

樹狀結構：
  1. 節點 = 相對重要性表上有 item code 的項目（各年份要一致）。
  2. 層級依 cu.item 的 display_level 與 sort_sequence；All items（SA0）為根。
  3. cu.item 有四處層級和 BLS 權重不符，用 PARENT_FIX 修正（每個上層權重 = 子項加總的檢查會確認）。
  4. 上層底下只有一個有指數的子項時（其餘是 Unsampled 或沒有子項），不展開，直接把上層當最細項目，
     用上層自己的指數與權重（例如自有住宅設算租金 SEHC、個人照護服務 SEGC）。
     這樣上層權重已包含 Unsampled 的部分，和 BLS 公布的數字一致。
  5. LEAF_FIX 列出的上層不展開，直接當最細項目（原因寫在 LEAF_FIX）。
  6. 沒有子項的節點是最細項目。

檢查（任一項不符就停下來）：
  - 每一年、每個上層的權重 = 子項（含沒有指數的項目）權重加總，誤差 0.02 以內；
  - 依 type 與所屬分支算出的食品、能源、核心商品、核心服務權重，和 BLS 表上的特殊彙總一致，誤差 0.05 以內
    （BLS 在更細的層級分商品／服務，少數最細項目同時含兩者，例如 SERA04 影片購買、訂閱與租借，只能整項歸一邊）；
  - 每個節點都有未季調序列。
"""
import argparse
import csv
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tree import ROOT_CODE, STRUCTURE, children_map, leaf_weights, load_special, load_weights, weight_years  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
RAW = os.path.join(os.path.dirname(HERE), "bls_raw")

# cu.item 的 display_level 和 BLS 權重結構不一致的地方：item code → 正確的上層
PARENT_FIX = {
    "SEFF": "SAF1121",   # 禽肉屬於肉類、禽肉與魚類；cu.item 把它放在肉類底下
    "SEFF02": "SEFF",    # 其他生禽肉（含火雞）屬於禽肉；cu.item 把它放在和禽肉同一層
    "SAF116": "SAF",     # 酒類屬於食品與飲料；cu.item 把它放在食品底下
    "SEEE": "SAE21",     # 資訊科技硬體與服務屬於資訊與資訊處理；cu.item 把它放在和資訊處理同一層
}
# 不往下展開、直接當最細項目的上層（使用者 2026-12 決定）：item code → 原因
LEAF_FIX = {
    "SEHP": "家務維護服務：子項（家事服務、園藝與草坪維護、家用品修理…）常常同一個月 2 項以上同時缺指數，"
            "上層本身也缺，各子項的反推數字沒有意義；上層本身照常由「家具家飾與家務」反推",
}
FOOD_ROOT = "SAF1"                          # 食品（含外食，不含酒類）
ENERGY_ROOTS = ("SEHE", "SEHF", "SETB")     # 燃油及其他燃料、能源服務、車用燃料
GROUPS = {"food": "食品", "energy": "能源", "cg": "核心商品", "cs": "核心服務"}
FIRST_MONTH = "2015M12"
TOL_PARENT, TOL_GROUP = 0.02, 0.05


def read_tsv(path):
    with open(path, encoding="utf-8") as f:
        return [{k.strip(): (v or "").strip() for k, v in r.items()} for r in csv.DictReader(f, delimiter="\t")]


def build(items_path, series_path):
    years = weight_years()
    if not years:
        raise ValueError("pipeline/weights/ 沒有任何權重檔，請先執行 make_weights.py")
    tables = {y: load_weights(y) for y in years}
    code_sets = {y: {r["code"] for r in rows if r["kind"] == "item"} for y, rows in tables.items()}
    latest = years[-1]
    codes = code_sets[latest]
    diff = [f"{y} 年：少了 {sorted(codes - s)}，多了 {sorted(s - codes)}" for y, s in code_sets.items() if s != codes]
    if diff:
        raise ValueError("各年份相對重要性表的項目不一致，需要先決定處理方式：\n  " + "\n  ".join(diff))

    items = {r["item_code"]: r for r in read_tsv(items_path)}
    lost = sorted(c for c in codes if c not in items)
    if lost:
        raise ValueError(f"cu.item 裡找不到這些 item code：{lost}")

    # 依 cu.item 排序與層級找上層
    order = sorted(codes, key=lambda c: int(items[c]["sort_sequence"]))
    if order[0] != ROOT_CODE:
        raise ValueError("cu.item 排序的第一個項目不是 All items（SA0）")
    parent, stack = {}, []
    for c in order:
        lv = -1 if c == ROOT_CODE else int(items[c]["display_level"])
        while stack and stack[-1][0] >= lv:
            stack.pop()
        parent[c] = stack[-1][1] if stack else None
        stack.append((lv, c))
    parent.update(PARENT_FIX)

    # 依上層重新排成樹狀順序（深度優先，同層依 cu.item 排序）
    kids = {}
    for c in order:
        if parent[c]:
            kids.setdefault(parent[c], []).append(c)
    # 只有一個有指數子項的上層：子項不列入，上層當最細項目（子項還有子項時停下來，需要另外決定）
    single = {p: ks[0] for p, ks in kids.items() if len(ks) == 1}
    for p, k in single.items():
        if k in kids:
            raise ValueError(f"{p} 只有一個有指數的子項 {k}，但 {k} 底下還有子項，需要先決定處理方式")
        del kids[p]
    for p in LEAF_FIX:
        if p not in kids:
            raise ValueError(f"LEAF_FIX 的 {p} 已經沒有子項，請從 LEAF_FIX 移除")
        del kids[p]
    tree_order = []

    def walk(c):
        tree_order.append(c)
        for k in kids.get(c, []):
            walk(k)
    walk(ROOT_CODE)

    old = {}
    if os.path.exists(STRUCTURE):
        with open(STRUCTURE, encoding="utf-8") as f:
            old = {n["code"]: n for n in json.load(f)}

    series = {}
    for r in read_tsv(series_path):
        if r["area_code"] == "0000" and r["periodicity_code"] == "R" and r["base_code"] == "S":
            series[(r["item_code"], r["seasonal"])] = (r["begin_year"] + r["begin_period"], r["end_year"] + r["end_period"])

    def under(c, roots):
        while c:
            if c in roots:
                return True
            c = parent[c]
        return False

    struct, no_zh, no_type, no_nsa, late = [], [], [], [], []
    for c in tree_order:
        prev = old.get(c, {})
        leaf = c not in kids
        node = {"code": c, "parent": parent[c], "en": items[c]["item_name"], "zh": prev.get("zh") or items[c]["item_name"], "leaf": leaf}
        if not prev.get("zh"):
            no_zh.append(c)
        if leaf:
            node["type"] = prev.get("type")
            if node["type"] not in ("c", "s") and c in single:      # 收合的上層沿用原本子項的分類（LEAF_FIX 沿用舊結構檔的分類）
                node["type"] = old.get(single[c], {}).get("type")
            if node["type"] not in ("c", "s"):
                no_type.append(c)
            node["group"] = ("food" if under(c, {FOOD_ROOT}) else "energy" if under(c, set(ENERGY_ROOTS))
                             else "cg" if node["type"] == "c" else "cs")
        nsa, sa = series.get((c, "U")), series.get((c, "S"))
        node["nsa"], node["sa"] = bool(nsa), bool(sa)
        if not nsa:
            no_nsa.append(c)
        elif nsa[0] > FIRST_MONTH:
            late.append(f"{c}（從 {nsa[0]}）")
        struct.append(node)

    # 上層的商品／服務分類：子項都一樣才標，否則 mix
    by_code = {n["code"]: n for n in struct}
    for n in reversed(struct):
        if not n["leaf"]:
            ts = {by_code[k]["type"] for k in kids[n["code"]]}
            n["type"] = ts.pop() if len(ts) == 1 else "mix"
    if no_type:
        raise ValueError(f"這些最細項目沒有商品（c）／服務（s）分類，請在 structure.json 補上 type 後重跑：{no_type}")
    if no_nsa:
        raise ValueError(f"這些項目在 cu.series 裡沒有未季調序列：{no_nsa}")

    problems = check(struct, tables)
    if problems:
        raise ValueError("結構檢查不通過：\n  " + "\n  ".join(problems[:30]))
    return struct, no_zh, late, years


def check(struct, tables):
    kids = children_map(struct)
    problems = []
    for y, rows in tables.items():
        w = {r["code"]: r["weight"] for r in rows if r["kind"] == "item"}
        extra = {}
        for r in rows:
            if r["kind"] in ("unsampled", "noindex"):
                extra[r["parent"]] = extra.get(r["parent"], 0) + r["weight"]
        for p, ks in kids.items():
            s = sum(w[k] for k in ks) + extra.get(p, 0)
            if abs(s - w[p]) > TOL_PARENT:
                problems.append(f"{y} 年 {p}：子項合計 {s:.3f}，表上 {w[p]:.3f}")
        # 食品、能源、核心商品、核心服務的權重和 BLS 特殊彙總比較
        lw = leaf_weights(struct, rows)
        g = {k: 0.0 for k in GROUPS}
        t = {"c": 0.0, "s": 0.0}
        for n in struct:
            if n["leaf"]:
                g[n["group"]] += lw[n["code"]]
                t[n["type"]] += lw[n["code"]]
        sp = load_special(y)
        sp["SAF1"] = w["SAF1"]
        for name, mine, code in [("食品", g["food"], "SAF1"), ("能源", g["energy"], "SA0E"),
                                 ("核心商品", g["cg"], "SACL1E"), ("核心服務", g["cs"], "SASLE"),
                                 ("核心 CPI", g["cg"] + g["cs"], "SA0L1E"),
                                 ("商品", t["c"], "SAC"), ("服務", t["s"], "SAS")]:
            if code not in sp:
                problems.append(f"{y} 年：表上找不到特殊彙總 {code}")
            elif abs(mine - sp[code]) > TOL_GROUP:
                problems.append(f"{y} 年 {name}：細項合計 {mine:.3f}，BLS 特殊彙總 {code} {sp[code]:.3f}")
    return problems


def main():
    ap = argparse.ArgumentParser(description="產生 pipeline/structure.json")
    ap.add_argument("--items", default=os.path.join(RAW, "cu.item"))
    ap.add_argument("--series", default=None, help="cu.series（預設 bls_raw/cu.series 或 cu.series.txt）")
    a = ap.parse_args()
    series = a.series or next((p for p in (os.path.join(RAW, "cu.series"), os.path.join(RAW, "cu.series.txt")) if os.path.exists(p)),
                              os.path.join(RAW, "cu.series"))
    try:
        struct, no_zh, late, years = build(a.items, series)
    except Exception as e:
        for line in str(e).splitlines():
            if line.strip():
                print(f"::error::{line.strip()}")
        sys.exit(1)
    with open(STRUCTURE, "w", encoding="utf-8") as f:
        json.dump(struct, f, ensure_ascii=False, indent=0)
    leaves = [n for n in struct if n["leaf"]]
    print(f"structure.json：{len(struct)} 個節點，最細項目 {len(leaves)} 個（{sum(n['sa'] for n in leaves)} 個有季調序列），"
          f"檢查 {years[0]}～{years[-1]} 年權重表通過")
    if late:
        print("  未季調序列晚於 2015 年 12 月才開始：" + "、".join(late))
    if no_zh:
        print(f"  以下項目沒有中文名稱，暫用英文：{no_zh}")


if __name__ == "__main__":
    main()
