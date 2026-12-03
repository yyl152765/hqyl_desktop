"""Offline transport and account-bound desktop entry-point regressions."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from selenium.webdriver.common.keys import Keys
from selenium.common.exceptions import StaleElementReferenceException

from backend.core.ziniao_browser import ZiniaoBrowserError
from backend.core import ziniao_ip_check
from backend.services.balance_evidence import BalanceEvidenceError
from backend.services.lazada_ads_monthly import LazadaAdsMonthlyService, validate_ads_monthly_request
from backend.services.lazada_ads_monthly_page import detect_country_from_url_or_name
from backend.services.lazada_ads_monthly_webdriver import ZiniaoMonthlyWebDriver
from tests import test_lazada_ads_monthly_bridge as bridge_tests


class WebDriverTransportTests(unittest.TestCase):
    def setUp(self):
        self.transport = ZiniaoMonthlyWebDriver.__new__(ZiniaoMonthlyWebDriver)
        self.driver = MagicMock()
        self.transport.drivers = {'1': self.driver}
        self.transport.targets = {'1': 'original'}
        self.transport.catalog = {'1': {'store_id': '1', 'store_name': 'Fixture-LZ泰国店铺'}}
        self.transport.expected_urls = {'1': 'https://sellercenter.lazada.co.th/apps/seller/login'}
        self.transport.auth_failed = False
        self.driver.current_window_handle = 'original'
        self.driver.current_url = 'https://sellercenter.lazada.co.th/apps/seller/login'
        self.driver.window_handles = ['original']

    def test_read_rebinds_closed_tab_before_one_script_dispatch(self):
        self.driver.window_handles = ['new']
        self.driver.current_url = 'https://sellercenter.lazada.co.th/sponsor/solutions/ads/report/'
        self.driver.execute_script.return_value = '{"ready":true}'
        self.assertEqual(self.transport.evaluate('1', 'JSON.stringify({ready:true})'), {'ready': True})
        self.assertEqual(self.transport.targets['1'], 'new')
        self.driver.execute_script.assert_called_once()

    def test_only_unique_expected_login_tab_is_selected(self):
        urls = {'original': 'https://sellercenter.lazada.co.th/apps/register/index',
                'login': 'https://sellercenter.lazada.co.th/apps/seller/login',
                'other': 'https://sellercenter.lazada.co.th.evil.example/apps/seller/login'}
        self.driver.window_handles = list(urls)
        self.driver.switch_to.window.side_effect = lambda h: setattr(self.driver, 'current_url', urls[h])
        self.assertEqual(self.transport.rebind_store_page('1', require_path=True), 'login')
        self.assertEqual(self.transport.targets['1'], 'login')
        urls['duplicate'] = urls['login']
        self.driver.window_handles = list(urls)
        with self.assertRaisesRegex(ZiniaoBrowserError, '唯一'):
            self.transport.rebind_store_page('1', require_path=True)
        self.assertEqual(self.transport.targets['1'], 'login')

    def test_native_input_clears_and_submits_once(self):
        element = MagicMock()
        self.driver.find_elements.return_value = [element]
        self.transport.input_text('1', '#date', '2026-11-01', submit=True)
        self.assertEqual([c.args for c in element.send_keys.call_args_list],
                         [(Keys.CONTROL, 'a'), (Keys.BACKSPACE,), ('2026-11-01',), (Keys.ENTER,)])
        self.driver.find_elements.return_value = [element, element]
        element.reset_mock()
        with self.assertRaises(ZiniaoBrowserError):
            self.transport.input_text('1', '#date', '2026-11-01')
        element.send_keys.assert_not_called()

    def test_saved_login_reports_boolean_only(self):
        self.driver.execute_script.return_value = {'filled': True}
        self.assertIs(self.transport.login_prefilled('1'), True)
        self.driver.execute_script.return_value = {'filled': 'not-a-boolean'}
        self.assertIs(self.transport.login_prefilled('1'), False)

    def test_crossborder_uses_gsp_saved_login_selectors(self):
        self.driver.current_url = 'https://gsp.lazada-seller.cn/page/login'
        self.driver.execute_script.return_value = {'filled':True}
        self.assertTrue(self.transport.login_prefilled('1'))
        self.assertIs(self.driver.execute_script.call_args.args[1], True)

    def test_native_download_retains_bytes_and_restores_default(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder)/'deep'/'coupon.xlsx'
            staged = []
            def trigger():
                config = self.driver.execute_cdp_cmd.call_args.args[1]
                path = Path(config['downloadPath'])
                staged.append(path)
                self.assertNotEqual(path.parent, target.parent)
                from openpyxl import Workbook
                book = Workbook()
                book.active.append(['Amount'])
                book.active.append(['10'])
                book.save(path/'Long native report name.xlsx')
                book.close()
            from backend.services.lazada_ads_monthly_download import wait_for_download
            def quick_wait(folder, snapshot, **kwargs):
                return wait_for_download(folder, snapshot, check_interval=.001, **kwargs)
            with patch('backend.services.lazada_ads_monthly_download.wait_for_download', side_effect=quick_wait):
                result = self.transport.download_file('1', trigger, target, timeout=1)
            self.assertEqual(result, target)
            self.assertTrue(target.is_file())
            self.assertFalse(staged[0].exists())
            self.driver.execute_cdp_cmd.assert_called_with('Browser.setDownloadBehavior', {'behavior':'default'})

    def test_failed_download_does_not_repeat_click(self):
        trigger = MagicMock(side_effect=ZiniaoBrowserError('download click failed'))
        with tempfile.TemporaryDirectory() as folder, self.assertRaises(ZiniaoBrowserError):
            self.transport.download_file('1', trigger, Path(folder)/'coupon.xlsx', timeout=1)
        trigger.assert_called_once()
        self.driver.execute_cdp_cmd.assert_called_with('Browser.setDownloadBehavior', {'behavior':'default'})

    def test_native_input_waits_for_same_fading_element_before_dispatch(self):
        element = MagicMock()
        element.is_displayed.side_effect = [False, True]
        self.driver.find_elements.return_value = [element]
        def wait(_):
            element.click.assert_not_called()
            element.send_keys.assert_not_called()
        with patch('backend.services.lazada_ads_monthly_webdriver.time.sleep', side_effect=wait) as sleep:
            self.transport.input_text('1', '#date', '2026-11-01', submit=True)
        sleep.assert_called_once()
        self.driver.find_elements.assert_called_once()
        element.click.assert_called_once()
        self.assertEqual([c.args for c in element.send_keys.call_args_list],
                         [(Keys.CONTROL, 'a'), (Keys.BACKSPACE,), ('2026-11-01',), (Keys.ENTER,)])

    def test_native_input_timeout_or_stale_never_dispatches_or_reselects(self):
        for stale in (False, True):
            with self.subTest(stale=stale):
                self.driver.reset_mock()
                element = MagicMock()
                element.is_displayed.return_value = False
                if stale:
                    element.is_displayed.side_effect = StaleElementReferenceException('private diagnostic')
                self.driver.find_elements.return_value = [element]
                with patch('backend.services.lazada_ads_monthly_webdriver.time.monotonic', side_effect=[0, 2]):
                    with self.assertRaises(ZiniaoBrowserError) as error:
                        self.transport.input_text('1', '#date', '2026-11-01', timeout=1)
                self.assertNotIn('private diagnostic', str(error.exception))
                self.driver.find_elements.assert_called_once()
                element.click.assert_not_called()
                element.send_keys.assert_not_called()

    def test_screenshot_keeps_native_window_bytes_and_verified_store_name(self):
        original = b'original window pixels, including native store toolbar'
        def capture(driver, path, store_name, label):
            self.assertIs(driver, self.driver)
            self.assertEqual(store_name, 'Fixture-LZ泰国店铺')
            Path(path).write_bytes(original)
        with tempfile.TemporaryDirectory() as root, patch(
                'backend.services.lazada_ads_monthly_webdriver.capture_balance_evidence',
                side_effect=capture) as capture_window:
            path = Path(root) / 'evidence.png'
            self.assertEqual(self.transport.screenshot('1', path), path)
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(list(Path(root).iterdir()), [path])
            capture_window.assert_called_once()
            self.driver.save_screenshot.assert_not_called()

    def test_screenshot_requires_catalog_name_before_capturing(self):
        for catalog in ({}, {'1': {}}, {'1': {'store_name': '  '}}):
            with self.subTest(catalog=catalog), tempfile.TemporaryDirectory() as root, patch(
                    'backend.services.lazada_ads_monthly_webdriver.capture_balance_evidence') as capture_window:
                self.transport.catalog = catalog
                path = Path(root) / 'evidence.png'
                with self.assertRaisesRegex(ZiniaoBrowserError, '店铺完整名称缺失'):
                    self.transport.screenshot('1', path)
                capture_window.assert_not_called()
                self.driver.save_screenshot.assert_not_called()
                self.assertFalse(path.exists())

    def test_screenshot_failure_is_not_replaced(self):
        def fail_capture(driver, path, store_name, label):
            Path(path).write_bytes(b'incomplete native capture')
            raise BalanceEvidenceError('店铺窗口已最小化')
        with tempfile.TemporaryDirectory() as root, patch(
                'backend.services.lazada_ads_monthly_webdriver.capture_balance_evidence',
                side_effect=fail_capture):
            path = Path(root) / 'evidence.png'
            with self.assertRaisesRegex(ZiniaoBrowserError, '店铺窗口已最小化'):
                self.transport.screenshot('1', path)
            self.assertFalse(path.exists())
            self.assertEqual(list(Path(root).iterdir()), [])
            self.driver.save_screenshot.assert_not_called()

    def test_same_url_tab_or_target_change_rejects_and_removes_staged_screenshot(self):
        for change_target in (False, True):
            with self.subTest(change_target=change_target), tempfile.TemporaryDirectory() as root:
                self.driver.current_window_handle = 'original'
                self.transport.targets['1'] = 'original'
                original_url = self.driver.current_url
                def changed_capture(driver, path, store_name, label):
                    Path(path).write_bytes(b'native capture before tab switch')
                    if change_target:
                        self.transport.targets['1'] = 'other-tab'
                    else:
                        driver.current_window_handle = 'other-tab'
                with patch('backend.services.lazada_ads_monthly_webdriver.capture_balance_evidence',
                           side_effect=changed_capture):
                    path = Path(root) / 'evidence.png'
                    with self.assertRaisesRegex(ZiniaoBrowserError, '页签发生变化'):
                        self.transport.screenshot('1', path)
                self.assertEqual(self.driver.current_url, original_url)
                self.assertFalse(path.exists())
                self.assertEqual(list(Path(root).iterdir()), [])
                self.driver.save_screenshot.assert_not_called()

    def test_screenshot_without_a_native_output_is_rejected(self):
        with tempfile.TemporaryDirectory() as root, patch(
                'backend.services.lazada_ads_monthly_webdriver.capture_balance_evidence'):
            path = Path(root) / 'evidence.png'
            with self.assertRaisesRegex(ZiniaoBrowserError, '原始窗口截图保存失败'):
                self.transport.screenshot('1', path)
            self.assertFalse(path.exists())
            self.driver.save_screenshot.assert_not_called()

    def test_open_store_uses_monthly_ip_budget_before_launcher(self):
        runtime = MagicMock()
        raw = {'browserId': '1', 'browserName': 'Shop TH', 'platformName': 'Lazada', 'site': 'TH'}
        detection_url = 'chrome-extension://' + 'a' * 32 + '/index.html?store=private-test-token'
        runtime.get_browser_list.return_value = [raw]
        runtime.open_store.return_value = {
            'browserId': '1', 'debuggingPort': 9222, 'ipDetectionPage': detection_url,
            'launcherPage': 'https://sellercenter.lazada.co.th/',
        }
        runtime.get_driver.return_value = self.driver
        transport = ZiniaoMonthlyWebDriver(
            {'account_id': 'test', 'company': 'fixture', 'username': 'fixture', 'password': 'fixture'},
            browser=runtime, http=MagicMock())
        transport.list_stores()
        self.driver.current_url = detection_url
        clock = MagicMock()
        elapsed = [0.0]
        clock.monotonic.side_effect = lambda: elapsed[0]
        clock.sleep.side_effect = lambda duration: elapsed.__setitem__(0, elapsed[0] + duration)
        self.driver.get.side_effect = lambda _: elapsed.__setitem__(0, 45.0)
        success = MagicMock()
        self.driver.find_elements.side_effect = lambda *_: [success] if elapsed[0] >= 90 else []
        runtime.open_launcher_page.side_effect = lambda *_: self.assertEqual(elapsed[0], 90)
        with patch('backend.core.ziniao_browser.ensure_ziniao_driver'), patch.object(
                ziniao_ip_check, 'time', clock), patch(
                'backend.services.lazada_ads_monthly_webdriver.ensure_ziniao_ip_check',
                wraps=ziniao_ip_check.ensure_ziniao_ip_check) as check:
            transport.open_store('1', 'Shop TH')
        check.assert_called_once_with(self.driver, detection_url, timeout=180)
        self.driver.get.assert_called_once_with(detection_url)
        runtime.open_launcher_page.assert_called_once_with(self.driver, 'https://sellercenter.lazada.co.th/')
        runtime.open_store.assert_called_once_with('1')
        self.assertEqual(transport.targets['1'], 'original')

    def test_store_matching_rejects_same_name_across_platforms(self):
        rows = [{'store_id':'1','store_name':'Shop TH','platform_name':'Lazada'},
                {'store_id':'2','store_name':'Shop TH','platform_name':'Shopee'}]
        with self.assertRaises(ZiniaoBrowserError):
            self.transport.match_store('Shop TH', rows)
        self.assertEqual(self.transport.match_store('Ｓｈｏｐ  TH', rows[:1])['store_id'], '1')

    def test_empty_catalog_stops_batch_before_per_store_matching(self):
        self.transport.browser = MagicMock()
        self.transport.browser.get_browser_list.return_value = []
        service = LazadaAdsMonthlyService(self.transport)
        with tempfile.TemporaryDirectory() as root, patch.object(
                self.transport, 'prepare_task') as prepare, patch.object(
                self.transport, 'match_store') as match, patch.object(
                self.transport, 'open_store') as open_store, patch.object(
                service, '_execute') as execute:
            with self.assertRaisesRegex(ZiniaoBrowserError, '未返回任何店铺目录') as raised:
                service.run_batch({'month': '2026-10', 'store_names': ['Shop TH', 'Shop MY'],
                                   'output_root': root})
            self.assertFalse(raised.exception.auth)
            self.assertFalse(self.transport.auth_failed)
            self.assertNotIn('未找到店铺', str(raised.exception))
            self.assertEqual(list(Path(root).iterdir()), [])
        self.transport.browser.get_browser_list.assert_called_once_with()
        prepare.assert_called_once()
        match.assert_not_called()
        open_store.assert_not_called()
        execute.assert_not_called()

    def test_nonempty_catalog_preserves_identity_and_site_matching(self):
        self.transport.browser = MagicMock()
        self.transport.browser.get_browser_list.return_value = [
            {'browserId': '1', 'browserName': 'Shop TH', 'platformName': 'Lazada', 'site': ' TH '},
            {'browserId': '2', 'browserName': 'Shop MY', 'platformName': 'Lazada', 'country': ' MY '},
        ]
        request = validate_ads_monthly_request({'month': '2026-10',
                                               'store_names': ['Shop TH', 'Shop MY']})
        matched, issues = LazadaAdsMonthlyService(self.transport)._resolve(self.transport, request)
        self.assertEqual(issues, [])
        self.assertEqual(matched, [
            {'requested_name': 'Shop TH', 'store_id': '1', 'store_name': 'Shop TH',
             'platform': 'Lazada', 'country': 'TH'},
            {'requested_name': 'Shop MY', 'store_id': '2', 'store_name': 'Shop MY',
             'platform': 'Lazada', 'country': 'MY'},
        ])
        self.transport.browser.get_browser_list.assert_called_once_with()

    def test_country_named_in_store_wins_over_warehouse_code(self):
        self.assertEqual(detect_country_from_url_or_name('', 'Fixture-LZ马来004-PH004'), 'MY')
        self.assertEqual(detect_country_from_url_or_name('', 'Fixture-PH004-MY004'), '')
        store = {'store_id':'1','store_name':'Fixture-LZ马来004-PH004',
                 'platform_name':'Lazada-泰国','site':''}
        browser = MagicMock()
        browser.list_stores.return_value = [store]
        browser.match_store.return_value = store
        request = validate_ads_monthly_request({'month':'2026-10','store_names':[store['store_name']]})
        matched, issues = LazadaAdsMonthlyService(browser)._resolve(browser, request)
        self.assertFalse(matched)
        self.assertIn('国家不一致', issues[0]['error'])

    def test_old_cli_manifest_rejected_before_starting_runtime(self):
        browser = MagicMock()
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'manifest.json'
            path.write_text(json.dumps({'schema_version':'lazada_ads_monthly_v2',
                                        'formula_version':'B-D-F_v1'}), encoding='utf8')
            with self.assertRaisesRegex(ValueError, '新建批次'):
                LazadaAdsMonthlyService(browser).retry_batch(path)
        browser.prepare_task.assert_not_called()
        browser.open_store.assert_not_called()


class DesktopAccountTests(unittest.TestCase):
    setUp = bridge_tests.TestLazadaAdsMonthlyBridge.setUp

    def test_start_uses_bound_credentials_and_closes_runtime(self):
        from backend import app_bridge
        payload = {'month':'2026-10', 'store_names':['Shop TH'], 'password':'untrusted-payload'}
        with patch.object(app_bridge, 'ZiniaoMonthlyWebDriver') as runtime, patch.object(
                app_bridge.lazada_ads_monthly, 'LazadaAdsMonthlyService') as service:
            self.assertTrue(self.bridge.start_lazada_ads_monthly(payload)['ok'])
            runner = self.bridge.tasks.start.call_args.args[1]
            runner(lambda note: None)
        request = runtime.call_args.args[0]
        self.assertEqual(request['password'], 'fake-password')
        self.assertEqual(request['account_id'], 'test')
        validated = service.return_value.run_batch.call_args.args[0]
        self.assertNotIn('password', validated)
        self.assertNotIn('company', validated)
        self.assertNotIn('cli_profile', validated)
        runtime.return_value.__exit__.assert_called_once()
        self.assertFalse(self.bridge._lazada_ads_monthly_active)
        self.assertNotIn('password', self.bridge.tasks.start.call_args.kwargs['context'])

    def test_missing_account_is_rejected_before_scheduling(self):
        self.settings.accounts = []
        result = self.bridge.start_lazada_ads_monthly({'month':'2026-10','store_names':['Shop TH']})
        self.assertTrue(result['requires_account'])
        self.bridge.tasks.start.assert_not_called()

    def test_preview_does_not_prepare_or_restart_runtime(self):
        from backend import app_bridge
        with patch.object(app_bridge, 'ZiniaoMonthlyWebDriver') as runtime:
            browser = runtime.return_value.__enter__.return_value
            browser.list_stores.return_value = []
            browser.match_store.side_effect = ZiniaoBrowserError('not found')
            self.bridge.preview_lazada_ads_monthly({'month':'2026-10','store_names':['Shop TH']})
        browser.ready.assert_called_once()
        browser.prepare_task.assert_not_called()


if __name__ == '__main__':
    unittest.main()
