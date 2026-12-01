"""Bridge tests for Lazada Ads Monthly Report."""
import json
import shutil
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from backend import app_bridge
from backend.app_bridge import AppBridge
from backend.config_store import AppSettings, BoundAccount
from backend.task_manager import TaskManager
from backend.services.lazada_ads_monthly import FORMULA_VERSION


class TestLazadaAdsMonthlyBridge(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.settings = AppSettings(output_dir=str(self.root), accounts=[BoundAccount('test','ziniao','Fixture','user','fake-password',{'company':'Fixture'})], active_account_ids={'ziniao':'test'})
        config = SimpleNamespace(load=lambda: self.settings, local_data_dir=self.root, config_dir=self.root)
        with patch.object(app_bridge, "ConfigStore", return_value=config):
            self.bridge = AppBridge()
        self.bridge.tasks = MagicMock()
        self.bridge.tasks.start.return_value = {"ok": True, "id": "test-task"}

    def test_dashboard_exposes_monthly_report(self):
        with patch.object(app_bridge, "get_group_options", return_value=[]), patch.object(
            app_bridge, "get_income_expense_category_options", return_value=[]
        ), patch.object(app_bridge, "get_income_expense_warehouse_options", return_value=[]):
            result = self.bridge.get_app_info()
        cards = [tool for tool in result["tools"] if tool["key"] == "lazada_ads_monthly"]
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0]["vendor"], "ziniao")
        self.assertEqual(cards[0]["status"], "ready")

    def test_launcher_menu_and_dashboard_reach_monthly_page(self):
        from launcher.main import resolve_entry_html

        page = resolve_entry_html(["--page=lazada-ads-monthly"])
        self.assertEqual(page.name, "lazada-ads-monthly.html")
        self.assertTrue(page.is_file())
        assets = Path(__file__).resolve().parents[1] / "frontend" / "assets"
        self.assertIn('id: "lazada_ads_monthly", href: "lazada-ads-monthly.html"',
                      (assets / "common.js").read_text(encoding="utf-8"))
        self.assertIn('lazada_ads_monthly: { href: "lazada-ads-monthly.html"',
                      (assets / "pages" / "dashboard.js").read_text(encoding="utf-8"))

    def test_get_lazada_ads_monthly_info(self):
        with patch.object(app_bridge, 'ziniao_runtime_paths', return_value={}), patch.object(app_bridge, 'ZiniaoMonthlyWebDriver') as cls:
            res = self.bridge.get_lazada_ads_monthly_info()
        cls.assert_not_called()
        self.assertEqual(res['runtime'], 'ziniaowebdriver')
        self.assertTrue(res["ok"])
        self.assertRegex(res["default_month"], r"^\d{4}-\d{2}$")
        self.assertTrue(len(res["countries"]) >= 7)
        codes = [c["code"] for c in res["countries"]]
        self.assertIn("AUTO", codes)
        self.assertIn("PH", codes)
        self.assertIn("MY", codes)
        self.assertIn("TH", codes)
        self.assertIn("ID", codes)
        self.assertIn("VN", codes)
        self.assertIn("SG", codes)

    def test_preview_lazada_ads_monthly(self):
        payload = {
            "month": "2026-10",
            "country": "TH",
            "store_names": ["Store TH 1"],
            "output_root": str(self.root),
        }
        with patch.object(app_bridge, "ZiniaoMonthlyWebDriver") as mock_cli_cls:
            cli = mock_cli_cls.return_value.__enter__.return_value
            cli.ready.return_value = None
            cli.profile = "default"
            cli.list_stores.return_value = [
                {"store_id": "111", "store_name": "Store TH 1", "platform_name": "lazada", "site": "TH"}
            ]
            cli.match_store.return_value = {
                "store_id": "111",
                "store_name": "Store TH 1",
                "platform_name": "lazada",
                "site": "TH",
            }

            res = self.bridge.preview_lazada_ads_monthly(payload)
            self.assertTrue(res["ok"])
            self.assertEqual(res["matched_count"], 1)
            self.assertEqual(res["matched"][0]["store_id"], "111")

    def test_start_lazada_ads_monthly_mutex(self):
        payload = {
            "month": "2026-10",
            "country": "TH",
            "store_names": ["Store TH 1"],
            "output_root": str(self.root),
        }
        res1 = self.bridge.start_lazada_ads_monthly(payload)
        self.assertTrue(res1["ok"])

        # Trying to start while active should be rejected by mutex
        res2 = self.bridge.start_lazada_ads_monthly(payload)
        self.assertFalse(res2["ok"])
        self.assertIn("已有 Lazada 广告月报任务正在运行", res2["error"])

    def test_retry_lazada_ads_monthly_invalid_manifest(self):
        res = self.bridge.retry_lazada_ads_monthly({"manifest_path": "nonexistent.json"})
        self.assertFalse(res["ok"])
        self.assertIn("请提供有效的批次 manifest", res["error"])

    def test_custom_range_preserved_in_task_context_and_runner(self):
        payload = {"start_date": "2026-09-29", "end_date": "2026-10-29",
                   "store_names": ["Store TH 1"], "country": "TH", "output_root": str(self.root)}
        result = self.bridge.start_lazada_ads_monthly(payload)
        self.assertTrue(result["ok"])
        call = self.bridge.tasks.start.call_args
        self.assertEqual(call.kwargs["context"]["start_date"], "2026-09-29")
        self.assertEqual(call.kwargs["context"]["end_date"], "2026-10-29")
        self.assertEqual(call.kwargs["context"]["period_label"], "2026-09-29 至 2026-10-29")
        with patch.object(app_bridge, "ZiniaoMonthlyWebDriver"), patch.object(
            app_bridge.lazada_ads_monthly, "LazadaAdsMonthlyService"
        ) as service:
            call.args[1](lambda message: None)
        request = service.return_value.run_batch.call_args.args[0]
        self.assertEqual((request["start_date"], request["end_date"]), ("2026-09-29", "2026-10-29"))

    def test_retry_forwards_original_range_to_validation(self):
        manifest = self.root / "manifest.json"
        manifest.write_text("{}", encoding="utf-8")
        result = self.bridge.retry_lazada_ads_monthly({"manifest_path": str(manifest),
            "start_date": "2026-10-01", "end_date": "2026-10-29"})
        self.assertTrue(result["ok"])
        runner = self.bridge.tasks.start.call_args.args[1]
        with patch.object(app_bridge, "ZiniaoMonthlyWebDriver"), patch.object(
            app_bridge.lazada_ads_monthly, "LazadaAdsMonthlyService"
        ) as service:
            runner(lambda message: None)
        call = service.return_value.retry_batch.call_args
        self.assertEqual(call.kwargs["start_date"], "2026-10-01")
        self.assertEqual(call.kwargs["end_date"], "2026-10-29")

    def test_running_monthly_rejects_preview_before_client_creation(self):
        self.bridge._lazada_ads_monthly_active = True
        with patch.object(app_bridge, "ZiniaoMonthlyWebDriver") as browser:
            result = self.bridge.preview_lazada_ads_monthly({})
        self.assertFalse(result['ok'])
        browser.assert_not_called()
        self.assertTrue(self.bridge._lazada_ads_monthly_active)

    def test_preview_blocks_start_retry_second_preview_and_other_tasks(self):
        self.bridge.tasks = TaskManager()
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        payload = {'month': '2026-10', 'store_names': ['Store TH 1']}
        manifest = self.root / 'manifest.json'
        manifest.write_text('{}', encoding='utf8')
        def preview(_request):
            entered.set()
            if not release.wait(5):
                raise RuntimeError('test timeout')
            return {'matched_count': 1}
        results = []
        with patch.object(app_bridge, 'ZiniaoMonthlyWebDriver') as browser, patch.object(
            app_bridge.lazada_ads_monthly, 'LazadaAdsMonthlyService'
        ) as service:
            service.return_value.preview_stores.side_effect = preview
            thread = threading.Thread(target=lambda: results.append(self.bridge.preview_lazada_ads_monthly(payload)))
            thread.start()
            try:
                self.assertTrue(entered.wait(3))
                self.assertFalse(self.bridge.start_lazada_ads_monthly(payload)['ok'])
                self.assertFalse(self.bridge.retry_lazada_ads_monthly({'manifest_path': str(manifest)})['ok'])
                self.assertFalse(self.bridge.preview_lazada_ads_monthly(payload)['ok'])
                self.assertFalse(self.bridge.tasks.start('other', lambda _: {})['ok'])
                self.assertTrue(self.bridge.tasks.latest_snapshot().get('empty'))
                self.assertEqual(browser.call_count, 1)
            finally:
                release.set()
                thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertTrue(results[0]['ok'])
        self.assertFalse(self.bridge._lazada_ads_monthly_active)
        with self.bridge.tasks.exclusive_operation():
            pass

    def test_other_running_task_blocks_preview_and_releases_local_flag(self):
        self.bridge.tasks = TaskManager()
        release = threading.Event()
        self.addCleanup(release.set)
        self.bridge.tasks.start('other module', lambda _: (release.wait(5), {})[1], exclusive=True)
        with patch.object(app_bridge, 'ZiniaoMonthlyWebDriver') as browser:
            result = self.bridge.preview_lazada_ads_monthly({'month': '2026-10', 'store_names': ['Store TH 1']})
        self.assertFalse(result['ok'])
        browser.assert_not_called()
        self.assertFalse(self.bridge._lazada_ads_monthly_active)

    def test_preview_failure_releases_both_reservations(self):
        self.bridge.tasks = TaskManager()
        with patch.object(app_bridge, 'ZiniaoMonthlyWebDriver', side_effect=RuntimeError('fixture')):
            result = self.bridge.preview_lazada_ads_monthly({'month': '2026-10', 'store_names': ['Store TH 1']})
        self.assertFalse(result['ok'])
        self.assertFalse(self.bridge._lazada_ads_monthly_active)
        with self.bridge.tasks.exclusive_operation():
            pass


if __name__ == "__main__":
    unittest.main()
