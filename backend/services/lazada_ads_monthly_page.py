"""Page interaction and country adapter for Lazada Ads Monthly Report.

Implements page navigation, login handling, date range selection,
Spend cards extraction with exact title resolution, and coupon filter submission.
"""
from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from backend.services.lazada_ads_monthly_download import _parse_decimal, DownloadError
from backend.services.lazada_ads_monthly_verify import verify_daily_spend

from backend.core.ziniao_browser import ZiniaoBrowserError, ZiniaoPageNavigatingError, ZiniaoClickNotDispatchedError
from backend.services.lazada_ads_monthly_webdriver import ZiniaoMonthlyWebDriver

logger = logging.getLogger(__name__)

SITE_PROFILES: dict[str, dict[str, Any]] = {
    "PH": {
        "country": "PH",
        "name": "菲律宾",
        "currency": "PHP",
        "host": "sellercenter.lazada.com.ph",
        "timezone": "Asia/Manila",
    },
    "MY": {
        "country": "MY",
        "name": "马来西亚",
        "currency": "MYR",
        "host": "sellercenter.lazada.com.my",
        "timezone": "Asia/Kuala_Lumpur",
    },
    "TH": {
        "country": "TH",
        "name": "泰国",
        "currency": "THB",
        "host": "sellercenter.lazada.co.th",
        "timezone": "Asia/Bangkok",
    },
    "ID": {
        "country": "ID",
        "name": "印度尼西亚",
        "currency": "IDR",
        "host": "sellercenter.lazada.co.id",
        "timezone": "Asia/Jakarta",
    },
    "VN": {
        "country": "VN",
        "name": "越南",
        "currency": "VND",
        "host": "sellercenter.lazada.vn",
        "timezone": "Asia/Ho_Chi_Minh",
    },
    "SG": {
        "country": "SG",
        "name": "新加坡",
        "currency": "SGD",
        "host": "sellercenter.lazada.sg",
        "timezone": "Asia/Singapore",
    },
}


def get_site_profile(country_code: str) -> dict[str, Any]:
    c = country_code.upper().strip()
    if c in SITE_PROFILES:
        return SITE_PROFILES[c]
    raise ValueError(f"无法核实 Lazada 站点: {c}")


def monthly_entry_host(store):
    platform = store.get('platform', '').lower()
    if store['country'] == 'TH' and ('全球' in platform or 'global' in platform):
        return 'sellercenter-th.lazada-seller.cn'
    return get_site_profile(store['country'])['host']


def detect_country_from_url_or_name(url: str, store_name: str) -> str:
    hostname = urlparse(url).hostname
    for code, prof in SITE_PROFILES.items():
        if prof["host"] == hostname or (code == 'TH' and hostname == 'sellercenter-th.lazada-seller.cn'):
            return code
    # A trailing warehouse code can belong to another country; use the named
    # country first and reject names that explicitly contain several countries.
    zh_map = {
        "菲律宾": "PH", "马来": "MY", "泰国": "TH",
        "印尼": "ID", "印度尼西亚": "ID", "越南": "VN", "新加坡": "SG"
    }
    named = {code for zh, code in zh_map.items() if zh in store_name}
    if named:
        return next(iter(named)) if len(named) == 1 else ""
    codes = {code for code in ("PH", "MY", "TH", "ID", "VN", "SG")
             if re.search(rf'(?:^|[-_\s\[(]){code}(?=$|[-_\s\])]|\d)', store_name.upper())}
    return next(iter(codes)) if len(codes) == 1 else ""


@dataclass
class SpendResult:
    raw_text: str
    decimal_value: Decimal | None
    precision: str  # "exact", "rounded_display", "unknown"
    currency: str
    error: str | None = None


def parse_spend_card_value(card_text: str, full_attr: str = "", currency_hint: str = "") -> SpendResult:
    """Evaluate precision and parse decimal spend.

    Per spec 1.2:
    50.16K / 15.94K is rounded display and cannot be treated as exact.
    If exact attribute (such as title="50169.92") is found, use it;
    otherwise flag precision_unverified.
    """
    clean_text = str(card_text or '').strip()
    abbreviated = bool(re.search(r'\d[\d.,]*\s*[KkMmBb万亿]', clean_text))
    for source in ([full_attr] if full_attr else []) + ([] if abbreviated else [clean_text]):
        try:
            amount = _parse_decimal(source)
            return SpendResult(clean_text, amount, 'exact', currency_hint)
        except Exception:
            continue
    return SpendResult(clean_text, None, 'rounded_display' if abbreviated else 'unknown',
                       currency_hint, 'precision_unverified')


def verify_spend_label_currency(label: str, expected_currency: str) -> None:
    match = re.fullmatch(r'(?:Spend|花费|消耗|广告花费)(?:\s*[（(]([^()（）]+)[)）])?', label.strip())
    if not match:
        raise ZiniaoBrowserError('无法核实 Spend 卡片标题')
    token = (match.group(1) or '').strip()
    if token:
        aliases = {
            'PHP': ('PHP', '₱', '菲律宾比索', '菲律宾披索'),
            'MYR': ('MYR', 'RM', '马币', '马来币', '林吉特', '马来西亚林吉特', '令吉', '马来西亚令吉'),
            'THB': ('THB', '฿', '泰铢', '泰銖'),
            'IDR': ('IDR', 'RP', '印尼盾', '印尼卢比', '印度尼西亚盾', '印度尼西亚卢比'),
            'VND': ('VND', '₫', 'Đ', '越南盾'),
            'SGD': ('SGD', 'S$', 'SG$', '新加坡元', '新加坡币', '新币', '新加坡美元'),
        }
        code = next((currency for currency, names in aliases.items() if token.upper() in names), None)
        if code != expected_currency:
            raise ZiniaoBrowserError(f'Spend 币种与站点不一致或币种标识无法核实：页面“{token}”，站点应为 {expected_currency}')


class LazadaMonthlyPageAdapter:
    """Verified DOM reads and native WebDriver input/clicks; never infer success from an ACK."""

    def __init__(self, browser: ZiniaoMonthlyWebDriver, store_id: str, country: str):
        self.browser, self.store_id = browser, store_id
        self.profile = dict(get_site_profile(country))
        store = getattr(browser, 'catalog', {}).get(store_id, {})
        if isinstance(store, dict):
            self.profile['host'] = monthly_entry_host({'country': country, 'platform': store.get('platform_name', '')})
        self.country = country
        self.evidence = {}
        self.coupon_scope = ''

    def read(self, expression, *, retry=True):
        for attempt in range(3):
            try:
                return self.browser.evaluate(self.store_id, f'JSON.stringify({expression})')
            except ZiniaoBrowserError as exc:
                if not retry or exc.auth or not isinstance(exc, ZiniaoPageNavigatingError) or attempt == 2:
                    raise
                # A redirect may replace the execution context. Re-read only; never replay clicks.
                time.sleep(1)

    def wait(self, predicate, message, timeout=25):
        until = time.monotonic() + timeout
        while time.monotonic() < until:
            value = predicate()
            if value:
                return value
            time.sleep(0.5)
        raise ZiniaoBrowserError(message)

    def element(self, selector, texts=None, *, label=None, label_selector='label', optional=False):
        # Return a unique selector for the observed node, without modifying the DOM.
        result = self.read('''(() => {
            const selector = %s, texts = %s, label = %s, labelSelector = %s;
            const visible = e => e.getBoundingClientRect().width > 0 && e.getBoundingClientRect().height > 0 && getComputedStyle(e).visibility !== 'hidden';
            let found = [...document.querySelectorAll(selector)].filter(visible);
            if (texts) found = found.filter(e => texts.includes((e.innerText || '').trim()));
            if (label) found = found.filter(e => label.includes((e.querySelector(labelSelector)?.innerText || '').trim()));
            if (found.length !== 1) return {count:found.length};
            let e = found[0], path = [];
            while(e && e.nodeType===1) {
                const tag=e.tagName.toLowerCase();
                const siblings=e.parentElement ? [...e.parentElement.children].filter(n=>n.tagName===e.tagName) : [e];
                path.unshift(tag+':nth-of-type('+(siblings.indexOf(e)+1)+')');
                e=e.parentElement;
            }
            return {count:1,selector:path.join(' > ')};
        })()''' % (json.dumps(selector), json.dumps(texts), json.dumps(label), json.dumps(label_selector)))
        if result.get('count') != 1:
            if optional and result.get('count') == 0:
                return None
            raise ZiniaoBrowserError(f'页面控件无法唯一定位 ({selector})，匹配数量 {result.get("count")}')
        return result['selector']

    def click(self, selector, texts=None, **kwargs):
        target = self.element(selector, texts, **kwargs)
        if target:
            self.browser.click(self.store_id, target)

    def ensure_logged_in(self):
        state = self.read('({path:location.pathname, host:location.hostname})')
        crossborder = self.profile['host'] == 'sellercenter-th.lazada-seller.cn'
        portal_hosts = ('gsp.lazada-seller.cn', 'gsp.lazada.com') if crossborder else ()
        if 'register' in state['path'].lower():
            self.assert_site()
            href = self.wait(lambda: self.read('document.querySelector("a.to-login-link")?.href'), '注册页登录入口未加载')
            parsed = urlparse(href)
            if parsed.scheme != 'https' or parsed.hostname != self.profile['host'] or parsed.path != '/apps/seller/login':
                raise ZiniaoBrowserError('注册页登录链接站点或路径不一致')
            self.click('a.to-login-link')
            # The registration link opens a new tab; the original tab remains alive.
            self.browser.expected_urls[self.store_id] = href
            def login_tab():
                try:
                    return self.browser.rebind_store_page(self.store_id,require_path=True)
                except ZiniaoBrowserError as exc:
                    if exc.auth:
                        raise
                    return None
            self.wait(login_tab, '未找到注册页打开的唯一登录标签')
            self.wait_for_page_ready()
            state = self.read('({path:location.pathname, host:location.hostname})')
        if 'login' not in state['path'].lower():
            if state['host'] not in portal_hosts:
                self.assert_site()
            return
        state = self.read('''(() => {
            const v=e=>e&&e.getBoundingClientRect().width>0;
            return {path:location.pathname,challenge:!![...document.querySelectorAll('#nc_1_wrapper,[class*="captcha"]')].find(v)};
        })()''')
        if 'login' not in state['path'].lower():
            self.assert_site()
            return
        if state['challenge']:
            raise ZiniaoBrowserError('Lazada 登录需要人工验证，请处理后重试')
        self.wait(lambda: self.browser.login_prefilled(self.store_id),
                  '紫鸟未自动填充完整登录信息，请检查店铺保存的账号',20)
        self.click('button.login-button')
        self.wait(lambda: 'login' not in str(self.read('location.pathname')).lower(), 'Lazada 登录未完成，请检查安全验证')
        if not portal_hosts or self.read('location.hostname') not in portal_hosts:
            self.assert_site()

    def assert_site(self):
        if self.read('location.hostname') != self.profile['host']:
            raise ZiniaoBrowserError('页面国家域名与店铺站点不一致，停止采集')

    def dismiss_overlays(self):
        for selector in ('.next-dialog .next-dialog-close', 'button.ant-modal-close', '[data-testid="dialog-close"]', '.a-l-notification-operate-btn.icon-close'):
            for attempt in range(2):
                try:
                    self.click(selector, optional=True)
                    break
                except ZiniaoClickNotDispatchedError as exc:
                    # A late promotion may replace/remove its close button
                    # while Lazada finishes rendering. No click was dispatched;
                    # resolve only this optional dismissal control once again.
                    if exc.auth or attempt:
                        raise
                    time.sleep(.2)

    def input_date_ant(self, selector, value):
        visible_dialog = '''[...document.querySelectorAll('.next-dialog,.ant-modal,[role="dialog"]')].some(e=>e.getBoundingClientRect().width>0&&e.getBoundingClientRect().height>0&&getComputedStyle(e).visibility!=='hidden')'''
        for attempt in range(2):
            self.dismiss_overlays()
            target = self.element(selector)
            try:
                self.browser.input_text(self.store_id, target, value, submit=True)
            except ZiniaoBrowserError as exc:
                if exc.auth or attempt or not self.read(visible_dialog):
                    raise
                # Retry only the same date value after an observed late dialog
                # is dismissed. Never replay downloads or business buttons.
                self.dismiss_overlays()
                self.wait(lambda: not self.read(visible_dialog), '联盟推广弹窗未关闭，停止设置日期')
                self.evidence.setdefault('date_input_recoveries', []).append({'value':value, 'reason':'late_dialog'})
                continue
            # The next endpoint must not reopen the picker before its controlled
            # state commits. A completed edit whose value visibly reverted can
            # be re-entered once; unknown input failures are never replayed.
            time.sleep(1)
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                if self.read(f'document.querySelector({json.dumps(selector)})?.value') == value:
                    return
                time.sleep(.5)
            if attempt:
                raise ZiniaoBrowserError(f'日期输入未生效：请求 {value}，已停止本店采集')
            self.evidence.setdefault('date_input_recoveries', []).append({'value':value, 'reason':'unapplied_edit'})

    def wait_for_page_ready(self, max_wait=25):
        self.wait(lambda: self.read('document.readyState') in ('complete', 'interactive'), '页面加载超时', max_wait)

    def navigate(self, target_url):
        current = self.read('location.href')
        if (self.profile['host'] == 'sellercenter-th.lazada-seller.cn'
                and urlparse(current).hostname in ('gsp.lazada-seller.cn', 'gsp.lazada.com')):
            self.ensure_logged_in()
            current = self.read('location.href')
        if str(current).rstrip('/#') != target_url.rstrip('/#'):
            self.browser.visit(self.store_id, target_url, timeout=40)
        self.wait_for_page_ready()
        self.ensure_logged_in()
        current = self.read('location.href')
        if urlparse(current).path.rstrip('/') != urlparse(target_url).path.rstrip('/'):
            self.browser.visit(self.store_id,target_url,timeout=40)
            self.wait_for_page_ready()
            self.ensure_logged_in()
            if urlparse(self.read('location.href')).path.rstrip('/') != urlparse(target_url).path.rstrip('/'):
                raise ZiniaoBrowserError('登录后无法进入目标报表，请检查店铺权限')
        self.dismiss_overlays()

    def select_date_range_ant(self, start_date, end_date):
        container = self.wait(lambda: self.read('''(() => {
            if(document.querySelector('.lzd-main-range-picker')) return '.lzd-main-range-picker';
            if(document.querySelector('.affiliate-performance__picker')) return '.affiliate-performance__picker';
            return null;
        })()'''), '未找到主统计日期控件')
        if container == '.lzd-main-range-picker':
            if self.read("!!document.querySelector('.lzd-compare-checkbox input')?.checked"):
                self.click('label.lzd-compare-checkbox')
                self.wait(lambda: self.read("document.querySelector('label.lzd-compare-checkbox input')?.checked === false"),
                          'VS 对比未关闭，停止设置统计日期')
        # The affiliate VS label is display-only. Never click product checkboxes.
        selectors = self.read('''(() => {
            const c=document.querySelector(%s); return [...c.querySelectorAll('input')].map(e=>e.placeholder);
        })()''' % json.dumps(container))
        if len(selectors) != 2 or not all(selectors):
            raise ZiniaoBrowserError('主日期控件结构变化')
        before = self.read(f'[...document.querySelectorAll({json.dumps(container + " input")})].map(e=>e.value)')
        order = [(0, start_date), (1, end_date)]
        if before[1] < start_date:
            order.reverse()
        for idx, value in order:
            self.input_date_ant(container + ' input[placeholder=' + json.dumps(selectors[idx], ensure_ascii=False) + ']', value)
        deadline = time.monotonic() + 25
        actual = []
        while time.monotonic() < deadline:
            actual = self.read(f'[...document.querySelectorAll({json.dumps(container + " input")})].map(e=>e.value)')
            if actual == [start_date, end_date]:
                break
            time.sleep(.5)
        else:
            values = actual if isinstance(actual, list) and len(actual) == 2 else [None, None]
            actual_range = ' 至 '.join(v if isinstance(v, str) and re.fullmatch(r'\d{4}-\d{2}-\d{2}', v)
                                      else '未识别' for v in values)
            raise ZiniaoBrowserError(f'日期选择没有生效：请求 {start_date} 至 {end_date}；实际 {actual_range}')
        time.sleep(1.5)
        self.wait(lambda: not self.read('''[...document.querySelectorAll('.ant-spin-spinning,.next-loading-mask,.next-loading-tip')].some(e=>e.getBoundingClientRect().width>0)'''), '统计数据仍在加载')
        return container

    def reselect_calendar_days(self, container, start, end):
        """Trigger the calendar's real range selection after a stale-card mismatch."""
        placeholder = self.read(f'document.querySelector({json.dumps(container + " input")})?.placeholder')
        if not placeholder:
            raise ZiniaoBrowserError('无法定位主日期范围的开始日期')
        self.click(container + ' input[placeholder=' + json.dumps(placeholder) + ']')
        for value in (start, end):
            selector = '.ant-picker-panel td.ant-picker-cell-in-view[title=' + json.dumps(value) + ']:not(.ant-picker-cell-disabled)'
            target = self.wait(lambda: self.element(selector, optional=True), f'日期 {value} 不可选择或日历未展开')
            self.browser.click(self.store_id, target)
        self.wait(lambda: self.read(f'[...document.querySelectorAll({json.dumps(container + " input")})].map(e=>e.value)') == [start, end],
                  '日历点击后日期范围未生效')
        time.sleep(2)

    def input_calendar_endpoint(self, target, text, date_selector, index):
        try:
            self.browser.input_text(self.store_id, target, text, submit=True)
        except ZiniaoBrowserError as exc:
            # RC Calendar may commit and unmount the exact input during the last
            # keystroke. Accept only an observed committed endpoint; never replay.
            if exc.auth:
                raise
            actual = self.read(f'document.querySelector({json.dumps(date_selector)})?.value')
            parts = str(actual or '').split(' - ')
            if len(parts) != 2 or parts[index] != text or self.read('!!document.querySelector(".rc-calendar")'):
                raise

    def select_date_range_rc(self, date_selector, start, end, close_selector):
        from datetime import date
        dates = [date.fromisoformat(d).strftime('%d/%m/%Y') for d in (start, end)]
        def displayed():
            return str(self.read(f'document.querySelector({json.dumps(date_selector)})?.value') or '')
        for index, (side, text) in enumerate(zip(('left', 'right'), dates)):
            for attempt in range(2):
                parts = displayed().split(' - ')
                if len(parts) == 2 and parts[index] == text:
                    break
                if not self.read('!!document.querySelector(".rc-calendar")'):
                    self.click(date_selector)
                target = self.wait(lambda: self.element(f'.rc-calendar-range-{side} input', optional=True), '日期面板未打开')
                self.input_calendar_endpoint(target, text, date_selector, index)
                # Let RC Calendar commit its controlled value before blurring
                # or reopening the other endpoint. DOM removal alone is early.
                time.sleep(1)
                if self.read('!!document.querySelector(".rc-calendar")'):
                    self.click(close_selector)
                self.wait(lambda: not self.read('!!document.querySelector(".rc-calendar")'), '日期面板未关闭')
                until = time.monotonic() + 5
                while time.monotonic() < until:
                    parts = displayed().split(' - ')
                    if len(parts) == 2 and parts[index] == text:
                        break
                    time.sleep(.5)
                else:
                    # A completed input whose displayed value did not change is
                    # safely editable once more; downloads are never replayed.
                    if attempt == 0:
                        continue
                    raise ZiniaoBrowserError('日期提交未生效，已停止本店采集')
                break
        expected = ' - '.join(dates)
        if displayed() != expected:
            raise ZiniaoBrowserError('日期范围回读不一致，已停止本店采集')
        return expected

    def _collect_spend(self, kind, start, end, screenshot_path):
        route = 'report' if kind == 'ads' else 'cps'
        self.navigate(f'https://{self.profile["host"]}/sponsor/solutions/ads/{route}/')
        if kind == 'affiliate':
            state = self.wait(lambda: self.read('''(() => {
                if(document.querySelector('.affiliate-performance__picker')) return 'performance';
                if(/Join Lazada affiliate|加入Lazada联盟|加入 Lazada 联盟/.test(document.body.innerText)
                   && document.querySelector('a[action_type="sa_report"]')) return 'unjoined';
                return null;
            })()'''), '联盟报表未加载或未开通，不能推定花费为零')
            if state == 'unjoined':
                return self.collect_affiliate_insight(start, end, screenshot_path)
        container = self.select_date_range_ant(start, end)
        selector = '.lzd-target-active-item,.lzd-target-unActive-item' if kind == 'ads' else '.affiliate-performance__card'
        label_selector = '.lzd-target-title-text' if kind == 'ads' else '.affiliate-performance__card-title-text'
        value_selector = '.lzd-money-wrapper' if kind == 'ads' else '.affiliate-performance__card-value'
        def snapshot():
            return self.read(r'''(() => {
                const cards=[...document.querySelectorAll(%s)].filter(e=>/^(Spend|花费|消耗|广告花费)(\s*[（(][^()（）]+[)）])?$/.test((e.querySelector(%s)?.innerText||'').trim()));
                const c=cards.length===1?cards[0]:null, v=c?.querySelector(%s);
                return {count:cards.length, text:v?.innerText, exact:v?.getAttribute('title'), label:c?.querySelector(%s)?.innerText,
                    country:document.querySelector('.affiliate-performance')?.getAttribute('sea'), host:location.hostname,
                    dates:[...document.querySelectorAll(%s)].map(e=>e.value)};
            })()''' % tuple(json.dumps(x) for x in (selector, label_selector, value_selector, label_selector, container+' input')))
        state = self.wait(lambda: (r if (r := snapshot()).get('text') else None), 'Spend 卡片未加载')
        # Wait for stable values after the SPA commits the selected range.
        for _ in range(20):
            time.sleep(0.5)
            next_state = snapshot()
            if next_state == state:
                break
            state = next_state
        else:
            raise ZiniaoBrowserError('Spend 卡片未稳定')
        self.evidence[kind] = {**state, 'currency':self.profile['currency'], 'verified':False}
        if state['count'] != 1 or state['dates'] != [start, end] or state['host'] != self.profile['host']:
            raise ZiniaoBrowserError('Spend 日期、站点或卡片范围核实失败')
        try:
            verify_spend_label_currency(state['label'], self.profile['currency'])
        except ZiniaoBrowserError:
            self.browser.screenshot(self.store_id, screenshot_path, full_page=False)
            raise
        if state.get('country') and state['country'].upper() != self.country:
            raise ZiniaoBrowserError('联盟页面站点标识不一致')
        result = parse_spend_card_value(state['text'], state.get('exact') or '', self.profile['currency'])
        export = None
        self.evidence[kind] = {**state, 'currency':self.profile['currency'], 'precision':result.precision, 'verified':False}
        daily_attempts = []
        if kind == 'ads':
            for attempt in range(2):
                destination = Path(screenshot_path).parent.parent / 'raw' / f'ads-daily-{attempt + 1}.xlsx'
                raw = self.browser.download_file(self.store_id, lambda: self.click('.sponsored-overview-download-btn button'), destination)
                try:
                    export = verify_daily_spend(raw, start, end, result.decimal_value, kind='ads', currency=self.profile['currency'])
                    break
                except DownloadError as exc:
                    daily_attempts.append({'file':str(raw), 'card':str(result.decimal_value), 'error_code':exc.code})
                    self.evidence[kind]['daily_attempts'] = daily_attempts
                    if attempt or exc.code not in ('spend_mismatch', 'date_unverified'):
                        raise
                    self.reselect_calendar_days(container, start, end)
                    state = self.wait(lambda: (r if (r := snapshot()).get('text') else None), '广告卡片重新加载失败')
                    verify_spend_label_currency(state['label'], self.profile['currency'])
                    if state['dates'] != [start, end] or state['host'] != self.profile['host']:
                        raise ZiniaoBrowserError('重新选择日期后站点或范围不一致')
                    result = parse_spend_card_value(state['text'], state.get('exact') or '', self.profile['currency'])
            after = snapshot()
            if after != state:
                raise ZiniaoBrowserError('下载期间广告卡片或日期变化，停止使用本次金额')
        # Affiliate promotion dialogs can appear after the initial navigation.
        self.dismiss_overlays()
        self.wait(lambda: not self.read("[...document.querySelectorAll('.next-dialog.svc-container')].some(e=>e.getBoundingClientRect().width>0)"), '推广弹窗未关闭，无法保留清晰截图')
        self.browser.screenshot(self.store_id, screenshot_path, full_page=False)
        self.evidence[kind] = {**state, 'currency':self.profile['currency'], 'precision':result.precision,
                               'source': 'Storewide Overview' if kind == 'ads' else 'Sponsored Affiliate Performance',
                               'daily_export': export, 'daily_attempts': daily_attempts, 'verified':result.precision == 'exact'}
        return result

    def collect_affiliate_insight(self, start, end, screenshot_path):
        if self.country != 'TH':
            raise ZiniaoBrowserError('此站点未验收联盟备用数据来源，不能将未开通视为零')
        href = self.read('document.querySelector(\'a[action_type="sa_report"]\')?.href')
        link = urlparse(str(href))
        if (link.scheme != 'https' or link.hostname != self.profile['host']
                or link.path != '/sponsor/solutions/ads/sa-report/' or link.username or link.password):
            raise ZiniaoBrowserError('联盟官方数据洞察入口未核实')
        self.browser.screenshot(self.store_id, Path(screenshot_path).with_name('affiliate-entry.png'))
        self.click('a[action_type="sa_report"]')
        self.wait(lambda: self.read('location.pathname') == link.path, '未进入联盟数据洞察')
        tab = '.sa-data-insight-new > .next-tabs > .next-tabs-bar .next-tabs-nav > li:nth-child(2)'
        self.wait(lambda: self.read('!!document.querySelector(' + json.dumps(tab) + ')'), '投资洞察入口未加载')
        self.click(tab, ['Investment Insight', '投资洞察'])
        scope = '.investment-insight-card'
        self.wait(lambda: self.read('!!document.querySelector(".investment-insight-card input.date-input")'), '投资洞察日期未加载')
        expected = self.select_date_range_rc(scope + ' input.date-input', start, end, tab)
        def snapshot():
            return self.read('''(() => {
                const c=document.querySelector('.investment-insight-card');
                const cards=[...c.querySelectorAll('.metric-card')].filter(e=>/^(Spend|花费)(\\s*[（(](THB|泰铢)[)）])?$/.test(e.querySelector('.metric-card-label')?.innerText.trim()));
                return {date:c.querySelector('input.date-input')?.value, host:location.hostname,
                    path:location.pathname, count:cards.length, label:cards[0]?.querySelector('.metric-card-label')?.innerText,
                    text:cards[0]?.querySelector('.metric-card-value')?.innerText,
                    busy:[...c.querySelectorAll('.next-loading-mask,.next-loading-tip')].some(e=>e.getBoundingClientRect().width>0)};
            })()''')
        time.sleep(2)
        state = self.wait(lambda: (s if (s := snapshot())['date'] == expected and s['count'] == 1 and s.get('text') and not s['busy'] else None), '投资洞察数据未加载')
        self.assert_site()
        text = state['text'].strip()
        if not (re.match(r'^(THB|泰铢)\s+', text) or '泰铢' in state['label'] or 'THB' in state['label']):
            raise ZiniaoBrowserError('投资洞察 Spend 币种未核实')
        result = parse_spend_card_value(re.sub(r'^泰铢\s+', 'THB ', text), '', 'THB')
        spend_scope = self.element(scope + ' .metric-card', label=['Spend', '花费', 'Spend(THB)', '花费(泰铢)'], label_selector='.metric-card-label')
        self.browser.hover(self.store_id, self.element(spend_scope + ' .metric-card-info'))
        definitions = (
            'Estimated total commission you will pay during the selected period, based on commissionable GMV × effective commission rate.',
            '在所选时间段内，基于可计佣GMV × 有效佣金率估算的您将支付的总佣金。',
        )
        definition = self.wait(lambda: self.read('''(() => {
            const text=[...document.querySelectorAll('.next-balloon,.next-overlay-wrapper,.ant-tooltip')].filter(e=>e.getBoundingClientRect().width>0).map(e=>e.innerText).join('\\n');
            return %s.find(t=>text.includes(t)) || null;
        })()''' % json.dumps(definitions, ensure_ascii=False)), '投资洞察指标定义不是所选范围的预计总佣金')
        self.browser.screenshot(self.store_id, Path(screenshot_path).with_name('affiliate-definition.png'))
        raw = self.browser.download_file(self.store_id, lambda: self.click(scope + ' button.download-btn'),
                                         Path(screenshot_path).parent.parent / 'raw' / 'affiliate-daily.xlsx')
        export = verify_daily_spend(raw, start, end, result.decimal_value, kind='affiliate_insight', currency='THB')
        if snapshot() != state:
            raise ZiniaoBrowserError('投资洞察下载期间金额或范围变化')
        self.browser.screenshot(self.store_id, screenshot_path, full_page=False)
        self.evidence['affiliate'] = {**state, 'dates': [start, end], 'currency': 'THB', 'precision': result.precision,
            'source': 'Sponsored Affiliate Investment Insight', 'definition': definition,
            'estimated_commission': True, 'daily_export': export}
        return result

    def collect_ads_spend(self, start_date, end_date, screenshot_path):
        return self._collect_spend('ads', start_date, end_date, screenshot_path)

    def collect_affiliate_spend(self, start_date, end_date, screenshot_path):
        return self._collect_spend('affiliate', start_date, end_date, screenshot_path)

    def _filter(self, labels, values):
        selector = self.element(self.coupon_scope+' .next-select', label=labels)
        selected = self.read(f'document.querySelector({json.dumps(selector)})?.querySelector("em")?.innerText')
        if selected not in values:
            self.browser.click(self.store_id, selector)
            # Hidden menus can remain mounted. Wait for the exact visible
            # option, keeping duplicate matches an error and dispatching once.
            target = self.wait(lambda: self.element('.next-select-menu-item', values, optional=True),
                               f'优惠券筛选选项未就绪（{labels[0]}：{" / ".join(values)}）')
            self.browser.click(self.store_id, target)
        selected = self.wait(lambda: (value if (value := self.read(
            f'document.querySelector({json.dumps(selector)})?.querySelector("em")?.innerText')) in values else None),
            f'优惠券筛选没有生效（{labels[0]}）')
        return selected

    def prepare_and_search_coupons(self, start_date, end_date, screenshot_path):
        self.navigate(f'https://{self.profile["host"]}/sponsor/solutions/ads/sd-account/#!/ads/1')
        self.wait(lambda: self.read('document.querySelectorAll("[action_type=transaction_history_tab]").length') == 1, '交易历史入口未加载')
        self.click('[action_type="transaction_history_tab"]')
        self.wait(lambda: self.read('!!document.querySelector("input.date-input")'), '交易历史筛选未加载')
        # The innermost tab panel containing this unique date field owns all filters/table.
        self.coupon_scope = self.element('.next-tabs-tabpane:has(input.date-input):not(:has(.next-tabs-tabpane input.date-input))')
        # PH's English wallet label is Voucher; Coupon remains in other sites.
        fields = ((['钱包','Wallet'], ['优惠券','Coupon','Voucher']),
                  (['交易类型','Transaction Type','Type'], ['充值','Top up','Top Up','Recharge']),
                  (['状态','Status'], ['全部','All']))
        selected = [self._filter(labels, values) for labels, values in fields]
        expected = self.select_date_range_rc(self.coupon_scope + ' input.date-input', start_date, end_date,
                                             '[action_type="transaction_history_tab"]')
        self.click(self.coupon_scope+' button', ['搜索','Search'])
        # The filters change before the async query replaces the old rows and
        # pagination, sometimes without a visible loading mask. Match the live
        # CLI-observed settling interval, then require repeated stable rows.
        time.sleep(7)
        def table_state():
            return self.read('''(() => {
                const c=document.querySelector(%s), table=c?.querySelector('.next-table');
                if(!table) return null;
                const text=table.innerText, busy=[...c.querySelectorAll('.next-loading-mask,.next-loading-tip')].some(e=>e.getBoundingClientRect().width>0);
                const emptyMessage=/暂无数据|No Data|没有找到数据|No records|无记录|没有数据/i.test(text);
                const pagination=c.querySelector('.next-pagination')?.innerText || '';
                const rows=[...table.querySelectorAll('tbody tr')].filter(e=>e.querySelectorAll('td').length>=8&&!/next-table-empty/.test(e.className));
                const empty=emptyMessage && rows.length===0;
                return {empty, busy, headers:[...table.querySelectorAll('thead th')].map(e=>e.innerText.trim()),
                    rowCount:rows.length,rows:rows.map(e=>[...e.querySelectorAll('td')].map(c=>c.innerText.trim())),pagination,date:c.querySelector('input.date-input')?.value,
                    filters:[...c.querySelectorAll('.next-select em')].map(e=>e.innerText),
                    lastPageDisabled:!!c.querySelector('.next-pagination .next-next[disabled],.next-pagination .next-next.disabled'),
                    host:location.hostname};
            })()''' % json.dumps(self.coupon_scope))
        state = self.wait(lambda: (s if (s := table_state()) and not s['busy'] and (s['rowCount'] or s['empty']) else None), '交易记录未加载完成')
        stable_samples = 0
        for _ in range(30):
            time.sleep(1)
            current = table_state()
            if current == state and current and not current['busy']:
                stable_samples += 1
                if stable_samples >= 2:
                    break
            else:
                stable_samples = 0
            state = current
        else:
            raise ZiniaoBrowserError('优惠券明细未稳定')
        if state['date'] != expected or state['filters'] != selected or state['host'] != self.profile['host']:
            raise ZiniaoBrowserError('交易历史筛选回读不一致')
        if not any(h in ('金额','Amount') for h in state['headers']):
            raise ZiniaoBrowserError('交易历史明细表头未核实')
        total_match = re.search(r'(?:共\s*|Total\s*[:：]?\s*|of\s+)([\d,]+)',state['pagination'], re.I)
        count = int(total_match.group(1).replace(',','')) if total_match else (state['rowCount'] if state['lastPageDisabled'] else None)
        if state['empty']:
            count = 0
        # Keep the verified filters and result table inside the original
        # viewport screenshot, including the empty-result state.
        visible_scope = self.read('''(() => {
            const nodes=document.querySelectorAll(%s), c=nodes.length===1?nodes[0]:null;
            if(!c?.querySelector('input.date-input') || !c.querySelector('.next-table')) return false;
            c.scrollIntoView({block:'center',behavior:'instant'});return true;
        })()''' % json.dumps(self.coupon_scope), retry=False)
        if visible_scope is not True:
            raise ZiniaoBrowserError('交易历史截图区域已变化，无法保留结果证据')
        self.browser.screenshot(self.store_id, screenshot_path, full_page=False)
        all_rows, pages, seen = list(state['rows']), 1, {json.dumps(state['rows'], ensure_ascii=False)}
        current = state
        while not current['empty'] and not current['lastPageDisabled']:
            if table_state() != current:
                raise ZiniaoBrowserError('优惠券列表在分页前发生变化，请重试该店铺')
            if pages >= 100:
                raise ZiniaoBrowserError('优惠券分页超过核对上限')
            previous = current
            self.click(self.coupon_scope + ' .next-pagination .next-next')
            current = self.wait(lambda: (s if (s := table_state()) and not s['busy'] and s['rows'] != previous['rows'] else None), '优惠券下一页未加载')
            time.sleep(.5)
            if table_state() != current:
                raise ZiniaoBrowserError('优惠券分页数据未稳定')
            if (current['date'] != expected or current['filters'] != selected or current['host'] != self.profile['host']
                    or current['headers'] != state['headers'] or current['empty']):
                raise ZiniaoBrowserError('优惠券分页筛选或表头发生变化')
            signature = json.dumps(current['rows'], ensure_ascii=False)
            if signature in seen:
                raise ZiniaoBrowserError('优惠券分页重复，无法确认完整性')
            seen.add(signature)
            all_rows.extend(current['rows'])
            pages += 1
            self.browser.screenshot(self.store_id, Path(screenshot_path).with_name(f'coupons-page-{pages}.png'))
        if count is not None and count != len(all_rows):
            raise ZiniaoBrowserError('优惠券全部页面行数与总记录数不一致')
        count = len(all_rows)
        result = {'is_empty':state['empty'], 'has_download':not state['empty'], 'filters_verified':True,
                  'expected_count':count, 'start_date':start_date,'end_date':end_date,'country':self.country,
                  'currency':self.profile['currency'], 'state':state, 'rows':all_rows, 'headers':state['headers'],
                  'all_pages_verified':True, 'page_count':pages}
        self.evidence['coupon'] = result
        return result

    def capture_coupon_download_blob(self, dest_path, timeout=30):
        """Keep the compatibility entry point; capture the native original file."""
        path = self.browser.download_file(self.store_id, self.trigger_coupon_download, dest_path, timeout=timeout)
        self.evidence['download'] = {'method':'native_download','file':str(path),'size':path.stat().st_size}
        return path

    def trigger_coupon_download(self):
        self.click(self.coupon_scope+' button', ['下载','Download','Export','导出'])
