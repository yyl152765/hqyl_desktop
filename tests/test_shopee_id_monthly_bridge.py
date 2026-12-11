from __future__ import annotations

import ast
import json
from datetime import date
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from backend import app_bridge
from backend.app_bridge import AppBridge
from backend.config_store import AppSettings, BoundAccount
from backend.core.ziniao_browser import account_profile
from backend.output_paths import directory_scope_key
from backend.services.shopee_id_monthly_invoice import load_batch
from launcher.main import resolve_entry_html


ROOT = Path(__file__).resolve().parents[1]


class ShopeeIdMonthlyBridgeTests(TestCase):
    def setUp(self) -> None:
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.account = BoundAccount(
            "ziniao-1",
            "ziniao",
            "测试公司",
            "operator",
            "private-secret-pwd",
            {"company": "测试公司"},
        )
        self.other = BoundAccount(
            "ziniao-2",
            "ziniao",
            "其他公司",
            "other-user",
            "other-secret-pwd",
            {"company": "其他公司"},
        )
        self.settings = AppSettings(
            output_dir=str(self.root / "global-output"),
            accounts=[self.account, self.other],
            active_account_ids={"ziniao": self.account.id},
        )
        self.saved_updates: list[dict] = []

        def save_config(updates: dict):
            self.saved_updates.append(updates)
            if "tool_output_dirs" in updates:
                self.settings.tool_output_dirs.update(updates["tool_output_dirs"])
            return self.settings

        self.config = SimpleNamespace(
            local_data_dir=self.root,
            load=lambda: self.settings,
            save=save_config,
        )
        with patch.object(app_bridge, "ConfigStore", return_value=self.config):
            self.bridge = AppBridge()
        self.bridge.tasks = Mock()
        self.bridge.tasks.start.return_value = {"ok": True, "id": "task-invoice-1"}

        self.profile = account_profile(self.bridge._payload_with_account({}, "ziniao"))
        self.browser = Mock(profile=self.profile)
        self.browser.list_stores.return_value = [
            {"store_id": "101", "store_name": "运营甲-SP印尼046-本土", "platform_name": "Shopee"},
            {"store_id": "102", "store_name": "运营乙-SP印尼047-本土", "platform_name": "Shopee"},
        ]
        factory_patch = patch.object(app_bridge, "ZiniaoBrowser")
        self.factory = factory_patch.start()
        self.factory.return_value.__enter__.return_value = self.browser
        self.addCleanup(factory_patch.stop)

        paths_patch = patch.object(
            app_bridge,
            "ziniao_runtime_paths",
            return_value={"client_path": "C:/ziniao/ziniao.exe", "webdriver_path": "C:/ziniao/drivers"},
        )
        paths_patch.start()
        self.addCleanup(paths_patch.stop)

    def test_countries_round_trip_and_retry_uses_saved_country_scope(self):
        service = app_bridge.shopee_id_monthly_invoice
        self.browser.list_stores.return_value.append(
            {"store_id": "201", "store_name": "测试-SP越南005", "platform_name": "Shopee"})
        request = {"countries": ["ID", "VN"], "store_scope": "all_selected", "month": "2026-10",
                   "output_dir": str(self.root / "monthly")}
        info = self.bridge.get_shopee_id_monthly_invoice_info()
        self.assertEqual(info["default_countries"], ["ID"])
        self.assertEqual({c["code"] for c in info["countries"]}, {"ID", "VN"})
        preview = self.bridge.preview_shopee_id_monthly_invoice_stores(request)
        self.assertEqual(preview["countries"], ["ID", "VN"])
        self.assertEqual([s["country"] for s in preview["stores"]], ["ID", "ID", "VN"])
        self.assertTrue(self.bridge.start_shopee_id_monthly_invoice(request)["ok"])
        runner = self.bridge.tasks.start.call_args.args[1]
        with patch.object(service, "run_batch", return_value={}):
            runner(lambda _: None)
        context = self.bridge.tasks.start.call_args.kwargs["context"]
        record = load_batch(context["manifest_path"])
        self.assertEqual(record["countries"], ["ID", "VN"])
        self.assertEqual([s["country"] for s in record["stores"]], ["ID", "ID", "VN"])
        self.assertEqual(self.browser.list_stores.call_count, 2)
        # Current form options never retarget the countries stored in the batch.
        self.assertTrue(self.bridge.retry_shopee_id_monthly_invoice({**context, "countries": ["VN"]})["ok"])
        self.assertEqual(self.bridge.tasks.start.call_args.kwargs["context"]["countries"], ["ID", "VN"])

    def test_local_finance_delivery_never_starts_browser_and_keeps_account_boundary(self):
        service = app_bridge.shopee_id_monthly_invoice
        path = service.create_batch(self.root / "monthly", self.profile, "2026-10", self.browser.list_stores.return_value)
        def build(_path, record):
            record.update(delivery_status="complete", delivery_dir=str(path.parent / "财务交付"),
                          delivery_files=[], delivery_error="")
        self.factory.reset_mock()
        with patch.object(service, "_build_delivery_in_record", side_effect=build) as builder:
            result = self.bridge.build_shopee_monthly_delivery({"manifest_path": str(path)})
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["result"]["delivery_status"], "complete")
            self.assertEqual(result["result"]["countries"], ["ID"])
            builder.assert_called_once()
            wrong = self.bridge.build_shopee_monthly_delivery({"manifest_path": str(path), "account_id": self.other.id})
            self.assertFalse(wrong["ok"])
            self.assertIn("账号", wrong["error"])
            self.bridge._shopee_id_invoice_active = True
            busy = self.bridge.build_shopee_monthly_delivery({"manifest_path": str(path)})
            self.assertFalse(busy["ok"])
            builder.assert_called_once()
        self.factory.assert_not_called()
        self.bridge.tasks.start.assert_not_called()

    def test_invalid_country_never_starts_task_or_browser(self):
        for countries in ([], ["TH"], "VN"):
            payload = {"countries": countries, "store_scope": "all_selected", "month": "2026-10"}
            self.assertFalse(self.bridge.preview_shopee_id_monthly_invoice_stores(payload)["ok"])
            self.assertFalse(self.bridge.start_shopee_id_monthly_invoice(payload)["ok"])
        self.factory.assert_not_called()
        self.bridge.tasks.start.assert_not_called()

    def test_production_modules_do_not_import_ziniao_cli_or_lazada_matchers(self) -> None:
        for rel in (
            "backend/services/shopee_id_monthly_invoice.py",
            "backend/services/shopee_id_invoice_gateway.py",
            "backend/services/shopee_id_income_report.py",
        ):
            source = (ROOT / rel).read_text(encoding="utf-8")
            tree = ast.parse(source)
            imported = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    imported.update(alias.name for alias in node.names)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    imported.add(node.module)
            self.assertFalse(
                any("ziniao_cli" in mod or "lazada" in mod for mod in imported),
                f"Forbidden import in {rel}: {imported}",
            )

    def test_all_mode_reads_full_bound_catalogue_and_start_uses_fresh_snapshot(self):
        from tests.test_shopee_id_all_stores import catalog
        self.browser.list_stores.return_value = catalog()
        payload = {"account_id": self.account.id, "store_scope": "all_indonesia", "month": "2026-10"}
        preview = self.bridge.preview_shopee_id_monthly_invoice_stores(payload)
        self.assertTrue(preview["ok"], preview)
        self.assertTrue(preview["can_start"])
        self.assertEqual(len(preview["stores"]), 211)
        self.assertEqual(preview["store_scope"], "all_indonesia")
        self.browser.prepare_task.assert_not_called()
        # The catalogue changed since preview; startup must take a new snapshot.
        self.browser.list_stores.return_value = catalog(212)
        start = self.bridge.start_shopee_id_monthly_invoice(payload)
        self.assertTrue(start["ok"], start)
        runner = self.bridge.tasks.start.call_args.args[1]
        context = self.bridge.tasks.start.call_args.kwargs["context"]
        with patch.object(app_bridge.shopee_id_monthly_invoice, "run_batch", return_value={}) as run:
            runner(lambda _: None)
        record = load_batch(context["manifest_path"], self.profile)
        self.assertEqual(record["store_scope"], "all_indonesia")
        self.assertEqual(len(record["stores"]), 212)
        self.assertEqual(self.browser.list_stores.call_count, 2)
        self.assertEqual(run.call_count, 1)
        self.assertEqual(self.factory.call_args.args[0]["username"], self.account.username)

        # Retry must use the saved batch even if the account gains more stores.
        self.browser.list_stores.reset_mock()
        self.browser.list_stores.return_value = catalog(213)
        retry = self.bridge.retry_shopee_id_monthly_invoice(context)
        self.assertTrue(retry["ok"], retry)
        with patch.object(app_bridge.shopee_id_monthly_invoice, "run_batch", return_value={}):
            self.bridge.tasks.start.call_args.args[1](lambda _: None)
        self.browser.list_stores.assert_not_called()
        self.assertEqual(len(load_batch(context["manifest_path"])["stores"]), 212)

    def test_retry_recovers_saved_invoices_without_starting_ziniao(self):
        from tests.test_shopee_id_batch_scheduling import LEGACY_CLOSE_ERROR, invoices_without_tax
        from tests.test_shopee_id_monthly_invoice import FakeInvoiceGateway

        service = app_bridge.shopee_id_monthly_invoice
        store = self.browser.list_stores.return_value[0]
        path = service.create_batch(self.root, self.profile, "2026-01", [store])
        service.run_batch(path, FakeInvoiceGateway(self.profile, {store["store_id"]: invoices_without_tax}))
        record = load_batch(path)
        record.update(status="incomplete", error=LEGACY_CLOSE_ERROR)
        record["stores"][0].update(status="failed", error=LEGACY_CLOSE_ERROR)
        service.write_json(path, record)

        self.assertTrue(self.bridge.retry_shopee_id_monthly_invoice({"manifest_path": str(path)})["ok"])
        result = self.bridge.tasks.start.call_args.args[1](lambda _: None)
        self.assertTrue(result["execution_complete"], result["completion_message"])
        self.assertEqual(result["unavailable_count"], 1)
        self.factory.assert_not_called()

    def test_all_mode_empty_account_stops_before_batch_or_store_export(self):
        self.browser.list_stores.return_value = []
        payload = {"account_id": self.account.id, "store_scope": "all_indonesia", "month": "2026-10"}
        preview = self.bridge.preview_shopee_id_monthly_invoice_stores(payload)
        self.assertFalse(preview["can_start"])
        self.assertTrue(self.bridge.start_shopee_id_monthly_invoice(payload)["ok"])
        with patch.object(app_bridge.shopee_id_monthly_invoice, "create_batch") as create:
            with self.assertRaisesRegex(ValueError, "未找到"):
                self.bridge.tasks.start.call_args.args[1](lambda _: None)
        create.assert_not_called()
        self.browser.open_store.assert_not_called()
        self.assertFalse(self.bridge._shopee_id_invoice_active)

    def test_months_and_concurrency_persist_and_retry_modes_filter_before_browser_start(self):
        payload = {"account_id": self.account.id, "store_scope": "all_indonesia",
                   "months": ["2026-06", "2026-01"], "max_workers": 3}
        started = self.bridge.start_shopee_id_monthly_invoice(payload)
        self.assertTrue(started["ok"], started)
        runner = self.bridge.tasks.start.call_args.args[1]
        context = self.bridge.tasks.start.call_args.kwargs["context"]
        with patch.object(app_bridge.shopee_id_monthly_invoice, "run_batch", return_value={}) as run:
            runner(lambda _: None)
        record = load_batch(context["manifest_path"])
        self.assertEqual(record["months"], ["2026-01", "2026-06"])
        self.assertEqual(record["max_workers"], 3)
        self.assertEqual(len(record["stores"]), 4)
        self.assertTrue(callable(run.call_args.kwargs["gateway_factory"]))
        for store in record["stores"]:
            store["status"] = "unavailable"
        record["status"] = "complete_with_unavailable"
        app_bridge.shopee_id_monthly_invoice.write_json(context["manifest_path"], record)
        self.factory.reset_mock()
        self.bridge.tasks.start.reset_mock()
        rejected = self.bridge.retry_shopee_id_monthly_invoice(context)
        self.assertFalse(rejected["ok"])
        self.bridge.tasks.start.assert_not_called()
        self.factory.assert_not_called()
        supplement = self.bridge.retry_shopee_id_monthly_invoice({**context, "retry_mode": "supplement"})
        self.assertTrue(supplement["ok"], supplement)
        with patch.object(app_bridge.shopee_id_monthly_invoice, "run_batch", return_value={}) as run:
            self.bridge.tasks.start.call_args.args[1](lambda _: None)
        self.assertEqual(run.call_args.kwargs["retry_mode"], "supplement")

    def test_bound_account_shorthand_exclusive_task_and_scoped_output_dir(self) -> None:
        scoped_dir = str(self.root / "shopee-id-invoices")
        self.settings.tool_output_dirs[directory_scope_key("shopee_id_monthly_invoice")] = scoped_dir
        info = self.bridge.get_shopee_id_monthly_invoice_info()
        self.assertTrue(info["ok"], info)
        self.assertEqual(info["output_dir"], scoped_dir)
        self.assertEqual(info["profile"], self.profile)

        result = self.bridge.start_shopee_id_monthly_invoice({
            "account_id": self.account.id,
            "username": "spoofed-user",
            "password": "spoofed-password",
            "company": "spoofed-company",
            "month": "2026-10",
            "store_names": "印尼046\n运营乙-SP印尼047-本土",
            "output_dir": "",
        })
        self.assertTrue(result["ok"], result)
        self.factory.assert_not_called()
        self.assertFalse(self.bridge.start_shopee_id_monthly_invoice({})["ok"])
        self.assertFalse(self.bridge.preview_shopee_id_monthly_invoice_stores({})["ok"])
        runner = self.bridge.tasks.start.call_args.args[1]
        with patch.object(app_bridge.shopee_id_monthly_invoice, "run_batch", return_value={"is_complete": True}):
            runner(lambda _: None)
        self.browser.prepare_task.assert_called_once()
        self.browser.list_stores.assert_called_once()
        self.assertEqual(self.factory.call_args.args[0]["password"], "private-secret-pwd")
        self.assertEqual(self.factory.call_args.args[0]["company"], "测试公司")

        call_kwargs = self.bridge.tasks.start.call_args.kwargs
        self.assertEqual(call_kwargs["tool"], "shopee_id_monthly_invoice")
        self.assertTrue(call_kwargs["exclusive"])
        context = call_kwargs["context"]
        self.assertEqual(set(context), {"manifest_path", "profile", "account_id", "month", "countries"})
        self.assertEqual(context["countries"], ["ID"])
        self.assertEqual(context["account_id"], self.account.id)
        self.assertEqual(context["month"], "2026-10")
        self.assertTrue(Path(context["manifest_path"]).is_relative_to(Path(scoped_dir)))

        manifest_text = Path(context["manifest_path"]).read_text(encoding="utf-8")
        self.assertNotIn("private-secret-pwd", manifest_text)
        self.assertNotIn("private-secret-pwd", json.dumps(context))
        record = load_batch(context["manifest_path"], self.profile)
        self.assertEqual([s["store_id"] for s in record["stores"]], ["101", "102"])
        self.assertEqual(record["stores"][0]["requested_name"], "印尼046")
        self.assertEqual(self.settings.output_dir, str(self.root / "global-output"))

        self.assertFalse(self.bridge._shopee_id_invoice_active)

    def test_unbound_account_requests_ziniao_account_dialog_without_starting_browser(self) -> None:
        self.settings.accounts = []
        self.settings.active_account_ids = {}
        preview = self.bridge.preview_shopee_id_monthly_invoice_stores({
            "month": "2026-10",
            "store_names": "印尼046",
        })
        self.assertFalse(preview["ok"])
        self.assertTrue(preview["requires_account"])
        self.assertEqual(preview["vendor"], "ziniao")

        started = self.bridge.start_shopee_id_monthly_invoice({
            "month": "2026-10",
            "store_names": "印尼046",
            "output_dir": str(self.root),
        })
        self.assertFalse(started["ok"])
        self.assertTrue(started["requires_account"])
        self.assertEqual(started["vendor"], "ziniao")
        self.factory.assert_not_called()

    def test_invalid_payload_never_launches_and_store_mismatch_never_opens_store(self) -> None:
        occupied = self.root / "file.txt"
        occupied.write_text("occupied", encoding="utf-8")
        today = date.today()
        for bad_payload in (
            {"month": today.strftime("%Y-%m"), "store_names": "印尼046", "output_dir": str(self.root)},
            {"month": f"{today.year + 1}-01", "store_names": "印尼046", "output_dir": str(self.root)},
            {"month": "2026-10", "store_names": "  \n ", "output_dir": str(self.root)},
            {"month": "2026-10", "store_names": "印尼046\n印尼046", "output_dir": str(self.root)},
            {"month": "2026-10", "store_names": "印尼046", "output_dir": str(occupied)},
        ):
            with self.subTest(payload=bad_payload):
                res = self.bridge.start_shopee_id_monthly_invoice(bad_payload)
                self.assertFalse(res["ok"])
        self.factory.assert_not_called()
        self.bridge.tasks.start.assert_not_called()

        for bad_name in ("印尼999", "泰国046", "046"):
            with self.subTest(store_name=bad_name):
                res = self.bridge.start_shopee_id_monthly_invoice({
                    "month": "2026-10",
                    "store_names": bad_name,
                    "output_dir": str(self.root),
                })
                self.assertTrue(res["ok"])
                runner = self.bridge.tasks.start.call_args.args[1]
                with self.assertRaises(ValueError):
                    runner(lambda _: None)
                self.assertFalse(self.bridge._shopee_id_invoice_active)
        self.browser.open_store.assert_not_called()

    def test_runner_and_dispatch_failures_redact_secrets_and_release_lock(self) -> None:
        res = self.bridge.start_shopee_id_monthly_invoice({
            "month": "2026-10",
            "store_names": "印尼046",
            "output_dir": str(self.root),
        })
        self.assertTrue(res["ok"], res)
        runner = self.bridge.tasks.start.call_args.args[1]
        context = self.bridge.tasks.start.call_args.kwargs["context"]

        with patch.object(
            app_bridge,
            "ShopeeIdInvoiceGateway",
            side_effect=RuntimeError("连接异常 private-secret-pwd"),
        ):
            failed_result = runner(lambda *_: None)
        manifest_path = context["manifest_path"]
        self.assertFalse(self.bridge._shopee_id_invoice_active)
        self.assertEqual(failed_result["status"], "failed")
        self.assertNotIn("private-secret-pwd", json.dumps(failed_result, ensure_ascii=False))
        self.assertNotIn("private-secret-pwd", Path(manifest_path).read_text(encoding="utf-8"))

        # Exclusive task rejection releases lock and fails batch cleanly.
        self.bridge.tasks.start.return_value = {"ok": False, "error": "已有任务正在运行"}
        self.factory.reset_mock()
        rejected = self.bridge.start_shopee_id_monthly_invoice({
            "month": "2026-10",
            "store_names": "印尼046",
            "output_dir": str(self.root),
        })
        self.assertFalse(rejected["ok"])
        self.assertFalse(self.bridge._shopee_id_invoice_active)
        self.factory.assert_not_called()

    def test_cross_account_progress_and_retry_are_rejected(self) -> None:
        res = self.bridge.start_shopee_id_monthly_invoice({
            "month": "2026-10",
            "store_names": "印尼046",
            "output_dir": str(self.root),
        })
        self.assertTrue(res["ok"])
        context = self.bridge.tasks.start.call_args.kwargs["context"]
        with patch.object(app_bridge.shopee_id_monthly_invoice, "run_batch", return_value={}):
            self.bridge.tasks.start.call_args.args[1](lambda _: None)

        self.assertTrue(self.bridge.get_shopee_id_monthly_invoice_progress(context)["ok"])
        self.assertFalse(
            self.bridge.get_shopee_id_monthly_invoice_progress(
                {**context, "account_id": self.other.id}
            )["ok"]
        )
        self.assertFalse(
            self.bridge.retry_shopee_id_monthly_invoice(
                {**context, "account_id": self.other.id}
            )["ok"]
        )

    def test_launcher_navigation_and_frontend_script_contract(self) -> None:
        self.assertEqual(
            resolve_entry_html(["--page=shopee-id-monthly-invoice"]).name,
            "shopee-id-monthly-invoice.html",
        )
        with patch.object(app_bridge, "get_group_options", return_value=[]):
            tools = self.bridge.get_app_info()["tools"]
        self.assertTrue(any(item["key"] == "shopee_id_monthly_invoice" for item in tools))

        for rel in ("frontend/assets/common.js", "frontend/assets/pages/dashboard.js"):
            self.assertIn("shopee-id-monthly-invoice.html", (ROOT / rel).read_text(encoding="utf-8"))

        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js unavailable")
        script = r"""
const fs = require('fs'), vm = require('vm'), assert = require('assert');
const elements = new Map();
function element() {
  return {
    value: '', textContent: '', className: '', disabled: false, hidden: false,
    listeners: {}, childNodes: [],
    addEventListener(n, f) { this.listeners[n] = f; },
    appendChild(e) { this.childNodes.push(e); },
    replaceChildren() { this.childNodes = []; }
  };
}
const e = id => { if (!elements.has(id)) elements.set(id, element()); return elements.get(id); };
global.document = { createElement: element };
let page, account = 'ziniao-1', sentStart, sentPreview, sentRetry, savedDir;
global.HQYL = {
  $: e,
  activeAccount: () => ({ id: account }),
  boot: p => { page = p; },
  showToast() {},
  openAccountDialog() { throw new Error('unexpected account dialog'); },
  api: () => ({
    get_shopee_id_monthly_invoice_info: async () => ({
      ok: true, default_month: '2026-10', output_dir: 'D:/ShopeeIDInvoices',
      client_path: 'C:/ziniao.exe', webdriver_path: 'C:/drivers', profile: 'p1'
    }),
    save_scoped_output_dirs: async p => { savedDir = p; return { ok: true }; },
    preview_shopee_id_monthly_invoice_stores: async p => {
      sentPreview = p;
      return { ok: true, stores: [{ store_id: '101', store_name: '运营甲-SP印尼046', requested_name: '印尼046' }], issues: [] };
    },
    start_shopee_id_monthly_invoice: async p => {
      sentStart = p;
      return { ok: true, context: { account_id: p.account_id, profile: 'p1', manifest_path: 'D:/m/manifest.json' } };
    },
    retry_shopee_id_monthly_invoice: async p => {
      sentRetry = p;
      return { ok: true, context: { account_id: p.account_id, profile: 'p1' } };
    },
    open_path: async () => ({ ok: true }),
    get_shopee_id_monthly_invoice_progress: async () => ({ ok: true, result: { profile: 'p1', stores: [] } })
  }),
  startTask: async fn => { await fn(); }
};
vm.runInThisContext(fs.readFileSync(process.argv[1], 'utf8'));
(async () => {
  await page.init();
  assert.equal(e('invoiceMonth').value, '2026-10');
  assert.equal(e('outputDir').value, 'D:/ShopeeIDInvoices');
  assert.equal(e('storeScope').value, 'all_selected');
  assert.equal(e('namesPanel').hidden, true);
  assert.equal(e('storeNames').disabled, true);
  assert.equal(e('startBtn').disabled, false);
  e('previewBtn').listeners.click();
  assert.equal(e('storeScope').disabled, true);
  await new Promise(r => setTimeout(r, 0));
  assert.equal(sentPreview.store_scope, 'all_selected');
  assert.equal(sentPreview.store_names, '');
  e('exportForm').listeners.submit({ preventDefault() {} });
  await new Promise(r => setTimeout(r, 0));
  assert.equal(sentStart.store_scope, 'all_selected');
  assert.equal(sentStart.store_names, '');
  page.setRunning(true);
  assert.equal(e('storeScope').disabled, true);
  page.setRunning(false);
  e('storeScope').value = 'named';
  e('storeScope').listeners.change();
  assert.equal(e('namesPanel').hidden, false);
  assert.equal(e('storeNames').disabled, false);
  assert.equal(e('previewBox').hidden, true);
  assert.equal(e('startBtn').disabled, true);
  e('storeNames').value = Array.from({length: 211}, (_, i) => `印尼${i + 1}`).join('\n');
  e('storeNames').listeners.input();
  assert.equal(e('startBtn').disabled, false);
  e('storeNames').value = '印尼046';
  e('storeNames').listeners.input();
  assert.equal(e('startBtn').disabled, false);
  assert.equal(e('previewBtn').disabled, false);
  e('previewBtn').listeners.click();
  await new Promise(r => setTimeout(r, 0));
  assert.equal(sentPreview.store_names, '印尼046');
  assert.equal(e('previewBox').hidden, false);
  e('exportForm').listeners.submit({ preventDefault() {} });
  await new Promise(r => setTimeout(r, 0));
  assert.equal(sentStart.month, '2026-10');
  assert.deepEqual(sentStart.months, ['2026-10']);
  assert.equal(sentStart.max_workers, 5);
  assert.equal(sentStart.store_scope, 'named');
  assert.equal(sentStart.store_names, '印尼046');
  assert.deepEqual(savedDir, { tool: 'shopee_id_monthly_invoice', output_dir: 'D:/ShopeeIDInvoices' });
  page.applyResult({
    manifest_path: 'D:/m/manifest.json', profile: 'p1', month: '2026-10',
    run_id: 'run-1', status: 'incomplete', is_complete: false, can_retry: true, can_supplement: true,
    store_count: 2, completed_count: 1, no_data_count: 1, failed_count: 1,
    file_count: 3, income_report_count: 2, master_invoice_count: 1, tax_invoice_count: 0,
    output_dir: 'D:/m',
    stores: [
      { store_id: '101', store_name: '甲-SP印尼046', requested_name: '印尼046', status: 'success', row_count: 0, income_report_count: 1, master_invoice_count: 0, tax_invoice_count: 0, evidence: { empty_text: 'No receipt found' } },
      { store_id: '102', store_name: '乙-SP印尼047', requested_name: '印尼047', status: 'failed', error: 'Verify 弹窗未关闭', income_report_count: 1, master_invoice_count: 1, tax_invoice_count: 0 }
    ]
  });
  assert.equal(e('retryBtn').disabled, false);
  assert.equal(e('storeResults').childNodes.length, 2);
  assert.equal(e('recordCount').textContent, '3');
  assert.equal(e('invoiceBreakdown').textContent, '收入报表 2 组 · Master 1 · Tax 0');
  assert.equal(e('storeResults').childNodes[0].childNodes.length, 10);
  assert.match(e('storeResults').childNodes[0].childNodes[9].textContent, /当月无税票/);
  e('retryBtn').listeners.click();
  await new Promise(r => setTimeout(r, 0));
  assert.equal(sentRetry.retry_mode, 'failed');
  e('supplementBtn').listeners.click();
  await new Promise(r => setTimeout(r, 0));
  assert.equal(sentRetry.retry_mode, 'supplement');
  assert.equal(sentRetry.manifest_path, 'D:/m/manifest.json');
  page.applyResult({
    manifest_path: 'D:/m/manifest.json', profile: 'p1', status: 'complete_with_unavailable',
    is_complete: false, execution_complete: true, can_supplement: true, can_retry: false,
    store_count: 4, completed_count: 4, unavailable_count: 4, file_count: 12
  });
  assert.equal(e('taskBadge').className, 'status-pill success');
  assert.equal(e('taskBadge').textContent, '已完成，可补查税票');
  assert.equal(e('outputFile').textContent, '可用文件已保存');
  assert.equal(e('retryBtn').disabled, true);
  assert.equal(e('supplementBtn').disabled, false);
  e('invoiceMonth').value = '2026-01';
  e('invoiceEndMonth').value = '2026-06';
  e('invoiceEndMonth').listeners.input();
  assert.equal(e('monthChoices').childNodes.length, 6);
  const third = e('monthChoices').childNodes[2].childNodes[0];
  third.checked = false;
  third.listeners.change();
  e('exportForm').listeners.submit({ preventDefault() {} });
  await new Promise(r => setTimeout(r, 0));
  assert.deepEqual(sentStart.months, ['2026-01', '2026-02', '2026-04', '2026-05', '2026-06']);
  page.setRunning(true);
  assert.equal(e('invoiceEndMonth').disabled, true);
  assert.equal(e('maxWorkers').disabled, true);
  assert.equal(e('supplementBtn').disabled, true);
  assert.equal(e('monthChoices').childNodes[0].childNodes[0].disabled, true);
  page.setRunning(false);
  e('invoiceEndMonth').value = '2026-11';
  e('invoiceEndMonth').listeners.input();
  assert.equal(e('startBtn').disabled, true);
  account = 'ziniao-2';
  page.onAccountsChanged();
  await new Promise(r => setTimeout(r, 0));
  assert.equal(e('retryBtn').disabled, true);
  assert.equal(e('previewBox').hidden, true);
})().catch(err => { console.error(err); process.exitCode = 1; });
"""
        proc = subprocess.run(
            [node, "-e", script, str(ROOT / "frontend/assets/pages/shopee-id-monthly-invoice.js")],
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
