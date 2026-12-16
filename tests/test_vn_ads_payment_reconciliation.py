"""Offline VN and ID checkout from the operator through the real quota wrapper and Q:R guard."""

from contextlib import ExitStack
from datetime import datetime
from decimal import Decimal
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from selenium.common.exceptions import InvalidSessionIdException

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime" / "superbrowser_process"))
from implement.shopee import ads_budget_guard as budget
from implement.shopee import id_shopee_ads_recharge as id_impl
from implement.shopee import vn_shopee_ads_recharge as vn_impl
from main.shopee import ads_recharge_guard as guard
from main.shopee import id_shopee_ads_recharge_operator_service as id_op
from main.shopee import vn_shopee_ads_recharge_operator_service as vn_op
from util.shopee_ads_store_selection import selected_sheet_alias


class CheckoutSheet:
    def __init__(self, alias, site_code):
        self.day = datetime.now(budget.SITE_TIMEZONE).date().isoformat()
        self.row = [alias, "", site_code] + [""] * 11 + [500000, "需充值", self.day, "已核验：七天消耗"]
        self.messages = []
        self.on_write = None

    def get_sheet_row_count(self, *_):
        return 2

    def safe_read_range(self, *args, select):
        span = args[-1]
        if span == "A2:R2":
            return [self.row.copy()]
        if span == "A2:C2":
            return [self.row[:3]]
        if span == "Q2:R2":
            return [self.row[16:]]
        raise AssertionError(span)

    def safe_update_range(self, *args, number_format):
        address, values = args[-2:]
        if address != "Q2:R2" or number_format != "@":
            raise AssertionError(address)
        self.row[16:] = values[0]
        self.messages.append(self.row[17])
        if self.on_write:
            self.on_write()


class _CheckoutCases:
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.tmp = self.stack.enter_context(tempfile.TemporaryDirectory())
        self.stop = threading.Event()
        self.sheet = CheckoutSheet(self.alias, self.site.SITE_CODE)
        self.name = f"测试-{self.alias}-普通店"
        self.settings = self.op.AdsRechargeSettings(store_names=[self.alias], sync_database=False, budget_days=7)
        self.driver = Mock(_ziniao_attempt_index=1, _ziniao_max_reopen_attempts=3)
        self.browser = Mock(driver=self.driver)
        self.pay = Mock()
        self.browser.find_element.side_effect = lambda _, path: self.pay if path == self.site.CONFIRM_BTN else Mock()
        self.stub(self.site, "WebdriverUtil", return_value=self.browser)
        self.stub(self.site, "dtd", new=self.sheet)
        self.stub(self.site, "log")
        self.login = self.stub(self.site, "_ensure_login", return_value=True)
        self.stub(self.site, "_wait_for_ads_credit", return_value=(Mock(), 100000, ""))
        self.prepare = self.stub(self.site, "prepare_verified_ads_budget", return_value=(True, 500000, "", "", "", "", 2))
        for name in ("close_alert", "_sleep_stop", "_wait_for_visible_element_by_xpaths"):
            self.stub(self.site, name)
        self.principal = self.stub(self.site, "wait_for_recharge_principal", return_value=500000)
        self.stub(self.site, "_get_optional_currency_text", return_value="40000")
        self.stub(self.site, "_wait_for_visible_text_by_xpaths", return_value="540000")
        self.stub(self.site, "_ensure_credit_card_payment_selected", return_value=(True, ""))
        self.stub(self.site, "_select_first_payoneer_card", return_value=(True, ""))
        self.wait = self.stub(self.site, "_wait_for_payment_result", return_value=(True, "页面提示支付成功"))
        self.success = self.stub(self.site, "_write_success")
        self.errors = self.stub(self.site, "_write_error")
        self.stub(self.op, "load_runtime_configs", return_value=({}, {}, Mock(runtime_root=self.tmp)))
        self.stub(self.op, "_prepare_log_directory", return_value=self.tmp)
        self.stub(self.op, "_prepare_module_runtime")
        self.stub(self.op, "setup_logger")
        self.stub(self.op, "_get_recharge_plan_shop", return_value=[{"shop_name": self.alias, "recharge_amount": "9999999"}])
        self.stub(self.op, "with_ads_store_lock", return_value=lambda func: func)
        self.stub(self.op.yingdao_util, "get_ip", return_value="127.0.0.1")
        for name in ("_safe_send_message", "_safe_send_result_files", "send_completion_files", "send_completion_text"):
            self.stub(self.op, name)
        self.register = self.stub(self.op, "append_success_recharge_log", return_value="")
        for name in ("create_run_log", "check_permission", "finish_run_log", "write_store_log", "force_close_current_store"):
            self.stub(guard, name)
        self.reserve = self.stub(guard, "reserve_quota")
        self.release = self.stub(guard, "release_quota")
        self.confirm = self.stub(guard, "confirm_quota")
        self.query = self.stub(guard, "query_ads_credit_with_reopened_store", return_value=Decimal(600000))
        self.stub(guard.time, "sleep")
        factory = self.stub(self.op, "LoadSuperBrowser")
        loader = factory.return_value
        loader.load_super_browser.side_effect = lambda: [{"browserName": self.name, "platform_name": "Shopee"}]

        def run_store(stores):
            func = factory.call_args.kwargs["func_dict"][f"{self.site.SITE_CODE}_shopee_ads_recharge"]
            self.worker_result = func(self.driver, stores[0]["browserName"], self.tmp)

        loader.use_all_browser_run_task_with_thread_pool.side_effect = run_store

    def stub(self, target, attr, **kw):
        return self.stack.enter_context(patch.object(target, attr, **kw))

    def execute(self):
        result = self.op.run_ads_recharge(settings=self.settings, stop_event=self.stop)
        self.assertEqual(len(result.records), 1, result.message)
        self.assertEqual(self.worker_result["status"], result.records[0]["status"])
        return result.records[0]

    def test_page_success_without_credit_stays_pending_everywhere(self):
        self.query.side_effect = [99000, 98000, 97000]
        record = self.execute()
        self.assertEqual(record["status"], "processing")
        self.assertEqual(record["recharge_amount"], "500000.00")
        self.assertTrue(record["retry_balance_check"])
        self.assertEqual(self.query.call_count, 3)
        self.assertEqual(len(self.sheet.messages), 2)
        for text in self.sheet.messages:
            self.assertTrue(text.startswith("支付待核验"))
            self.assertNotIn("支付成功", text)
        self.confirm.assert_called_once()
        self.release.assert_not_called()
        self.success.assert_not_called()
        self.register.assert_not_called()
        self.pay.click.assert_called_once()

    def test_first_read_confirms_page_success_and_preserves_total(self):
        marker_at_click = []
        self.pay.click.side_effect = lambda: marker_at_click.append(self.sheet.row[17])
        self.assertEqual(self.execute()["status"], "success")
        self.assertTrue(marker_at_click[0].startswith("支付待核验"))
        self.assertIn("余额复查确认支付成功", self.sheet.row[17])
        self.assertIn("540000", self.sheet.row[17])
        self.assertIn(self.tax_label, self.sheet.row[17])
        self.query.assert_called_once()
        self.register.assert_called_once()
        self.pay.click.assert_called_once()

    def test_warehouse_uses_its_own_wallet_and_waits_for_confirmed_credit(self):
        self.name = f"测试-{self.alias}-仓发"
        self.query.side_effect = [100000, 600000]
        self.assertEqual(self.execute()["status"], "success")
        self.browser.go_to.assert_called_once_with("https://seller.shopee.cn/portal/marketing/pas/index")
        self.assertEqual(self.prepare.call_args.kwargs["site_code"], self.site.SITE_CODE)
        self.assertEqual(self.prepare.call_args.kwargs["budget_days"], 7)
        self.assertEqual(self.query.call_count, 2)
        self.assertTrue(self.sheet.messages[0].startswith("支付待核验"))
        self.assertIn("余额复查确认支付成功", self.sheet.messages[1])
        self.pay.click.assert_called_once()

    def test_small_top_up_is_not_confirmed_by_an_unrelated_tiny_increase(self):
        self.prepare.return_value = (True, self.small_amount, "", "", "", "", 2)
        self.sheet.row[14] = self.small_amount
        self.principal.return_value = self.small_amount
        self.query.return_value = Decimal(100001)
        self.assertEqual(self.execute()["status"], "processing")
        self.assertNotIn("支付成功", self.sheet.row[17])
        self.register.assert_not_called()
        self.pay.click.assert_called_once()

    def test_custom_payment_disconnect_checks_balance_without_touching_sheet(self):
        self.settings.recharge_mode = "custom"
        self.settings.custom_recharge_items = [{"store_name": self.alias, "amount": "500000"}]
        self.stub(self.op, "WebdriverUtil", return_value=self.browser)
        self.stub(self.op, "sleep_or_stop")
        self.wait.return_value = ("processing", "invalid session id")
        self.assertEqual(self.execute()["status"], "corrected_success")
        self.assertEqual(self.sheet.messages, [])
        self.query.assert_called_once()
        self.pay.click.assert_called_once()
        self.prepare.assert_not_called()

    def test_reported_failure_then_late_credit_is_one_payment(self):
        self.wait.return_value = (False, "支付失败")
        self.query.side_effect = [100001, 99000, 599700]
        record = self.execute()
        self.assertEqual(record["status"], "corrected_success")
        self.assertTrue(record["corrected_to_success"])
        self.assertEqual(self.query.call_count, 3)
        self.assertIn("余额复查确认支付成功", self.sheet.row[17])
        self.errors.assert_not_called()
        self.pay.click.assert_called_once()

    def test_lost_click_response_never_reopens_checkout(self):
        self.pay.click.side_effect = InvalidSessionIdException("invalid session id")
        self.assertEqual(self.execute()["status"], "corrected_success")
        self.wait.assert_not_called()
        self.pay.click.assert_called_once()
        self.confirm.assert_called_once()
        self.query.assert_called_once()

    def test_unavailable_button_never_marks_payment_submitted(self):
        self.pay.is_enabled.return_value = False
        record = self.execute()
        self.assertEqual(record["status"], "failed")
        self.assertIn("未提交支付", self.sheet.row[17])
        self.assertFalse(self.browser._ads_payment_attempt.submitted)
        self.pay.click.assert_not_called()
        self.query.assert_not_called()
        self.release.assert_called_once()

    def test_same_attempt_cannot_be_reused_after_a_lost_response(self):
        self.pay.click.side_effect = InvalidSessionIdException("invalid session id")
        self.assertEqual(self.execute()["status"], "corrected_success")
        self.browser.move_to_click.reset_mock()
        with self.assertRaises(self.site.AdsDataValidationError):
            self.site.recharge_ads(self.browser, self.name, 500000)
        self.browser.move_to_click.assert_not_called()
        self.pay.click.assert_called_once()

    def test_no_payment_when_wallet_baseline_is_missing(self):
        self.stub(guard, "_read_balance_before_with_retries", return_value=None)
        self.assertEqual(self.execute()["status"], "failed")
        self.assertIn("未提交支付", self.sheet.row[17])
        self.reserve.assert_not_called()
        self.pay.click.assert_not_called()
        self.query.assert_not_called()

    def test_login_failure_never_counts_as_completed_or_rechecks_old_amount(self):
        self.login.return_value = False
        self.assertEqual(self.execute()["status"], "failed")
        self.prepare.assert_not_called()
        self.query.assert_not_called()
        self.pay.click.assert_not_called()
        self.register.assert_not_called()

    def test_collection_failure_never_checks_old_sheet_amount(self):
        self.prepare.side_effect = self.site.AdsDataValidationError("七天消耗待核验")
        record = self.execute()
        self.assertEqual(record["status"], "failed")
        self.assertEqual(record["recharge_amount"], "0")
        self.assertFalse(record["retry_balance_check"])
        self.pay.click.assert_not_called()
        self.query.assert_not_called()

    def test_unconfirmed_marker_prevents_click(self):
        self.sheet.on_write = lambda: self.sheet.row.__setitem__(17, "外部修改")
        self.assertEqual(self.execute()["status"], "failed")
        self.pay.click.assert_not_called()
        self.query.assert_not_called()
        self.release.assert_called_once()
        self.assertEqual(self.sheet.row[17], "外部修改")

    def test_operator_edit_during_checkout_is_preserved(self):
        self.pay.click.side_effect = lambda: self.sheet.row.__setitem__(17, "人工更新")
        record = self.execute()
        self.assertEqual(record["status"], "success")
        self.assertIn("写回未确认", record["message"])
        self.assertEqual(self.sheet.row[17], "人工更新")
        self.pay.click.assert_called_once()

    def test_stop_during_pending_write_clears_only_our_marker(self):
        self.sheet.on_write = self.stop.set
        self.assertEqual(self.execute()["status"], "skipped_stopped")
        self.assertIn("本次未提交支付", self.sheet.row[17])
        self.pay.click.assert_not_called()
        self.release.assert_called_once()
        self.query.assert_not_called()

    def test_deadline_cannot_be_crossed_during_marker_write(self):
        now = [0]
        with patch.object(self.site.time, "monotonic", side_effect=lambda: now[0]):
            attempt = self.site.PaymentAttempt(timeout=10)

            def write(message, **kwargs):
                now[0] = 11
                return message

            attempt.write_result = write
            with self.assertRaises(self.site.AdsDataValidationError):
                attempt.before_click(self.name, self.driver, 500000)
        self.assertFalse(attempt.submitted)

    def test_second_submit_cannot_enter_while_payment_marker_is_being_written(self):
        attempt = self.site.PaymentAttempt()

        def concurrent_call(*, message, checkout_amount):
            with self.assertRaises(self.site.AdsDataValidationError):
                attempt.before_click(self.name, self.driver, checkout_amount)
            return message

        attempt.write_result = concurrent_call
        attempt.before_click(self.name, self.driver, 500000)
        self.assertTrue(attempt.submitted)

    def test_payment_wait_still_running_cannot_overwrite_corrected_result(self):
        delayed = threading.Event()
        ready = threading.Event()
        finished = threading.Event()
        original_timeout = self.op._run_with_timeout

        def late_result(*_, **kw):
            ready.set()
            delayed.wait(5)
            return False, "支付失败"

        def force_timeout(action, seconds, message, log, on_timeout=None):
            if on_timeout is None:
                return original_timeout(action, seconds, message, log)

            def work():
                try:
                    action()
                finally:
                    finished.set()

            threading.Thread(target=work, daemon=True).start()
            self.assertTrue(ready.wait(5))
            on_timeout()
            raise self.op.StoreTaskTimeout(message)

        self.wait.side_effect = late_result
        self.stub(self.op, "_run_with_timeout", side_effect=force_timeout)
        try:
            self.assertEqual(self.execute()["status"], "corrected_success")
            self.assertIn("余额复查确认支付成功", self.sheet.row[17])
        finally:
            delayed.set()
            self.assertTrue(finished.wait(5))
        self.assertEqual(len(self.sheet.messages), 2)
        self.assertIn("余额复查确认支付成功", self.sheet.row[17])
        self.pay.click.assert_called_once()

    def test_no_retry_on_a_newly_blocked_row_or_changed_amount(self):
        self.sheet.row[17] = "支付待核验：先前已提交"
        result = budget.sync_verified_ads_budget(
            dtd=self.sheet, access_token="", union_id="", doc_id="", sheet_name="",
            store_name=self.name, site_code=self.site.SITE_CODE, expense_snapshot={}, balance=None,
        )
        self.assertFalse(result["ready"])
        self.assertEqual(self.sheet.row[17], "支付待核验：先前已提交")
        self.sheet.row[17] = "已核验：七天消耗"
        self.sheet.row[14] = 510000
        self.assertEqual(self.execute()["status"], "failed")
        self.pay.click.assert_not_called()
        self.assertEqual(self.sheet.messages, [])

    def test_final_write_is_still_bound_to_selected_alias(self):
        self.assertIsNone(selected_sheet_alias.get())
        self.stub(self.op, "select_sheet_targets", return_value=(
            [{"browserName": self.name}], {self.name: self.alias}, {},
        ))
        self.stub(self.op, "verify_selected_stores")
        self.settings.selected_stores = [{"store_name": self.name}]
        aliases = []
        self.sheet.on_write = lambda: aliases.append(selected_sheet_alias.get())
        self.assertEqual(self.execute()["status"], "success")
        self.assertEqual(aliases, [self.alias, self.alias])
        self.assertIsNone(selected_sheet_alias.get())


class VietnamCheckoutTests(_CheckoutCases, unittest.TestCase):
    site = vn_impl
    op = vn_op
    alias = "越南001"
    small_amount = 300000
    tax_label = "VAT"


class IndonesiaCheckoutTests(_CheckoutCases, unittest.TestCase):
    site = id_impl
    op = id_op
    alias = "印尼001"
    small_amount = 40000
    tax_label = "PPN"
