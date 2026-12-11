"""
CPI 項目樹狀結構與權重。

讀取結構檔與權重 CSV、分配沒有指數項目的權重、補缺月（上層反推）、計算當月權重、季調權重與貢獻度、驗證。
公式見 CLAUDE.md「二、3～5、7、10」。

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


# ================================================================ 計算
# 月份索引：months[0] 是 2015 年 12 月（2016 年權重的起點），之後逐月到最新月份。
# 指數、權重、貢獻都是和 months 對齊的 list；沒有數字的月份是 None。

CORE_GROUPS = ("cg", "cs")
TOL_FAIL = {"yoy": 0.03, "mom": 0.02}     # 超過就失敗（使用者 2026-12 決定）
TOL_WARN = 0.005                            # 超過只警告


def month_index(months):
    return {m: i for i, m in enumerate(months)}


def node_weights(struct, years):
    """各年 12 月表 → 每個節點的權重（底下最細項目權重加總，含分配的 Unsampled），未正規化。"""
    kids = children_map(struct)

    def leaves_under(c):
        return [c] if c not in kids else [x for k in kids[c] for x in leaves_under(k)]
    out = {}
    for y in years:
        lw = leaf_weights(struct, load_weights(y))
        out[y] = {n["code"]: sum(lw[l] for l in leaves_under(n["code"])) for n in struct}
    return out


def fill_missing(struct, raw, months, years, sa_method="implied"):
    """
    項目缺月時由上層補值（CLAUDE.md「二、7」）。由上往下處理，上層先補好再補子項。
    raw：{code: {"nsa": [...], "sa": [... 或 None（沒有季調序列）]}}
    回傳 filled（同格式）、subst {code: {"nsa": [月份索引], "sa": [...]}}、fallback [(code, "nsa"|"sa", 月份)]。

    上層反推（未季調、季調都用）：
      同一年內，上層指數相對前一年 12 月的變動 ≈ 各子項變動依 12 月權重的加權平均，所以
        R_缺(t) = [W_上層 × R_上層(t) − Σ 已知子項 w_j × R_j(t)] ÷ W_缺
      R = I(t) ÷ I(前一年 12 月)；同一個上層底下同時缺好幾項時，這幾項用同一個 R。
      未季調的 w 是 12 月相對重要性；季調的 w 用季調權重近似：w_j × SA_j(12月) ÷ NSA_j(12月)。
      沒有季調序列的子項在季調反推裡用未季調指數（和月增率貢獻的做法一致）。
    無法反推時（前一年 12 月沒有數字、上層沒有季調序列、反推結果不合理），
      改用最近一層有指數的上層漲幅，從前一個有數字的月份接續：I_i(t) = I_i(s) × A(t) ÷ A(s)，並列入 fallback。
    sa_method="chain"：季調一律用上層漲幅接續（開發比較用）。
    總指數也沒有的月份（2025/10）整月留空，不補。
    """
    by = {n["code"]: n for n in struct}
    kids = children_map(struct)
    CW = node_weights(struct, years)
    T = len(months)
    root_code = struct[0]["code"]
    filled = {n["code"]: {"nsa": list(raw[n["code"]]["nsa"]),
                          "sa": list(raw[n["code"]]["sa"]) if raw[n["code"]]["sa"] is not None else None} for n in struct}
    subst = {n["code"]: {"nsa": [], "sa": []} for n in struct}
    fallback = []

    def chain(c, kind, t):
        p = by[c]["parent"]
        while p is not None and filled[p][kind] is None:
            p = by[p]["parent"]
        A = filled[p][kind] if p is not None else None
        F = filled[c][kind]
        last = max((s for s in range(t) if F[s] is not None), default=None)
        if A is None or last is None or A[t] is None or A[last] is None:
            raise ValueError(f"{c} {months[t]}（{'季調' if kind == 'sa' else '未季調'}）沒有指數，也無法由上層補值")
        F[t] = F[last] * A[t] / A[last]

    def eff(k, kind):
        """反推時子項使用的序列：季調沒有序列就用未季調。"""
        return filled[k][kind] if filled[k][kind] is not None else filled[k]["nsa"]

    for kind in ("nsa", "sa"):
        root = raw[root_code][kind]
        for n in struct:
            P = n["code"]
            if P not in kids:
                continue
            FP = filled[P][kind]
            for t in range(T):
                if root[t] is None:
                    continue
                M = [k for k in kids[P] if raw[k][kind] is not None and raw[k][kind][t] is None]
                if not M:
                    continue
                y, mo = int(months[t][:4]), int(months[t][5:])
                D, yy = (t - 12, y - 1) if mo == 12 else (t - mo, y - 1)
                ok = kind == "nsa" or sa_method == "implied"
                ok = (ok and FP is not None and D >= 0 and yy in CW and FP[t] is not None and FP[D] is not None
                      and all(eff(k, kind)[D] is not None and filled[k]["nsa"][D] is not None for k in kids[P])
                      and all(eff(k, kind)[t] is not None for k in kids[P] if k not in M))
                if ok:
                    if kind == "nsa":
                        w = {k: CW[yy][k] for k in kids[P]}
                    else:
                        w = {k: CW[yy][k] * eff(k, kind)[D] / filled[k]["nsa"][D] for k in kids[P]}
                    WP, WM = sum(w.values()), sum(w[k] for k in M)
                    known = sum(w[k] * eff(k, kind)[t] / eff(k, kind)[D] for k in kids[P] if k not in M)
                    RP = FP[t] / FP[D]
                    RM = (WP * RP - known) / WM if WM > 0 else None
                    ok = RM is not None and RM > 0 and abs(RM - RP) <= 0.5
                for k in M:
                    if ok:
                        filled[k][kind][t] = filled[k][kind][D] * RM
                    else:
                        chain(k, kind, t)
                        if kind == "nsa" or sa_method == "implied":
                            fallback.append((k, kind, months[t]))
                    subst[k][kind].append(t)
    return filled, subst, fallback


def substitution_alerts(struct, subst, months):
    """
    反推可能沒有意義的情況（使用者 2026-12 決定：照常更新，但開 Issue 通知）：
      - 同一個上層底下，同一個月有 2 項以上子項同時反推（這幾項只能用同一個 R，個別數字沒有意義）；
      - 上層本身是反推，底下又有子項反推。
    未季調、季調分開看。回傳 [{"code", "zh", "kind", "reason", "months"}]，沒有就是空的。
    處理方式：把這個上層列進 make_structure.py 的 LEAF_FIX，不再往下展開（例如家務維護服務）。
    """
    by = {n["code"]: n for n in struct}
    kids = children_map(struct)
    out = []
    for P, ks in kids.items():
        for kind in ("nsa", "sa"):
            multi, both = [], []
            for t in range(len(months)):
                hit = [k for k in ks if t in subst[k][kind]]
                if len(hit) >= 2:
                    multi.append(months[t])
                if hit and t in subst[P][kind]:
                    both.append(months[t])
            for reason, ms in (("同一個月 2 項以上子項同時反推", multi), ("上層本身是反推，底下又有子項反推", both)):
                if ms:
                    out.append({"code": P, "zh": by[P]["zh"], "kind": kind, "reason": reason, "months": ms})
    return out


def base_weights(struct, years, core=False):
    """各年 12 月表 → 最細項目權重（含分配的 Unsampled），正規化成合計 100。core=True 只取核心項目。"""
    out = {}
    for y in years:
        lw = leaf_weights(struct, load_weights(y))
        if core:
            keep = {n["code"] for n in struct if n["leaf"] and n["group"] in CORE_GROUPS}
            lw = {c: w for c, w in lw.items() if c in keep}
        s = sum(lw.values())
        out[y] = {c: w * 100 / s for c, w in lw.items()}
    return out


def _dec_of(months, t):
    """t 月使用的 12 月：t 本身是 12 月就是自己，否則是前一年 12 月。回傳 (月份索引, 權重表年份)。"""
    y, m = int(months[t][:4]), int(months[t][5:])
    if m == 12:
        return t, y
    return t - m, y - 1


def monthly_weights(W, idx, tot, months):
    """
    當月權重 w_i(t) = w_i(12月) × [I_i(t) ÷ I_i(12月)] ÷ [I_總(t) ÷ I_總(12月)]（未季調）。
    W：{年份: {code: 12 月權重}}；idx：{code: 未季調指數}；tot：總指數（未季調）。
    """
    T = len(months)
    out = {c: [None] * T for c in next(iter(W.values()))}
    for t in range(T):
        d, y = _dec_of(months, t)
        if d < 0 or y not in W:
            continue
        if tot[t] is None or tot[d] is None:
            continue
        g = tot[t] / tot[d]
        for c, w in W[y].items():
            I = idx[c]
            if I[t] is not None and I[d] is not None:
                out[c][t] = w * I[t] / I[d] / g
    return out


def _pct(a, b):
    return None if a is None or b is None else (a / b - 1) * 100


def contributions(W, nsa, sa, tot_nsa, tot_sa, months):
    """
    W：{年份: {code: 12 月權重（%）}}；nsa、sa：{code: 指數}（sa 為 None 的項目改用未季調）。
    回傳 dict：
      w       當月權重 w_i(t)（未季調推算）
      wsa     季調權重 w_i(t) × [SA_i(t) ÷ NSA_i(t)] ÷ [SA_總(t) ÷ NSA_總(t)]（和 BLS 新聞稿 Table 6 一致）
      mom     月增率貢獻（季調漲幅 × 上月季調權重；沒有季調序列的項目用未季調漲幅 × 季調權重，項目自己的 SA ÷ NSA 比值當 1）
      mom_nsa 月增率貢獻（未季調漲幅 × 上月未季調權重；驗證用）
      yoy     年增率貢獻（未季調，跨 1 月分兩段）
      total   {"mom": 總指數季調月增率, "mom_nsa": 未季調月增率, "yoy": 未季調年增率}
    貢獻單位是百分點；總指數變動單位是 %。
    """
    T = len(months)
    codes = list(next(iter(W.values())))
    w = monthly_weights(W, nsa, tot_nsa, months)
    wsa = sa_weights(w, {c: (sa[c] if sa.get(c) is not None else nsa[c]) for c in codes}, nsa, tot_nsa, tot_sa)
    mom = {c: [None] * T for c in codes}
    mom_nsa = {c: [None] * T for c in codes}
    yoy = {c: [None] * T for c in codes}
    total = {"mom": [None] * T, "mom_nsa": [None] * T, "yoy": [None] * T}
    for t in range(1, T):
        total["mom"][t] = _pct(tot_sa[t], tot_sa[t - 1])
        total["mom_nsa"][t] = _pct(tot_nsa[t], tot_nsa[t - 1])
        if total["mom_nsa"][t] is None:
            continue
        for c in codes:
            X = sa[c] if sa.get(c) is not None else nsa[c]
            ch = _pct(X[t], X[t - 1])
            if ch is not None and total["mom"][t] is not None and wsa[c][t - 1] is not None:
                mom[c][t] = wsa[c][t - 1] * ch / 100
            ch = _pct(nsa[c][t], nsa[c][t - 1])
            if ch is not None and w[c][t - 1] is not None:
                mom_nsa[c][t] = w[c][t - 1] * ch / 100
    for t in range(12, T):
        s = t - 12
        d, y = _dec_of(months, t) if int(months[t][5:]) != 12 else (s, int(months[s][:4]))
        total["yoy"][t] = _pct(tot_nsa[t], tot_nsa[s])
        if total["yoy"][t] is None or tot_nsa[d] is None or y not in W:
            continue
        link = tot_nsa[d] / tot_nsa[s]
        for c in codes:
            I = nsa[c]
            wo = w[c][s]
            if None in (I[t], I[s], I[d], wo):
                continue
            yoy[c][t] = wo * (I[d] / I[s] - 1) + link * W[y][c] * (I[t] / I[d] - 1)
    return {"w": w, "wsa": wsa, "mom": mom, "mom_nsa": mom_nsa, "yoy": yoy, "total": total}


def sa_weights(w, X, nsa, tot_nsa, tot_sa):
    """季調權重：w × [X(t) ÷ NSA(t)] ÷ [SA_總(t) ÷ NSA_總(t)]；X 是季調指數（沒有季調序列的項目就是未季調，比值為 1）。"""
    out = {}
    for c, wc in w.items():
        row = []
        for t, v in enumerate(wc):
            ok = None not in (v, X[c][t], nsa[c][t], tot_sa[t], tot_nsa[t])
            row.append(v * (X[c][t] / nsa[c][t]) / (tot_sa[t] / tot_nsa[t]) if ok else None)
        out[c] = row
    return out


def node_own_mom(struct, res, filled, tot_nsa, tot_sa, leaves):
    """
    上層自己的季調月增率貢獻（CLAUDE.md「二、4」：逐層展開時，上層總計線 = 這個值，
    和子項加總的差額是該層的「季調差異」）。
    上層權重 = 底下最細項目的未季調當月權重加總，再換成季調權重；上層漲幅用上層自己的季調指數。
    只算底下最細項目都在 leaves 裡（核心模式：全部是核心項目）、而且有季調序列的上層；其他回傳 None。
    """
    kids = children_map(struct)
    T = len(tot_nsa)

    def under(c):
        return [c] if c not in kids else [x for k in kids[c] for x in under(k)]
    out = {}
    for n in struct[1:]:
        c = n["code"]
        if c not in kids or filled[c]["sa"] is None:
            continue
        L = under(c)
        if any(l not in leaves for l in L):
            continue
        S, N = filled[c]["sa"], filled[c]["nsa"]
        row = [None] * T
        for t in range(1, T):
            ws = [res["w"][l][t - 1] for l in L]
            if None in ws or None in (S[t], S[t - 1], N[t - 1], tot_sa[t - 1], tot_nsa[t - 1], res["total"]["mom"][t]):
                continue
            wp = sum(ws) * (S[t - 1] / N[t - 1]) / (tot_sa[t - 1] / tot_nsa[t - 1])
            row[t] = wp * (S[t] / S[t - 1] - 1)
        out[c] = row
    return out


def group_own_mom(res, L, g_nsa, g_sa, tot_nsa, tot_sa):
    """
    一組最細項目 L 用 BLS 官方彙總序列（g_nsa、g_sa）算的季調月增率貢獻（通用分類的能源、核心商品、核心服務用）。
    權重 = L 的未季調當月權重加總，換成季調權重；漲幅用官方季調指數。
    """
    T = len(tot_nsa)
    row = [None] * T
    for t in range(1, T):
        ws = [res["w"][l][t - 1] for l in L]
        if None in ws or None in (g_sa[t], g_sa[t - 1], g_nsa[t - 1], tot_sa[t - 1], tot_nsa[t - 1], res["total"]["mom"][t]):
            continue
        wp = sum(ws) * (g_sa[t - 1] / g_nsa[t - 1]) / (tot_sa[t - 1] / tot_nsa[t - 1])
        row[t] = wp * (g_sa[t] / g_sa[t - 1] - 1)
    return row


def sum_over(res_part, codes, t):
    vals = [res_part[c][t] for c in codes]
    return None if any(v is None for v in vals) else sum(vals)


def check_totals(res, months, label, first=1):
    """
    各項貢獻加總 vs 總指數變動。年增率用未季調；月增率用未季調檢查（季調的差額是「季調差異」，不檢查）。
    回傳 (差異表 {"yoy": [...], "mom": [...]}, 錯誤訊息, 警告訊息)。
    """
    codes = list(res["yoy"])
    diffs = {"yoy": [None] * len(months), "mom": [None] * len(months)}
    errors, warns = [], []
    for kind, part, tot in (("yoy", "yoy", "yoy"), ("mom", "mom_nsa", "mom_nsa")):
        for t in range(first, len(months)):
            tv = res["total"][tot][t]
            sv = sum_over(res[part], codes, t)
            if tv is None or sv is None:
                continue
            d = sv - tv
            diffs[kind][t] = d
            name = f"{label}{'年增率' if kind == 'yoy' else '月增率'} {months[t]}：各項加總 {sv:.4f}、總指數 {tv:.4f}、差 {d:+.4f} 個百分點"
            if abs(d) > TOL_FAIL[kind]:
                errors.append(name)
            elif abs(d) > TOL_WARN:
                warns.append(name)
    return diffs, errors, warns
