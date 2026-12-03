"""Behavior checks for monthly scope, catalog races and safe failure retries."""
from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class MonthlyWithdrawalFrontendTests(unittest.TestCase):
    def test_month_scope_catalog_retry_and_evidence_behavior(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js is required")
        script = r'''
const fs = require("node:fs");
const vm = require("node:vm");
const assert = require("node:assert/strict");
const elements = new Map();
function element(id = "") {
  if (id && elements.has(id)) return elements.get(id);
  const item = { value: "", children: [], options: [], listeners: {}, disabled: false, checked: false,
    classList: { toggle() {} },
    appendChild(child) { this.children.push(child); this.options.push(child); },
    addEventListener(type, fn) { this.listeners[type] = fn; },
  };
  Object.defineProperty(item, "textContent", { get() { return this.text || ""; }, set(value) { this.text = value; this.children = []; this.options = []; } });
  if (id) elements.set(id, item);
  return item;
}
let page;
let account = { id: "account-a", username: "fixture", extra: {} };
let request;
let opened;
let pendingCatalog;
const toasts = [];
const info = { ok: true, countries: ["PH", "MY", "TH", "VN"].map(code => ({ code })), default_month: "2026-11",
  operator_names: ["操作人甲"], default_dingtalk_operator_name: "操作人甲", dingtalk_configured: true };
const api = {
  get_lazada_withdrawal_statistics_info: async () => info,
  get_lazada_withdrawal_catalog: () => new Promise(resolve => { pendingCatalog = resolve; }),
  start_lazada_withdrawal_statistics: async (value) => { request = value; return { ok: true }; },
  open_path: async (path) => { opened = path; return { ok: true }; },
};
const context = { URL, Date, document: { createElement: () => element() }, HQYL: {
  $: element, boot: value => { page = value; }, api: () => api,
  activeAccount: () => account, startTask: async start => start(), appendLog() {}, showToast: text => toasts.push(text),
} };
vm.runInNewContext(fs.readFileSync(process.argv[2], "utf8"), context);
const submit = () => element("lazadaWithdrawalForm").listeners.submit({ preventDefault() {} });
(async () => {
  await page.init({ settings: {} });
  assert.equal(page.key, "lazada_withdrawal_statistics");
  assert.equal(page.title, "Lazada跨境店铺提现统计");
  assert.equal(element("lazadaMonth").value, "2026-11");
  assert.equal(element("lazadaPeriod").textContent, "2026-11-01 至 2026-11-30");
  assert.equal(element("lazadaStores").disabled, true);
  element("lazadaStores").value = "stale manual names";
  await submit();
  assert.deepEqual(Array.from(request.countries), ["PH", "MY", "TH", "VN"]);
  assert.equal(request.store_scope, "all_crossborder");
  assert.equal(request.store_names, "");
  assert.equal(request.month, "2026-11");
  assert.equal("start_date" in request, false);
  assert.equal("dingtalk_app_secret" in request, false);

  // Full year/month math, including leap February.
  element("lazadaMonth").value = "2024-02";
  element("lazadaMonth").listeners.change();
  assert.equal(element("lazadaPeriod").textContent, "2024-02-01 至 2024-02-29");

  // A response belonging to the previous scope cannot become the displayed list.
  const stale = element("lazadaRefreshCatalogBtn").listeners.click();
  element("lazadaCountryVN").checked = false;
  element("lazadaCountryVN").listeners.change();
  pendingCatalog({ ok: true, stores: [{ store_name: "stale", country: "VN" }], pending: [] });
  await stale;
  assert.equal(element("lazadaCatalogBody").children.length, 0);
  const fresh = element("lazadaRefreshCatalogBtn").listeners.click();
  pendingCatalog({ ok: true, stores: [{ store_id: "s-ph", store_name: "<b>literal name</b>", country: "PH" }], pending: [{ store_name: "主账号", reason: "站点不明" }], counts: { PH: 1, MY: 0, TH: 0 } });
  await fresh;
  assert.match(element("lazadaCatalogStatus").textContent, /待核对 1/);
  assert.equal(element("lazadaPendingDetails").hidden, false);
  assert.equal(element("lazadaCatalogBody").children[0].children[0].textContent, "<b>literal name</b>");
  assert.equal(element("skuCount").textContent, "1");
  page.onAccountsChanged();
  assert.equal(element("lazadaCatalogBody").children.length, 0);

  // Completed means written, not merely collected. Retry retains original month and IDs.
  page.onTaskUpdate({ context: { account_id: "account-a", month: "2026-11" } });
  page.applyResult({ stores: [
    { country: "PH", store_id: "done", store_name: "已登记店", status: "success", sheet_write_status: "written", amount: "100.00", usd_total: "2.00" },
    { country: "VN", store_id: "retry-vn", store_name: "待登记店", status: "success", sheet_write_status: "write_failed", amount: "250000", usd_total: "10.00", evidence_dir: "C:/fixture/screenshots", evidence_url: "https://alidocs.dingtalk.com/i/nodes/fixture" },
    { country: "MY", store_id: "retry-my", store_name: "失败店", status: "failed", evidence_url: "https://untrusted.invalid/fixture" },
  ] });
  assert.equal(element("recordCount").textContent, "1");
  assert.match(element("failedCount").textContent, /未完成 2/);
  const rows = element("lazadaResultBody").children;
  assert.equal(rows[1].children[2].textContent, "250000 VND");
  assert.equal(rows[1].children[4].textContent, "登记失败，待补跑");
  assert.equal(rows[2].children[5].textContent, "未生成");
  assert.equal(rows[1].children[5].children[1].rel, "noopener noreferrer");
  await rows[1].children[5].children[0].listeners.click();
  assert.equal(opened, "C:/fixture/screenshots");
  assert.equal(element("lazadaRetryFailedBtn").disabled, false);
  account = { ...account, id: "account-b" };
  const before = request;
  await element("lazadaRetryFailedBtn").listeners.click();
  assert.equal(request, before);
  assert.match(toasts.at(-1), /原批次/);
  account = { ...account, id: "account-a" };
  await element("lazadaRetryFailedBtn").listeners.click();
  assert.equal(request.month, "2026-11");
  assert.equal(request.store_scope, "selected");
  assert.deepEqual(Array.from(request.countries), ["MY", "VN"]);
  assert.deepEqual(Array.from(request.store_ids), ["retry-vn", "retry-my"]);
  assert.equal(request.store_names, "待登记店\n失败店");

  // Editing a retry list discards pinned IDs instead of silently ignoring edits.
  element("lazadaStores").value = "新指定店铺";
  element("lazadaStores").listeners.input();
  await submit();
  assert.deepEqual(Array.from(request.store_ids), []);
  assert.equal(request.store_names, "新指定店铺");
  page.setRunning(true);
  ["lazadaMonth", "lazadaStoreScope", "lazadaDingtalkOperator", "lazadaCountryPH", "lazadaCountryMY", "lazadaCountryTH", "lazadaCountryVN", "lazadaRefreshCatalogBtn", "lazadaStores", "lazadaRetryFailedBtn"].forEach(id => assert.equal(element(id).disabled, true, id));
  page.setRunning(false);
  assert.equal(element("lazadaStores").disabled, false);
  page.applyResult({ preview: true, stores: [{ country: "PH", store_name: "示例", status: "preview" }] });
  assert.equal(element("lazadaRetryFailedBtn").disabled, true);
  assert.equal(element("recordCount").textContent, "0");

  // Reopening a running task restores its actual scope without unlocking controls.
  elements.clear(); request = null; account = { id: "account-a", username: "fixture", extra: {} };
  vm.runInNewContext(fs.readFileSync(process.argv[2], "utf8"), context);
  await page.init({ settings: {} });
  page.onTaskUpdate({ status: "running", context: { account_id: "account-b", month: "2026-09", countries: ["MY", "VN"] } });
  assert.equal(element("lazadaMonth").value, "2026-09");
  assert.equal(element("lazadaPeriod").textContent, "2026-09-01 至 2026-09-30");
  assert.equal(element("lazadaCountryMY").checked, true);
  assert.equal(element("lazadaCountryVN").checked, true);
  assert.equal(element("lazadaCountryPH").checked, false);
  assert.equal(element("lazadaCountryTH").checked, false);
  ["lazadaMonth", "lazadaCountryMY", "lazadaRefreshCatalogBtn", "lazadaRetryFailedBtn"].forEach(id => assert.equal(element(id).disabled, true, id));
  assert.equal(account.id, "account-a");

  // Completed results from a bridge without task.context restore the same scope.
  page.onTaskUpdate({ status: "success", result: { month: "2026-08", account_id: "account-b", countries: ["PH"],
    stores: [{ store_id: "123", store_name: "补跑合成店", country: "PH", status: "failed" }],
    pending: [{ store_name: "<b>待核对合成店</b>", reason: "站点尚未确认" }] } });
  page.setRunning(false);
  assert.equal(element("lazadaMonth").value, "2026-08");
  assert.equal(element("lazadaCountryPH").checked, true);
  assert.equal(element("lazadaCountryVN").checked, false);
  assert.equal(element("lazadaPendingDetails").hidden, false);
  assert.equal(element("lazadaPendingList").children[0].textContent, "<b>待核对合成店</b>：站点尚未确认");
  assert.match(element("failedCount").textContent, /待核对 1/);
  assert.match(element("lazadaCatalogStatus").textContent, /本批次名单/);
  await element("lazadaRetryFailedBtn").listeners.click();
  assert.equal(request, null);
  account = { ...account, id: "account-b" };
  await element("lazadaRetryFailedBtn").listeners.click();
  assert.equal(request.month, "2026-08");
  assert.deepEqual(Array.from(request.countries), ["PH"]);
  assert.deepEqual(Array.from(request.store_ids), ["123"]);

  // A delayed catalog preview cannot replace the completed batch's pending list.
  const delayedPreview = element("lazadaRefreshCatalogBtn").listeners.click();
  page.applyResult({ month: "2026-08", account_id: "account-b", countries: ["PH"], stores: [], pending: [] });
  pendingCatalog({ ok: true, stores: [], pending: [{ store_name: "过期项", reason: "旧预览" }] });
  await delayedPreview;
  assert.equal(element("lazadaPendingList").children.length, 0);
  assert.equal(element("lazadaPendingDetails").hidden, true);

  // A verified VND-only result has no invented USD; unresolved legacy rows are
  // visible even when the browser catalog itself has no pending candidates.
  page.applyResult({ stores: [
    { country: "VN", store_id: "vnd-done", store_name: "越南合成店", status: "success", sheet_write_status: "written", amount: "250000", usd_total: "", message: "按越南盾 VND 登记，美元实付未确认" },
    { country: "VN", store_id: "vn-unavailable", store_name: "越南受限店", status: "page_unavailable", balance_page_unavailable: true, message: "平台未开放" }
  ], pending: [], legacy_unbound_rows: [
    { country: "TH", sheet_id: "legacy", row_number: 2, store_name: "旧负责人合成店", reason: "店铺身份需核对" }
  ] });
  assert.equal(element("recordCount").textContent, "1");
  assert.equal(element("lazadaResultBody").children[0].children[2].textContent, "250000 VND");
  assert.equal(element("lazadaResultBody").children[0].children[3].textContent, "—");
  assert.match(element("failedCount").textContent, /目录待核对 0 \/ 旧表待核对 1 行 \/ My Balance 未开放 1/);
  assert.equal(element("lazadaPendingDetails").hidden, false);
  assert.equal(element("lazadaPendingList").children[0].textContent, "旧表第 2 行 · 旧负责人合成店：店铺身份需核对");
  assert.match(element("lazadaCatalogStatus").textContent, /目录待核对 0；旧表待核对 1 行/);
  assert.doesNotMatch(element("lazadaResultBody").children[1].children[7].textContent, /收入账单仅归档/);
})().catch(error => { console.error(error); process.exitCode = 1; });
'''
        with tempfile.TemporaryDirectory() as directory:
            harness = Path(directory) / "withdrawal-monthly.cjs"
            harness.write_text(script, encoding="utf-8")
            result = subprocess.run([node, str(harness), str(ROOT / "frontend/assets/pages/lazada-withdrawal-statistics.js")], capture_output=True, text=True, encoding="utf-8", errors="replace")
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
