"""
產生 CPI Driver 的資料檔。

  從 BLS API（排程使用，需要環境變數 BLS_API_KEY）：
      python pipeline/build_data.py --api --out data/cpi.json

  只查最新月份（1 次請求，排程判斷有沒有新資料用）：
      python pipeline/build_data.py --latest

  開發用：把 API 抓到的原始數字存起來，之後重算不必再呼叫 API（檔案裡沒有 API key）：
      python pipeline/build_data.py --api --save-raw raw.json --out data/cpi.json
      python pipeline/build_data.py --from-raw raw.json --out data/cpi.json

只用 Python 標準函式庫。
"""
import argparse
import json
import os
import sys
from datetime import date
from difflib import SequenceMatcher

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sources                                           # noqa: E402
from tree import (CORE_GROUPS, base_weights, check_totals, contributions, fill_missing,  # noqa: E402
                  load_structure, weight_years)

FIRST_MONTH = "2015-12"            # 2016 年權重的起點；網頁從 2016 年 1 月開始
ROOT, CORE = "SA0", "SA0L1E"
OFFICIAL = {"cpi": "SA0", "core": "SA0L1E", "food": "SAF1", "energy": "SA0E", "cg": "SACL1E", "cs": "SASLE"}
OFFICIAL_EN = {"SA0L1E": "All items less food and energy", "SA0E": "Energy",
               "SACL1E": "Commodities less food and energy commodities", "SASLE": "Services less energy services"}


def series_list(struct):
    ids = []
    for n in struct:
        ids.append(sources.NSA + n["code"])
        if n["sa"]:
            ids.append(sources.SA + n["code"])
    for c in OFFICIAL.values():
        for p in (sources.NSA, sources.SA):
            if p + c not in ids:
                ids.append(p + c)
    return ids


def fetch_raw(key):
    struct = load_structure()
    ids = series_list(struct)
    vals, cat, n_req, no_data = sources.fetch(ids, int(FIRST_MONTH[:4]), date.today().year, key, catalog=True)
    names = {sid: (c.get("item") or "") for sid, c in cat.items()}
    return {"values": vals, "names": names, "requests": n_req, "no_data": no_data}


def _norm(s):
    return " ".join("".join(ch if ch.isalnum() else " " for ch in (s or "").lower()).split())


def check_names(struct, names):
    """API 回傳的項目名稱要和 structure.json 對得上，否則代表 BLS 改了項目，需要重建結構檔。"""
    problems = []
    for n in struct:
        got = names.get(sources.NSA + n["code"])
        if got is None:
            continue
        if SequenceMatcher(None, _norm(n["en"]), _norm(got)).ratio() < 0.6:
            problems.append(f"{n['code']}：結構檔是「{n['en']}」，API 是「{got}」")
    if problems:
        raise ValueError("BLS 項目名稱和 structure.json 不同，需要重建結構檔（見 README）：\n  " + "\n  ".join(problems[:15]))


def month_list(last):
    out, y, m = [], int(FIRST_MONTH[:4]), int(FIRST_MONTH[5:])
    while f"{y}-{m:02d}" <= last:
        out.append(f"{y}-{m:02d}")
        m += 1
        if m == 13:
            y, m = y + 1, 1
    return out


def compute(raw):
    """原始數字 → 貢獻度、驗證結果。回傳 (data, report)；驗證不通過時丟出 ValueError。"""
    struct = load_structure()
    V = raw["values"]
    check_names(struct, raw.get("names", {}))
    root = V[sources.NSA + ROOT]
    last = max(m for m, v in root.items() if v is not None)
    months = month_list(last)

    # 總指數與官方彙總：每個月都要有回傳（BLS 明確標示 "-" 的月份記為 None）
    def series(sid, strict):
        d = V.get(sid)
        if d is None:
            raise ValueError(f"API 沒有回傳 {sid}")
        if strict:
            lost = [m for m in months if m not in d]
            if lost:
                raise ValueError(f"{sid} 缺少月份 {lost[:6]}，BLS 回傳的資料不完整")
        return [d.get(m) for m in months]

    official = {}
    for k, c in OFFICIAL.items():
        official[k] = {"nsa": series(sources.NSA + c, True), "sa": series(sources.SA + c, True)}
    gap = [months[t] for t, v in enumerate(official["cpi"]["nsa"]) if v is None]

    # 權重表：最新月份屬於 Y 年時，需要 Y−1 年 12 月表
    years = weight_years()
    need = list(range(int(FIRST_MONTH[:4]), int(last[:4])))
    lack = [y for y in need if y not in years]
    if lack:
        raise ValueError(f"缺少 {lack} 年 12 月的相對重要性表：請到 BLS 下載後執行 pipeline/make_weights.py，"
                         f"產生 pipeline/weights/ri_{lack[-1]}.csv 再 commit")

    rawn = {n["code"]: {"nsa": series(sources.NSA + n["code"], False),
                        "sa": series(sources.SA + n["code"], False) if n["sa"] else None} for n in struct}
    rawn[ROOT] = official["cpi"]
    filled, subst, fallback = fill_missing(struct, rawn, months, need)

    leaves = [n["code"] for n in struct if n["leaf"]]
    core_leaves = [n["code"] for n in struct if n["leaf"] and n["group"] in CORE_GROUPS]
    W = base_weights(struct, need)
    Wc = base_weights(struct, need, core=True)
    nsa = {c: filled[c]["nsa"] for c in leaves}
    sa = {c: filled[c]["sa"] for c in leaves}
    res = contributions(W, nsa, sa, official["cpi"]["nsa"], official["cpi"]["sa"], months)
    resc = contributions(Wc, {c: nsa[c] for c in core_leaves}, {c: sa[c] for c in core_leaves},
                         official["core"]["nsa"], official["core"]["sa"], months)
    d1, e1, w1 = check_totals(res, months, "CPI ")
    d2, e2, w2 = check_totals(resc, months, "核心 CPI ")
    report = {"months": months, "struct": struct, "filled": filled, "subst": subst, "W": W, "Wc": Wc,
              "res": res, "resc": resc, "fallback": fallback, "diffs": {"cpi": d1, "core": d2}, "warnings": w1 + w2, "gap": gap,
              "official": official, "requests": raw.get("requests"), "no_data": raw.get("no_data", [])}
    if e1 or e2:
        raise ValueError("各項貢獻加總和總指數變動的差異超過 0.02 個百分點：\n  " + "\n  ".join((e1 + e2)[:20]))
    return make_data(report), report


def _r(v, d):
    return None if v is None else round(v, d)


def make_data(rep):
    """資料檔：月份從 2016 年 1 月開始（索引 1 起）。"""
    months, struct, filled, subst, res, resc = rep["months"], rep["struct"], rep["filled"], rep["subst"], rep["res"], rep["resc"]
    cut = slice(1, None)
    kids = {}
    for n in struct:
        if n["parent"]:
            kids.setdefault(n["parent"], []).append(n["code"])
    core_leaf = {n["code"] for n in struct if n["leaf"] and n["group"] in CORE_GROUPS}

    def has_core(c):
        return c in core_leaf if c not in kids else any(has_core(k) for k in kids[c])

    nodes = []
    for n in struct:
        c = n["code"]
        node = {"id": c, "p": n["parent"], "zh": n["zh"], "en": n["en"], "kids": kids.get(c, []), "lf": n["leaf"],
                "core": has_core(c), "type": n["type"],
                "nsa": [_r(v, 3) for v in filled[c]["nsa"][cut]],
                "sa": [_r(v, 3) for v in filled[c]["sa"][cut]] if filled[c]["sa"] is not None else None}
        if n["leaf"]:
            node["group"] = n["group"]
        sub = {k: [months[t] for t in subst[c][k] if t >= 1] for k in ("nsa", "sa")}
        if sub["nsa"] or sub["sa"]:
            node["sub"] = sub                       # 以上層指數代替的月份
        nodes.append(node)

    def pack(r, codes):
        return {c: {"yoy": [_r(v, 5) for v in r["yoy"][c][cut]], "mom": [_r(v, 5) for v in r["mom"][c][cut]],
                    "w": [_r(v, 4) for v in r["w"][c][cut]]} for c in codes}

    def totals(r, off):
        T = len(months)
        codes = list(r["yoy"])
        sadiff = [None] * T
        for t in range(1, T):
            vals = [r["mom"][c][t] for c in codes]
            if r["total"]["mom"][t] is not None and None not in vals:
                sadiff[t] = r["total"]["mom"][t] - sum(vals)
        return {"yoy": [_r(v, 4) for v in r["total"]["yoy"][cut]], "mom": [_r(v, 4) for v in r["total"]["mom"][cut]],
                "sadiff": [_r(v, 5) for v in sadiff[cut]]}

    last = months[-1]
    return {
        "source": "api",
        "vintage": f"BLS · 資料至 {last[:4]} 年 {int(last[5:])} 月",
        "revised": "",
        "nextRelease": "",
        "months": months[1:],
        "official": {k: {"nsa": [_r(x, 3) for x in v["nsa"][cut]], "sa": [_r(x, 3) for x in v["sa"][cut]]}
                     for k, v in rep["official"].items()},
        "nodes": nodes,
        "contrib": {"cpi": pack(res, list(res["yoy"])), "core": pack(resc, list(resc["yoy"]))},
        "totals": {"cpi": totals(res, "cpi"), "core": totals(resc, "core")},
    }


def main():
    ap = argparse.ArgumentParser()
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--api", action="store_true", help="從 BLS API 讀取")
    src.add_argument("--from-raw", metavar="RAW_JSON", help="開發用：從 --save-raw 存的檔案讀取")
    src.add_argument("--latest", action="store_true", help="只查最新月份（1 次請求）")
    ap.add_argument("--save-raw", metavar="RAW_JSON", help="開發用：把 API 原始數字存起來")
    ap.add_argument("--out")
    a = ap.parse_args()
    key = os.environ.get("BLS_API_KEY", "").strip()
    try:
        if a.latest:
            print(sources.latest_month(key))
            return
        if not a.out:
            raise ValueError("請用 --out 指定輸出檔")
        if a.api:
            raw = fetch_raw(key)
            if a.save_raw:
                with open(a.save_raw, "w", encoding="utf-8") as f:
                    json.dump(raw, f)
        else:
            with open(a.from_raw, encoding="utf-8") as f:
                raw = json.load(f)
        data, rep = compute(raw)
    except Exception as e:
        # GitHub 的 Annotations 只顯示每則錯誤的第一行，所以每一行分開輸出
        msg = sources._scrub(str(e), key)
        for line in msg.splitlines():
            if line.strip():
                print(f"::error::{line.strip()}")
        sys.exit(1)

    for w in rep["warnings"][:20]:
        print(f"::warning::{w}")
    if len(rep["warnings"]) > 20:
        print(f"::warning::另有 {len(rep['warnings']) - 20} 個月份差異超過 0.005 個百分點")
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
    n_sub = sum(1 for n in data["nodes"] if n.get("sub"))
    print(f"{data['vintage']} | {data['months'][0]} → {data['months'][-1]} | 節點 {len(data['nodes'])}，"
          f"最細項目 {len(data['contrib']['cpi'])}（核心 {len(data['contrib']['core'])}） | "
          f"API 請求 {rep['requests'] if rep['requests'] is not None else '—'} 次 | 以上層指數代替的項目 {n_sub} 個 | "
          f"整月沒有資料：{'、'.join(rep['gap']) or '無'}")


if __name__ == "__main__":
    main()
