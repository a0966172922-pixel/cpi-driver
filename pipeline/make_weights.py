"""
把 BLS 每年 12 月的「相對重要性」表（Relative importance, U.S. city average, CPI-U）
轉成 pipeline/weights/ri_YYYY.csv（YYYY = 表上的 12 月年份）。

每年 2 月：用瀏覽器到 https://www.bls.gov/cpi/tables/relative-importance/home.htm
下載前一年 12 月的 XLSX，放進 bls_raw/，然後執行：

    python pipeline/make_weights.py bls_raw/2026.xlsx

2015～2019 年 BLS 只提供封存的 TXT，直接給壓縮檔即可（會讀裡面 2015 年以後的表）：

    python pipeline/make_weights.py bls_raw/ri-archive-2010-2019.zip

只用 Python 標準函式庫（XLSX 用 zipfile 直接讀，不需要 openpyxl）。

項目名稱用 bls_raw/cu.item 對到 BLS item code。BLS 改過名稱的舊名稱寫在 ALIASES；
「Unsampled …」與 NO_INDEX 列出的項目沒有指數，權重之後按比例分給同層有指數的項目。
遇到不認得的名稱會停下來列出，請確認後補進 ALIASES 或 NO_INDEX 再執行。

輸出欄位：
  section  expenditure（支出分類）或 special（特殊彙總，只供驗證）
  level    BLS 表上的縮排層級（0 = All items；僅供參考，樹狀結構以 structure.json 為準）
  name     BLS 當年的原始名稱
  weight   CPI-U 相對重要性（%）
  code     BLS item code（沒有指數的項目留空）
  kind     item（有指數）、unsampled（未抽樣）、noindex（沒有指數）、special（特殊彙總）
  parent   unsampled、noindex 項目所屬上層的 item code（依表上縮排）
"""
import argparse
import csv
import io
import os
import re
import sys
import xml.etree.ElementTree as ET
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
OUT_DIR = os.path.join(HERE, "weights")
DEFAULT_ITEMS = os.path.join(ROOT, "bls_raw", "cu.item")
FIRST_TABLE_YEAR = 2015          # 2016 年的權重從 2015 年 12 月表推算
FIELDS = ["section", "level", "name", "weight", "code", "kind", "parent"]

# BLS 改過名稱的項目：舊名稱 → item code（code 沒變，只是名稱不同）
ALIASES = {
    "Other pork including roasts and picnics": "SEFD04",                      # 2015–2017
    "Other poultry including turkey": "SEFF02",                               # 2015–2017
    "Sugar and artificial sweeteners": "SEFR01",                              # 2015–2018
    "Baby food": "SEFT05",                                                    # 2015–2022
    "Men's furnishings": "SEAA02",                                            # 2015–2018
    "Women's underwear, nightwear, sportswear and accessories": "SEAC04",     # 2015–2018
    "Airline fare": "SETG01",                                                 # 2015–2016
    "Cable and satellite television and radio service": "SERA02",            # 2015–2016
    "Cable and satellite television service": "SERA02",                      # 2017–2022
    "Video discs and other media, including rental of video and audio": "SERA04",  # 2015–2016
    "Video discs and other media, including rental of video": "SERA04",      # 2017–2022
    "Audio discs, tapes and other media": "SERA06",                          # 2015–2016
    "Photographers and film processing": "SERD02",                           # 2015–2017
    "Club dues and fees for participant sports and group exercises": "SERF01",  # 2015–2016
    "Child care and nursery school": "SEEB03",                               # 2015–2019
    "Land-line telephone services": "SEED04",                                # 2015–2020
    "Personal computers and peripheral equipment": "SEEE01",                 # 2015–2018
    "Computers, peripherals, and smart home assistant devices": "SEEE01",    # 2019
    # 相對重要性表和 cu.item 的名稱一直不同（2015–2025 年皆然）
    "Housing at school, excluding board": "SEHB01",                # cu.item：Lodging while at school
    "Care of invalids and elderly at home": "SEMD03",              # cu.item：Home health care
    "Technical and business school tuition and fees": "SEEB04",    # cu.item：Technical and vocational school tuition and fixed fees
}

# 有權重、但 BLS 沒有公布指數的項目（不是 Unsampled 開頭）。
# 目前沒有：表上三個看似沒有指數的項目，cu.item 都有名稱不同的對應序列，列在 ALIASES 最後三行。
NO_INDEX = set()


def norm(s):
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def load_items(path):
    with open(path, encoding="utf-8") as f:
        rows = list(csv.DictReader(f, delimiter="\t"))
    by_name = {}
    for r in rows:
        by_name.setdefault(norm(r["item_name"]), []).append(r["item_code"].strip())
    return by_name


# ---------------------------------------------------------------- 讀 BLS 原始檔
def _xlsx_rows(data):
    """讀 XLSX 裡名稱為 Table 1 的工作表，回傳每列 [A, B, C, ...]（只用標準函式庫）。"""
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
          "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships"}
    z = zipfile.ZipFile(io.BytesIO(data))
    shared = []
    if "xl/sharedStrings.xml" in z.namelist():
        for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall("m:si", ns):
            shared.append("".join(t.text or "" for t in si.iter("{%s}t" % ns["m"])))
    wb = ET.fromstring(z.read("xl/workbook.xml"))
    rels = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
    target = {r.get("Id"): r.get("Target") for r in rels}
    sheet = None
    for s in wb.find("m:sheets", ns):
        if s.get("name", "").strip().lower() == "table 1":
            sheet = target[s.get("{%s}id" % ns["r"])]
            break
    if sheet is None:
        raise ValueError("XLSX 裡找不到名為「Table 1」的工作表")
    sheet = sheet.lstrip("/")
    if not sheet.startswith("xl/"):
        sheet = "xl/" + sheet
    rows = []
    for row in ET.fromstring(z.read(sheet)).iter("{%s}row" % ns["m"]):
        cells = {}
        for c in row.findall("m:c", ns):
            col = re.match(r"[A-Z]+", c.get("r")).group(0)
            v = c.find("m:v", ns)
            if c.get("t") == "s":
                val = shared[int(v.text)] if v is not None else ""
            elif c.get("t") == "inlineStr":
                val = "".join(t.text or "" for t in c.iter("{%s}t" % ns["m"]))
            else:
                val = v.text if v is not None else None
            cells[col] = val
        rows.append([cells.get(k) for k in "ABCDE"])
    return rows


def _year_from_title(text):
    m = re.search(r"Relative importance of components in the Consumer\s+Price\s+Indexes:?\s+U\.S\. city average,\s+December\s+(\d{4})",
                  " ".join(text.split()), re.I)
    if not m:
        raise ValueError("檔案開頭找不到「Relative importance … U.S. city average, December YYYY」標題，不是相對重要性表 Table 1？")
    return int(m.group(1))


def read_xlsx(data):
    rows = _xlsx_rows(data)
    year = _year_from_title(" ".join(str(c) for r in rows[:4] for c in r if c))
    out, section = [], None
    for a, b, c, *_ in rows:
        name = (b or "").strip()
        if name == "Expenditure category":
            section = "expenditure"
            continue
        if name == "Special aggregate indexes":
            section = "special"
            continue
        if not section or not name or c in (None, ""):
            continue
        out.append((section, int(float(a)), name, float(c)))
    return year, out


def read_txt(text):
    year = _year_from_title(" ".join(text.splitlines()[:6]))
    out, section, pend = [], None, None
    num = r"(\d*\.\d+|\d+)"
    for ln in text.splitlines():
        s = ln.strip()
        if s == "Expenditure category":
            section, pend = "expenditure", None
            continue
        if s == "Special aggregate indexes":
            section, pend = "special", None
            continue
        if not section or not s:
            continue
        # 名稱後面接一串點或兩個以上空白，再接 CPI-U、CPI-W 兩個數字
        m = re.match(r"^( *)(.*?)(?:\.{2,}|\s{2,})\s*" + num + r"\s+" + num + r"\s*$", ln)
        if m:
            sp, name = len(m.group(1)), m.group(2).strip()
            if pend:                                   # 上一行是被折行的名稱開頭
                sp, name = pend[0], pend[1] + " " + name
                pend = None
            out.append((section, sp - 1, name, float(m.group(3))))
        else:
            sp = len(ln) - len(ln.lstrip())
            pend = (pend[0], pend[1] + " " + s) if pend else (sp, s)
    return year, out


def read_source(path):
    """回傳 [(year, rows), ...]。"""
    low = path.lower()
    with open(path, "rb") as f:
        data = f.read()
    if low.endswith(".xlsx"):
        return [read_xlsx(data)]
    if low.endswith(".txt"):
        return [read_txt(data.decode("latin-1"))]
    if low.endswith(".zip"):
        z = zipfile.ZipFile(io.BytesIO(data))
        out = []
        for n in sorted(z.namelist()):
            m = re.search(r"(?:^|/)(\d{4})\.txt$", n)
            if m and int(m.group(1)) >= FIRST_TABLE_YEAR:
                out.append(read_txt(z.read(n).decode("latin-1")))
        if not out:
            raise ValueError(f"{path} 裡找不到 {FIRST_TABLE_YEAR} 年以後的 YYYY.txt")
        return out
    raise ValueError(f"不支援的檔案類型：{path}（請用 .xlsx、.txt 或封存的 .zip）")


# ---------------------------------------------------------------- 轉成 CSV 列
def convert(year, rows, by_name):
    alias = {norm(k): v for k, v in ALIASES.items()}
    noidx = {norm(k) for k in NO_INDEX}
    out, unknown, stack = [], [], []
    for section, level, name, w in rows:
        key = norm(name)
        rec = {"section": section, "level": level, "name": name, "weight": f"{w:.3f}", "code": "", "kind": "", "parent": ""}
        codes = by_name.get(key, [])
        if section == "special":
            rec["kind"] = "special"
            rec["code"] = codes[0] if len(codes) == 1 else ""
            out.append(rec)
            continue
        while stack and stack[-1][0] >= level:
            stack.pop()
        parent = stack[-1][1] if stack else ""
        if key in alias:
            rec["code"], rec["kind"] = alias[key], "item"
        elif len(codes) == 1:
            rec["code"], rec["kind"] = codes[0], "item"
        elif key.startswith("unsampled "):
            rec["kind"], rec["parent"] = "unsampled", parent
        elif key in noidx:
            rec["kind"], rec["parent"] = "noindex", parent
        else:
            unknown.append(f"{name}（第 {level} 層，上層 {parent or '無'}）" + (f"；cu.item 有多個相同名稱 {codes}" if codes else ""))
        if rec["code"]:
            stack.append((level, rec["code"]))
        out.append(rec)
    if unknown:
        raise ValueError(f"{year} 年 12 月表有不認得的項目名稱，請確認後加進 make_weights.py 的 ALIASES（改名）或 NO_INDEX（沒有指數）：\n  "
                         + "\n  ".join(unknown))
    return out


def check(year, recs):
    exp = [r for r in recs if r["section"] == "expenditure"]
    if not exp or norm(exp[0]["name"]) != "all items" or abs(float(exp[0]["weight"]) - 100) > 1e-6:
        raise ValueError(f"{year} 年：第一列應該是 All items = 100")
    # 表上的最細列（下一列沒有更深）權重合計應該接近 100
    leaf = sum(float(r["weight"]) for i, r in enumerate(exp)
               if i + 1 == len(exp) or int(exp[i + 1]["level"]) <= int(r["level"]))
    if abs(leaf - 100) > 0.05:
        raise ValueError(f"{year} 年：最細列權重合計 {leaf:.3f}，和 100 差太多，可能讀錯格式")
    codes = [r["code"] for r in exp if r["code"]]
    dup = sorted({c for c in codes if codes.count(c) > 1})
    if dup:
        raise ValueError(f"{year} 年：同一個 item code 出現多次：{dup}")
    return leaf


def compare(year, recs):
    """和前一年的 CSV 比較，列出新增、消失、改名的項目（只提示，不擋）。"""
    prev_path = os.path.join(OUT_DIR, f"ri_{year - 1}.csv")
    if not os.path.exists(prev_path):
        return []
    with open(prev_path, encoding="utf-8", newline="") as f:
        prev = [r for r in csv.DictReader(f) if r["section"] == "expenditure"]
    cur = [r for r in recs if r["section"] == "expenditure"]
    msgs = []
    pc = {r["code"]: r["name"] for r in prev if r["code"]}
    cc = {r["code"]: r["name"] for r in cur if r["code"]}
    for c in cc.keys() - pc.keys():
        msgs.append(f"新增 {c} {cc[c]}")
    for c in pc.keys() - cc.keys():
        msgs.append(f"消失 {c} {pc[c]}")
    for c in cc.keys() & pc.keys():
        if cc[c] != pc[c]:
            msgs.append(f"改名 {c}：{pc[c]} → {cc[c]}")
    pu = {(r["kind"], r["name"]) for r in prev if not r["code"]}
    cu = {(r["kind"], r["name"]) for r in cur if not r["code"]}
    for k, n in cu - pu:
        msgs.append(f"新增沒有指數的項目（{k}）{n}")
    for k, n in pu - cu:
        msgs.append(f"消失沒有指數的項目（{k}）{n}")
    return msgs


def main():
    ap = argparse.ArgumentParser(description="把 BLS 12 月相對重要性表轉成 pipeline/weights/ri_YYYY.csv")
    ap.add_argument("files", nargs="+", help="BLS 原始檔：.xlsx、.txt 或封存的 .zip")
    ap.add_argument("--items", default=DEFAULT_ITEMS, help="BLS 項目代碼表 cu.item（預設 bls_raw/cu.item）")
    a = ap.parse_args()
    try:
        by_name = load_items(a.items)
        tables = sorted((t for p in a.files for t in read_source(p)), key=lambda t: t[0])
        os.makedirs(OUT_DIR, exist_ok=True)
        for year, rows in tables:
            recs = convert(year, rows, by_name)
            leaf = check(year, recs)
            msgs = compare(year, recs)
            path = os.path.join(OUT_DIR, f"ri_{year}.csv")
            with open(path, "w", encoding="utf-8", newline="") as f:
                w = csv.DictWriter(f, fieldnames=FIELDS, lineterminator="\n")
                w.writeheader()
                w.writerows(recs)
            n = sum(1 for r in recs if r["kind"] == "item")
            nu = sum(1 for r in recs if r["kind"] in ("unsampled", "noindex"))
            print(f"{os.path.relpath(path, ROOT)}：{year} 年 12 月，有指數 {n} 項、沒有指數 {nu} 項，最細列合計 {leaf:.3f}")
            for m in msgs:
                print(f"  和 {year - 1} 年比較：{m}")
    except Exception as e:
        for line in str(e).splitlines():
            if line.strip():
                print(f"::error::{line.strip()}")
        sys.exit(1)


if __name__ == "__main__":
    main()
