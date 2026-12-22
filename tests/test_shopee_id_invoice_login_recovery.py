import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from backend.core.ziniao_browser import ZiniaoBrowserError, ZiniaoPageNavigatingError

from backend.services.shopee_id_invoice_gateway import ShopeeIdInvoiceGateway, INVOICE_URL, InvoiceExportError
from backend.services.shopee_id_login import LOGIN_PAGE_STATE, LOGIN_CLICK_GUARD_JS
from tests.shopee_id_fixtures import income_file
from tests.test_shopee_id_invoice_gateway import FakeWebDriverBrowser


LOGIN_URL = "https://accounts.shopee.co.id/seller/login"


class ReloginInvoiceBrowser(FakeWebDriverBrowser):
    def __init__(self, store, *, expire_after=0, repeat=False, change_row=False):
        super().__init__(store)
        self.expire_after = expire_after
        self.repeat = repeat
        self.change_row = change_row
        self.expirations = 0
        self.logged_out = False
        self.login_clicks = 0
        self.month_selections = 0
        self.url = INVOICE_URL
        self.navigations = []
        self.driver.get.side_effect = self.navigate

    def navigate(self, url):
        self.url = url
        self.navigations.append(url)

    def evaluate(self, store_id, script):
        if script == LOGIN_PAGE_STATE:
            return {"url": LOGIN_URL if self.logged_out else "https://seller.shopee.co.id/",
                    "login_page": self.logged_out, "seller_ready": not self.logged_out,
                    "password_count": 1, "account_count": 1, "account_filled": True,
                    "password_filled": True, "button_count": 1, "button_disabled": False,
                    "button_selector": "#login", "challenge": False}
        if self.download_call_count >= self.expire_after and (not self.expirations or self.repeat):
            self.logged_out = True
            self.expirations += 1
        state = super().evaluate(store_id, script)
        if self.logged_out:
            state["url"] = LOGIN_URL
        return state

    def click_verified(self, store_id, selector, guard):
        if selector == "#login":
            assert guard == LOGIN_CLICK_GUARD_JS
            self.login_clicks += 1
            self.logged_out = False
            self.selected_month_text = "November 2026"
            self.popper_open = False
            if self.change_row:
                self.month_rows["October 2026"][0]["description"] = "Changed invoice - October 2026"
        else:
            super().click_verified(store_id, selector, guard)

    def click(self, store_id, selector):
        if selector == self.options[2]["selector"]:
            self.month_selections += 1
        super().click(store_id, selector)


class InvoiceLoginRecoveryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = {"store_id": "synthetic", "store_name": "Test-印尼001", "platform_name": "Shopee"}
        self.income_calls = 0

    def export(self, browser):
        gateway = ShopeeIdInvoiceGateway(browser.profile, browser=browser, timeout=.3,
                                         download_timeout=.3, autofill_timeout=.2,
                                         verify_wait_timeout=.2, poll_interval=.01)
        gateway.preflight([self.store])
        def income(_browser, _store, month, folder, **kwargs):
            self.income_calls += 1
            self.assertTrue(callable(kwargs["recover_login"]))
            return income_file(folder, month)
        with patch("backend.services.shopee_id_invoice_gateway.export_monthly_income_report", side_effect=income):
            return gateway.export(self.store, "2026-10", self.root / "download")

    def test_login_at_invoice_entry_reselects_month_and_downloads(self):
        browser = ReloginInvoiceBrowser(self.store)
        result = self.export(browser)
        self.assertEqual(result["file_count"], 7)
        self.assertEqual(browser.login_clicks, 1)
        self.assertEqual(browser.month_selections, 1)
        self.assertEqual(browser.navigations, [INVOICE_URL, INVOICE_URL])

    def test_mid_invoice_login_keeps_completed_download_and_revalidates_month(self):
        browser = ReloginInvoiceBrowser(self.store, expire_after=1)
        result = self.export(browser)
        self.assertEqual(result["file_count"], 7)
        self.assertEqual(browser.login_clicks, 1)
        self.assertEqual(browser.month_selections, 2)
        self.assertEqual(browser.download_call_count, 6)
        self.assertEqual(self.income_calls, 1)
        self.assertEqual(len(set(f["path"] for f in result["files"])), 7)

    def test_changed_row_after_login_preserves_first_pdf_and_stops(self):
        browser = ReloginInvoiceBrowser(self.store, expire_after=1, change_row=True)
        with self.assertRaisesRegex(InvoiceExportError, "描述或日期") as caught:
            self.export(browser)
        self.assertEqual(browser.download_call_count, 1)
        self.assertEqual(len(caught.exception.partial_files), 2)
        self.assertTrue(all(Path(f["path"]).is_file() for f in caught.exception.partial_files))

    def test_second_login_loss_does_not_resubmit(self):
        browser = ReloginInvoiceBrowser(self.store, repeat=True)
        with self.assertRaises(InvoiceExportError):
            self.export(browser)
        self.assertEqual(browser.login_clicks, 1)
        self.assertEqual(browser.download_call_count, 0)

    def test_navigation_read_is_retried_before_login_classification(self):
        browser = ReloginInvoiceBrowser(self.store)
        evaluate = browser.evaluate
        calls = 0
        def navigating(store_id, script):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise ZiniaoPageNavigatingError("navigation")
            return evaluate(store_id, script)
        browser.evaluate = navigating
        with patch("backend.services.shopee_id_login.time.sleep"):
            result = self.export(browser)
        self.assertEqual(browser.login_clicks, 1)
        self.assertEqual(result["file_count"], 7)

    def test_repeated_navigation_read_is_bounded_and_general_errors_not_retried(self):
        from backend.services.shopee_id_login import read_shopee_page_state
        from unittest.mock import Mock
        for error, expected_calls in ((ZiniaoPageNavigatingError("navigation"), 5),
                                      (ZiniaoBrowserError("connection failed"), 1)):
            browser = Mock()
            browser.evaluate.side_effect = error
            with patch("backend.services.shopee_id_login.time.sleep"), self.assertRaises(type(error)):
                read_shopee_page_state(browser, "synthetic", "snapshot")
            self.assertEqual(browser.evaluate.call_count, expected_calls)
            browser.click.assert_not_called()

