"""Offline checks for Vietnam and Indonesia payment feedback after the final click."""

from contextlib import ExitStack
from pathlib import Path
import sys
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

from selenium.common.exceptions import InvalidSessionIdException
from selenium.webdriver.remote.remote_connection import RemoteConnection


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime" / "superbrowser_process"))
from implement.shopee import id_shopee_ads_recharge as id_impl
from implement.shopee import vn_shopee_ads_recharge as vn_impl


class Clock:
    def __init__(self):
        self.elapsed = 0.0

    def monotonic(self):
        return self.elapsed

    def sleep(self, seconds):
        self.elapsed += seconds


class _PaymentResultCases:
    def setUp(self):
        self.clock = Clock()
        self.config = SimpleNamespace(timeout=60)
        self.driver = SimpleNamespace(
            command_executor=SimpleNamespace(client_config=self.config),
            window_handles=["checkout"],
            switch_to=SimpleNamespace(window=Mock()),
        )
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(time, "monotonic", self.clock.monotonic))
        stack.enter_context(patch.object(time, "sleep", self.clock.sleep))
        self.popup = stack.enter_context(patch.object(self.site, "_get_payment_popup_text", return_value=""))
        self.body = stack.enter_context(patch.object(self.site, "_get_visible_body_text", return_value=""))

    def read(self, timeout=1):
        previous = self.config.timeout
        result = self.site._wait_for_payment_result(self.driver, timeout=timeout)
        self.assertEqual(self.config.timeout, previous)
        return result

    def test_explicit_success_title_or_standalone_result_line(self):
        for title in ("Payment Successful", "PAYMENT COMPLETED!", "支付成功。", "付款成功", self.success_title):
            with self.subTest(title=title):
                self.popup.return_value = title
                self.assertIs(self.read()[0], True)
        self.body.assert_not_called()
        self.popup.return_value = ""
        self.body.return_value = "Shopee\nPayment Successful!\nOK"
        self.assertIs(self.read()[0], True)

    def test_generic_or_negated_text_never_confirms_payment(self):
        for text in ("Completed", "成功", "Order Completed", "OK", "Not Payment Successful",
                     "是否支付成功？", "Payment Successful history", "Download failed", "Payment failed. Previous order completed",
                     "Payment Successful\nPayment Failed", "Payment Processing\nPayment Successful"):
            with self.subTest(text=text):
                self.body.return_value = text
                status, message = self.read()
                self.assertEqual(status, "processing")
                self.assertNotIn(text, message)

    def test_explicit_failure_popup_has_priority_over_background_history(self):
        self.body.return_value = "Payment Successful"
        for text in ("Payment Unsuccessful", "Payment failed!", "支付失败", self.failure_title):
            with self.subTest(text=text):
                self.popup.return_value = text
                self.assertIs(self.read()[0], False)
        self.body.assert_not_called()

    def test_local_processing_status_ignores_success_from_an_older_receipt(self):
        self.driver.window_handles = ["history", "checkout"]
        for text in self.processing_titles:
            with self.subTest(title=text):
                self.popup.side_effect = [text, self.success_title]
                self.assertEqual(self.read()[0], "processing")
                self.driver.switch_to.window.assert_called_once_with("checkout")
                self.driver.switch_to.window.reset_mock()

    def test_processing_can_resolve_inside_wait_budget(self):
        self.popup.side_effect = ["Payment Processing", "Payment Successful"]
        self.assertIs(self.read(timeout=3)[0], True)
        self.assertEqual(self.clock.elapsed, 2)
        self.body.assert_not_called()

    def test_processing_in_new_window_does_not_accept_an_older_receipt(self):
        self.driver.window_handles = ["history", "checkout"]
        self.popup.side_effect = ["Payment Processing", "Payment Successful"]
        self.assertEqual(self.read()[0], "processing")
        self.driver.switch_to.window.assert_called_once_with("checkout")

    def test_deadline_limits_each_store_without_mutating_global_timeout(self):
        observed = []
        self.driver.switch_to.window.side_effect = lambda _: observed.append(self.config.timeout)
        self.config.timeout = 0.5
        with patch.object(RemoteConnection, "set_timeout") as global_timeout:
            status, message = self.read(timeout=3)
        global_timeout.assert_not_called()
        self.assertEqual(status, "processing")
        self.assertIn("3 秒", message)
        self.assertEqual(self.clock.elapsed, 3)
        self.assertEqual(observed, [0.5, 0.25])

    def test_slow_command_does_not_trigger_more_reads_at_deadline(self):
        self.driver.window_handles = ["old", "checkout"]
        self.driver.switch_to.window.side_effect = lambda _: self.clock.sleep(1)
        self.assertEqual(self.read()[0], "processing")
        self.driver.switch_to.window.assert_called_once_with("checkout")
        self.popup.assert_not_called()
        self.body.assert_not_called()

    def test_result_returned_after_deadline_is_left_for_balance_review(self):
        def slow_result(_):
            self.clock.sleep(2)
            return "Payment Failed"

        self.popup.side_effect = slow_result
        self.assertEqual(self.read(timeout=1)[0], "processing")
        self.assertEqual(self.clock.elapsed, 2)
        self.body.assert_not_called()

    def test_disconnection_or_empty_window_list_needs_balance_review(self):
        self.driver.switch_to.window.side_effect = InvalidSessionIdException("private session data")
        status, message = self.read(timeout=150)
        self.assertEqual(status, "processing")
        self.assertNotIn("private session data", message)
        self.driver.window_handles = []
        self.assertEqual(self.read(timeout=150)[0], "processing")
        self.assertEqual(self.clock.elapsed, 0)

    def test_temporary_transport_failure_can_recover_without_resubmitting(self):
        self.popup.side_effect = [TimeoutError("unavailable"), "支付成功"]
        self.assertIs(self.read(timeout=3)[0], True)
        self.assertEqual(self.clock.elapsed, 2)

    def test_generic_ok_cannot_reverse_failure_or_timeout_after_single_click(self):
        for outcome in (False, "processing", True):
            with self.subTest(outcome=outcome), ExitStack() as stack:
                browser = Mock(driver=self.driver)
                pay_button = Mock()
                browser.find_element.side_effect = lambda by, xpath: pay_button if xpath == self.site.CONFIRM_BTN else object()
                browser.find_elements.return_value = [Mock(text="OK")]
                for name, result in (
                    ("_check_stop", None), ("_sleep_stop", None), ("close_alert", None),
                    ("_wait_for_visible_element_by_xpaths", Mock()),
                    ("wait_for_recharge_principal", "500000"),
                    ("_get_optional_currency_text", "40000"),
                    ("_wait_for_visible_text_by_xpaths", "540000"),
                    ("_ensure_credit_card_payment_selected", (True, "")),
                    ("_select_first_payoneer_card", (True, "")),
                ):
                    stack.enter_context(patch.object(self.site, name, return_value=result))
                wait = stack.enter_context(patch.object(self.site, "_wait_for_payment_result", return_value=(outcome, "待复查")))
                status, message = self.site.recharge_ads(browser, "测试店001", 500000)
                self.assertEqual(status, outcome)
                self.assertEqual("支付成功" in message, outcome is True)
                pay_button.click.assert_called_once_with()
                self.assertNotIn(call(pay_button), browser.move_to_click.call_args_list)
                browser.find_elements.assert_not_called()
                wait.assert_called_once_with(self.driver, timeout=self.site.PAYMENT_RESULT_TIMEOUT_SECONDS)


class VietnamPaymentResultTests(_PaymentResultCases, unittest.TestCase):
    site = vn_impl
    success_title = "Thanh toán thành công"
    failure_title = "Thanh toán thất bại"
    processing_titles = ("Đang xử lý thanh toán",)


class IndonesiaPaymentResultTests(_PaymentResultCases, unittest.TestCase):
    site = id_impl
    success_title = "Pembayaran Berhasil"
    failure_title = "Pembayaran Gagal"
    processing_titles = ("Pembayaran Diproses", "Pembayaran sedang diproses")


if __name__ == "__main__":
    unittest.main()
