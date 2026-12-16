"""Exercise the desktop form contract without a real account, database or sheet."""

from contextlib import ExitStack
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from backend.app_bridge import AppBridge
from backend.services import shopee_ads_recharge as service


class BudgetSettingsTests(unittest.TestCase):
    payload = {"username": "test", "password": "test", "store_names": "示例店"}

    def test_sheet_payload_defaults_and_invalid_input(self):
        for site in ("vn", "id"):
            payload = dict(self.payload, site_code=site)
            self.assertEqual(service.validate_shopee_ads_payload(payload).budget_days, 10)
            for days in ("", None, True, 0, -1, 1.5, "1e2", "12+1", 2**53):
                with self.subTest(site=site, days=days), self.assertRaisesRegex(ValueError, "预算天数"):
                    service.validate_shopee_ads_payload(dict(payload, budget_days=days))

    def test_other_sites_and_custom_amount_ignore_hidden_input(self):
        for site, mode in (("ph", "sheet"), ("th", "sheet"), ("my", "sheet"), ("vn", "custom"), ("id", "custom")):
            payload = dict(self.payload, site_code=site, recharge_mode=mode, store_names="示例店 350000", budget_days=-1)
            self.assertIsNone(service.validate_shopee_ads_payload(payload).budget_days)

    def test_saved_site_days_round_trip_independently_and_survive_custom_mode(self):
        with TemporaryDirectory() as tmp, ExitStack() as stack:
            for site in ("id", "vn"):
                module = service.get_site_module(site)
                root = Path(tmp) / site
                paths = module.RuntimeFiles(
                    str(root), str(root), str(root / "settings.json"),
                    str(root / "fallback"), str(root / "fallback/settings.json"),
                    str(root / "process.yaml"), str(root / "global.yaml"),
                )
                stack.enter_context(patch.object(module, "get_runtime_files", return_value=paths))
                for key in ("DEFAULT_GLOBAL_CONFIG", "DEFAULT_PROCESS_CONFIG"):
                    stack.enter_context(patch.object(module, key, deepcopy(getattr(module, key))))
            stack.enter_context(patch("backend.app_bridge.resolve_runtime_paths", return_value={}))
            bridge = AppBridge.__new__(AppBridge)
            self.assertEqual(bridge.get_shopee_ads_info()["budget_days_by_site"], {"id": 10, "vn": 10})
            for site, days in (("vn", "14"), ("id", 3)):
                self.assertTrue(bridge.save_shopee_ads_config({"site_code": site, "budget_days": days})["ok"])
                self.assertFalse(bridge.save_shopee_ads_config({"site_code": site, "budget_days": 0})["ok"])
                self.assertTrue(bridge.save_shopee_ads_config({"site_code": site, "recharge_mode": "custom"})["ok"])
            self.assertEqual(bridge.get_shopee_ads_info()["budget_days_by_site"], {"vn": 14, "id": 3})

    def test_run_uses_submitted_days_without_changing_the_default(self):
        for site, days in (("vn", "14"), ("id", 3)):
            module = service.get_site_module(site)
            job = service.validate_shopee_ads_payload(dict(
                self.payload, site_code=site, budget_days=days, client_path="client", webdriver_path="driver",
            ))
            with (
                patch.object(service, "prepare_runtime_database"),
                patch.object(service, "desktop_dingtalk_doc_credentials", return_value={"app_key": "key", "app_secret": "test"}),
                patch.object(service, "private_site_settings", return_value={}),
                patch.object(module, "run_ads_recharge", return_value=Mock()) as run,
            ):
                service.run_shopee_ads_recharge(job)
            settings = run.call_args.kwargs["settings"]
            base = deepcopy(module.DEFAULT_PROCESS_CONFIG)
            merged = module._merge_settings_into_config(base, settings)
            self.assertEqual(merged["operator"]["budget_days"], int(days))
            self.assertEqual(module.build_settings_from_config(merged).budget_days, int(days))
            self.assertEqual(base["operator"]["budget_days"], 10)
