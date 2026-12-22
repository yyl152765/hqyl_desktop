"""Bounded recovery of the observed Shopee Indonesia seller login form.

Credentials stay inside ZiNiao's autofill and the page. Only readiness booleans
and the location of the uniquely identified submit button leave the page.
"""
from __future__ import annotations

import time
from typing import Any, Callable
from urllib.parse import urlsplit

from backend.core.ziniao_browser import (
    ZiniaoBrowserError, ZiniaoClickNotDispatchedError, ZiniaoPageNavigatingError,
)


SHOPEE_ID_HOST = "seller.shopee.co.id"
SHOPEE_ID_LOGIN_HOST = "accounts.shopee.co.id"


class ShopeeLoginRequired(ValueError):
    def __init__(self):
        super().__init__("店铺 Shopee 登录已失效，需要恢复登录后继续本店账单")


def read_shopee_page_state(browser: Any, store_id: str, script: str) -> Any:
    """Re-read only a document lost during navigation, never replay an action."""
    for attempt in range(5):
        try:
            return browser.evaluate(store_id, script)
        except ZiniaoPageNavigatingError:
            if attempt == 4:
                raise
            time.sleep(.1)


def is_shopee_login_url(url: str) -> bool:
    try:
        parsed = urlsplit(str(url or ""))
        if (parsed.scheme != "https" or parsed.username or parsed.password
                or parsed.port not in (None, 443)):
            return False
        host, path = parsed.hostname, parsed.path.rstrip("/")
        return ((host == SHOPEE_ID_LOGIN_HOST and path == "/seller/login")
                or (host == SHOPEE_ID_HOST and path in
                    {"/account/signin", "/account/login", "/buyer/login"}))
    except ValueError:
        return False


def _owns_id_seller_url(url: str) -> bool:
    try:
        parsed = urlsplit(str(url or ""))
        return (parsed.scheme == "https" and parsed.hostname == SHOPEE_ID_HOST
                and not parsed.username and not parsed.password
                and parsed.port in (None, 443))
    except ValueError:
        return False


LOGIN_OBSERVATION_JS = r"""
function readShopeeLogin() {
  const visible = e => Boolean(e && [...e.getClientRects()].some(r => r.width > 0 && r.height > 0) &&
    getComputedStyle(e).visibility !== 'hidden' && !e.closest('[aria-hidden="true"]'));
  const norm = s => (s || '').replace(/\s+/g, ' ').trim();
  const path = location.pathname.replace(/\/$/, '');
  const loginPage = (location.origin === 'https://accounts.shopee.co.id' && path === '/seller/login') ||
    (location.origin === 'https://seller.shopee.co.id' &&
      ['/account/signin','/account/login','/buyer/login'].includes(path));
  const filled = input => {
    if (!input) return false;
    for (const selector of [':autofill', ':-webkit-autofill']) {
      try { if (input.matches(selector)) return true; } catch {}
    }
    // ZiNiao may display the saved credential without exposing its value.
    if (input.placeholder.trim()) {
      try { return !input.matches(':placeholder-shown'); } catch {}
    }
    try { return Boolean(input.value.length); } catch { return false; }
  };
  const passwords = [...document.querySelectorAll('input[type="password"]')].filter(visible);
  const password = passwords.length === 1 && passwords[0].name === 'password' ? passwords[0] : null;
  const form = password?.form;
  const accounts = form ? [...form.querySelectorAll('input[name="loginKey"]')].filter(visible) : [];
  const account = accounts.length === 1 ? accounts[0] : null;
  const buttons = form ? [...form.querySelectorAll('button,input[type="submit"]')].filter(e =>
    visible(e) && e.form === form && /^(log\s*in|sign\s*in|masuk|登录|登入)$/i.test(
      norm(e.tagName === 'INPUT' ? e.value : e.innerText || e.getAttribute('aria-label')))) : [];
  const button = buttons.length === 1 ? buttons[0] : null;
  const disabled = !button || Boolean(button.closest(
    ':disabled,[disabled],[aria-disabled="true"],[inert],.disabled,.is-disabled'));
  const challenge = [...document.querySelectorAll(
    'iframe[src*="captcha"],iframe[src*="recaptcha"],input[autocomplete="one-time-code"],'+
    '[id*="captcha"],[class*="captcha"],input[name="otp"],input[name="verificationCode"]')].some(visible) ||
    [...document.querySelectorAll('[role="dialog"],[aria-modal="true"]')].filter(visible).some(e =>
      /captcha|验证码|滑块|\botp\b|verification\s*code|kode\s*verifikasi/i.test(e.innerText));
  const error = Boolean(form && /incorrect|invalid password|wrong password|password.{0,15}(incorrect|wrong)|kata sandi.{0,15}salah|密码.{0,8}(错误|不正确)/i.test(form.innerText));
  let selector = '';
  if (button) {
    const parts = [];
    for (let el = button; el && el.nodeType === 1; el = el.parentElement) {
      if (el.id && document.querySelectorAll('#' + CSS.escape(el.id)).length === 1) {
        parts.unshift('#' + CSS.escape(el.id)); break;
      }
      const siblings = el.parentElement ? [...el.parentElement.children].filter(s => s.tagName === el.tagName) : [el];
      parts.unshift(el.tagName.toLowerCase() + ':nth-of-type(' + (siblings.indexOf(el) + 1) + ')');
    }
    selector = parts.join(' > ');
  }
  return {button, snapshot: {
    url: location.origin + location.pathname,
    login_page: loginPage,
    seller_ready: location.origin === 'https://seller.shopee.co.id' && !loginPage &&
      document.readyState !== 'loading' && Boolean(document.querySelector('#app')?.children.length),
    password_count: passwords.length, account_count: accounts.length,
    account_filled: filled(account), password_filled: filled(password),
    button_count: buttons.length, button_disabled: disabled, button_selector: selector,
    challenge, login_error: error,
  }};
}
"""

LOGIN_PAGE_STATE = "(() => {" + LOGIN_OBSERVATION_JS + "return JSON.stringify(readShopeeLogin().snapshot);})()"
LOGIN_CLICK_GUARD_JS = LOGIN_OBSERVATION_JS + r"""
const login = readShopeeLogin();
const state = login.snapshot;
return state.login_page && !state.challenge && !state.login_error &&
  state.password_count === 1 && state.account_count === 1 &&
  state.account_filled && state.password_filled && !state.button_disabled &&
  login.button === arguments[0];
"""


def recover_shopee_login(
    browser: Any, store_id: str, *, autofill_timeout: float = 120.0,
    wait_timeout: float = 60.0, poll_interval: float = .25,
    progress: Callable[[str], None] | None = None, stop_event: Any = None,
) -> bool:
    """Submit at most once, then let the caller restore its business stage."""
    interval = max(float(poll_interval), .01)
    deadline = time.monotonic() + max(float(autofill_timeout), 0)
    submitted = False
    seller_seen = False
    fill_seen = False
    next_click = 0.0
    undispatched = 0
    if progress:
        progress(f"检测到 Shopee 登录页，等待紫鸟填充账号和密码（最多 {autofill_timeout:g} 秒）")
    while True:
        if stop_event is not None and stop_event.is_set():
            raise ValueError("本批次已暂停，结束等待 Shopee 登录恢复")
        try:
            state = browser.evaluate(store_id, LOGIN_PAGE_STATE)
        except ZiniaoPageNavigatingError:
            state = None
        if state is not None:
            if not isinstance(state, dict):
                raise ValueError("无法识别 Shopee 登录页面结构")
            url = str(state.get("url") or "")
            if state.get("challenge"):
                raise ValueError("Shopee 登录触发人工验证或验证码（OTP/Captcha），请在本店窗口完成后重试")
            if is_shopee_login_url(url):
                seller_seen = False
                if state.get("login_error"):
                    raise ValueError("Shopee 未接受已填充的登录信息，请核对本店保存的账号和密码")
                if state.get("password_count", 0) > 1 or state.get("account_count", 0) > 1 or state.get("button_count", 0) > 1:
                    raise ValueError("Shopee 登录表单或登录按钮不唯一，已停止自动提交")
                filled = state.get("account_filled") and state.get("password_filled")
                if filled and not fill_seen and not submitted:
                    fill_seen = True
                    deadline = max(deadline, time.monotonic() + max(float(wait_timeout), 0))
                ready = (state.get("login_page") and filled and state.get("password_count") == 1
                         and state.get("account_count") == 1 and state.get("button_count") == 1
                         and not state.get("button_disabled") and state.get("button_selector"))
                if ready and not submitted and next_click <= time.monotonic() < deadline:
                    try:
                        browser.click_verified(store_id, state["button_selector"], LOGIN_CLICK_GUARD_JS)
                    except ZiniaoClickNotDispatchedError:
                        undispatched += 1
                        next_click = time.monotonic() + min(3.0, interval * (1 + undispatched))
                        if undispatched == 1 and progress:
                            progress("登录按钮点击前检查未通过，尚未提交，等待稳定后重新定位")
                    except ZiniaoBrowserError as exc:
                        if exc.auth or getattr(browser, "auth_failed", False):
                            raise
                        submitted = True
                        if progress:
                            progress("登录点击结果未确认，正在等待 Shopee 返回，不重复提交")
                    else:
                        submitted = True
                        if progress:
                            progress("已点击 LOG IN，正在等待 Shopee 登录结果")
                    if submitted:
                        deadline = time.monotonic() + max(float(wait_timeout), 0)
            elif _owns_id_seller_url(url) and state.get("seller_ready"):
                if seller_seen:
                    if progress:
                        progress("Shopee 登录已恢复，重新进入账单页面并核对目标月份")
                    return True
                seller_seen = True
            elif _owns_id_seller_url(url):
                seller_seen = False
            else:
                raise ValueError("登录恢复页面已离开 Shopee 印尼允许的地址，已停止操作")
        else:
            seller_seen = False
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            if submitted:
                raise ValueError("等待 Shopee 登录成功超时；已提交一次登录，不会重复提交")
            if fill_seen:
                raise ValueError("已检测到登录信息填充，等待 Shopee 登录按钮可点击超时")
            raise ValueError("等待紫鸟填充 Shopee 登录账号和密码超时，请核对本店自动填充")
        time.sleep(min(interval, remaining))
