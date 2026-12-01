"""Read the Ads Credit principal at each of the two Shopee checkout steps."""

from decimal import Decimal

from selenium.common.exceptions import StaleElementReferenceException, TimeoutException
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait

from util.shopee_ads_money import SITE_CURRENCY, ShopeeMoneyParseError, parse_shopee_money


_PREVIEW_PRINCIPAL = "//*[@data-testid='topup-product-price']"
# Some checkout layouts identify the item by class, others by its field label.
_PRICE_ROW = "contains(concat(' ', normalize-space(@class), ' '), ' price-item ')"
_PRODUCT_ROW = "contains(concat(' ', normalize-space(@class), ' '), ' product-price ')"
_VALUE = "contains(concat(' ', normalize-space(@class), ' '), ' value ')"
_PRODUCT_LABELS = (
    "Product Price", "Top-up Amount", "Top Up Amount", "Top-up",
    "商品价格", "商品價格", "充值金额", "充值", "儲值金額",
)
_PRODUCT_LABEL = " or ".join(f"normalize-space(.)='{label}'" for label in _PRODUCT_LABELS)
_CHECKOUT_PRINCIPAL = (
    f"//*[{_VALUE}][ancestor::*[{_PRODUCT_ROW} or {_PRICE_ROW}][1]"
    f"[{_PRODUCT_ROW} or *[{_PRODUCT_LABEL}]]]"
)


class RechargePrincipalError(ValueError):
    """The displayed principal could not be matched to the amount entered."""


def wait_for_recharge_principal(
    driver, site_code: str, expected_amount: int, *, checkout: bool = False, timeout: float = 20
) -> Decimal:
    """Wait for exactly one visible principal to reflect the entered amount."""
    expected = parse_shopee_money(expected_amount, site_code)
    xpath = _CHECKOUT_PRINCIPAL if checkout else _PREVIEW_PRINCIPAL
    stage = "付款确认页" if checkout else "充值预览页"
    field = "商品价格" if checkout else "topup-product-price"
    last_read = "未找到可见本金字段"

    def matches(browser):
        nonlocal last_read
        try:
            elements = [e for e in browser.find_elements(By.XPATH, xpath) if e.is_displayed()]
            if len(elements) != 1:
                last_read = f"可见本金字段有 {len(elements)} 个" if elements else "未找到可见本金字段"
                return False
            actual = parse_shopee_money(elements[0].text, site_code)
        except StaleElementReferenceException:
            last_read = "页面正在刷新本金字段"
            return False
        except ShopeeMoneyParseError:
            last_read = "本金字段无法解析为该币种的单个精确金额"
            return False
        last_read = f"页面本金 {actual}"
        return actual == expected

    original_wait = driver.timeouts.implicit_wait
    driver.implicitly_wait(0)
    try:
        WebDriverWait(driver, timeout).until(matches)
    except TimeoutException:
        raise RechargePrincipalError(
            f"{stage}本金校验失败（{field}），预期 {SITE_CURRENCY[site_code]} {expected}，{last_read}"
        ) from None
    finally:
        driver.implicitly_wait(original_wait)
    return expected
