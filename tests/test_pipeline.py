"""
資料流程的測試（只用標準函式庫）：python -m unittest discover tests

用 data/cpi.json 裡的指數重建「API 原始數字」，再往後延伸月份，模擬每年 1、2 月權重表交接的兩個時間點：
  (a) 資料到 12 月（例如 2026/12，2027-01-13 發布）：還不需要 2026 年 12 月表，貢獻度要正常；
      12 月當月的相對重要性（要等 2026 年 12 月表）是空的，資料檔不能出錯。
  (b) 資料到 1 月（例如 2027/01，2027-02-11 發布）但還沒有 ri_2026.csv：要失敗，並產生
      「需要更新 2026 年 12 月權重表」的 Issue；補上權重表後重跑要能正常更新。
"""
import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "pipeline"))
import build_data as B   # noqa: E402
import sources           # noqa: E402
import tree              # noqa: E402


def next_month(m):
    y, mm = int(m[:4]), int(m[5:])
    return f"{y + (mm == 12)}-{mm % 12 + 1:02d}"


def raw_from_data():
    """data/cpi.json → build_data.compute() 吃的原始數字（2015/12 用 2016/1 的數字代替）。"""
    with open(os.path.join(ROOT, "data", "cpi.json"), encoding="utf-8") as f:
        d = json.load(f)
    months = ["2015-12"] + d["months"]
    vals = {}

    def put(sid, arr):
        arr = [arr[0]] + arr
        vals[sid] = {m: v for m, v in zip(months, arr)}
    for n in d["nodes"]:
        put(sources.NSA + n["id"], n["nsa"])
        if n["sa"] is not None:
            put(sources.SA + n["id"], n["sa"])
    for k, c in B.OFFICIAL.items():
        put(sources.NSA + c, d["official"][k]["nsa"])
        put(sources.SA + c, d["official"][k]["sa"])
    return {"values": vals, "names": {}, "requests": 0, "no_data": []}


def extend(raw, n):
    """每個序列往後延伸 n 個月（每月 +0.2%）。"""
    raw = copy.deepcopy(raw)
    for sid, s in raw["values"].items():
        last = max(s)
        for _ in range(n):
            m = next_month(last)
            s[m] = round(s[last] * 1.002, 3)
            last = m
    return raw


class WeightYearBoundary(unittest.TestCase):
    """測的是年份交接的流程，不是數字準確度：資料檔沒有 2015/12 的指數（用 2016/1 代替），
    2016 年的權重因此不準，所以這裡放寬驗證門檻（真正的驗證在 build_data.py 每次執行時做）。"""

    @classmethod
    def setUpClass(cls):
        cls._tol = tree.TOL_FAIL
        tree.TOL_FAIL = {"yoy": 99, "mom": 99}
        cls.raw = raw_from_data()
        cls.last = max(cls.raw["values"][sources.NSA + "SA0"])
        cls.years = tree.weight_years()

    @classmethod
    def tearDownClass(cls):
        tree.TOL_FAIL = cls._tol

    def months_to(self, target):
        n, m = 0, self.last
        while m < target:
            m, n = next_month(m), n + 1
        return extend(self.raw, n)

    def test_a_december(self):
        """資料到最新權重表的下一年 12 月：正常計算；12 月當月相對重要性是空的。"""
        y = self.years[-1] + 1
        data, rep = B.compute(self.months_to(f"{y}-12"))
        self.assertEqual(data["months"][-1], f"{y}-12")
        for src in ("cpi", "core"):
            for c, v in data["contrib"][src].items():
                self.assertIsNotNone(v["yoy"][-1], c)
                self.assertIsNotNone(v["mom"][-1], c)
                self.assertIsNone(v["w"][-1], c)           # 要等 y 年 12 月表
                self.assertIsNotNone(v["w"][-2], c)        # 網頁顯示上月權重，用的是這個
            self.assertIsNotNone(data["totals"][src]["yoy"][-1])
        json.dumps(data, ensure_ascii=False, allow_nan=False)   # 不能有 NaN
        self.assertTrue(all(r["m"] > f"{y}-12" for r in data["releases"]))

    def test_b_january_without_table(self):
        """資料到下一年 1 月、還沒有權重表：失敗並寫出 Issue；補上權重表後正常。"""
        y = self.years[-1] + 1
        raw = self.months_to(f"{y + 1}-01")
        with self.assertRaises(B.WeightsMissing) as cm:
            B.compute(raw)
        issue = cm.exception.issue()
        self.assertEqual(issue["title"], f"需要更新 {y} 年 12 月權重表")
        self.assertIn(B.RI_URL, issue["body"])
        self.assertIn(f"python pipeline/make_weights.py bls_raw/{y}.xlsx", issue["body"])

        # 命令列：失敗（exit 1）、印出 ::error::、寫出 --issue-file
        with tempfile.TemporaryDirectory() as tmp:
            rp, ip = os.path.join(tmp, "raw.json"), os.path.join(tmp, "issue.json")
            with open(rp, "w", encoding="utf-8") as f:
                json.dump(raw, f)
            r = subprocess.run([sys.executable, os.path.join(ROOT, "pipeline", "build_data.py"), "--from-raw", rp,
                                "--out", os.path.join(tmp, "cpi.json"), "--issue-file", ip],
                               capture_output=True, text=True, env={**os.environ, "BLS_API_KEY": ""})
            self.assertEqual(r.returncode, 1)
            self.assertIn("::error::", r.stdout)
            with open(ip, encoding="utf-8") as f:
                self.assertEqual(json.load(f)["title"], f"需要更新 {y} 年 12 月權重表")
            self.assertFalse(os.path.exists(os.path.join(tmp, "cpi.json")))

            # 補上權重表（這裡用前一年的表代替）後重跑：正常
            wdir = os.path.join(tmp, "weights")
            shutil.copytree(tree.WEIGHTS_DIR, wdir)
            shutil.copy(os.path.join(wdir, f"ri_{y - 1}.csv"), os.path.join(wdir, f"ri_{y}.csv"))
            old = tree.WEIGHTS_DIR
            tree.WEIGHTS_DIR = wdir
            try:
                data, rep = B.compute(raw)
            finally:
                tree.WEIGHTS_DIR = old
            self.assertEqual(data["months"][-1], f"{y + 1}-01")
            self.assertIsNotNone(data["contrib"]["cpi"]["SEHC"]["w"][-2])   # 12 月權重補上了


class SubstitutionAlerts(unittest.TestCase):
    def test_alerts(self):
        struct = [{"code": "P", "parent": None, "zh": "上層"}, {"code": "A", "parent": "P", "zh": "甲"},
                  {"code": "B", "parent": "P", "zh": "乙"}, {"code": "C", "parent": "P", "zh": "丙"}]
        months = ["2026-01", "2026-02", "2026-03"]
        subst = {"P": {"nsa": [2], "sa": []}, "A": {"nsa": [0, 2], "sa": []}, "B": {"nsa": [0], "sa": []}, "C": {"nsa": [], "sa": [1]}}
        out = tree.substitution_alerts(struct, subst, months)
        self.assertEqual([(a["reason"], a["months"]) for a in out],
                         [("同一個月 2 項以上子項同時反推", ["2026-01"]), ("上層本身是反推，底下又有子項反推", ["2026-03"])])
        self.assertIsNotNone(B.substitution_notice(out))
        self.assertIsNone(B.substitution_notice([]))


if __name__ == "__main__":
    unittest.main()
