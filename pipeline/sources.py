"""
呼叫 BLS Public Data API v2，取得 CPI-U 美國城市平均的未季調（CUUR0000…）與季調（CUSR0000…）指數。

API 規則（CLAUDE.md「三、2、3」）：
- BLS 出錯時 HTTP 仍回 200，錯誤寫在回傳的 status 欄位；每次都檢查，不是 REQUEST_SUCCEEDED 就失敗。
- REQUEST_SUCCEEDED 時 message 也可能有內容：
    「No Data Available for Series … Year: …」→ 該序列那一年整年沒有資料，當成缺月（之後用上層指數代替）；
    其他訊息（例如 Series does not exist）→ 失敗。
- 不重試迴圈：只有網路逾時或連線失敗再試 1 次；key 錯誤、額度用完立刻停止。
- key 只從環境變數讀取、放在 POST body，輸出時最多顯示前 4 碼。

請求次數：每次最多 50 個序列、20 年。一次完整更新約 11 次（見 build_data.py 的輸出），
每天上限 500 次；查最新月份只用 1 次。
"""
import json
import re
import socket
import urllib.error
import urllib.request
from datetime import date

API_URL = "https://api.bls.gov/publicAPI/v2/timeseries/data/"
BATCH = 50
TIMEOUT = 120
NSA, SA = "CUUR0000", "CUSR0000"


class BLSError(RuntimeError):
    pass


def mask(key):
    """API key 只顯示前 4 碼。"""
    return (key[:4] + "…") if key else "（沒有設定）"


def _scrub(text, key):
    return text.replace(key, mask(key)) if key else text


def _post(body, key):
    """送出一次請求；只有逾時或連線失敗時再試 1 次。"""
    data = json.dumps(body).encode()
    req = urllib.request.Request(API_URL, data=data, headers={"Content-Type": "application/json", "User-Agent": "cpi-driver/1.0"})
    last = None
    for attempt in (1, 2):
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            raise BLSError(f"BLS API 回傳 HTTP {e.code}，不重試") from None
        except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError) as e:
            last = e
            if attempt == 1:
                print("::warning::連線 BLS API 逾時或失敗，再試 1 次")
        except json.JSONDecodeError:
            raise BLSError("BLS API 回傳的內容不是 JSON，不重試") from None
    raise BLSError(_scrub(f"連不上 BLS API（已再試 1 次）：{last}", body.get("registrationkey", "")))


def _check_status(payload, key):
    status = payload.get("status", "")
    msgs = [str(m) for m in payload.get("message", []) if m]
    if status == "REQUEST_SUCCEEDED":
        return msgs
    text = _scrub(" / ".join(msgs) or "（沒有說明）", key)
    low = text.lower()
    if "key" in low and ("invalid" in low or "not valid" in low or "expired" in low or "inactive" in low):
        raise BLSError(f"BLS API key 錯誤或失效（目前的 key：{mask(key)}）：{text}\n"
                       "請到 Settings → Secrets and variables → Actions 更新 BLS_API_KEY。")
    if "threshold" in low or "limit" in low or "exceeded" in low:
        raise BLSError(f"BLS API 今天的請求額度已用完：{text}\n額度在美東時間午夜重置，請明天再執行。")
    raise BLSError(f"BLS API 回傳 {status or '未知狀態'}：{text}")


NO_DATA = re.compile(r"No Data Available for Series (\S+) Year: (\d{4})")


def fetch(series_ids, start_year, end_year, key, catalog=False):
    """
    回傳 ({series_id: {"YYYY-MM": float 或 None}}, {series_id: catalog 資料}, 請求次數, 沒有資料的序列年份清單)。
    值為 "-" 的月份記成 None；整個月份沒回傳的就不在 dict 裡。
    """
    if not key:
        raise BLSError("沒有設定 BLS_API_KEY\n"
                       "排程：請到 Settings → Secrets and variables → Actions 新增名為 BLS_API_KEY 的 Secret；"
                       "本機：先執行 export BLS_API_KEY=你的key")
    out, cat, no_data, n_req = {}, {}, [], 0
    ids = list(dict.fromkeys(series_ids))
    for k in range(0, len(ids), BATCH):
        chunk = ids[k:k + BATCH]
        body = {"seriesid": chunk, "startyear": str(start_year), "endyear": str(end_year), "registrationkey": key}
        if catalog:
            body["catalog"] = True
        payload = _post(body, key)
        n_req += 1
        msgs = _check_status(payload, key)
        bad = []
        for m in msgs:
            hit = NO_DATA.search(m)
            if hit and hit.group(1) in chunk:
                no_data.append((hit.group(1), int(hit.group(2))))
            else:
                bad.append(m)
        if bad:
            raise BLSError("BLS API 回傳訊息：\n  " + "\n  ".join(_scrub(m, key) for m in bad[:15]))
        series = (payload.get("Results") or {}).get("series") or []
        got = {s.get("seriesID") for s in series}
        if got != set(chunk):
            raise BLSError(f"BLS API 回傳的序列和要求的不一致：少了 {sorted(set(chunk) - got)[:10]}")
        for s in series:
            vals = {}
            for d in s.get("data", []):
                p = d.get("period", "")
                if not re.fullmatch(r"M(0[1-9]|1[0-2])", p):
                    continue                                   # M13 是年平均
                v = d.get("value", "").replace(",", "").strip()
                try:
                    vals[f"{d['year']}-{p[1:]}"] = float(v)
                except ValueError:
                    vals[f"{d['year']}-{p[1:]}"] = None         # "-"：BLS 沒有這個月的資料
            out[s["seriesID"]] = vals
            if catalog and s.get("catalog"):
                cat[s["seriesID"]] = s["catalog"]
    return out, cat, n_req, no_data


def latest_month(key):
    """用 1 次請求查總指數（未季調）的最新月份，回傳 "YYYY-MM"。"""
    y = date.today().year
    vals, _, _, _ = fetch([NSA + "SA0"], y - 1, y, key)
    months = [m for m, v in vals.get(NSA + "SA0", {}).items() if v is not None]
    if not months:
        raise BLSError("BLS API 沒有回傳總指數的資料")
    return max(months)
