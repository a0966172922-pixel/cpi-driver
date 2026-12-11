// CPI Driver 網頁端計算
// 貢獻度、季調差異都已在 Python（pipeline/tree.py）算好並驗證；這裡只做顯示用的加總、漲幅與格式。
// 沒有數字的月份一律是 null：任何函式遇到 null 都回傳 null，不會產生 NaN。

const ok = v => v !== null && v !== undefined && Number.isFinite(v);

// 單一指數序列的變動率（%）；lag = 1（月增率）或 12（年增率）
function pctChange(series, t, lag) {
  if (!series || t - lag < 0) return null;
  const a = series[t], b = series[t - lag];
  return ok(a) && ok(b) && b !== 0 ? (a / b - 1) * 100 : null;
}

// 年化漲幅（%）：(本月 ÷ k 個月前)^(12/k) − 1
function annualized(series, t, k) {
  if (!series || t - k < 0) return null;
  const a = series[t], b = series[t - k];
  return ok(a) && ok(b) && b !== 0 ? (Math.pow(a / b, 12 / k) - 1) * 100 : null;
}

// 多個序列在 t 月的合計；任一個沒有數字就回傳 null（不把缺值當 0）
function sumAt(arrays, t) {
  let s = 0;
  for (const a of arrays) {
    const v = a ? a[t] : null;
    if (!ok(v)) return null;
    s += v;
  }
  return s;
}

// 正負號：+、−（U+2212）、±
function signed(v, d) {
  if (!ok(v)) return "—";
  const r = Number(Math.abs(v).toFixed(d));
  return (r === 0 ? "±" : v > 0 ? "+" : "−") + Math.abs(v).toFixed(d);
}

// 貢獻度的小數位數：依大小自動 2–4 位，讓很小的貢獻不會顯示成 0；忽略 null
function decFor(vals) {
  const a = vals.filter(ok).map(Math.abs);
  if (!a.length) return 2;
  const m = Math.max(...a);
  let d = m >= 0.1 ? 2 : m >= 0.01 ? 3 : 4;
  const pos = a.filter(v => v > 0);
  const smallest = pos.length ? Math.min(...pos) : Infinity;
  if (d < 4 && smallest < 0.5 * Math.pow(10, -d)) d++;
  return d;
}

// 不加正號的數字（頭條、刻度）：負號用 −（U+2212）
function plain(v, d) {
  if (!ok(v)) return "—";
  const s = v.toFixed(d);
  return Number(s) === 0 ? Math.abs(v).toFixed(d) : s.replace("-", "−");
}

// 權重：≥1% 顯示 1 位、<1% 顯示 2 位
const fmtWeight = w => ok(w) ? `${w.toFixed(Math.abs(w) < 1 ? 2 : 1)}%` : "—";

// t 月年增率用到的前一年 12 月（t 本身是 12 月時是去年 12 月）：回傳月份索引
function decemberBefore(months, t) {
  const m = +months[t].slice(5);
  return t - (m === 12 ? 12 : m);
}

// 這個項目在 t 月的數字有沒有用到「由上層補值」的月份。
// node.sub = { nsa: [月份], sa: [月份], chain: { nsa: [...], sa: [...] } }（資料檔）
// 年增率看未季調的 t、t−12、中間的 12 月；月增率看 t、t−1（有季調序列看季調，否則看未季調）。
// 回傳 null 或 { label: "由上層反推" | "以上層指數代替", months: [...], kind: "nsa" | "sa" }
function subFlag(node, months, t, mode) {
  if (!node || !node.sub) return null;
  const kind = mode === "yoy" ? "nsa" : (node.sa ? "sa" : "nsa");
  const list = node.sub[kind] || [];
  if (!list.length) return null;
  const idx = mode === "yoy" ? [t, t - 12, decemberBefore(months, t)] : [t, t - 1];
  const hit = [...new Set(idx.filter(i => i >= 0).map(i => months[i]))].filter(m => list.includes(m)).sort();
  if (!hit.length) return null;
  const chain = (node.sub.chain && node.sub.chain[kind]) || [];
  return { label: hit.some(m => chain.includes(m)) ? "以上層指數代替" : "由上層反推", months: hit, kind };
}

// t 月的變動為什麼沒有數字。mode："yoy"、"mom"，或數字 k（k 個月年化）。offNsa = 總指數未季調序列（null = BLS 沒有發布）。
// notes：月份 → 原因（例如 {"2025-10": "2025 年聯邦政府停擺"}）。有數字時回傳 ""。
function gapReason(months, offNsa, t, mode, notes) {
  const lab = i => { const [y, m] = months[i].split("-"); return `${y} 年 ${+m} 月`; };
  const why = i => notes && notes[months[i]] ? `（${notes[months[i]]}）` : "";
  if (!ok(offNsa[t])) return `BLS 未發布 ${lab(t)}資料${why(t)}`;
  const lag = mode === "yoy" ? 12 : mode === "mom" ? 1 : mode;
  const word = mode === "yoy" ? "年增率" : mode === "mom" ? "月增率" : ` ${mode} 個月年化`;
  if (t - lag >= 0 && !ok(offNsa[t - lag])) {
    return `BLS 未發布 ${lab(t - lag)}資料${why(t - lag)}，所以沒有 ${lab(t)}的${word}`;
  }
  return "";
}

if (typeof module !== "undefined") module.exports = { ok, plain, pctChange, annualized, sumAt, signed, decFor, fmtWeight, decemberBefore, subFlag, gapReason };
