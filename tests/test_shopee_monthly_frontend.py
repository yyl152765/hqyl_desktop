"""Unified monthly invoice UI contracts; no store browsers or business files."""
from pathlib import Path
import shutil
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]


class ShopeeMonthlyFrontendTests(unittest.TestCase):
    def run_node(self, script, source):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js unavailable")
        result = subprocess.run(
            [node, "-e", script, str(ROOT / source)],
            capture_output=True, text=True, encoding="utf-8", timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_country_scope_delivery_and_late_account_response(self):
        self.run_node(r"""
const fs = require('fs'), vm = require('vm'), assert = require('assert');
const elements = new Map();
function element() {
  return { value: '', checked: false, textContent: '', className: '', disabled: false,
    hidden: false, listeners: {}, childNodes: [],
    addEventListener(name, fn) { this.listeners[name] = fn; },
    appendChild(child) { this.childNodes.push(child); },
    replaceChildren() { this.childNodes = []; }
  };
}
const e = id => { if (!elements.has(id)) elements.set(id, element()); return elements.get(id); };
const flush = () => new Promise(resolve => setTimeout(resolve, 0));
const fire = (id, name = 'click') => e(id).listeners[name]({ preventDefault() {} });
const tick = async (id, checked) => { e(id).checked = checked; fire(id, 'change'); await flush(); };
global.document = { createElement: element };
let page, account = 'one', starts = [], previews = [], rebuilds = [], retries = [], paths = [];
let deferredPreview, deferredBuild, excludedCount = 0, selectionNotice = "";
const sample = {
  profile: 'one-profile', manifest_path: 'D:/old/manifest.json', run_id: 'old',
  month: '2026-10', months: ['2026-10'], countries: ['VN'], max_workers: 5,
  store_count: 1, task_count: 1, completed_count: 1, file_count: 2,
  income_report_count: 1, master_invoice_count: 1, tax_invoice_count: 0,
  status: 'complete', is_complete: true, can_retry: false, can_supplement: false,
  can_build_delivery: true, delivery_dir: 'D:/old/财务交付', delivery_status: 'failed',
  delivery_error: '目标被占用', output_dir: 'D:/old',
  stores: [{ country: 'VN', store_id: 'v1', store_name: '运营-SP越南005', month: '2026-10',
    status: 'success', income_report_count: 1, master_invoice_count: 1, tax_invoice_count: 0,
    evidence: { tax_invoice_policy: 'not_applicable' },
    store_output_dir: 'D:/old/invoices/attempt_1', delivery_dir: 'D:/old/财务交付/2026-10/越南' }]
};
global.HQYL = {
  $: e, activeAccount: () => ({ id: account }), boot: value => { page = value; },
  showToast() {}, openAccountDialog() { throw new Error('unexpected account prompt'); },
  startTask: async fn => { await fn(); },
  api: () => ({
    get_shopee_id_monthly_invoice_info: async () => ({ ok: true, default_month: '2026-10',
      output_dir: 'D:/selected', client_path: 'C:/ziniao', webdriver_path: 'C:/driver', profile: account + '-profile' }),
    preview_shopee_id_monthly_invoice_stores: async p => {
      previews.push(p); if (deferredPreview) return new Promise(r => { deferredPreview = r; });
      return { ok: true, stores: [{ store_id: 'v1', store_name: '越南005' }], issues: [], excluded_count: excludedCount, selection_notice: selectionNotice };
    },
    save_scoped_output_dirs: async () => ({ ok: true }),
    start_shopee_id_monthly_invoice: async p => { starts.push(p); return { ok: true, context: { account_id: account, profile: account + '-profile' } }; },
    retry_shopee_id_monthly_invoice: async p => { retries.push(p); return { ok: true, context: { account_id: account, profile: account + '-profile' } }; },
    build_shopee_monthly_delivery: async p => {
      rebuilds.push(p); if (deferredBuild) return new Promise(r => { deferredBuild = r; });
      return { ok: true, result: { ...sample, delivery_status: 'success', delivery_error: '' } };
    },
    open_path: async path => { paths.push(path); return { ok: true }; }
  })
};
vm.runInThisContext(fs.readFileSync(process.argv[1], 'utf8'));
(async () => {
  await page.init();
  assert.equal(page.key, 'shopee_id_monthly_invoice');
  assert.equal(page.title, 'Shopee月度账单与税票下载');
  assert.equal(e('countryID').checked, true);
  assert.equal(e('countryVN').checked, false);
  assert.equal(e('storeScope').value, 'all_selected');
  fire('previewBtn'); await flush();
  assert.deepEqual(previews.at(-1).countries, ['ID']);
  assert.equal(e('previewBox').hidden, false);
  excludedCount = 3;
  selectionNotice = '越南中国卖家中心未纳入已验证的本土流程';
  fire('previewBtn'); await flush();
  assert.match(e('previewBox').textContent, /共匹配 1 家/);
  assert.doesNotMatch(e('previewBox').textContent, /共匹配 4 家/);
  assert.match(e('previewBox').textContent, /另有 3 家店铺未纳入本批/);
  assert.match(e('previewBox').textContent, /越南中国卖家中心/);
  await tick('countryVN', true);
  assert.equal(e('previewBox').hidden, true);
  fire('exportForm', 'submit'); await flush();
  assert.deepEqual(starts.at(-1).countries, ['ID', 'VN']);
  assert.equal(starts.at(-1).store_scope, 'all_selected');
  await tick('countryID', false); await tick('countryVN', false);
  assert.equal(e('startBtn').disabled, true);
  assert.equal(e('previewBtn').disabled, true);
  const count = starts.length;
  fire('exportForm', 'submit'); await flush();
  assert.equal(starts.length, count);
  assert.match(e('startIssues').textContent, /至少选择一个国家/);
  await tick('countryVN', true);
  page.setRunning(true);
  assert.equal(e('countryID').disabled, true);
  assert.equal(e('countryVN').disabled, true);
  page.setRunning(false);

  // A late preview is invalidated by a country revision, even if its request completes.
  deferredPreview = true; fire('previewBtn');
  await tick('countryID', true);
  deferredPreview({ ok: true, stores: [{ store_id: 'v1', store_name: '越南005' }], issues: [] });
  deferredPreview = null; await flush();
  assert.equal(e('previewBox').hidden, true);

  // Restored task countries are independent of the next task form.
  await tick('countryVN', false);
  page.applyResult(sample);
  assert.match(e('batchScope').textContent, /^越南 ·/);
  assert.equal(e('countryID').checked, true);
  assert.equal(e('countryVN').checked, false);
  const row = e('storeResults').childNodes[0];
  assert.equal(row.childNodes.length, 10);
  assert.equal(row.childNodes[0].textContent, '越南');
  assert.equal(row.childNodes[7].textContent, '不适用');
  assert.equal(e('taskBadge').textContent, '财务交付待处理');
  assert.match(e('deliveryMessage').textContent, /无需重新下载/);
  assert.equal(e('buildDeliveryBtn').disabled, false);
  fire('openDeliveryBtn'); fire('openDirectoryBtn');
  await flush();
  assert.deepEqual(paths, ['D:/old/财务交付', 'D:/old']);
  fire('buildDeliveryBtn'); await flush();
  assert.deepEqual(rebuilds[0], { account_id: 'one', manifest_path: 'D:/old/manifest.json' });
  assert.equal(starts.length, count);
  assert.equal(retries.length, 0);
  assert.equal(e('taskBadge').textContent, '已完成');

  // A logical income group may retain two books and their original ZIP.
  page.applyResult({ ...sample, file_count: 2,
    output_files: ['D:/old/main.xlsx', 'D:/old/xi.xlsx', 'D:/old/income.zip', 'D:/old/master.pdf', 'D:/old/main.xlsx'],
    stores: [{ ...sample.stores[0], files: [{ invoice_type: 'income_report',
      income_components: [{ component: 'main' }, { component: 'shopee_xi' }] }] }] });
  assert.equal(e('recordCount').textContent, '4');
  assert.equal(e('recordLabel').textContent, '已保存原件');
  assert.match(e('invoiceBreakdown').textContent, /收入报表 1 组/);
  assert.equal(e('storeResults').childNodes[0].childNodes[4].textContent, '1 组（双本）');
  assert.match(e('storeResults').childNodes[0].childNodes[9].textContent, /普通收入与 ShopeeXI 两本/);
  assert.match(e('storeResults').childNodes[0].childNodes[9].textContent, /财务交付合成一份 Excel/);
  page.applyResult({ ...sample, output_files: [] });
  assert.equal(e('recordCount').textContent, '0');
  page.applyResult(sample);
  assert.equal(e('recordCount').textContent, '2');
  assert.equal(e('storeResults').childNodes[0].childNodes[4].textContent, '1 份');

  // Only finished real batches can report pending delivery as incomplete.
  page.applyResult({ ...sample, delivery_status: 'pending', delivery_error: '' });
  assert.equal(e('taskBadge').textContent, '财务交付待处理');
  assert.match(e('deliveryMessage').textContent, /无需重新下载/);
  for (const status of ['pending', 'running']) {
    e('taskBadge').textContent = '运行中';
    page.applyResult({ ...sample, status, is_complete: false, delivery_status: 'pending' });
    assert.equal(e('taskBadge').textContent, '运行中');
    assert.doesNotMatch(e('deliveryMessage').textContent, /无需重新下载/);
  }

  // Complete copies cannot hide the original missing-tax status.
  page.applyResult({ ...sample, countries: ['ID'], status: 'complete_with_unavailable',
    is_complete: false, execution_complete: true, can_supplement: true,
    delivery_status: 'partial', delivery_error: '第 1 行平台未提供 Tax Invoice', unavailable_count: 1 });
  assert.equal(e('taskBadge').textContent, '财务交付待处理');
  assert.equal(e('supplementBtn').disabled, false);
  assert.match(e('deliveryMessage').textContent, /平台未提供的税票需点击“补查税票”/);
  assert.match(e('deliveryMessage').textContent, /已有原件的交付文件可本地重新生成/);
  assert.doesNotMatch(e('deliveryMessage').textContent, /无需重新下载/);
  page.applyResult({ ...sample, countries: ['ID'], status: 'complete_with_unavailable',
    is_complete: false, execution_complete: true, can_supplement: true,
    delivery_status: 'success', delivery_error: '', unavailable_count: 1 });
  assert.equal(e('taskBadge').textContent, '已完成，可补查税票');
  fire('supplementBtn'); await flush();
  assert.deepEqual(Object.keys(retries[0]).sort(), ['account_id','client_path','manifest_path','retry_mode','webdriver_path']);
  assert.equal(retries[0].manifest_path, sample.manifest_path);

  page.applyResult(sample); deferredBuild = true; fire('buildDeliveryBtn');
  account = 'two'; page.onAccountsChanged(); await flush();
  deferredBuild({ ok: true, result: { ...sample, delivery_status: 'success' } });
  deferredBuild = null; await flush();
  assert.equal(e('storeResults').childNodes.length, 0);
  assert.equal(e('buildDeliveryBtn').disabled, true);
  assert.equal(e('openDeliveryBtn').disabled, true);

  page.applyResult({ ...sample, profile: 'two-profile', preview: true });
  assert.equal(e('taskBadge').textContent, '界面演示');
  assert.equal(e('buildDeliveryBtn').disabled, true);
  assert.equal(e('openDeliveryBtn').disabled, true);
})().catch(error => { console.error(error); process.exitCode = 1; });
""", "frontend/assets/pages/shopee-id-monthly-invoice.js")

    def test_preview_api_has_no_real_download_or_delivery_claim(self):
        self.run_node(r"""
const fs = require('fs'), vm = require('vm'), assert = require('assert');
global.document = { currentScript: null };
global.window = { localStorage: { getItem() { return null; } }, location: { href: 'http://localhost/' } };
global.location = { search: '?preview=1&account=ziniao' };
// Expose the existing preview factory without booting unrelated sidebar/dialog code.
const source = fs.readFileSync(process.argv[1], 'utf8').replace(/\r\n/g, '\n');
vm.runInThisContext(source.replace('    $,\n    api,', '    $,\n    createPreviewApi,\n    api,'));
(async () => {
  const api = HQYL.createPreviewApi();
  const payload = { store_scope: 'all_selected', countries: ['ID', 'VN'], months: ['2026-09', '2026-10'] };
  const preview = await api.preview_shopee_id_monthly_invoice_stores(payload);
  assert.deepEqual([...new Set(preview.stores.map(s => s.country))], ['ID', 'VN']);
  const task = await api.start_shopee_id_monthly_invoice(payload);
  assert.equal(task.result.task_count, 8);
  assert.equal(task.result.preview, true);
  assert.equal(task.result.is_complete, false);
  assert.equal(task.result.can_build_delivery, false);
  assert.equal(task.result.delivery_dir, '');
  assert.match(task.result.completion_message, /未下载或生成真实文件/);
  assert.equal(task.result.stores.find(s => s.country === 'VN').evidence.tax_invoice_policy, 'not_applicable');
  const delivery = await api.build_shopee_monthly_delivery({});
  assert.equal(delivery.ok, false);
  assert.match(delivery.error, /界面演示/);
})().catch(error => { console.error(error); process.exitCode = 1; });
""", "frontend/assets/common.js")


if __name__ == "__main__":
    unittest.main()
