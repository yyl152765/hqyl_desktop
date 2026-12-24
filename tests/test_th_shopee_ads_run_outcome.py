import tempfile
import unittest
from unittest.mock import Mock, patch

from backend.services import shopee_ads_recharge as service


th = service.get_site_module("th")


class ThaiRunOutcomeTests(unittest.TestCase):
    def test_unconfirmed_stores_are_not_reported_as_success(self):
        for status in ("processing", "failed", "skipped_limit", "unknown", None):
            with self.subTest(status=status):
                records = [{"status": "success"}, {"status": status}]
                complete, state, message = th._summarize_run_outcome(records, 2)
                self.assertFalse(complete)
                self.assertEqual(state, "failed")
                self.assertIn("勿整批重复充值", message)
        complete, _, message = th._summarize_run_outcome([{"status": "success"}], 2)
        self.assertFalse(complete)
        self.assertIn("失败 1", message)

    def test_normal_skip_and_confirmed_payment_are_complete(self):
        records = [{"status": s} for s in ("success", "corrected_success", "skipped")]
        complete, state, message = th._summarize_run_outcome(records, 3)
        self.assertTrue(complete)
        self.assertEqual(state, "success")
        self.assertIn("成功 2，处理中 0，跳过 1，失败 0", message)

    def test_custom_amount_uses_marker_not_text_to_distinguish_submission(self):
        class Blocked(str):
            pre_payment_blocked = True

        with (
            patch.object(th, "WebdriverUtil"),
            patch.object(th, "sleep_or_stop"),
            patch.object(th.recharge_module, "log"),
            patch.object(th.recharge_module, "_ensure_login", return_value=True),
            patch.object(th.recharge_module, "close_alert"),
            patch.object(th.recharge_module, "_write_error"),
            patch.object(th.recharge_module, "recharge_ads", side_effect=[
                (False, Blocked("校验异常")), (False, "校验异常"),
            ]),
        ):
            driver = Mock(current_url="about:blank", _ziniao_stop_event=None)
            blocked = th._run_custom_ads_recharge(driver, "泰国001", "500")
            uncertain = th._run_custom_ads_recharge(driver, "泰国001", "500")
        self.assertEqual(blocked["status"], "failed")
        self.assertIs(blocked["pre_payment_blocked"], True)
        self.assertFalse(uncertain["pre_payment_blocked"])

    def test_sheet_batch_checks_only_possible_submissions_and_reports_to_desktop(self):
        stores = ["泰国001", "泰国002", "泰国003", "泰国004", "泰国005"]
        plan = [{"shop_name": name, "recharge_amount": "800"} for name in stores]
        browser = Mock()
        browser.load_super_browser.return_value = [
            {"browserName": name, "platform_name": "Shopee"} for name in stores
        ]
        results = [
            {"status": "failed", "message": "预览金额不符", "pre_payment_blocked": True},
            {"status": "processing", "message": "等待超时"},
            {"status": "failed", "message": "Payment Failed"},
            None,
            # Last store never reaches the worker.
        ]

        def run_workers(targets):
            worker = loader.call_args.kwargs["func_dict"]["th_shopee_ads_recharge"]
            for target in targets[:-1]:
                worker(object(), target["browserName"], tmp)

        browser.use_all_browser_run_task_with_thread_pool.side_effect = run_workers
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(service, "prepare_runtime_database"),
            patch.object(service, "desktop_dingtalk_doc_credentials", return_value={"app_key": "key", "app_secret": "test"}),
            patch.object(service, "private_site_settings", return_value={}),
            patch.object(th, "load_runtime_configs", return_value=({}, {}, Mock(runtime_root=tmp))),
            patch.object(th, "_prepare_log_directory", return_value=tmp),
            patch.object(th, "_prepare_module_runtime"),
            patch.object(th, "setup_logger"),
            patch.object(th, "LoadSuperBrowser", return_value=browser) as loader,
            patch.object(th, "_get_recharge_plan_shop", return_value=plan),
            patch.object(th, "ads_recharge_guard") as guard,
            patch.object(th.yingdao_util, "get_ip", return_value="127.0.0.1"),
            patch.object(th.recharge_module, "th_shopee_ads_recharge", side_effect=results),
            patch.object(th.recharge_module, "_write_error"),
            patch.object(th.recharge_module, "_write_success"),
            patch.object(th, "_write_sheet_corrected_success") as corrected,
            patch.object(th, "append_success_recharge_log", return_value="test"),
            patch.object(th, "send_completion_text") as notify,
            patch.object(th, "send_completion_files"),
        ):
            guard.install_recharge_quota_guard.return_value.pop.side_effect = lambda name: {
                "reservation": name, "balance_before": 50, "recharge_amount": 800,
            }
            guard.verify_recharge_status_with_balance_check.side_effect = [
                dict(status="corrected_success", message="复查成功", balance_after=850,
                     retry_balance_check=True, corrected_to_success=True),
                dict(status="failed", message="支付失败", balance_after=50,
                     retry_balance_check=True, corrected_to_success=False),
            ]
            job = service.ShopeeAdsRechargeQuery(
                site_code="th", company="test", username="test", password="", store_names=tuple(stores),
                client_path=__file__, webdriver_path=tmp, sync_database=False,
            )
            result = service.run_shopee_ads_recharge(job)

        calls = guard.verify_recharge_status_with_balance_check.call_args_list
        self.assertEqual([call.kwargs["store_name"] for call in calls], stores[1:3])
        guard.confirm_quota.assert_called_once_with(stores[1])
        guard.release_quota.assert_any_call(stores[0])
        corrected.assert_called_once()
        self.assertEqual(corrected.call_args.args[2], stores[1])
        _, state, records, message = guard.finish_run_log.call_args.args
        self.assertEqual(state, "failed")
        self.assertEqual([r["status"] for r in records], ["failed", "corrected_success", "failed", "failed", "failed"])
        self.assertFalse(records[0]["retry_balance_check"])
        self.assertFalse(records[0]["corrected_to_success"])
        self.assertIsNone(records[0]["balance_after"])
        self.assertIn("成功 1，处理中 0，跳过 0，失败 4（其中付款前拦截 1）", message)
        self.assertFalse(result["success"])
        self.assertFalse(result["is_complete"])
        self.assertEqual(result["completion_message"], message)
        self.assertIn(message, notify.call_args.args[2])
