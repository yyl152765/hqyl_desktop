import sys
import threading
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import Mock, call, patch

SUPERBROWSER_ROOT = Path(__file__).resolve().parents[1] / "runtime" / "superbrowser_process"
if str(SUPERBROWSER_ROOT) not in sys.path:
    sys.path.insert(0, str(SUPERBROWSER_ROOT))

from implement.shopee import id_shopee_ads_recharge as id_impl
from implement.shopee import vn_shopee_ads_recharge as vn_impl
from util.stop_control import StopRequestedError


class _InitialCreditRetryCases:
    def setUp(self):
        self.browser = Mock()
        self.event = threading.Event()
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(self.site, "stop_event", self.event))
        self.stack.enter_context(patch.object(self.site, "_sleep_stop"))
        self.stack.enter_context(patch.object(self.site, "_short_page_context", return_value=""))
        self.close_alert = self.stack.enter_context(patch.object(self.site, "close_alert"))
        self.logger = self.stack.enter_context(patch.object(self.site, "log"))

    def test_empty_first_read_reenters_original_wallet_and_requires_two_stable_reads(self):
        balance = Mock(text=f"{self.currency}250.000")
        candidate = (balance, 250000, balance.text)
        with (
            patch.object(self.site.time, "time", side_effect=[0, 0, 2, 3, 3, 3.5]),
            patch.object(self.site.time, "sleep"),
            patch.object(self.site, "_find_ads_credit_candidate", side_effect=[
                (None, None, ""), candidate, candidate,
            ]) as read,
        ):
            result = self.site._wait_for_ads_credit(
                self.browser, "测试店铺", timeout=1, retry_wallet_url=self.site.DEFAULT_ADS_WALLET_URL,
            )
        self.assertEqual(result, (balance, 250000, ""))
        self.assertEqual(read.call_args_list, [call(self.browser.driver, self.site.ADS_CREDIT_FALLBACKS)] * 3)
        self.assertEqual(self.close_alert.call_args_list, [call(self.browser)] * 2)
        self.browser.go_to.assert_called_once_with(self.site.DEFAULT_ADS_WALLET_URL)

    def test_no_reload_for_unparseable_candidate_or_noninitial_read(self):
        for text, url in ((f"过去 7 天的回扣: {self.currency}0", self.site.DEFAULT_ADS_WALLET_URL), ("", None)):
            with self.subTest(text=text), patch.object(
                self.site, "_wait_for_amount_element_by_xpaths", return_value=(None, 0, text),
            ) as read:
                _, _, error = self.site._wait_for_ads_credit(self.browser, "测试店铺", retry_wallet_url=url)
                self.assertIn("未可靠识别", error)
                read.assert_called_once()
                self.browser.go_to.assert_not_called()

    def test_zero_follows_existing_balance_recheck_without_navigation(self):
        zero = Mock(text=f"{self.currency}0")
        full = Mock(text=f"{self.currency}250.000")
        with patch.object(self.site, "_wait_for_amount_element_by_xpaths", side_effect=[
            (zero, 0, zero.text), (full, 250000, full.text),
        ]):
            result = self.site._wait_for_ads_credit(self.browser, "测试店铺", retry_wallet_url=self.site.DEFAULT_ADS_WALLET_URL)
        self.assertEqual(result, (full, 250000, ""))
        self.browser.go_to.assert_not_called()

    def test_stop_after_first_read_prevents_navigation(self):
        def missing(*args, **kwargs):
            self.event.set()
            return None, 0, ""

        with (
            patch.object(self.site, "_wait_for_amount_element_by_xpaths", side_effect=missing),
            self.assertRaises(StopRequestedError),
        ):
            self.site._wait_for_ads_credit(self.browser, "测试店铺", retry_wallet_url=self.site.DEFAULT_ADS_WALLET_URL)
        self.browser.go_to.assert_not_called()

    def test_stop_during_navigation_prevents_second_read(self):
        self.browser.go_to.side_effect = lambda url: self.event.set()
        with (
            patch.object(self.site, "_wait_for_amount_element_by_xpaths", return_value=(None, 0, "")) as read,
            self.assertRaises(StopRequestedError),
        ):
            self.site._wait_for_ads_credit(self.browser, "测试店铺", retry_wallet_url=self.site.DEFAULT_ADS_WALLET_URL)
        read.assert_called_once()

    def test_reload_error_does_not_expose_browser_details(self):
        self.browser.go_to.side_effect = self.site.WebDriverException("sensitive-driver-details")
        with patch.object(self.site, "_wait_for_amount_element_by_xpaths", return_value=(None, 0, "")):
            _, _, error = self.site._wait_for_ads_credit(
                self.browser, "测试店铺", retry_wallet_url=self.site.DEFAULT_ADS_WALLET_URL,
            )
        self.assertIn("已停止充值", error)
        self.assertNotIn("sensitive-driver-details", error + str(self.logger.mock_calls))

    def test_both_wallet_routes_stop_and_mark_pending_once_when_retry_is_empty(self):
        for name, url in (
            ("测试普通店", self.site.DEFAULT_ADS_WALLET_URL),
            ("测试仓发店", "https://seller.shopee.cn/portal/marketing/pas/index"),
        ):
            self.browser.reset_mock()
            with (
                self.subTest(name=name),
                patch.object(self.site, "WebdriverUtil", return_value=self.browser),
                patch.object(self.site, "_ensure_login", return_value=True),
                patch.object(self.site, "ads_wallet_url", self.site.DEFAULT_ADS_WALLET_URL),
                patch.object(self.site, "_wait_for_amount_element_by_xpaths", return_value=(None, 0, "")) as read,
                patch.object(self.site, "mark_ads_pending_review") as pending,
                patch.object(self.site, "prepare_verified_ads_budget") as budget,
                patch.object(self.site, "recharge_ads") as pay,
                patch.object(self.site, "_write_error"),
            ):
                result = getattr(self.site, f"{self.site.SITE_CODE}_shopee_ads_recharge")(
                    self.browser.driver, name, budget_days=14,
                )
                self.assertEqual(result["status"], "failed")
                self.assertEqual(self.browser.go_to.call_args_list, [call(url), call(url)])
                self.assertEqual(read.call_count, 2)
                pending.assert_called_once()
                self.assertEqual(pending.call_args.kwargs["budget_days"], 14)
                budget.assert_not_called()
                pay.assert_not_called()


class VietnamInitialCreditRetryTests(_InitialCreditRetryCases, unittest.TestCase):
    site = vn_impl
    currency = "₫"


class IndonesiaInitialCreditRetryTests(_InitialCreditRetryCases, unittest.TestCase):
    site = id_impl
    currency = "Rp"
