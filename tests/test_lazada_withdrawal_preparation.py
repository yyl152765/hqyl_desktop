"""Regression coverage for preparation failures before withdrawal collection."""
from __future__ import annotations

import json
import logging
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from selenium.common.exceptions import WebDriverException

from backend.services import lazada_balance_language as language
from backend.services import lazada_withdrawal_statistics as service
from test_lazada_balance_language import Driver, FIXTURE, Error, sync_playwright


class LoginPreparationTests(unittest.TestCase):
    def setUp(self):
        self.driver = Mock()
        self.driver.current_url = "https://gsp.lazada-seller.cn/page/login"
        self.util = SimpleNamespace(driver=self.driver)
        self.withdrawal = Mock()
        self.logger = Mock(spec=logging.Logger)

    def ensure(self):
        with patch.object(service.time, "sleep"):
            service._ensure_withdrawal_login(self.util, self.withdrawal, self.logger)

    def test_new_check_handles_login_page_after_extension_handoff(self):
        self.driver.current_url = "chrome-extension://fixture/index.html"
        def first_check(_):
            self.driver.current_url = "https://gsp.lazada-seller.cn/page/login"
            raise RuntimeError("未识别到 Lazada 已登录页面，请人工确认当前店铺状态")
        self.withdrawal._ensure_lazada_login.side_effect = first_check
        def wait(_):
            self.withdrawal._ensure_lazada_login.side_effect = None
        with patch.object(service.time, "sleep", side_effect=wait):
            service._ensure_withdrawal_login(self.util, self.withdrawal, self.logger)
        self.assertEqual(self.withdrawal._ensure_lazada_login.call_count, 2)
        self.driver.get.assert_not_called()
        self.driver.refresh.assert_not_called()
        self.driver.close.assert_not_called()

    def test_success_is_not_repeated(self):
        self.ensure()
        self.withdrawal._ensure_lazada_login.assert_called_once_with(self.util)
        self.logger.warning.assert_not_called()

    def test_loading_login_button_is_rechecked(self):
        self.withdrawal._ensure_lazada_login.side_effect = [
            RuntimeError("当前疑似登录页，但未找到登录按钮，请人工确认"), None,
        ]
        self.ensure()
        self.assertEqual(self.withdrawal._ensure_lazada_login.call_count, 2)

    def test_retry_budget_is_three_checks(self):
        self.withdrawal._ensure_lazada_login.side_effect = RuntimeError(
            "未识别到 Lazada 已登录页面，请人工确认当前店铺状态")
        with self.assertRaisesRegex(RuntimeError, "未识别到"):
            self.ensure()
        self.assertEqual(self.withdrawal._ensure_lazada_login.call_count, 3)
        self.assertEqual(self.logger.warning.call_count, 2)

    def test_permanent_login_failure_and_driver_disconnect_are_not_retried(self):
        for error in (
            RuntimeError("Lazada 跳转到注册页，尚未确认登录；请人工完成登录后重试"),
            RuntimeError("点击登录后仍未进入 Lazada Seller Center/GSP 首页，请检查紫鸟店铺登录态"),
            RuntimeError("密码错误"),
            WebDriverException("invalid session id"),
        ):
            with self.subTest(error=str(error)):
                self.withdrawal._ensure_lazada_login.reset_mock(side_effect=True)
                self.withdrawal._ensure_lazada_login.side_effect = error
                with self.assertRaises(type(error)):
                    self.ensure()
                self.assertEqual(self.withdrawal._ensure_lazada_login.call_count, 1)

    def test_untrusted_or_registration_page_does_not_receive_retry(self):
        for url in ("https://unrelated.invalid/login", "https://gsp.lazada.com/apps/register",
                    "http://gsp.lazada.com/page/login", "https://gsp.lazada.com:444/page/login"):
            with self.subTest(url=url):
                self.driver.current_url = url
                self.withdrawal._ensure_lazada_login.reset_mock(side_effect=True)
                self.withdrawal._ensure_lazada_login.side_effect = RuntimeError(
                    "未识别到 Lazada 已登录页面，请人工确认当前店铺状态")
                with self.assertRaisesRegex(RuntimeError, "未识别到"):
                    self.ensure()
                self.assertEqual(self.withdrawal._ensure_lazada_login.call_count, 1)


class LanguagePreparationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if sync_playwright is None:
            raise unittest.SkipTest("Playwright unavailable")
        cls.runtime = sync_playwright().start()
        cls.addClassCleanup(cls.runtime.stop)
        try:
            cls.browser = cls.runtime.chromium.launch(headless=True, channel="msedge")
        except Error:
            cls.browser = cls.runtime.chromium.launch(headless=True)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.context = self.browser.new_context(viewport={"width": 1500, "height": 900})
        self.addCleanup(self.context.close)
        self.page = self.context.new_page()
        self.page.set_default_timeout(1000)
        self.actions = []
        self.options = {}
        self.page.expose_binding("recordLanguageAction", lambda _, name, trusted: self.actions.append((name, trusted)))
        def fulfill(route):
            parsed = urlsplit(route.request.url)
            locale = parse_qs(parsed.query).get("locale", ["en_US"])[0]
            body = FIXTURE.replace("__OPTIONS__", json.dumps(self.options)).replace("__LOCALE__", json.dumps(locale))
            if self.options.get("balanceModal"):
                body = body.replace("</body>", """
<div role="dialog" style="position:fixed;inset:0;background:white;z-index:1000">
  <p>Seller balance updated</p><button onclick="this.parentNode.remove()">Close</button>
</div></body>""")
            route.fulfill(status=200, content_type="text/html", body=body)
        self.page.route("**/*", fulfill)
        self.driver = Driver(self.page)
        self.withdrawal = Mock()
        self.logger = Mock(spec=logging.Logger)

    def prepare(self, **options):
        self.options = options
        self.page.goto("https://sellercenter.lazada.vn/apps/balance?locale=en_US")
        return service._prepare_withdrawal_language(self.driver, self.withdrawal, self.logger, timeout=.6)

    def test_known_modal_is_closed_before_language_and_after_document_reload(self):
        result = self.prepare(balanceModal=True)
        self.assertEqual(result["language"], "zh_CN")
        self.assertEqual(self.page.locator('[role="dialog"]').count(), 0)
        self.assertEqual(self.actions, [("trigger", True), ("chinese", True)])
        self.assertEqual(self.withdrawal.close_lazada_popups.call_count, 2)

    def test_modal_arriving_after_first_cleanup_is_dismissed_on_retry(self):
        injected = False
        def show_late_modal(script):
            nonlocal injected
            if not injected and "lazada_seller_language_state" in script:
                injected = True
                self.assertEqual(self.withdrawal.close_lazada_popups.call_count, 1)
                self.assertEqual(self.page.locator('[role="dialog"]').count(), 0)
                self.page.evaluate("""() => {
                  const dialog = document.createElement('div');
                  dialog.setAttribute('role', 'dialog');
                  dialog.style.cssText = 'position:fixed;inset:0;background:white;z-index:1000';
                  dialog.innerHTML = '<p>Seller balance updated</p><button>Close</button>';
                  dialog.querySelector('button').onclick = () => dialog.remove();
                  document.body.append(dialog);
                }""")
        self.driver.after_execute = show_late_modal
        result = self.prepare()
        self.assertTrue(injected)
        self.assertEqual(result["language"], "zh_CN")
        self.logger.warning.assert_called_once_with(
            "语言菜单入口暂不可操作，清理已知弹窗后重试（%s/3）", 2)
        self.assertEqual(self.withdrawal.close_lazada_popups.call_count, 3)
        self.assertEqual(self.page.locator('[role="dialog"]').count(), 0)
        self.assertEqual(self.actions, [("trigger", True), ("chinese", True)])

    def test_unknown_obstruction_remains_blocked_after_bounded_retry(self):
        with self.assertRaisesRegex(language.LazadaLanguageError, "语言菜单入口被遮挡"):
            self.prepare(cover=True)
        self.assertEqual(self.withdrawal.close_lazada_popups.call_count, 3)
        self.assertEqual(self.actions, [])
        self.assertEqual(self.page.locator("#cover").count(), 1)

    def test_chinese_selection_without_verified_reload_is_never_repeated(self):
        with self.assertRaisesRegex(language.LazadaLanguageError, "未确认页面重载"):
            self.prepare(mode="silent")
        self.assertEqual(self.actions, [("trigger", True), ("chinese", True)])
        self.assertEqual(self.withdrawal.close_lazada_popups.call_count, 1)


class CollectionPreparationBoundaryTests(unittest.TestCase):
    def test_language_reload_merchant_change_stops_before_filter_or_collection(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            job = service.LazadaWithdrawalStatisticsQuery(company="fixture", username="fixture", password="fixture",
                country="MY", start_date="2026-11-01", end_date="2026-11-30", store_names=("Fixture",),
                collect_evidence=True, store_id="fixture-store")
            driver = Mock()
            driver.current_url = "https://sellercenter.lazada.com.my/apps/balance"
            driver.execute_script.side_effect = ["1001", "1002"]
            withdrawal = Mock()
            recorder = Mock()
            with patch.object(service, "_reference_modules", return_value=(None, withdrawal, None, Mock())), \
                 patch.object(service.time, "sleep"), \
                 patch.object(service, "_prepare_withdrawal_language"), \
                 patch.object(service, "_select_withdrawal_filter") as select_filter, \
                 patch.object(service, "_collect_verified_withdrawals") as collect, \
                 patch("backend.services.lazada_withdrawal_evidence.WithdrawalEvidenceRecorder", return_value=recorder):
                recorder.scope = {}
                result = service._process_ph_my(driver, job, "Fixture", root, Mock(spec=logging.Logger))
            self.assertEqual(result.status, "failed")
            self.assertIn("商户身份变化", result.message)
            select_filter.assert_not_called()
            collect.assert_not_called()
            recorder.capture_page_context.assert_not_called()


if __name__ == "__main__":
    unittest.main()
