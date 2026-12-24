"""Offline regression coverage for Shopee recharge amounts before payment."""

from contextlib import ExitStack
from decimal import Decimal
from importlib import import_module
import json
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest.mock import Mock, call, patch

from selenium.webdriver.common.by import By

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime" / "superbrowser_process"))
from implement.shopee.ads_recharge_principal import RechargePrincipalError, wait_for_recharge_principal


def price(text, displayed=True):
    element = Mock(text=text)
    element.is_displayed.return_value = displayed
    return element


class PrincipalTests(unittest.TestCase):
    def setUp(self):
        self.driver = Mock()
        self.driver.timeouts.implicit_wait = 0

    def verify(self, site="ph", amount=1000, *, checkout=False, timeout=0):
        return wait_for_recharge_principal(self.driver, site, amount, checkout=checkout, timeout=timeout)

    def test_site_currencies_compare_exactly(self):
        for site, value in (("ph", "₱1,000.00"), ("my", "RM1,000.00"), ("th", "฿1,000.00"),
                            ("id", "Rp1.000"), ("vn", "1.000₫")):
            with self.subTest(site=site):
                self.driver.find_elements.return_value = [price(value)]
                result = self.verify(site)
                self.assertIsInstance(result, Decimal)
                self.assertEqual(result, Decimal(1000))

    def test_mismatch_ambiguity_and_invalid_currency_cannot_pass(self):
        for text in ("₱1,000.01", "₱999.99", "PHP 1,000.00 / PHP 2,000.00", "RM1,000", "1k"):
            for checkout in (False, True):
                with self.subTest(text=text, checkout=checkout):
                    self.driver.find_elements.return_value = [price(text)]
                    with self.assertRaises(RechargePrincipalError):
                        self.verify(checkout=checkout)

    def test_missing_hidden_and_conflicting_principals_cannot_pass(self):
        for elements in ([], [price("₱1,000", displayed=False)], [price("₱1,000"), price("₱999")],
                         [price("₱1,000"), price("₱1,000")]):
            for checkout in (False, True):
                with self.subTest(elements=len(elements), checkout=checkout):
                    self.driver.find_elements.return_value = elements
                    with self.assertRaises(RechargePrincipalError):
                        self.verify(checkout=checkout)

    def test_mismatch_reports_expected_and_observed_principal(self):
        self.driver.find_elements.return_value = [price("₱1,000.01")]
        for checkout, field in ((False, "topup-product-price"), (True, "商品价格")):
            with self.subTest(checkout=checkout):
                with self.assertRaises(RechargePrincipalError) as failure:
                    self.verify(checkout=checkout)
                message = str(failure.exception)
                for detail in (field, "PHP 1000", "1000.01"):
                    self.assertIn(detail, message)

    def test_explicit_wait_disables_and_restores_store_wait_on_success_and_failure(self):
        for checkout in (False, True):
            for found in (True, False):
                with self.subTest(checkout=checkout, found=found):
                    self.driver.timeouts.implicit_wait = 60
                    self.driver.implicitly_wait.reset_mock()
                    self.driver.implicitly_wait.side_effect = lambda seconds: setattr(
                        self.driver.timeouts, "implicit_wait", seconds
                    )

                    def find(by, xpath):
                        self.assertEqual(self.driver.timeouts.implicit_wait, 0)
                        return [price("₱1,000")] if found else []

                    self.driver.find_elements.side_effect = find
                    if found:
                        self.assertEqual(self.verify(checkout=checkout), Decimal(1000))
                    else:
                        with self.assertRaises(RechargePrincipalError):
                            self.verify(checkout=checkout)
                    self.assertEqual(self.driver.implicitly_wait.call_args_list, [call(0), call(60)])
                    self.assertEqual(self.driver.timeouts.implicit_wait, 60)

    def test_waits_for_custom_amount_to_replace_previous_default(self):
        previous, updated = price("₱500"), price("₱1,000")
        self.driver.find_elements.side_effect = [[previous], [updated]]
        self.assertEqual(self.verify(timeout=2), Decimal(1000))
        self.assertGreaterEqual(self.driver.find_elements.call_count, 2)

    def test_selectors_exclude_total_tax_and_unlabelled_price_rows(self):
        # Run the actual Selenium XPath against a checkout fixture using the
        # same Windows XML engine used by the Thai confirmation tests.
        shell = shutil.which("powershell.exe")
        if not shell:
            self.skipTest("Windows XPath fixture runner unavailable")
        fixture = """
        <form>
          <div data-testid="topup-total-price" id="preview-total">1120.00</div>
          <div data-testid="topup-product-price" id="preview-principal">1000.00</div>
          <div class="tax-rate price-item"><div>VAT</div><div class="value" id="vat">120.00</div></div>
          <div class="final-price price-item"><div>Total</div><div class="value" id="total">1120.00</div></div>
          <div class="price-item"><div>Top-up Amount incl. VAT</div><div class="value" id="taxed">1120.00</div></div>
          <div class="price-item"><div class="value" id="unknown">1000.00</div></div>
          <div class="product-price price-item">
            <div class="value" id="product">1000.00</div>
            <div class="tax-rate price-item"><div>VAT</div><div class="value" id="nested-vat">120.00</div></div>
          </div>
          <div class="price-item"><div>Top-up Amount</div><div class="value" id="labelled">1000.00</div></div>
        </form>"""
        selectors = []
        self.driver.find_elements.return_value = [price("1000.00")]
        for checkout in (False, True):
            self.verify(checkout=checkout)
            by, xpath = self.driver.find_elements.call_args.args
            self.assertEqual(by, By.XPATH)
            selectors.append(xpath)
        for site in ("ph", "my", "th", "id", "vn"):
            recharge = import_module(f"implement.shopee.{site}_shopee_ads_recharge")
            selectors.append(" | ".join(recharge.PAYMENT_TOTAL_FALLBACKS))
        script = """
        $ErrorActionPreference = 'Stop'
        $payload = [Console]::In.ReadToEnd() | ConvertFrom-Json
        $doc = [xml]$payload.fixture
        foreach ($xpath in $payload.selectors) {
            (@($doc.SelectNodes($xpath) | ForEach-Object { $_.GetAttribute('id') }) -join ',')
        }
        """
        run = subprocess.run(
            [shell, "-NoProfile", "-NonInteractive", "-Command", script],
            input=json.dumps({"fixture": fixture, "selectors": selectors}), capture_output=True,
            text=True, encoding="utf-8", check=True, timeout=20,
        )
        self.assertEqual(run.stdout.splitlines(), ["preview-principal", "product,labelled"] + ["total"] * 5)


class RechargeSubmissionTests(unittest.TestCase):
    def test_mismatch_stops_before_the_next_submission_in_each_site(self):
        for site in ("ph", "my", "th", "id", "vn"):
            recharge = import_module(f"implement.shopee.{site}_shopee_ads_recharge")
            for fail_at_checkout in (False, True):
                with self.subTest(site=site, fail_at_checkout=fail_at_checkout):
                    self.check_blocked_submission(recharge, site, fail_at_checkout)

    def check_blocked_submission(self, recharge, site, fail_at_checkout):
        browser = Mock()
        browser.driver.timeouts.implicit_wait = 0
        checkout_button, pay_button, control = Mock(), Mock(), Mock()
        controls = {recharge.RECHARGE_SUBMIT: checkout_button, recharge.CONFIRM_BTN: pay_button}
        browser.find_element.side_effect = lambda by, xpath: controls.get(xpath, control)

        def check_amount(driver, site_code, expected_amount, *, checkout=False, **kwargs):
            self.assertEqual(site_code, site)
            self.assertEqual(expected_amount, 500000)
            actual = "500001" if checkout == fail_at_checkout else "500000"
            driver.find_elements.return_value = [price(actual)]
            return wait_for_recharge_principal(driver, site_code, expected_amount, checkout=checkout, timeout=0)

        optional_text = "_get_optional_visible_text" if site == "ph" else "_get_optional_currency_text"
        with ExitStack() as stack:
            stack.enter_context(patch.object(recharge.time, "sleep"))
            stack.enter_context(patch.object(recharge, "close_alert"))
            stack.enter_context(patch.object(recharge, optional_text, return_value="-"))
            stack.enter_context(patch.object(recharge, "_wait_for_visible_element_by_xpaths",
                                            side_effect=lambda driver, xpaths, **kw: controls.get(xpaths[0], control)))
            if site == "th":
                stack.enter_context(patch.object(recharge, "_fill_custom_amount"))
            stack.enter_context(patch.object(recharge, "wait_for_recharge_principal", side_effect=check_amount))
            select_card = stack.enter_context(patch.object(recharge, "_ensure_credit_card_payment_selected"))
            success, message = recharge.recharge_ads(browser, "test shop", 500000)

        self.assertIs(success, False)
        self.assertTrue(message)
        self.assertEqual(browser.move_to_click.call_args_list.count(call(checkout_button)), int(fail_at_checkout))
        self.assertNotIn(call(pay_button), browser.move_to_click.call_args_list)
        pay_button.click.assert_not_called()
        select_card.assert_not_called()
