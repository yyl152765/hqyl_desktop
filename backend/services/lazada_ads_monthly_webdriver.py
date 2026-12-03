"""Account-bound WebDriver transport for the monthly advertising report."""
from __future__ import annotations

import os
import re
import time
import unicodedata
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from selenium.common.exceptions import NoSuchWindowException, TimeoutException
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.common.action_chains import ActionChains

from backend.core.ziniao_browser import ZiniaoBrowser, ZiniaoBrowserError
from backend.core.ziniao_ip_check import ensure_ziniao_ip_check
from backend.services.balance_evidence import BalanceEvidenceError, capture_balance_evidence
from backend.services.lazada_balance_login import PREFILLED_STATE_SCRIPT


def normalize_store_name(name: str) -> str:
    return re.sub(r'\s+', ' ', unicodedata.normalize('NFKC', str(name or ''))).strip()


class ZiniaoMonthlyWebDriver(ZiniaoBrowser):
    """Reuse desktop credentials, driver provisioning and verified store cleanup."""

    def __init__(self, request: dict, **kwargs):
        super().__init__(request, **kwargs)
        self.expected_urls: dict[str, str] = {}

    def identity_fingerprint(self) -> str:
        return self.profile

    def evaluate(self, store_id: str, script: str):
        if self.auth_failed:
            raise ZiniaoBrowserError('紫鸟账号登录已失效，本次任务已停止', auth=True)
        driver = self.drivers.get(store_id)
        try:
            # Login can close its old tab. Rebind before dispatching a script,
            # only when exactly one page of this store has the expected host.
            if driver is not None and self.targets.get(store_id) not in driver.window_handles:
                self.rebind_store_page(store_id)
        except ZiniaoBrowserError:
            raise
        except Exception:
            raise ZiniaoBrowserError('读取店铺页签状态失败') from None
        return super().evaluate(store_id, script)

    def list_stores(self) -> list[dict]:
        rows = super().list_stores()
        if not rows:
            raise ZiniaoBrowserError('紫鸟未返回任何店铺目录，请核对当前账号和客户端网络后重新匹配')
        for row in rows:
            raw = self._raw_stores[row['store_id']]
            row['site'] = str(raw.get('site') or raw.get('country') or '').strip()
        return rows

    @staticmethod
    def match_store(requested_name: str, stores: list[dict]) -> dict:
        target = normalize_store_name(requested_name)
        matches = [s for s in stores if normalize_store_name(s['store_name']) == target]
        if not target or not matches:
            raise ZiniaoBrowserError(f'未找到店铺: {requested_name}，请核对所选紫鸟账号及完整名称')
        if len(matches) != 1:
            raise ZiniaoBrowserError(f'店铺名称 {requested_name} 对应多个店铺，无法唯一确认')
        return matches[0]

    def _check_ip(self, driver, detection_url: str) -> None:
        ensure_ziniao_ip_check(driver, detection_url, timeout=180)

    def open_store(self, store_id: str, store_name: str, entry_url: str = '') -> dict:
        # Cross-border saved credentials belong to GSP. Opening the country
        # report first redirects to a different, unfilled local login form.
        launch_url = ('https://gsp.lazada-seller.cn/page/login'
                      if urlsplit(entry_url).hostname == 'sellercenter-th.lazada-seller.cn' else entry_url)
        super().open_store({'store_id': store_id, 'store_name': store_name}, url=launch_url)
        self.expected_urls[store_id] = launch_url
        return {'reused': False}

    def visit(self, store_id: str, url: str, timeout: int = 40) -> None:
        driver = self._driver(store_id)
        self.expected_urls[store_id] = url
        try:
            driver.set_page_load_timeout(timeout)
            driver.get(url)
        except TimeoutException:
            # The page adapter verifies the resulting URL and loaded DOM. Never replay navigation.
            pass
        except Exception:
            raise ZiniaoBrowserError('广告月报页面导航失败，请检查店铺连接') from None

    def rebind_store_page(self, store_id: str, *, require_path: bool = False) -> str:
        driver = self.drivers.get(store_id)
        if driver is None:
            raise ZiniaoBrowserError('店铺浏览器连接已失效')
        expected = urlsplit(self.expected_urls.get(store_id, ''))
        if not expected.hostname:
            raise ZiniaoBrowserError('缺少已核实的目标页面')
        previous = self.targets.get(store_id)
        try:
            matches = []
            for handle in list(driver.window_handles):
                try:
                    driver.switch_to.window(handle)
                    actual = urlsplit(driver.current_url)
                except NoSuchWindowException:
                    continue
                if (actual.scheme == 'https' and actual.hostname == expected.hostname
                        and not actual.username and not actual.password and actual.port in (None, 443)
                        and (not require_path or actual.path.rstrip('/') == expected.path.rstrip('/'))):
                    matches.append(handle)
            if len(matches) != 1:
                raise ZiniaoBrowserError('无法唯一确认同店铺的目标页面标签')
            driver.switch_to.window(matches[0])
            self.targets[store_id] = matches[0]
            return matches[0]
        except Exception as exc:
            if previous in driver.window_handles:
                driver.switch_to.window(previous)
            if isinstance(exc, ZiniaoBrowserError):
                raise
            raise ZiniaoBrowserError('检查店铺页面标签失败') from None

    def login_prefilled(self, store_id: str) -> bool:
        try:
            # Return only a boolean; credentials never cross the browser boundary.
            driver = self._driver(store_id)
            is_gsp = urlsplit(driver.current_url).hostname in ('gsp.lazada-seller.cn', 'gsp.lazada.com')
            state = driver.execute_script(PREFILLED_STATE_SCRIPT, is_gsp)
            return isinstance(state, dict) and state.get('filled') is True
        except Exception:
            raise ZiniaoBrowserError('无法核实紫鸟自动填充状态') from None

    def input_text(self, store_id: str, selector: str, text: str,
                   clear: bool = True, timeout: int = 15, submit: bool = False) -> None:
        try:
            elements = self._driver(store_id).find_elements('css selector', selector)
            if len(elements) != 1:
                raise ZiniaoBrowserError('无法唯一定位可输入的页面控件')
            element = elements[0]
            deadline = time.monotonic() + timeout
            # Date-picker popovers can still be fading in when their DOM has
            # measurable bounds. Observe this exact node before dispatching;
            # never resolve a positional selector again or replay the input.
            while not (element.is_displayed() and element.is_enabled()):
                if time.monotonic() >= deadline:
                    raise ZiniaoBrowserError('页面输入控件尚不可操作，请检查日期控件或遮挡弹窗')
                time.sleep(min(.1, max(0, deadline - time.monotonic())))
            if time.monotonic() >= deadline:
                raise ZiniaoBrowserError('页面输入控件等待超时，尚未执行输入')
            element.click()
            if clear:
                element.send_keys(Keys.CONTROL, 'a')
                element.send_keys(Keys.BACKSPACE)
            element.send_keys(text)
            if submit:
                element.send_keys(Keys.ENTER)
        except ZiniaoBrowserError:
            raise
        except Exception:
            raise ZiniaoBrowserError('页面输入失败，请检查日期控件或遮挡弹窗') from None

    def screenshot(self, store_id: str, save_path: Path | str,
                   full_page: bool = False, timeout: int = 15) -> Path:
        """Preserve the verified store's native browser chrome and visible page."""
        store_name = getattr(self, 'catalog', {}).get(store_id, {}).get('store_name')
        if not isinstance(store_name, str) or not store_name.strip():
            raise ZiniaoBrowserError('截图所需的店铺完整名称缺失，请重新匹配店铺')
        path = Path(save_path)
        temporary = path.with_name(f'.{path.stem}.{uuid4().hex}.png')
        try:
            driver = self._driver(store_id)
            page_handle = driver.current_window_handle
            if not page_handle or page_handle != self.targets.get(store_id):
                raise ZiniaoBrowserError('截图前无法确认目标店铺页签')
            path.parent.mkdir(parents=True, exist_ok=True)
            capture_balance_evidence(driver, temporary, store_name, '广告月报')
            # The shared capture verifies the window identity, URL and page
            # visibility. A different tab can have the same URL, so verify its
            # handle too before publishing this image as successful evidence.
            if (driver.current_window_handle != page_handle
                    or self.targets.get(store_id) != page_handle):
                raise ZiniaoBrowserError('截图期间目标店铺页签发生变化，请重试该店铺')
            if not temporary.is_file() or temporary.stat().st_size == 0:
                raise ValueError()
            os.replace(temporary, path)
            return path
        except ZiniaoBrowserError:
            raise
        except BalanceEvidenceError as exc:
            raise ZiniaoBrowserError(f'含店铺名的原始窗口截图失败：{exc}') from None
        except Exception:
            raise ZiniaoBrowserError('含店铺名的原始窗口截图保存失败') from None
        finally:
            temporary.unlink(missing_ok=True)

    def hover(self, store_id, selector):
        driver = self._driver(store_id)
        elements = driver.find_elements('css selector', selector)
        if len(elements) != 1 or not elements[0].is_displayed():
            raise ZiniaoBrowserError('无法唯一确认指标说明图标')
        ActionChains(driver).move_to_element(elements[0]).pause(.7).perform()

    def download_file(self, store_id, trigger, destination, *, timeout=60):
        """Native download into a new per-export directory; never reuse an old file."""
        import shutil
        import tempfile
        from backend.services.lazada_ads_monthly_download import wait_for_download, compute_sha256
        destination = Path(destination).resolve()
        # Native Lazada filenames contain seller/name/report/date. Keep their
        # staging path short on Windows, then preserve bytes under a short name.
        incoming = Path(tempfile.mkdtemp(prefix='hqyl-lazada-export-')).resolve()
        driver = self._driver(store_id)
        try:
            driver.execute_cdp_cmd('Browser.setDownloadBehavior', {
                'behavior': 'allow', 'downloadPath': str(incoming)})
            trigger()
            original = wait_for_download(incoming, {}, timeout=timeout)
            target = destination.with_suffix(original.suffix.lower())
            if target.exists():
                raise ZiniaoBrowserError('本次下载目标已存在，停止覆盖原件')
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(original, target)
            if compute_sha256(original) != compute_sha256(target):
                raise ZiniaoBrowserError('下载原件复制校验失败')
            # Only remove the exact directory created by this call after hashing
            # the retained original. Failed exports stay available for diagnosis.
            if incoming.parent == Path(tempfile.gettempdir()).resolve() and incoming.name.startswith('hqyl-lazada-export-'):
                shutil.rmtree(incoming)
            return target
        finally:
            # Restore Chromium's normal per-profile download location.
            try:
                driver.execute_cdp_cmd('Browser.setDownloadBehavior', {'behavior': 'default'})
            except Exception:
                pass  # Store lifecycle cleanup remains responsible for lost sessions.
