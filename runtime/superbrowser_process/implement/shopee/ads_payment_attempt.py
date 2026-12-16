"""Shared VN/ID safeguards around the one irreversible checkout click.

The site adapters own the browser selectors, login, tax and amount checks.
The operator owns balance reconciliation and the final payment status.
"""

import re
import threading
import time
from functools import partial
from uuid import uuid4

from selenium.common.exceptions import InvalidSessionIdException, NoSuchWindowException, WebDriverException

from implement.shopee.ads_verified_collection import AdsDataValidationError
from util.stop_control import raise_if_stopped


class PaymentAttempt:
    """One store run. Only the checkout worker may cross the submit boundary."""

    def __init__(self, timeout=None):
        self._lock = threading.Lock()
        self._deadline = time.monotonic() + timeout if timeout is not None else None
        self._expired = False
        self._preparing = False
        self.submitted = False
        self.write_result = None

    @property
    def expired(self):
        return self._expired or (self._deadline is not None and time.monotonic() >= self._deadline)

    def expire(self):
        with self._lock:
            self._expired = True

    def require_open(self, *, start_submit=False):
        with self._lock:
            if self.expired or self._preparing or self.submitted:
                raise AdsDataValidationError("单店任务已超时或已提交，禁止再次提交支付")
            if start_submit:
                self._preparing = True

    def before_click(self, store_name, driver, amount, *, check_stop=None):
        # Claim the submit step before writing its marker. Do not hold the
        # lock during document I/O, so an operator timeout can still stop us.
        self.require_open(start_submit=True)
        if self.write_result:
            pending = f"支付待核验：准备提交，充值金额：{amount}，请勿重复支付。核验号 {uuid4().hex[:12]}"
            if self.write_result(message=pending, checkout_amount=amount) != pending:
                raise AdsDataValidationError("无法确认表格已登记支付待核验，本次未提交支付")
            self.write_result = partial(self.write_result, expected_message=pending)
        try:
            with self._lock:
                if check_stop is None:
                    raise_if_stopped(driver=driver)
                else:
                    check_stop(store_name, driver)
                if self.expired or self.submitted:
                    raise AdsDataValidationError("单店任务已超时或已提交，禁止再次提交支付")
                self.submitted = True
                self._preparing = False
        except Exception:
            if self.write_result and not self.submitted:
                # May only clear our own marker, never a newer manual decision.
                self.write_result(message="提交前已停止，本次未提交支付。")
            raise



def submit_once(webdriver_util, store_name, amount, submit_btn, *, check_stop, read_result, log):
    """A transport error after dispatch is never permission to click again."""
    driver = webdriver_util.driver
    check_stop(store_name, driver)
    if not submit_btn.is_displayed() or not submit_btn.is_enabled():
        return False, "付款按钮当前不可用，未提交支付。"
    check_stop(store_name, driver)
    attempt = getattr(webdriver_util, "_ads_payment_attempt", None)
    if not isinstance(attempt, PaymentAttempt):
        attempt = webdriver_util._ads_payment_attempt = PaymentAttempt()
    attempt.before_click(store_name, driver, amount, check_stop=check_stop)
    try:
        # move_to_click may issue a fallback click after a lost response.
        submit_btn.click()
        return read_result()
    except Exception as exc:
        log.warning(f"{store_name}: 支付提交时通信异常（{type(exc).__name__}），仅复查余额")
        return "processing", "支付提交结果未知，请勿重复支付。"


def run_sheet_payment(webdriver_util, store_name, amount, *, attempt, write_result, recharge):
    attempt = attempt or PaymentAttempt()
    attempt.require_open()
    attempt.write_result = write_result
    webdriver_util._ads_payment_attempt = attempt
    outcome, message = recharge(webdriver_util, store_name, amount)
    # A late worker must never overwrite the operator's verified result.
    if not attempt.submitted and not attempt.expired and not outcome:
        message = write_result(message=message)
    status = "processing" if outcome == "processing" else "success" if outcome else "failed"
    return {"status": status, "message": message}


def wait_for_ads_credit(
    webdriver_util, store_name, *, timeout, retry_wallet_url, read_amount,
    close_alert, check_stop, sleep_stop, log,
):
    driver = webdriver_util.driver

    def read_wallet():
        if retry_wallet_url:
            check_stop(store_name, driver)
        close_alert(webdriver_util)
        result = read_amount(timeout=timeout)
        if retry_wallet_url:
            check_stop(store_name, driver)
        return result

    element, amount, text = read_wallet()
    # Only the initial, pre-payment read supplies a URL. Never navigate during
    # expense verification, checkout or a post-payment balance check.
    if retry_wallet_url and element is None and not text:
        log.warning("首次未找到广告余额，重新进入原广告钱包页读取一次")
        try:
            webdriver_util.go_to(retry_wallet_url)
            sleep_stop(5, store_name, driver)
            element, amount, text = read_wallet()
        except (InvalidSessionIdException, NoSuchWindowException):
            raise
        except WebDriverException:
            check_stop(store_name, driver)
            return None, 0, f"{store_name}:重新加载广告钱包页失败，已停止充值。"
        if element is None:
            return None, 0, f"{store_name}:重试后仍未可靠识别 Ads Credit 广告余额，已停止充值。"
    if element is None:
        candidate_note = f"最后候选文本={text!r}。" if text else ""
        return None, 0, f"{store_name}:未可靠识别 Ads Credit 广告余额，已停止充值。{candidate_note}"

    retry_count = 0
    while amount <= 0 and retry_count < 10:
        if retry_wallet_url:
            sleep_stop(1, store_name, driver)
        else:
            time.sleep(1)
        refreshed_element, refreshed_amount, refreshed_text = read_amount(timeout=2)
        if refreshed_element is not None:
            element = refreshed_element
            amount = refreshed_amount
            text = refreshed_text
        retry_count += 1

    log.info(f"{store_name}: Ads Credit 广告余额：{text}")
    return element, amount, ""


def _text_has_payment_success(text):
    return bool(re.search(
        r"^\s*(?:(?:your )?payment (?:was |is )?(?:successful|completed)|"
        r"(?:支付|付款)成功|thanh toán thành công|pembayaran berhasil)[.!。！]?\s*$",
        text or "", re.I | re.M,
    ))


def _text_has_payment_fail(text):
    return bool(re.search(
        r"^\s*(?:(?:your )?payment (?:was |is )?(?:unsuccessful|failed|cancelled|canceled)|"
        r"(?:支付|付款)失[败敗]|thanh toán thất bại|pembayaran gagal)[.!。！]?\s*$",
        text or "", re.I | re.M,
    ))


def _text_has_payment_processing(text):
    text = (text or "").lower()
    processing_words = [
        "payment processing",
        "unable to get your payment confirmation",
        "check back on the payment status",
        "next 10 minutes",
        "支付处理中",
        "待确认",
        "đang xử lý thanh toán",
        "pembayaran diproses",
        "pembayaran sedang diproses",
    ]
    return any(word in text for word in processing_words)


def wait_for_payment_result(driver, *, timeout, read_popup, read_body, clock, log):
    """付款点击后只读结果。断联、超时或结果矛盾均须复查余额。"""
    deadline = clock.monotonic() + timeout
    config = getattr(getattr(driver, "command_executor", None), "client_config", None)
    previous_timeout = getattr(config, "timeout", None)
    disconnected = "支付已提交，浏览器会话已失效，等待重新开店余额复查"

    def can_read():
        remaining = deadline - clock.monotonic()
        if remaining <= 0:
            return False
        # Selenium 的 GET 可能由传输层重试。仅调整当前店铺的连接，避免并发串用。
        if config is not None:
            limit = min(4.0, remaining / 4)
            if isinstance(previous_timeout, (int, float)) and previous_timeout > 0:
                limit = min(limit, previous_timeout)
            config.timeout = limit
        return True

    try:
        while can_read():
            try:
                handles = list(driver.window_handles)
                if not handles:
                    return "processing", disconnected
                for handle in reversed(handles):
                    if not can_read():
                        break
                    driver.switch_to.window(handle)
                    if not can_read():
                        break
                    text = read_popup(driver)
                    if not text and can_read():
                        text = read_body(driver)
                    if clock.monotonic() >= deadline:
                        break
                    if not text:
                        continue
                    if _text_has_payment_processing(text):
                        # The active payment is pending. An older tab can show a previous receipt.
                        break
                    success = _text_has_payment_success(text)
                    failed = _text_has_payment_fail(text)
                    if success and failed:
                        return "processing", "支付结果提示相互矛盾，等待余额复查"
                    if failed:
                        return False, "页面提示支付失败"
                    if success:
                        return True, "页面提示支付成功"
            except Exception as exc:
                if isinstance(exc, (InvalidSessionIdException, NoSuchWindowException)) or any(
                    marker in str(exc).lower()
                    for marker in ("invalid session id", "no such window", "disconnected", "connection refused")
                ):
                    return "processing", disconnected
                log.warning("支付结果暂时无法读取，等待复查（%s）", type(exc).__name__)
            remaining = deadline - clock.monotonic()
            if remaining > 0:
                clock.sleep(min(2, remaining))
    finally:
        if config is not None:
            config.timeout = previous_timeout
    return "processing", f"提交后 {timeout} 秒内未确认支付结果，等待余额复查"
