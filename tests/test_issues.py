"""
.github/scripts/issues.sh 的測試：用假的 gh 指令（把 Issue 存在 JSON 檔）模擬 GitHub，
確認失敗時開 Issue、重複失敗時留言、成功時留言「已恢復」並關閉、補值通知開 Issue。

    python -m unittest discover tests

需要 bash（macOS、Linux 內建；Windows 請用 Git Bash 或 WSL），沒有 bash 時跳過。
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, ".github", "scripts", "issues.sh")

# 假的 gh：只實作 issues.sh 用到的 issue list / view / create / comment / close
FAKE_GH = r'''
import json, os, sys
db = os.environ["FAKE_GH_DB"]
state = json.load(open(db, encoding="utf-8"))
a = sys.argv[1:]
def opt(name):
    return a[a.index(name) + 1] if name in a else None
def save():
    json.dump(state, open(db, "w", encoding="utf-8"), ensure_ascii=False)
if a[:2] == ["issue", "list"]:
    rows = [i for i in state["issues"] if i["state"] == "open"]
    jq = opt("--jq")
    for i in rows:
        if "env.T" in jq:
            if i["title"] == os.environ["T"]:
                print(i["number"])
        else:
            print(f"{i['number']}\t{i['title']}")
elif a[:2] == ["issue", "view"]:
    # issues.sh 用 --jq 取出最後一則有 <!-- cpi-driver: 標記的內文
    i = next(i for i in state["issues"] if i["number"] == int(a[2]))
    marked = [b for b in [i["body"]] + i["comments"] if "<!-- cpi-driver:" in b]
    print(marked[-1] if marked else "")
elif a[:2] == ["issue", "create"]:
    n = len(state["issues"]) + 1
    state["issues"].append({"number": n, "title": opt("--title"), "state": "open", "body": sys.stdin.read(), "comments": []})
    save()
elif a[:2] == ["issue", "comment"]:
    next(i for i in state["issues"] if i["number"] == int(a[2]))["comments"].append(sys.stdin.read())
    save()
elif a[:2] == ["issue", "close"]:
    next(i for i in state["issues"] if i["number"] == int(a[2]))["state"] = "closed"
    save()
else:
    sys.exit("fake gh: 不支援 " + " ".join(a))
'''


@unittest.skipIf(shutil.which("bash") is None, "沒有 bash")
class IssueScript(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.db = os.path.join(self.tmp, "db.json")
        with open(self.db, "w", encoding="utf-8") as f:
            json.dump({"issues": []}, f)
        bindir = os.path.join(self.tmp, "bin")
        os.mkdir(bindir)
        with open(os.path.join(bindir, "fake_gh.py"), "w", encoding="utf-8") as f:
            f.write(FAKE_GH)
        gh = os.path.join(bindir, "gh")
        with open(gh, "w", encoding="utf-8") as f:
            f.write(f'#!/usr/bin/env bash\nexec "{sys.executable}" "{bindir}/fake_gh.py" "$@"\n')
        os.chmod(gh, 0o755)
        self.path = bindir + os.pathsep + os.environ["PATH"]

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def run_script(self, mode, **env):
        e = {**os.environ, "PATH": self.path, "FAKE_GH_DB": self.db, "RUN_URL": "https://example.invalid/run/1",
             "FAIL_TITLE": "", "FAIL_BODY": "", "ERRORS": "", "NOTICE_TITLE": "", "NOTICE_BODY": "", **env}
        r = subprocess.run(["bash", SCRIPT, mode], env=e, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        with open(self.db, encoding="utf-8") as f:
            return json.load(f)["issues"]

    def test_failure_then_recover(self):
        # 第一次失敗：開「CPI 更新失敗」，內文有錯誤訊息與執行紀錄
        s = self.run_script("failure", ERRORS="BLS API key 錯誤或失效（目前的 key：ab12…）")
        self.assertEqual([(i["title"], i["state"]) for i in s], [("CPI 更新失敗", "open")])
        self.assertIn("ab12…", s[0]["body"])
        self.assertIn("https://example.invalid/run/1", s[0]["body"])
        # 同樣的錯誤再失敗一次（另一次執行）：不重複留言
        s = self.run_script("failure", ERRORS="BLS API key 錯誤或失效（目前的 key：ab12…）", RUN_URL="https://example.invalid/run/2")
        self.assertEqual((len(s), len(s[0]["comments"])), (1, 0))
        # 錯誤內容變了：在同一個 Issue 留言，不重開
        s = self.run_script("failure", ERRORS="又失敗了")
        self.assertEqual(len(s), 1)
        self.assertIn("又失敗了", s[0]["comments"][0])
        # 又回到第一種錯誤：和上一則不同，所以留言
        s = self.run_script("failure", ERRORS="BLS API key 錯誤或失效（目前的 key：ab12…）")
        self.assertEqual(len(s[0]["comments"]), 2)
        # 成功：留言「已恢復」並關閉
        s = self.run_script("success")
        self.assertEqual(s[0]["state"], "closed")
        self.assertIn("已恢復", s[0]["comments"][-1])

    def test_weights_missing(self):
        # E(b)：資料到 2027/01 但沒有 ri_2026.csv → 用 build_data.py --issue-file 的標題開 Issue
        title = "需要更新 2026 年 12 月權重表"
        body = "請依下列步驟補上 … pipeline/make_weights.py bls_raw/2026.xlsx"
        s = self.run_script("failure", FAIL_TITLE=title, FAIL_BODY=body, ERRORS="缺少 2026 年 12 月的相對重要性表")
        self.assertEqual(s[0]["title"], title)
        self.assertIn("make_weights.py", s[0]["body"])
        self.assertIn("缺少 2026 年 12 月", s[0]["body"])
        # 隔天排程還沒補上、錯誤相同：不留言（使用者 2026-12 決定）
        for run in (2, 3):
            s = self.run_script("failure", FAIL_TITLE=title, FAIL_BODY=body, ERRORS="缺少 2026 年 12 月的相對重要性表",
                                RUN_URL=f"https://example.invalid/run/{run}")
        self.assertEqual((len(s), len(s[0]["comments"])), (1, 0))
        # 補上權重表後重跑成功：關閉
        s = self.run_script("success")
        self.assertEqual(s[0]["state"], "closed")

    def test_notice(self):
        # 補值通知：網站照常更新（success），開 Issue；內容相同不留言、多了月份才留言；不會被自動關閉
        title = "CPI 補值需要確認：家事服務"
        s = self.run_script("success", NOTICE_TITLE=title, NOTICE_BODY="- **家事服務**：2026-11")
        self.assertEqual([(i["title"], i["state"]) for i in s], [(title, "open")])
        s = self.run_script("success", NOTICE_TITLE=title, NOTICE_BODY="- **家事服務**：2026-11")
        self.assertEqual((len(s), len(s[0]["comments"]), s[0]["state"]), (1, 0, "open"))
        s = self.run_script("success", NOTICE_TITLE=title, NOTICE_BODY="- **家事服務**：2026-11、2026-12")
        self.assertEqual((len(s), len(s[0]["comments"]), s[0]["state"]), (1, 1, "open"))

    def test_success_leaves_other_issues(self):
        # 成功時只關閉失敗的 Issue，其他 Issue（例如使用者自己開的）不動
        with open(self.db, "w", encoding="utf-8") as f:
            json.dump({"issues": [{"number": 1, "title": "網站建議", "state": "open", "body": "", "comments": []}]}, f)
        s = self.run_script("success")
        self.assertEqual(s[0]["state"], "open")


if __name__ == "__main__":
    unittest.main()
