"""An already-signed-in China home must authorize Global without another login."""
import unittest
from unittest.mock import Mock, patch

from selenium.common.exceptions import StaleElementReferenceException

from backend.services import temu_on_sale_login as login
from tests.test_temu_on_sale_login import Clock, Driver, GLOBAL, HOME, REGION, SITE_PICKER, SSO


class HomeDriver(Driver):
    def __init__(self):
        super().__init__()
        self.urls = {'main': HOME}
        self.china_logged_in = True
        self.modal_open = False
        self.home_entry = Mock()
        self.home_entry.click.side_effect = self.open_global
        self.home_entries = [self.home_entry]
        self.home_confirm = Mock()
        self.home_confirm.click.side_effect = self.confirm_global
        self.dialog = Mock()
        self.dialog.text = '即将前往 Seller Central (全球) 的 示例店铺 确认授权并前往'
        self.dialog.find_elements.side_effect = lambda by, selector: (
            [self.home_confirm] if selector == '.' + login.CONFIRM_BUTTON else [])
        self.dialogs = [self.dialog]

    def open_global(self):
        self.events.append('home_global')
        self.modal_open = True

    def confirm_global(self):
        self.events.append('home_confirm')
        self.urls[self.active] = GLOBAL
        self.logged_in = True

    def find_elements(self, by, selector):
        if selector == login.HOME_GLOBAL_ENTRY:
            return self.home_entries if self.current_url == HOME else []
        if selector == login.HOME_AUTHORIZATION:
            return self.dialogs if self.current_url == HOME and self.modal_open else []
        return super().find_elements(by, selector)

    def with_metadata(self):
        self.execute_cdp_cmd = Mock(side_effect=lambda *_: {'targetInfos': [
            {'type': 'page', 'targetId': h, 'url': u} for h, u in self.urls.items()]})
        return self


class HomeGlobalLoginTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        for name, function in [('monotonic', self.clock.now), ('sleep', self.clock.sleep)]:
            patcher = patch.object(login.time, name, side_effect=function)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_existing_home_enters_global_and_confirms_without_login_or_direct_jump(self):
        driver = HomeDriver()
        self.assertEqual(login.ensure_temu_session(driver), 'main')
        self.assertEqual(driver.events, ['home_global', 'home_confirm'])
        driver.get.assert_not_called()
        driver.phone_button.click.assert_not_called()
        driver.region.click.assert_not_called()
        driver.global_entry.click.assert_not_called()
        # The real home has a hidden checkbox outside the no-checkbox modal.
        self.assertTrue(driver.checkboxes)
        driver.dialog.find_elements.assert_any_call('css selector', 'input[type="checkbox"]')

    def test_phone_login_followed_by_home_uses_global_navigation(self):
        driver = HomeDriver()
        driver.urls['main'] = login.PHONE_LOGIN_URL
        driver.china_logged_in = False
        self.assertEqual(login.ensure_temu_session(driver), 'main')
        self.assertEqual(driver.events, ['phone_tab', 'phone_submit', 'home_global', 'home_confirm'])
        driver.get.assert_not_called()
        driver.phone_button.click.assert_called_once()

    def test_global_authorization_requiring_main_page_login_finishes_once(self):
        driver = HomeDriver()
        def authorize():
            driver.events.append('home_confirm')
            driver.urls['main'] = login.PHONE_LOGIN_URL
            driver.modal_open = False
        def submit():
            driver.events.append('phone_submit')
            driver.urls['main'] = SITE_PICKER
            driver.labels = []
            driver.checkboxes = []
        driver.home_confirm.click.side_effect = authorize
        driver.phone_button.click.side_effect = submit
        self.assertEqual(login.ensure_temu_session(driver), 'main')
        self.assertEqual(driver.events[:-1], ['home_global', 'home_confirm', 'phone_tab', 'phone_submit'])
        driver.home_entry.click.assert_called_once()
        driver.home_confirm.click.assert_called_once()
        driver.phone_button.click.assert_called_once()
        driver.get.assert_called_once_with(GLOBAL)

    def test_home_is_preferred_over_stale_region_and_login_tabs(self):
        driver = HomeDriver().with_metadata()
        driver.urls = {'stale-region': REGION, 'main': HOME, 'old-popup': SSO}
        driver.active = 'stale-region'
        self.assertEqual(login.ensure_temu_session(driver), 'main')
        self.assertEqual(driver.events, ['home_global', 'home_confirm'])
        driver.get.assert_not_called()
        driver.phone_button.click.assert_not_called()
        driver.confirm_button.click.assert_not_called()

    def test_global_result_in_new_tab_is_found_without_touching_old_login(self):
        for metadata in (False, True):
            with self.subTest(metadata=metadata):
                driver = HomeDriver()
                if metadata:
                    driver.with_metadata()
                driver.urls['old-popup'] = SSO
                def confirmed():
                    driver.urls['global-business'] = GLOBAL
                    driver.logged_in = True
                driver.home_confirm.click.side_effect = confirmed
                self.assertEqual(login.ensure_temu_session(driver), 'global-business')
                driver.home_entry.click.assert_called_once()
                driver.home_confirm.click.assert_called_once()
                driver.phone_button.click.assert_not_called()

    def test_existing_global_authorization_modal_does_not_reclick_home_entry(self):
        driver = HomeDriver()
        driver.modal_open = True
        self.assertEqual(login.ensure_temu_session(driver), 'main')
        driver.home_entry.click.assert_not_called()
        driver.home_confirm.click.assert_called_once()

    def test_wrong_region_or_ambiguous_authorization_never_submits(self):
        for wrong_region in (True, False):
            with self.subTest(wrong_region=wrong_region):
                driver = HomeDriver()
                driver.modal_open = True
                if wrong_region:
                    driver.dialog.text = '即将前往 Seller Central (美国) 确认授权并前往'
                else:
                    driver.dialogs.append(Mock())
                with self.assertRaisesRegex(ValueError, '无法唯一确认.*全球'):
                    login.ensure_temu_session(driver)
                driver.home_entry.click.assert_not_called()
                driver.home_confirm.click.assert_not_called()
                driver.get.assert_not_called()

    def test_ambiguous_home_global_entry_is_not_clicked(self):
        driver = HomeDriver()
        driver.home_entries.append(Mock())
        with self.assertRaisesRegex(ValueError, '无法唯一确认.*全球入口'):
            login.ensure_temu_session(driver)
        driver.home_entry.click.assert_not_called()

    def test_home_global_does_not_bypass_a_challenge_or_missing_seller(self):
        for challenge in (True, False):
            with self.subTest(challenge=challenge):
                driver = HomeDriver()
                driver.challenge = challenge
                driver.china_logged_in = False
                with self.assertRaisesRegex(ValueError, '人工验证' if challenge else '未完成'):
                    login.ensure_temu_session(driver, timeout=2)
                driver.home_entry.click.assert_not_called()
                driver.home_confirm.click.assert_not_called()

    def test_pending_global_navigation_never_replays_click_or_relogs(self):
        for phase in ('entry', 'confirmation'):
            with self.subTest(phase=phase):
                driver = HomeDriver()
                if phase == 'entry':
                    driver.home_entry.click.side_effect = None
                else:
                    driver.home_confirm.click.side_effect = None
                with self.assertRaisesRegex(ValueError, '已登录.*全球站点尚未完成'):
                    login.ensure_temu_session(driver, timeout=3)
                driver.home_entry.click.assert_called_once()
                self.assertEqual(driver.home_confirm.click.call_count, int(phase == 'confirmation'))
                driver.get.assert_not_called()
                driver.phone_button.click.assert_not_called()

    def test_stale_result_after_global_dispatch_is_not_replayed(self):
        driver = HomeDriver()
        driver.home_entry.click.side_effect = StaleElementReferenceException('after dispatch')
        with self.assertRaisesRegex(ValueError, '已登录.*全球站点尚未完成'):
            login.ensure_temu_session(driver, timeout=3)
        driver.home_entry.click.assert_called_once()
        driver.get.assert_not_called()


if __name__ == '__main__':
    unittest.main()
