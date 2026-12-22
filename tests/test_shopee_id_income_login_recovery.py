from __future__ import annotations

from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from backend.core.ziniao_browser import ZiniaoBrowserError
from backend.services import shopee_id_income_report as income
from backend.services.shopee_id_login import ShopeeLoginRequired
from tests.test_shopee_id_income_report import ReportBrowser, history_row


LOGIN_URL = "https://accounts.shopee.co.id/seller/login"


class RedirectingReportBrowser(ReportBrowser):
    def __init__(self, pages=None, *, logged_out=False, on_next=False, after_export=False):
        super().__init__(pages)
        self.logged_out = logged_out
        self.redirect_on_next = on_next
        self.redirect_after_export = after_export
        self.redirect_every_navigation = False

    def navigate(self, url):
        super().navigate(url)
        if self.redirect_every_navigation:
            self.logged_out = True

    def evaluate(self, store_id, script):
        if self.logged_out:
            # A login page does not need to expose finance-specific fields.
            return {"url": LOGIN_URL}
        return super().evaluate(store_id, script)

    def click(self, store_id, selector):
        super().click(store_id, selector)
        if selector == "#next" and self.redirect_on_next:
            self.redirect_on_next = False
            self.logged_out = True
        elif selector == "#export" and self.redirect_after_export:
            self.redirect_after_export = False
            self.logged_out = True

    def recover(self):
        self.logged_out = False
        return True


class IncomeLoginRecoveryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name) / "income"

    def export(self, browser, **kwargs):
        return income.export_monthly_income_report(
            browser, "synthetic", "2026-10", self.directory,
            timeout=.15, generation_timeout=.2, download_timeout=.2,
            poll_interval=.01, refresh_interval=.01, **kwargs,
        )

    def test_initial_login_recovers_once_and_downloads_from_fixed_history_page(self):
        browser = RedirectingReportBrowser(logged_out=True)
        recover = Mock(side_effect=browser.recover)
        result = self.export(browser, recover_login=recover)
        recover.assert_called_once_with()
        self.assertEqual(browser.navigations, [income.MY_REPORTS_INCOME_URL])
        self.assertEqual(browser.clicks, ["#download-1"])
        self.assertEqual(result["source"], "history")
        self.assertTrue(Path(result["path"]).is_file())

    def test_second_page_login_restarts_scan_from_page_one(self):
        browser = RedirectingReportBrowser(
            [[history_row("2026-09")], [history_row()]], on_next=True,
        )
        recover = Mock(side_effect=browser.recover)
        result = self.export(browser, recover_login=recover)
        recover.assert_called_once_with()
        self.assertEqual(browser.navigations, [income.MY_REPORTS_INCOME_URL])
        self.assertEqual(browser.clicks, ["#next", "#next", "#download-1"])
        self.assertEqual(result["history_page"], 2)
        self.assertEqual(result["source"], "history")

    def test_login_after_export_waits_for_history_without_resubmitting(self):
        browser = RedirectingReportBrowser([[]], after_export=True)
        recover = Mock(side_effect=browser.recover)
        result = self.export(browser, recover_login=recover)
        recover.assert_called_once_with()
        self.assertEqual(browser.clicks.count("#export"), 1)
        self.assertEqual(browser.clicks.count("#download-1"), 1)
        self.assertEqual(result["source"], "generated")

    def test_missing_history_after_export_and_recovery_never_resubmits(self):
        browser = RedirectingReportBrowser([[]], after_export=True)

        def recover():
            browser.pages = [[]]
            return browser.recover()

        recovery = Mock(side_effect=recover)
        with self.assertRaisesRegex(ValueError, "生成超时.*未重复点击 Export"):
            self.export(browser, recover_login=recovery)
        recovery.assert_called_once_with()
        self.assertEqual(browser.clicks, ["#export"])

    def test_login_reported_during_export_call_also_preserves_submission(self):
        browser = RedirectingReportBrowser([[]])
        original_click = browser.click

        def interrupted_click(store_id, selector):
            original_click(store_id, selector)
            if selector == "#export":
                browser.logged_out = True
                raise ShopeeLoginRequired()

        browser.click = interrupted_click
        recover = Mock(side_effect=browser.recover)
        result = self.export(browser, recover_login=recover)
        recover.assert_called_once_with()
        self.assertEqual(browser.clicks.count("#export"), 1)
        self.assertEqual(result["source"], "generated")

    def test_uncertain_click_error_is_not_treated_as_login_or_retried(self):
        browser = RedirectingReportBrowser([[]])
        original_click = browser.click

        def uncertain_click(store_id, selector):
            original_click(store_id, selector)
            if selector == "#export":
                raise ZiniaoBrowserError("点击回执未确认")

        browser.click = uncertain_click
        recover = Mock(side_effect=browser.recover)
        with self.assertRaisesRegex(ZiniaoBrowserError, "点击回执未确认"):
            self.export(browser, recover_login=recover)
        recover.assert_not_called()
        self.assertEqual(browser.clicks, ["#export"])

    def test_absent_or_unsuccessful_recovery_preserves_login_failure(self):
        for recovery in (None, Mock(return_value=False)):
            with self.subTest(recovery_present=recovery is not None):
                browser = RedirectingReportBrowser(logged_out=True)
                with self.assertRaisesRegex(ShopeeLoginRequired, "登录已失效"):
                    self.export(browser, recover_login=recovery)
                self.assertEqual(browser.clicks, [])
                self.assertEqual(browser.navigations, [])
                if recovery is not None:
                    recovery.assert_called_once_with()

    def test_repeated_login_after_recovery_is_not_retried_again(self):
        browser = RedirectingReportBrowser(logged_out=True)

        def recover():
            browser.redirect_every_navigation = True
            return browser.recover()

        recovery = Mock(side_effect=recover)
        with self.assertRaisesRegex(ShopeeLoginRequired, "登录已失效"):
            self.export(browser, recover_login=recovery)
        recovery.assert_called_once_with()
        self.assertEqual(browser.navigations, [income.MY_REPORTS_INCOME_URL])
        self.assertEqual(browser.clicks, [])

    def test_unrelated_host_never_invokes_login_recovery(self):
        browser = RedirectingReportBrowser()
        browser.url = "https://accounts.shopee.co.id.evil.test/seller/login"
        recovery = Mock(side_effect=browser.recover)
        with self.assertRaisesRegex(ValueError, "不是 Shopee 印尼卖家中心"):
            self.export(browser, recover_login=recovery)
        recovery.assert_not_called()
        self.assertEqual(browser.clicks, [])


if __name__ == "__main__":
    unittest.main()
