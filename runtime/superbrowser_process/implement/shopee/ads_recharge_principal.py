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


# Thai settlement renders the detail row and a separate side summary.
# Require one value per visible location. Never read a total, tax or discount.
_TH_LABELS = _PRODUCT_LABELS + ("ราคาสินค้า", "จำนวนเงินเติม", "จำนวนเงินที่เติม", "ยอดเติมเงิน")
_TH_LABEL = " or ".join(f"normalize-space(translate(., ':：', ''))='{label}'" for label in _TH_LABELS)


def _class_token(token):
    return f"contains(concat(' ', normalize-space(@class), ' '), ' {token} ')"


_TH_CHARGE = " or ".join(_class_token(name) for name in ("final-price", "tax-rate", "discount", "total-price"))
_TH_DETAIL = (
    f"//*[{_VALUE}][not(ancestor-or-self::*[{_TH_CHARGE}])]"
    f"[ancestor::*[{_PRODUCT_ROW} or {_PRICE_ROW}][1][{_PRODUCT_ROW} or *[{_TH_LABEL}]]]"
)
_TH_SIDE = (
    f"//*[{_class_token('side-price-wrapper')}]"
    f"[*[{_class_token('label-column')}]/*[{_PRODUCT_ROW} and ({_TH_LABEL})]]"
    f"/*[{_class_token('value-column')}]/*[{_PRODUCT_ROW} and {_VALUE}]"
    f"[not(ancestor-or-self::*[{_TH_CHARGE}])]"
)


class RechargePrincipalError(ValueError):
    """The displayed principal could not be matched to the amount entered."""


def wait_for_recharge_principal(
    driver, site_code: str, expected_amount: int, *, checkout: bool = False, timeout: float = 20,
    check_stop=None,
) -> Decimal:
    """Require a unique principal per location and agreement across locations."""
    expected = parse_shopee_money(expected_amount, site_code)
    selectors = (_CHECKOUT_PRINCIPAL,) if checkout else (_PREVIEW_PRINCIPAL,)
    if checkout and site_code == "th":
        selectors = (_TH_DETAIL, _TH_SIDE)
    stage = "付款确认页" if checkout else "充值预览页"
    field = "商品价格" if checkout else "topup-product-price"
    last_read = "未找到可见本金字段"

    def matches(browser):
        nonlocal last_read
        if check_stop is not None:
            check_stop()
        try:
            amounts = []
            for xpath in selectors:
                elements = [e for e in browser.find_elements(By.XPATH, xpath) if e.is_displayed()]
                if len(elements) > 1:
                    last_read = f"同一区域可见本金字段有 {len(elements)} 个"
                    return False
                if elements:
                    amounts.append(parse_shopee_money(elements[0].text, site_code))
            if not amounts:
                last_read = "未找到可见本金字段"
                return False
            if len(set(amounts)) > 1:
                last_read = "付款明细与侧栏本金不一致"
                return False
            actual = amounts[0]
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
