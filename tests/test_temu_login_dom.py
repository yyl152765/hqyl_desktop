"""Synthetic DOM regressions for protected autofill and consent hit targets."""
import unittest
from pathlib import Path

from backend.services.temu_on_sale_login import (
    HOME_GLOBAL_ENTRY, LOGIN_READY, PHONE_BUTTON, _enter_home_global, _prepare_submit,
)


class Element:
    def __init__(self, locator):
        self.locator = locator

    def find_elements(self, by, selector):
        return [Element(x) for x in self.locator.locator(('xpath=' if by == 'xpath' else '') + selector).all()]

    def find_element(self, by, selector):
        return self.find_elements(by, selector)[0]

    def is_displayed(self):
        return self.locator.is_visible()

    def is_enabled(self):
        return self.locator.is_enabled()

    def is_selected(self):
        return self.locator.is_checked()

    def click(self):
        self.locator.click()

    @property
    def text(self):
        return self.locator.inner_text()

    def execute_script(self, script):
        return self.locator.page.evaluate('() => {' + script + '}')


class LoginDomTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            raise unittest.SkipTest('Playwright unavailable')
        cls.runtime = sync_playwright().start()
        cls.addClassCleanup(cls.runtime.stop)
        executable = Path(r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe')
        if executable.is_file():
            cls.browser = cls.runtime.chromium.launch(headless=True, executable_path=str(executable))
        else:
            cls.browser = cls.runtime.chromium.launch(headless=True)
        cls.addClassCleanup(cls.browser.close)

    def page(self, extra=''):
        page = self.browser.new_page()
        self.addCleanup(page.close)
        page.set_content('''<!doctype html>
          <input id="usernameId" placeholder="请输入手机号">
          <input id="passwordId" type="password" placeholder="请输入密码">
          <label style="display:block;width:500px">
            <span class="CBX_squareInputWrapper_fixture" style="display:inline-block;width:16px;height:16px;background:#ddd">
              <input type="checkbox" style="width:0;height:0;opacity:0;position:absolute">
            </span>
            I agree to <a href="#terms" onclick="window.openedTerms=true;event.preventDefault()">privacy terms</a>
          </label>
          <button onclick="window.submitted=true">登录</button>''' + extra)
        return page

    def state(self, page):
        return page.evaluate('() => {' + LOGIN_READY + '}')

    def test_protected_autofill_does_not_read_either_credential_getter(self):
        page = self.page()
        page.evaluate('''() => {
          for (const e of document.querySelectorAll('#usernameId,#passwordId')) {
            e.value='synthetic-filled-field';
            Object.defineProperty(e,'value',{get(){throw new Error('credential read');}});
          }
        }''')
        state = self.state(page)
        self.assertTrue(state['filled'])
        self.assertNotIn('synthetic-filled-field', str(state))

    def test_empty_account_or_password_is_never_treated_as_filled(self):
        for empty in ('usernameId', 'passwordId'):
            with self.subTest(empty=empty):
                page = self.page()
                page.locator('#usernameId').fill('synthetic-account')
                page.locator('#passwordId').fill('synthetic-password')
                page.locator('#' + empty).fill('')
                self.assertFalse(self.state(page)['filled'])

    def test_empty_fields_without_placeholder_are_not_filled(self):
        page = self.page()
        page.evaluate("document.querySelectorAll('input').forEach(e=>e.removeAttribute('placeholder'))")
        self.assertFalse(self.state(page)['filled'])

    def test_duplicate_visible_password_is_ambiguous_but_hidden_form_is_ignored(self):
        page = self.page('<input id="duplicate" type="password" placeholder="password" value="synthetic">')
        page.locator('#usernameId').fill('synthetic-account')
        page.locator('#passwordId').fill('synthetic-password')
        self.assertFalse(self.state(page)['filled'])
        page.locator('#duplicate').evaluate("e=>e.style.display='none'")
        self.assertTrue(self.state(page)['filled'])

    def test_consent_clicks_only_checkbox_area_and_never_terms_link(self):
        page = self.page()
        button = _prepare_submit(Element(page.locator('html')), PHONE_BUTTON)
        self.assertTrue(button)
        self.assertTrue(page.locator('input[type=checkbox]').is_checked())
        self.assertFalse(page.evaluate('Boolean(window.openedTerms || window.submitted)'))

    def test_home_global_and_scoped_confirmation_ignore_background_checkbox(self):
        page = self.page()
        page.set_content('''<div class="account-info_mallInfo__fixture">synthetic-store</div>
          <label hidden><input type="checkbox">Unrelated background consent</label>
          <a>全球Best Seller款</a><div class="index-module__container___fixture">
            <a class="index-module__drItem___fixture" onclick="document.querySelector('#auth').hidden=false">全球</a>
            <a class="index-module__drItem___fixture">美国</a><a class="index-module__drItem___fixture">欧区</a>
            <a class="index-module__drItem___fixture" onclick="window.merchantClicked=true">商家中心</a>
          </div><div id="auth" data-testid="beast-core-modal-inner" hidden>
            即将前往 Seller Central (全球) 的 示例 店铺
            <a onclick="window.termsClicked=true">隐私政策</a>
            <button onclick="window.confirmed=true">确认授权并前往</button>
          </div>''')
        self.assertEqual(page.locator('xpath=' + HOME_GLOBAL_ENTRY).count(), 1)
        browser = Element(page.locator('html'))
        entered, confirmed = set(), set()
        self.assertTrue(_enter_home_global(browser, 'main', entered, confirmed))
        self.assertTrue(_enter_home_global(browser, 'main', entered, confirmed))
        self.assertTrue(page.evaluate('window.confirmed'))
        self.assertFalse(page.evaluate('Boolean(window.merchantClicked || window.termsClicked)'))
        self.assertEqual(entered, {'main'})
        self.assertEqual(confirmed, {'main'})

    def test_home_authorization_for_another_region_does_not_submit(self):
        page = self.page()
        page.set_content('''<div data-testid="beast-core-modal-inner">
          即将前往 Seller Central (美国) 的 示例 店铺
          <button onclick="window.confirmed=true">确认授权并前往</button></div>''')
        with self.assertRaisesRegex(ValueError, '无法唯一确认.*全球'):
            _enter_home_global(Element(page.locator('html')), 'main', set(), set())
        self.assertFalse(page.evaluate('Boolean(window.confirmed)'))


if __name__ == '__main__':
    unittest.main()
