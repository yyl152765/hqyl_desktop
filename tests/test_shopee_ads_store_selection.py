import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from backend.services import shopee_ads_recharge as service
from backend.services.shopee_ads_recharge import selectable_ads_stores, validate_shopee_ads_payload


def store(store_id, name, platform="Shopee"):
    return {"store_id": str(store_id), "store_name": name, "platform_name": platform}


class ShopeeAdsStoreSelectionTests(unittest.TestCase):
    def setUp(self):
        self.payload = {"site_code": "th", "username": "operator", "password": "test-password"}
        self.selected = store(11, "示例仓发泰国001", "Shopee-中国卖家中心")

    def test_catalog_filters_platform_site_conflicts_and_duplicate_names(self):
        stores = [
            self.selected,
            store(12, "示例仓发菲律宾001"),
            store(13, "示例仓发泰国002", "Shopee Philippines"),
            store(14, "示例仓发泰国003", "Lazada"),
            store(15, "示例仓发泰国004"),
            store(16, "示例仓发泰国004"),
            store(17, "示例仓发无站点"),
        ]
        self.assertEqual(selectable_ads_stores("th", stores), [self.selected])

    def test_selected_stores_take_precedence_over_manual_input(self):
        job = validate_shopee_ads_payload({
            **self.payload,
            "selected_stores": [self.selected],
            "store_names": "泰国009",
        })
        self.assertEqual(job.store_names, (self.selected["store_name"],))
        self.assertEqual(job.selected_stores, (self.selected,))

    def test_catalog_custom_amount_is_bound_to_selected_store(self):
        job = validate_shopee_ads_payload({
            **self.payload,
            "recharge_mode": "custom",
            "selected_stores": [{**self.selected, "amount": "120.50"}],
            "custom_recharge_items": [{"store_name": "泰国009", "amount": "999"}],
        })
        self.assertEqual(job.custom_recharge_items, ({"store_name": self.selected["store_name"], "amount": "120.50"},))

    def test_empty_invalid_or_wrong_country_selection_fails(self):
        for selection in ([], [store(12, "菲律宾001")], [self.selected, self.selected]):
            with self.subTest(selection=selection), self.assertRaises(ValueError):
                validate_shopee_ads_payload({**self.payload, "selected_stores": selection, "store_names": "泰国009"})

    def test_nonpositive_or_nonfinite_custom_amount_fails(self):
        for amount in ("", "-1", "0", "NaN", "1e9"):
            with self.subTest(amount=amount), self.assertRaisesRegex(ValueError, "有效的正数"):
                validate_shopee_ads_payload({
                    **self.payload,
                    "recharge_mode": "custom",
                    "selected_stores": [{**self.selected, "amount": amount}],
                })

    def test_desktop_runner_dispatches_only_the_selected_browser_in_both_modes(self):
        module = service.get_site_module("th")
        alias = self.selected["store_name"]
        selected = {**self.selected, "store_name": f"运营甲-{alias}"}
        target = {
            "browserId": selected["store_id"],
            "browserName": selected["store_name"],
            "platform_name": selected["platform_name"],
        }
        unrelated = {**target, "browserId": "12", "browserName": f"{target['browserName']}0"}
        recharge_plan = [
            {"shop_name": f"{alias}0", "recharge_amount": "999"},
            {"shop_name": alias, "recharge_amount": "180"},
        ]

        def read_plan(_log, _pcfg, *, sheet_shop_names):
            sheet_shop_names.extend(row["shop_name"] for row in recharge_plan)
            return recharge_plan

        for mode in ("sheet", "custom"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                seen_sheet_aliases = []

                def run_sheet(_driver, _store_name, _output_path):
                    seen_sheet_aliases.append(module.recharge_module.selected_sheet_alias.get())
                    return {"status": "processing", "message": "模拟处理中"}

                stop_event = threading.Event()
                loader = Mock()
                loader.load_super_browser.return_value = [unrelated, target]
                payload = {
                    **self.payload,
                    "recharge_mode": mode,
                    "selected_stores": [{**selected, "amount": "180"}],
                    "client_path": __file__,
                    "webdriver_path": tmp,
                    "sync_database": False,
                }
                pcfg = {"ziniao": {"user_info": {}}, "dingtalk": {"agent": {}}, "operator": {}, "shopee": {}}
                cfg = {"ziniao": {"browser": {"version": "v6"}, "script": {"output_path": tmp}}}
                with (
                    patch.object(service, "prepare_runtime_database"),
                    patch.object(service, "desktop_dingtalk_doc_credentials", return_value={"app_key": "key", "app_secret": "secret"}),
                    patch.object(service, "private_site_settings", return_value={}),
                    patch.object(module, "load_runtime_configs", return_value=(pcfg, cfg, Mock(runtime_root=tmp))),
                    patch.object(module, "_prepare_log_directory", return_value=tmp),
                    patch.object(module, "setup_logger", return_value=Mock()),
                    patch.object(module, "LoadSuperBrowser", return_value=loader) as create_loader,
                    patch.object(module, "_get_recharge_plan_shop", side_effect=read_plan),
                    patch.object(module.recharge_module, "th_shopee_ads_recharge", side_effect=run_sheet) as sheet_worker,
                    patch.object(module, "_run_custom_ads_recharge", return_value={
                        "status": "processing", "message": "模拟处理中", "recharge_amount": "180",
                    }) as custom_worker,
                    patch.object(module.yingdao_util, "get_ip", return_value="127.0.0.1"),
                    patch.object(module, "ads_recharge_guard") as guard,
                ):
                    def run_workers(stores):
                        worker = create_loader.call_args.kwargs["func_dict"]["th_shopee_ads_recharge"]
                        for browser in stores:
                            worker(Mock(), browser["browserName"], tmp)
                        stop_event.set()

                    loader.use_all_browser_run_task_with_thread_pool.side_effect = run_workers
                    guard.install_recharge_quota_guard.return_value.pop.return_value = {}
                    guard.verify_recharge_status_with_balance_check.return_value = {
                        "status": "processing", "message": "模拟处理中", "balance_after": None,
                        "retry_balance_check": False, "corrected_to_success": False,
                    }
                    result = service.run_shopee_ads_recharge(validate_shopee_ads_payload(payload), stop_event=stop_event)

                self.assertTrue(result["stopped"], result["message"])
                loader.use_all_browser_run_task_with_thread_pool.assert_called_once_with([target])
                self.assertEqual(result["matched_store_count"], 1)
                guard.verify_recharge_status_with_balance_check.assert_called_once()
                self.assertEqual(guard.verify_recharge_status_with_balance_check.call_args.kwargs["recharge_amount"], "180")
                if mode == "sheet":
                    self.assertEqual(seen_sheet_aliases, [alias])
                    sheet_worker.assert_called_once()
                    custom_worker.assert_not_called()
                else:
                    custom_worker.assert_called_once()
                    self.assertEqual(custom_worker.call_args.args[1:], (selected["store_name"], "180"))
                    sheet_worker.assert_not_called()
