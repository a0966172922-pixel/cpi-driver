"""
產生 CPI Driver 的資料檔。

  從 BLS API（排程使用，需要環境變數 BLS_API_KEY）：
      python pipeline/build_data.py --api --out data/cpi.json

  只查最新月份（1 次請求，排程判斷有沒有新資料用）：
      python pipeline/build_data.py --latest

  排程用的兩個輸出檔（.github/workflows/update.yml 讀取後開 Issue）：
      --issue-file  FILE  執行失敗、而且原因明確需要人處理時（例如缺 12 月權重表），寫入 Issue 的標題與內文
      --notice-file FILE  照常更新、但需要人確認時（例如同層多項反推），寫入 Issue 的標題與內文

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
from tree import (CORE_GROUPS, TOL_FAIL, base_weights, check_totals, contributions, fill_missing,  # noqa: E402
                  group_own_mom, load_structure, node_own_mom, substitution_alerts, weight_years)

FIRST_MONTH = "2015-12"            # 2016 年權重的起點；網頁從 2016 年 1 月開始
ROOT, CORE = "SA0", "SA0L1E"
OFFICIAL = {"cpi": "SA0", "core": "SA0L1E", "food": "SAF1", "energy": "SA0E", "cg": "SACL1E", "cs": "SASLE"}
NEW_GAP_LIMIT = 3.0                # 最新月份新出現缺值的項目，權重合計超過這個 % 就失敗（使用者 2026-12 決定）
RI_URL = "https://www.bls.gov/cpi/tables/relative-importance/home.htm"
RELEASE_DATES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "release_dates.csv")
OFFICIAL_EN = {"SA0L1E": "All items less food and energy", "SA0E": "Energy",
               "SACL1E": "Commodities less food and energy commodities", "SASLE": "Services less energy services"}


class WeightsMissing(ValueError):
    """缺少某年 12 月的相對重要性表：排程失敗，並開「需要更新 YYYY 年 12 月權重表」的 Issue。"""

    def __init__(self, years):
        self.years = years
        y = years[-1]
        super().__init__(f"缺少 {'、'.join(map(str, years))} 年 12 月的相對重要性表：請到 BLS 下載後執行 pipeline/make_weights.py，"
                         f"產生 pipeline/weights/ri_{y}.csv 再 commit（步驟見 README「每年 2 月：更新相對重要性表」）")

    def issue(self):
        y = self.years[-1]
        return {
            "title": f"需要更新 {y} 年 12 月權重表",
            "body": "\n".join([
                f"BLS 已經發布 {y + 1} 年的 CPI，但 repository 裡還沒有 {y} 年 12 月的相對重要性表，所以這次沒有更新資料。",
                "",
                "請依下列步驟補上（BLS 網站會擋程式下載，需要用瀏覽器手動下載）：",
                "",
                f"1. 到 {RI_URL} ，下載 December {y} 的 XLSX。",
                f"2. 檔名改成 `{y}.xlsx`，上傳到 repository 的 `bls_raw/` 資料夾。",
                f"3. 在電腦上執行 `python pipeline/make_weights.py bls_raw/{y}.xlsx`，產生 `pipeline/weights/ri_{y}.csv`。",
                "4. 如果程式停下來說有「不認得的項目名稱」，依 README 的說明處理。",
                f"5. commit `pipeline/weights/ri_{y}.csv`。push 後排程會自動重跑；也可以到 Actions 手動執行。",
                "",
                "補上後這個 Issue 會在下一次成功更新時自動關閉。",
            ]),
        }


def substitution_notice(alerts):
    """同層多項反推的通知（照常更新，但開 Issue）。"""
    if not alerts:
        return None
    names = "、".join(dict.fromkeys(a["zh"] for a in alerts))
    lines = ["下列上層的子項反推可能沒有意義：同一個月 2 項以上子項同時反推，或上層本身是反推、底下又有子項反推。",
             "這次資料照常更新。建議把這些上層列進 `pipeline/make_structure.py` 的 `LEAF_FIX`，改成最細項目、不再往下展開"
             "（家務維護服務就是這樣處理的），重建結構檔後 commit。", ""]
    for a in alerts:
        ms = a["months"]
        lines.append(f"- **{a['zh']}**（`{a['code']}`，{'未季調' if a['kind'] == 'nsa' else '季調'}）：{a['reason']}，"
                     f"{len(ms)} 個月：{'、'.join(ms[:24])}{' …' if len(ms) > 24 else ''}")
    return {"title": f"CPI 補值需要確認：{names}", "body": "\n".join(lines)}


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


def compute(raw, sa_method="implied"):
    """
    原始數字 → 貢獻度、驗證結果。回傳 (data, report)；驗證不通過時丟出 ValueError。
    最新月份 = 總指數（未季調）有數字的最後一個月；總指數還沒有數字的月份視為 BLS 還沒發布，不算錯誤。
    """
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
        raise WeightsMissing(lack)

    rawn = {n["code"]: {"nsa": series(sources.NSA + n["code"], False),
                        "sa": series(sources.SA + n["code"], False) if n["sa"] else None} for n in struct}
    rawn[ROOT] = official["cpi"]
    check_new_gaps(struct, rawn, months, need)
    filled, subst, fallback = fill_missing(struct, rawn, months, need, sa_method=sa_method)

    leaves = [n["code"] for n in struct if n["leaf"]]
    core_leaves = [n["code"] for n in struct if n["leaf"] and n["group"] in CORE_GROUPS]
    W = base_weights(struct, need)
    Wc = base_weights(struct, need, core=True)
    nsa = {c: filled[c]["nsa"] for c in leaves}
    sa = {c: filled[c]["sa"] for c in leaves}
    res = contributions(W, nsa, sa, official["cpi"]["nsa"], official["cpi"]["sa"], months)
    resc = contributions(Wc, {c: nsa[c] for c in core_leaves}, {c: sa[c] for c in core_leaves},
                         official["core"]["nsa"], official["core"]["sa"], months)
    own = node_own_mom(struct, res, filled, official["cpi"]["nsa"], official["cpi"]["sa"], set(leaves))
    ownc = node_own_mom(struct, resc, filled, official["core"]["nsa"], official["core"]["sa"], set(core_leaves))
    # 通用分類（網頁的「通用分類」檢視）：能源、核心商品、核心服務用 BLS 官方彙總序列；食品就是 SAF1 節點
    by_group = {g: [n["code"] for n in struct if n["leaf"] and n["group"] == g] for g in ("energy", "cg", "cs")}
    for g, L in by_group.items():
        own["@" + g] = group_own_mom(res, L, official[g]["nsa"], official[g]["sa"], official["cpi"]["nsa"], official["cpi"]["sa"])
    d1, e1, w1 = check_totals(res, months, "CPI ")
    d2, e2, w2 = check_totals(resc, months, "核心 CPI ")
    report = {"months": months, "struct": struct, "filled": filled, "subst": subst, "W": W, "Wc": Wc,
              "res": res, "resc": resc, "alerts": substitution_alerts(struct, subst, months), "own": own, "ownc": ownc, "fallback": fallback, "diffs": {"cpi": d1, "core": d2}, "warnings": w1 + w2, "gap": gap,
              "official": official, "requests": raw.get("requests"), "no_data": raw.get("no_data", [])}
    if e1 or e2:
        raise ValueError(f"各項貢獻加總和總指數變動的差異太大（年增率超過 {TOL_FAIL['yoy']}、月增率超過 {TOL_FAIL['mom']} 個百分點）：\n  "
                         + "\n  ".join((e1 + e2)[:20]))
    return make_data(report), report


def check_new_gaps(struct, rawn, months, years):
    """
    最新月份「上個月有、這個月沒有」的最細項目（未季調或季調），權重合計超過 NEW_GAP_LIMIT % 就失敗，
    避免 BLS 資料異常時大量項目被上層補值而沒人發現。權重用最新月份所屬年份使用的前一年 12 月表（正規化成 100）。
    """
    t = len(months) - 1
    y = int(months[t][:4]) - 1          # 這一年各月份權重的起點（12 月當月的表要等隔年 2 月才發布）
    W = base_weights(struct, [y])[y]
    lost = []
    for n in struct:
        if not n["leaf"]:
            continue
        for kind in ("nsa", "sa"):
            X = rawn[n["code"]][kind]
            if X is not None and X[t] is None and X[t - 1] is not None:
                lost.append(n)
                break
    total = sum(W[n["code"]] for n in lost)
    if total > NEW_GAP_LIMIT:
        names = "、".join(f"{n['zh']}（{n['code']}，{W[n['code']]:.2f}%）" for n in sorted(lost, key=lambda n: -W[n["code"]]))
        raise ValueError(f"{months[t]} 有 {len(lost)} 個項目上個月有數字、這個月沒有，權重合計 {total:.2f}%，"
                         f"超過 {NEW_GAP_LIMIT:g}%：請先確認 BLS 資料是否異常，再決定是否放寬這項檢查\n" + names)
    return lost


def _dst_us(d):
    """美國夏令時間：3 月第二個星期日 ～ 11 月第一個星期日。"""
    def nth_sunday(y, m, n):
        first = date(y, m, 1)
        return first.toordinal() + (6 - first.weekday()) % 7 + 7 * (n - 1)
    return nth_sunday(d.year, 3, 2) <= d.toordinal() < nth_sunday(d.year, 11, 1)


def load_releases(last):
    """
    pipeline/release_dates.csv → 資料月份晚於 last 的發布時間（美東 8:30，換算成台北時間）。
    網頁顯示下一個還沒到的時間；沒有未來日期時就不顯示。
    """
    import csv
    out = []
    if not os.path.exists(RELEASE_DATES):
        return out
    with open(RELEASE_DATES, encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            m, d = r["data_month"].strip(), r["release_date"].strip()
            if m <= last:
                continue
            dd = date.fromisoformat(d)
            hh = 20 if _dst_us(dd) else 21                 # 美東 8:30 = 台北 20:30（夏令）／21:30
            out.append({"m": m, "et": f"{d} 08:30", "tpe": f"{d}T{hh}:30:00+08:00"})
    return sorted(out, key=lambda x: x["tpe"])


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
            # 由上層補值的月份；chain = 其中無法反推、改用上層漲幅接續的月份（網頁標示「以上層指數代替」，其餘標示「由上層反推」）
            ch = {k: [m for (cc, kk, m) in rep["fallback"] if cc == c and kk == k and m in sub[k]] for k in ("nsa", "sa")}
            if ch["nsa"] or ch["sa"]:
                sub["chain"] = ch
            node["sub"] = sub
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
        "releases": load_releases(last),
        "months": months[1:],
        "official": {k: {"nsa": [_r(x, 3) for x in v["nsa"][cut]], "sa": [_r(x, 3) for x in v["sa"][cut]]}
                     for k, v in rep["official"].items()},
        "nodes": nodes,
        "contrib": {"cpi": pack(res, list(res["yoy"])), "core": pack(resc, list(resc["yoy"]))},
        "totals": {"cpi": totals(res, "cpi"), "core": totals(resc, "core")},
        # 上層自己的季調月增率貢獻（逐層展開時的總計線；和子項加總的差額是該層的季調差異）；
        # "@energy"、"@cg"、"@cs" 是通用分類三組（用 BLS 官方彙總序列）
        "own": {"cpi": {c: [_r(v, 5) for v in r[cut]] for c, r in rep["own"].items()},
                "core": {c: [_r(v, 5) for v in r[cut]] for c, r in rep["ownc"].items()}},
    }


def _write_json(path, obj):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)


def main():
    ap = argparse.ArgumentParser()
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--api", action="store_true", help="從 BLS API 讀取")
    src.add_argument("--from-raw", metavar="RAW_JSON", help="開發用：從 --save-raw 存的檔案讀取")
    src.add_argument("--latest", action="store_true", help="只查最新月份（1 次請求）")
    ap.add_argument("--save-raw", metavar="RAW_JSON", help="開發用：把 API 原始數字存起來")
    ap.add_argument("--out")
    ap.add_argument("--issue-file", help="排程用：失敗原因明確需要人處理時，寫入 Issue 標題與內文（JSON）")
    ap.add_argument("--notice-file", help="排程用：照常更新但需要人確認時，寫入 Issue 標題與內文（JSON）")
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
        if isinstance(e, WeightsMissing) and a.issue_file:
            _write_json(a.issue_file, e.issue())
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
    notice = substitution_notice(rep["alerts"])
    if notice:
        print(f"::warning::{notice['title']}（照常更新）")
        if a.notice_file:
            _write_json(a.notice_file, notice)
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
    n_sub = sum(1 for n in data["nodes"] if n.get("sub"))
    print(f"{data['vintage']} | {data['months'][0]} → {data['months'][-1]} | 節點 {len(data['nodes'])}，"
          f"最細項目 {len(data['contrib']['cpi'])}（核心 {len(data['contrib']['core'])}） | "
          f"API 請求 {rep['requests'] if rep['requests'] is not None else '—'} 次 | 由上層補值的項目 {n_sub} 個 | "
          f"整月沒有資料：{'、'.join(rep['gap']) or '無'}")


if __name__ == "__main__":
    main()
