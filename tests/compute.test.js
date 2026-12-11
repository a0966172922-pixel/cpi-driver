// site/compute.js 的測試：node tests/compute.test.js
// 重點是沒有數字的月份（null）不會產生 NaN，也不會被當成 0。
const assert = require("assert");
const C = require("../site/compute.js");

const months = ["2025-08", "2025-09", "2025-10", "2025-11", "2025-12", "2026-01"];
const idx = [100, 101, null, 103, 104, 105];

// 漲幅與年化
assert.strictEqual(C.pctChange(idx, 1, 1).toFixed(4), "1.0000");
assert.strictEqual(C.pctChange(idx, 2, 1), null);       // 本月沒有數字
assert.strictEqual(C.pctChange(idx, 3, 1), null);       // 上月沒有數字
assert.strictEqual(C.pctChange(idx, 0, 12), null);      // 期間不夠
assert.strictEqual(C.annualized(idx, 5, 3), null);      // 3 個月前沒有數字
assert.strictEqual(C.annualized(idx, 4, 3).toFixed(4), (Math.pow(104 / 101, 4) * 100 - 100).toFixed(4));

// 加總：任一項是 null 就是 null
assert.strictEqual(C.sumAt([[1], [2]], 0), 3);
assert.strictEqual(C.sumAt([[1], [null]], 0), null);
assert.strictEqual(C.sumAt([[1], [undefined]], 0), null);

// 格式
assert.strictEqual(C.signed(0.123, 2), "+0.12");
assert.strictEqual(C.signed(-0.123, 2), "−0.12");
assert.strictEqual(C.signed(-0.0001, 2), "±0.00");
assert.strictEqual(C.signed(null, 2), "—");
assert.strictEqual(C.signed(NaN, 2), "—");
assert.strictEqual(C.plain(-0.08, 2), "−0.08");
assert.strictEqual(C.plain(-0.001, 2), "0.00");
assert.strictEqual(C.plain(null, 2), "—");
assert.strictEqual(C.decFor([null, NaN]), 2);
assert.strictEqual(C.decFor([0.5, null]), 2);
assert.strictEqual(C.decFor([0.05]), 3);
assert.strictEqual(C.decFor([0.5, 0.001]), 3);          // 很小的貢獻多給 1 位（同 PCE 版）
assert.strictEqual(C.fmtWeight(12.34), "12.3%");
assert.strictEqual(C.fmtWeight(0.345), "0.34%");
assert.strictEqual(C.fmtWeight(null), "—");

// 年增率用到的 12 月
const ms = ["2025-11", "2025-12", "2026-01", "2026-02"];
assert.strictEqual(C.decemberBefore(ms, 3), 1);
assert.strictEqual(C.decemberBefore(ms, 1), -11);        // 12 月本身：前一年 12 月

// 補值標示
const node = { sa: true, sub: { nsa: ["2025-09"], sa: ["2025-11"], chain: { nsa: [], sa: ["2025-11"] } } };
assert.strictEqual(C.subFlag(node, months, 3, "mom").label, "以上層指數代替");
assert.strictEqual(C.subFlag(node, months, 4, "mom").months[0], "2025-11");   // 12 月的月增率用到 11 月
assert.strictEqual(C.subFlag(node, months, 5, "mom"), null);
assert.strictEqual(C.subFlag({ sa: false, sub: { nsa: ["2025-11"], sa: [] } }, months, 4, "mom").label, "由上層反推");
assert.strictEqual(C.subFlag({ sa: true, sub: { nsa: ["2025-09"], sa: [] } }, months, 1, "yoy").label, "由上層反推");
assert.strictEqual(C.subFlag({}, months, 1, "mom"), null);

// 沒有數字的原因
const notes = { "2025-10": "2025 年聯邦政府停擺" };
assert.strictEqual(C.gapReason(months, idx, 2, "mom", notes), "BLS 未發布 2025 年 10 月資料（2025 年聯邦政府停擺）");
assert.strictEqual(C.gapReason(months, idx, 3, "mom", notes), "BLS 未發布 2025 年 10 月資料（2025 年聯邦政府停擺），所以沒有 2025 年 11 月的月增率");
assert.strictEqual(C.gapReason(months, idx, 4, "mom", notes), "");
// 年化（k 個月前沒有數字）
assert.strictEqual(C.gapReason(months, idx, 5, 3, notes), "BLS 未發布 2025 年 10 月資料（2025 年聯邦政府停擺），所以沒有 2026 年 1 月的 3 個月年化");
assert.strictEqual(C.gapReason(months, idx, 4, 6, notes), "");   // 6 個月前在資料開始之前：不是缺資料

console.log("compute.js 測試通過");
