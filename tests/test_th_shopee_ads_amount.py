"""Thailand-only checks for amount entry and the two settlement price locations."""

from contextlib import nullcontext
from decimal import Decimal
import json
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

from selenium.webdriver import Keys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime" / "superbrowser_process"))
from implement.shopee import ads_recharge_principal as prices
from implement.shopee import th_shopee_ads_recharge as th
from util.stop_control import StopRequestedError


def price(value):
    node = Mock(text=value)
    node.is_displayed.return_value = True
    return node


class ThaiTopUpTests(unittest.TestCase):
    def setUp(self):
        self.driver = Mock()
        self.driver.timeouts.implicit_wait = 30

    def fill(self, values):
        field = Mock()
        field.get_property.side_effect = values
        with (
            patch.object(th, "_wait_for_visible_element_by_xpaths", return_value=field),
            patch.object(th, "_find_visible_elements", return_value=[field]),
            patch.object(th, "_sleep_stop"),
        ):
            th._fill_custom_amount(self.driver, "test", 7500)
        return field

    def test_replace_default_without_pausing_on_an_empty_value(self):
        field = self.fill(["7500", "7,500.00"])
        field.send_keys.assert_called_once()
        self.assertNotIn(Keys.BACKSPACE, field.send_keys.call_args.args)
        self.assertEqual(field.send_keys.call_args.args[-2:], ("7500", Keys.TAB))
        self.assertEqual(field.get_property.call_count, 2)
        field.clear.assert_not_called()
        self.driver.execute_script.assert_not_called()

    def test_reformat_after_first_read_retries_the_input_only_once(self):
        field = self.fill(["7500", "2007500", "7500", "7500"])
        self.driver.execute_script.assert_called_once()
        self.assertEqual(self.driver.execute_script.call_args.args[1:], (field, "7500"))

    def test_persistent_mismatch_and_ambiguous_fields_stop(self):
        with self.assertRaises(prices.RechargePrincipalError):
            self.fill(["2007500", "7.500"])
        self.driver.execute_script.assert_called_once()
        with (
            patch.object(th, "_wait_for_visible_element_by_xpaths"),
            patch.object(th, "_find_visible_elements", return_value=[Mock(), Mock()]),
            self.assertRaises(prices.RechargePrincipalError),
        ):
            th._fill_custom_amount(self.driver, "test", 7500)

    def verify(self, main, side, **kwargs):
        self.driver.find_elements.side_effect = lambda by, path: {
            prices._TH_DETAIL: main, prices._TH_SIDE: side,
        }[path]
        return prices.wait_for_recharge_principal(self.driver, "th", 7500, checkout=True, timeout=0, **kwargs)

    def test_one_or_two_authoritative_locations(self):
        item = price("฿7,500.00")
        for main, side in [([item], []), ([], [item]), ([item], [item])]:
            with self.subTest(main=len(main), side=len(side)):
                self.assertEqual(self.verify(main, side), Decimal("7500"))

    def test_one_good_value_cannot_mask_a_conflict_or_an_ambiguity(self):
        item = price("฿7,500.00")
        for other in [[price("฿8,025.00")], [price("RM7,500")], [item, item]]:
            for main, side in [([item], other), (other, [item])]:
                with self.assertRaises(prices.RechargePrincipalError):
                    self.verify(main, side)
        self.driver.implicitly_wait.assert_called_with(30)

    def test_can_stop_while_waiting_for_checkout_shell(self):
        stop = Mock(side_effect=StopRequestedError())
        with self.assertRaises(StopRequestedError):
            self.verify([], [], check_stop=stop)
        self.driver.find_elements.assert_not_called()
        self.driver.implicitly_wait.assert_called_with(30)

    def test_settlement_xpath_distinguishes_two_product_prices_from_vat_and_totals(self):
        shell = shutil.which("powershell.exe")
        if not shell:
            self.skipTest("Windows XPath fixture runner unavailable")
        fixture = """
        <form>
          <div class="side-price-wrapper">
            <div class="label-column"><div class="product-price label">Product Price:</div></div>
            <div class="value-column"><div class="product-price value" id="side"/></div>
          </div>
          <div class="price-info">
            <div class="product-price price-item"><div class="label">Product Price:</div><div class="value" id="item"/></div>
            <div class="price-item"><div>ราคาสินค้า：</div><div class="value" id="thai"/></div>
            <div class="price-item"><div>Top-up incl. VAT:</div><div class="value" id="incl"/></div>
            <div class="tax-rate price-item"><div>VAT:</div><div class="value" id="vat"/></div>
            <div class="final-price price-item"><div>Payment Total:</div><span class="value" id="gross"/></div>
            <div class="discount price-item"><div>Top-up:</div><div class="value" id="discount"/></div>
          </div>
        </form>
        """
        script = """
        $ErrorActionPreference = 'Stop'
        $inputData = [Console]::In.ReadToEnd() | ConvertFrom-Json
        $doc = [xml]$inputData.fixture
        foreach ($xpath in $inputData.selectors) {
            (@($doc.SelectNodes($xpath) | ForEach-Object { $_.GetAttribute('id') }) -join ',')
        }
        """
        result = subprocess.run(
            [shell, "-NoProfile", "-NonInteractive", "-Command", script],
            input=json.dumps({"fixture": fixture, "selectors": [prices._TH_DETAIL, prices._TH_SIDE]}),
            capture_output=True, text=True, encoding="utf-8", check=True, timeout=20,
        )
        self.assertEqual(result.stdout.splitlines(), ["item,thai", "side"])

    def test_price_change_after_card_selection_prevents_final_click(self):
        browser = Mock(driver=self.driver)
        confirm = Mock()
        browser.find_element.return_value = confirm
        with (
            patch.object(th, "_sleep_stop"),
            patch.object(th, "close_alert"),
            patch.object(th, "_wait_for_visible_element_by_xpaths"),
            patch.object(th, "_fill_custom_amount"),
            patch.object(th, "wait_for_recharge_principal", side_effect=[
                Decimal("7500"), Decimal("7500"), prices.RechargePrincipalError("conflicting amounts"),
            ]),
            patch.object(th, "_get_optional_currency_text", return_value="525"),
            patch.object(th, "_wait_for_visible_text_by_xpaths", return_value="฿8,025"),
            patch.object(th, "_ensure_credit_card_payment_selected", return_value=(True, "")),
            patch.object(th, "_select_payment_card", return_value=(True, "")),
            patch.object(th, "_TemporaryRemoteTimeout", side_effect=lambda _: nullcontext()),
            patch.object(th, "_new_payment_confirmation_context", return_value={"existing_handles": ["source"]}),
            patch.object(th, "payment_card_type", "payoneer"),
            patch.object(th, "log"),
        ):
            ok, message = th.recharge_ads(browser, "test", "7500")
        self.assertIs(ok, False)
        self.assertTrue(message.pre_payment_blocked)
        confirm.click.assert_not_called()

    def test_fractional_or_ambiguous_plan_is_never_rounded_up(self):
        with (
            patch.object(th, "close_alert"),
            patch.object(th, "_wait_for_visible_element_by_xpaths"),
            patch.object(th, "_fill_custom_amount") as fill,
        ):
            for amount in ("7499.99", "7.500", "7500 THB"):
                ok, msg = th.recharge_ads(Mock(driver=self.driver), "test", amount)
                self.assertIs(ok, False)
                self.assertTrue(msg.pre_payment_blocked)
            fill.assert_not_called()
