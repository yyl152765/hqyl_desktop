"""Synthetic regressions for Shopee Indonesia login recovery; no real accounts."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import threading
import unittest
from unittest.mock import patch

from backend.core.ziniao_browser import (
    ZiniaoBrowserError, ZiniaoClickNotDispatchedError, ZiniaoPageNavigatingError,
)
from backend.services import shopee_id_login as login

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


LOGIN_URL = "https://accounts.shopee.co.id/seller/login"
SELLER_URL = "https://seller.shopee.co.id/"


def login_state(**changes):
    state = {
        "url": LOGIN_URL, "login_page": True, "seller_ready": False,
        "account_count": 1, "password_count": 1, "button_count": 1,
        "account_filled": True, "password_filled": True,
        "button_disabled": False, "button_selector": "#login",
        "challenge": False, "login_error": False,
    }
    return {**state, **changes}


def seller_state(**changes):
    return login_state(url=SELLER_URL, login_page=False, seller_ready=True,
                       account_count=0, password_count=0, button_count=0,
                       button_selector="", **changes)


class ScriptedBrowser:
    def __init__(self, states, click_errors=()):
        self.states = list(states)
        self.click_errors = list(click_errors)
        self.reads = []
        self.clicks = []
        self.auth_failed = False

    def evaluate(self, store_id, script):
        assert script == login.LOGIN_PAGE_STATE
        self.reads.append(store_id)
        state = self.states.pop(0) if len(self.states) > 1 else self.states[0]
        if isinstance(state, Exception):
            raise state
        return copy.deepcopy(state)

    def click_verified(self, store_id, selector, guard):
        self.clicks.append((store_id, selector, guard))
        if self.click_errors:
            error = self.click_errors.pop(0)
            if error is not None:
                raise error


class LoginRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.now = 0.0
        self.sleep_hook = None
        clock = patch.object(login.time, "monotonic", side_effect=lambda: self.now)
        pause = patch.object(login.time, "sleep", side_effect=self.sleep)
        clock.start()
        pause.start()
        self.addCleanup(clock.stop)
        self.addCleanup(pause.stop)

    def sleep(self, seconds):
        self.now += seconds
        if self.sleep_hook:
            self.sleep_hook()

    def recover(self, browser, **kwargs):
        options = dict(autofill_timeout=.12, wait_timeout=.08, poll_interval=.01)
        options.update(kwargs)
        return login.recover_shopee_login(browser, "synthetic-store", **options)

    def test_only_exact_https_indonesia_login_addresses_are_recognized(self):
        for url in (
            LOGIN_URL, LOGIN_URL + "/?next=private", LOGIN_URL.replace(".id/", ".id:443/"),
            "https://seller.shopee.co.id/account/signin",
            "https://seller.shopee.co.id/account/login",
            "https://seller.shopee.co.id/buyer/login",
        ):
            with self.subTest(url=url):
                self.assertTrue(login.is_shopee_login_url(url))
        for url in (
            "http://accounts.shopee.co.id/seller/login",
            "https://accounts.shopee.co.id.evil.test/seller/login",
            "https://accounts.shopee.com.my/seller/login",
            "https://accounts.shopee.co.id:444/seller/login",
            "https://accounts.shopee.co.id:not-a-port/seller/login",
            "https://synthetic:secret@accounts.shopee.co.id/seller/login",
            "https://accounts.shopee.co.id/seller/login-extra",
            "https://accounts.shopee.co.id/seller/login/nested",
            "https://seller.shopee.co.id/portal/finance/income", "", "https://[",
        ):
            with self.subTest(url=url):
                self.assertFalse(login.is_shopee_login_url(url))

    def test_prefilled_form_submits_once_then_requires_two_seller_observations(self):
        browser = ScriptedBrowser([login_state(), seller_state(), seller_state()])
        messages = []
        self.assertTrue(self.recover(browser, progress=messages.append))
        self.assertEqual(browser.clicks, [("synthetic-store", "#login", login.LOGIN_CLICK_GUARD_JS)])
        self.assertEqual(browser.reads, ["synthetic-store"] * 3)
        self.assertTrue(any("已点击 LOG IN" in text for text in messages))
        self.assertTrue(any("登录已恢复" in text for text in messages))

    def test_waits_for_both_autofilled_fields_and_enabled_button(self):
        browser = ScriptedBrowser([
            login_state(account_filled=False, password_filled=False),
            login_state(password_filled=False), login_state(button_disabled=True),
            login_state(), seller_state(), seller_state(),
        ])
        self.assertTrue(self.recover(browser))
        self.assertEqual(len(browser.reads), 6)
        self.assertEqual(len(browser.clicks), 1)
        self.assertGreaterEqual(self.now, .05)

    def test_known_undispatched_click_rereads_and_uses_fresh_selector(self):
        browser = ScriptedBrowser([
            login_state(button_selector="#old"), login_state(button_selector="#new"),
            login_state(button_selector="#new"), seller_state(), seller_state(),
        ], [ZiniaoClickNotDispatchedError("not dispatched"), None])
        self.assertTrue(self.recover(browser))
        self.assertEqual([call[1] for call in browser.clicks], ["#old", "#new"])
        self.assertEqual(len(browser.reads), 5)

    def test_uncertain_click_is_observed_without_second_submission(self):
        browser = ScriptedBrowser([
            login_state(), login_state(), seller_state(), seller_state(),
        ], [ZiniaoBrowserError("uncertain transport result")])
        messages = []
        self.assertTrue(self.recover(browser, progress=messages.append))
        self.assertEqual(len(browser.clicks), 1)
        self.assertTrue(any("不重复提交" in text for text in messages))

    def test_still_on_login_after_click_times_out_without_resubmitting(self):
        for click_error in (None, ZiniaoBrowserError("uncertain result")):
            with self.subTest(uncertain=click_error is not None):
                browser = ScriptedBrowser([login_state()], [click_error])
                with self.assertRaisesRegex(ValueError, "已提交一次登录"):
                    self.recover(browser)
                self.assertEqual(len(browser.clicks), 1)

    def test_missing_autofill_or_disabled_button_times_out_without_click(self):
        for state, message in (
            (login_state(password_filled=False), "填充.*超时"),
            (login_state(account_filled=False), "填充.*超时"),
            (login_state(button_disabled=True), "按钮可点击超时"),
        ):
            with self.subTest(state=state), self.assertRaisesRegex(ValueError, message):
                browser = ScriptedBrowser([state])
                try:
                    self.recover(browser)
                finally:
                    self.assertEqual(browser.clicks, [])

    def test_challenge_ambiguity_and_login_error_stop_before_submission(self):
        for changes, message in (
            ({"challenge": True}, "OTP/Captcha"),
            ({"password_count": 2}, "不唯一"),
            ({"account_count": 2}, "不唯一"),
            ({"button_count": 2}, "不唯一"),
            ({"login_error": True}, "未接受"),
        ):
            with self.subTest(changes=changes):
                browser = ScriptedBrowser([login_state(**changes)])
                with self.assertRaisesRegex(ValueError, message):
                    self.recover(browser)
                self.assertEqual(browser.clicks, [])

    def test_untrusted_address_never_receives_click_even_with_ready_fields(self):
        for url in (
            "https://accounts.shopee.co.id.evil.test/seller/login",
            "http://accounts.shopee.co.id/seller/login",
            "https://accounts.shopee.co.id:444/seller/login",
            "https://synthetic:secret@accounts.shopee.co.id/seller/login",
            "https://accounts.shopee.co.id/seller/login/other",
        ):
            with self.subTest(url=url):
                browser = ScriptedBrowser([login_state(url=url)])
                with self.assertRaisesRegex(ValueError, "已离开"):
                    self.recover(browser)
                self.assertEqual(browser.clicks, [])

    def test_pause_before_or_during_autofill_stops_without_submission(self):
        for already_paused in (True, False):
            with self.subTest(already_paused=already_paused):
                stop = threading.Event()
                if already_paused:
                    stop.set()
                else:
                    self.sleep_hook = stop.set
                browser = ScriptedBrowser([login_state(password_filled=False)])
                with self.assertRaisesRegex(ValueError, "已暂停"):
                    self.recover(browser, stop_event=stop)
                self.assertEqual(browser.clicks, [])
                self.assertEqual(len(browser.reads), int(not already_paused))

    def test_transient_navigation_is_retried_and_resets_seller_confirmation(self):
        browser = ScriptedBrowser([
            ZiniaoPageNavigatingError("navigation"), login_state(), seller_state(),
            ZiniaoPageNavigatingError("navigation"), seller_state(), seller_state(),
        ])
        self.assertTrue(self.recover(browser))
        self.assertEqual(len(browser.reads), 6)
        self.assertEqual(len(browser.clicks), 1)

    def test_client_auth_failure_is_propagated_without_retries(self):
        browser = ScriptedBrowser([login_state()], [ZiniaoBrowserError("client expired", auth=True)])
        with self.assertRaises(ZiniaoBrowserError) as caught:
            self.recover(browser)
        self.assertTrue(caught.exception.auth)
        self.assertEqual(len(browser.reads), 1)
        self.assertEqual(len(browser.clicks), 1)


LOGIN_HTML = """<!doctype html><html><body><div id="app">
  <form onsubmit="event.preventDefault()">
    <input type="text" name="loginKey" placeholder="Phone number / Username / Email" autocomplete="on">
    <div><input type="password" name="password" placeholder="Password" autocomplete="current-password">
      <button id="eye" type="submit" aria-label="Show password"></button></div>
    <button type="submit" class="login-submit">LOG IN</button>
  </form>
  <button id="facebook" type="submit">Facebook</button>
  <button id="google" type="submit">Google</button>
  <button id="main-sub" type="submit">Login with Main/Sub Account</button>
  <button id="outside-login">LOG IN</button>
</div></body></html>"""


@unittest.skipIf(sync_playwright is None, "Playwright is optional for synthetic DOM evaluation")
class LoginDOMTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.runtime = sync_playwright().start()
        try:
            edge = Path("C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe")
            cls.browser = cls.runtime.chromium.launch(
                headless=True, executable_path=str(edge) if edge.is_file() else None)
        except Exception:
            cls.runtime.stop()
            raise

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.runtime.stop()

    def setUp(self):
        self.context = self.browser.new_context()
        self.addCleanup(self.context.close)
        self.page = self.context.new_page()
        self.page.route("**/*", lambda route: route.fulfill(content_type="text/html", body=LOGIN_HTML))
        self.page.goto(LOGIN_URL + "?next=synthetic-private-token")
        self.guard = "(el) => {" + login.LOGIN_CLICK_GUARD_JS.replace("arguments[0]", "el") + "}"

    def state(self):
        return json.loads(self.page.evaluate(login.LOGIN_PAGE_STATE))

    def filled_form(self):
        self.page.locator('input[name="loginKey"]').fill("synthetic-private-username")
        self.page.locator('input[name="password"]').fill("synthetic-private-password")

    def allowed(self, selector=".login-submit"):
        return self.page.locator(selector).evaluate(self.guard)

    def test_observed_form_uniquely_identifies_login_without_revealing_credentials(self):
        self.filled_form()
        state = self.state()
        self.assertEqual((state["account_count"], state["password_count"], state["button_count"]), (1, 1, 1))
        self.assertTrue(state["account_filled"])
        self.assertTrue(state["password_filled"])
        self.assertEqual(self.page.locator(state["button_selector"]).count(), 1)
        self.assertEqual(self.page.locator(state["button_selector"]).inner_text(), "LOG IN")
        self.assertEqual(state["url"], LOGIN_URL)
        serialized = json.dumps(state)
        for secret in ("synthetic-private-username", "synthetic-private-password", "synthetic-private-token"):
            self.assertNotIn(secret, serialized)
        self.assertTrue(self.allowed(state["button_selector"]))
        for selector in ("#eye", "#facebook", "#google", "#main-sub", "#outside-login"):
            self.assertFalse(self.allowed(selector), selector)

    def test_empty_focused_fields_and_disabled_button_never_pass_guard(self):
        self.page.locator('input[name="password"]').focus()
        self.assertFalse(self.state()["password_filled"])
        self.assertFalse(self.allowed())
        self.page.locator('input[name="password"]').evaluate("e => e.removeAttribute('placeholder')")
        self.assertFalse(self.state()["password_filled"])
        self.assertFalse(self.allowed())
        self.filled_form()
        self.page.locator(".login-submit").evaluate("e => e.disabled = true")
        self.assertTrue(self.state()["button_disabled"])
        self.assertFalse(self.allowed())
        self.page.locator(".login-submit").evaluate("e => {e.disabled=false;e.setAttribute('aria-disabled','true')}")
        self.assertFalse(self.allowed())

    def test_visual_autofill_survives_private_value_getter(self):
        self.filled_form()
        self.page.locator('input[name="password"]').evaluate("""e => {
            Object.defineProperty(e, 'value', {get() {throw Error('private getter unavailable')}});
        }""")
        self.assertTrue(self.state()["password_filled"])
        self.assertTrue(self.allowed())
        self.page.locator('input[name="loginKey"]').fill("")
        self.page.locator('input[name="loginKey"]').evaluate("""e => {
            const matches=e.matches.bind(e);
            e.matches=s => s === ':-webkit-autofill' || matches(s);
            Object.defineProperty(e, 'value', {get() {throw Error('private getter unavailable')}});
        }""")
        self.assertTrue(self.state()["account_filled"])
        self.assertTrue(self.allowed())

    def test_visible_captcha_or_otp_blocks_submit_but_hidden_widget_does_not(self):
        self.filled_form()
        for html in (
            '<div id="captcha-slider">Slide to verify</div>',
            '<input autocomplete="one-time-code">',
            '<div role="dialog">Enter verification code</div>',
        ):
            with self.subTest(html=html):
                self.page.locator("body").evaluate("(e, html) => {const block=document.createElement('section');block.id='challenge-fixture';block.innerHTML=html;e.append(block)}", html)
                self.assertTrue(self.state()["challenge"])
                self.assertFalse(self.allowed())
                self.page.locator("#challenge-fixture").evaluate("e => e.style.display='none'")
                self.assertFalse(self.state()["challenge"])
                self.assertTrue(self.allowed())
                self.page.locator("#challenge-fixture").evaluate("e => e.remove()")

    def test_empty_anti_fraud_captcha_container_does_not_block_login(self):
        self.filled_form()
        self.page.locator("body").evaluate("""e => {
            const container = document.createElement('div');
            container.id = 'anti_fraud_captcha';
            container.style.width = '1920px';
            e.append(container);
        }""")
        captcha = self.page.locator("#anti_fraud_captcha")
        # The real login page retains this block even without a challenge.
        # A nonempty getClientRects() alone does not establish visibility.
        rect = captcha.evaluate("""e => ({count:e.getClientRects().length,
            width:e.getBoundingClientRect().width,height:e.getBoundingClientRect().height})""")
        self.assertEqual(rect, {"count": 1, "width": 1920, "height": 0})
        self.assertFalse(self.state()["challenge"])
        self.assertTrue(self.allowed())

        captcha.evaluate("e => e.innerHTML='<div style=\"height:40px\">Slide to verify</div>'")
        self.assertGreater(captcha.evaluate("e => e.getBoundingClientRect().height"), 0)
        self.assertTrue(self.state()["challenge"])
        self.assertFalse(self.allowed())

        captcha.evaluate("e => e.replaceChildren()")
        self.assertEqual(captcha.evaluate("e => e.getBoundingClientRect().height"), 0)
        self.assertFalse(self.state()["challenge"])
        self.assertTrue(self.allowed())

    def test_ambiguous_form_or_platform_error_never_passes_guard(self):
        self.filled_form()
        self.page.locator("form").evaluate("e => e.insertAdjacentHTML('beforeend','<button id=duplicate>LOG IN</button>')")
        self.assertEqual(self.state()["button_count"], 2)
        self.assertFalse(self.allowed())
        self.page.locator("#duplicate").evaluate("e => e.remove()")
        self.page.locator("form").evaluate("e => e.insertAdjacentHTML('beforeend','<input id=extra-password type=password>')")
        self.assertEqual(self.state()["password_count"], 2)
        self.assertFalse(self.allowed())
        self.page.locator("#extra-password").evaluate("e => e.remove()")
        self.page.locator("form").evaluate("e => e.insertAdjacentHTML('beforeend','<p>Incorrect password</p>')")
        self.assertTrue(self.state()["login_error"])
        self.assertFalse(self.allowed())

    def test_same_form_on_untrusted_origin_or_path_is_never_clickable(self):
        for url in (
            "https://accounts.shopee.co.id.evil.test/seller/login",
            "https://accounts.shopee.co.id:444/seller/login",
            "https://accounts.shopee.co.id/seller/login/other",
            "https://seller.shopee.co.id/portal/finance/income",
        ):
            with self.subTest(url=url):
                self.page.goto(url)
                self.filled_form()
                self.assertFalse(self.state()["login_page"])
                self.assertFalse(self.allowed())

    def test_http_document_context_never_passes_dom_guard(self):
        self.filled_form()
        # Edge's HSTS list upgrades this site's real http URL before route
        # interception. Inject only the location binding to exercise an HTTP
        # document against the actual DOM observer/guard without network access.
        http_location = "const location={origin:'http://accounts.shopee.co.id',pathname:'/seller/login'};"
        observer = "(() => {" + http_location + login.LOGIN_OBSERVATION_JS + "return readShopeeLogin().snapshot;})()"
        guarded = "(el) => {" + http_location + login.LOGIN_CLICK_GUARD_JS.replace("arguments[0]", "el") + "}"
        self.assertFalse(self.page.evaluate(observer)["login_page"])
        self.assertFalse(self.page.locator(".login-submit").evaluate(guarded))


if __name__ == "__main__":
    unittest.main()
