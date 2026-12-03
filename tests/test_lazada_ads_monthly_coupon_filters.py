"""Local DOM regressions for Lazada's asynchronous coupon wallet selector."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.core.ziniao_browser import ZiniaoBrowserError
from backend.services.lazada_ads_monthly_page import LazadaMonthlyPageAdapter


class _LocalBrowser:
    """Only intercepted fixture pages; no store, credentials or remote requests."""

    def __init__(self, page):
        self.page = page
        self.catalog = {}

    def evaluate(self, store_id, expression):
        value = self.page.evaluate(expression)
        return json.loads(value) if isinstance(value, str) else value

    def click(self, store_id, selector):
        self.page.locator(selector).click(timeout=500)

    def visit(self, store_id, url, **kwargs):
        self.page.goto(url)

    def screenshot(self, store_id, path, **kwargs):
        self.page.screenshot(path=str(path))


class _ShortWaitAdapter(LazadaMonthlyPageAdapter):
    def wait(self, predicate, message, timeout=25):
        return super().wait(predicate, message, timeout=min(timeout, 2))


class CouponFilterDomTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright

        edge = Path("C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe")
        if not edge.is_file():
            raise unittest.SkipTest("Headless Edge fixture unavailable")
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch(executable_path=str(edge), headless=True)

    @classmethod
    def tearDownClass(cls):
        if hasattr(cls, "browser"):
            cls.browser.close()
            cls.playwright.stop()

    def setUp(self):
        self.page = self.browser.new_page(viewport={"width": 1000, "height": 800})
        self.addCleanup(self.page.close)
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        # Production settling delays are unnecessary for this controlled local
        # table; browser timers still run, so delayed menus/commits are real.
        sleeper = patch(
            "backend.services.lazada_ads_monthly_page.time.sleep",
            side_effect=lambda seconds: self.page.wait_for_timeout(min(seconds, .025) * 1000),
        )
        sleeper.start()
        self.addCleanup(sleeper.stop)

    def fixture(self, *, selected="All", options=None, menu_delay=0,
                commit_delay=0, hidden_old=False):
        settings = json.dumps({
            "selected": selected,
            "options": options if options is not None else ["Voucher", "Prepaid", "All"],
            "menuDelay": menu_delay,
            "commitDelay": commit_delay,
            "hiddenOld": hidden_old,
        })
        html = """<!doctype html><html><head><style>
            .next-select {display:inline-block; padding:12px; margin:8px; border:1px solid;}
            .next-select label {display:block;} .next-select-menu-item {padding:8px;}
            table {margin-top:20px;} td,th {padding:12px;}
            </style></head><body>
            <button action_type="transaction_history_tab">Transaction History</button>
            <section id="panel" class="next-tabs-tabpane">
              <input class="date-input" value="01/11/2026 - 30/11/2026">
              <span id="wallet" class="next-select"><label>Wallet</label><em>All</em></span>
              <span class="next-select"><label>Transaction Type</label><em>Top up</em></span>
              <span class="next-select"><label>Status</label><em>All</em></span>
              <button id="search">Search</button>
              <table class="next-table"><thead><tr><th>Amount</th></tr></thead>
                <tbody><tr class="next-table-empty"><td colspan="8">No Data</td></tr></tbody>
              </table>
              <div class="next-pagination">Total 0<button class="next-next" disabled>Next</button></div>
            </section><div id="menus"></div>
            <script>
            const config=SETTINGS;
            window.events={opens:0,options:[],hidden:0,searches:0,trusted:[]};
            const wallet=document.querySelector('#wallet');
            wallet.querySelector('em').textContent=config.selected;
            if(config.hiddenOld) {
              const old=document.createElement('li');
              old.className='next-select-menu-item'; old.textContent='Voucher';
              old.style.display='none'; old.onclick=()=>events.hidden++;
              document.querySelector('#menus').append(old);
            }
            wallet.onclick=e=>{
              events.opens++; events.trusted.push(e.isTrusted);
              setTimeout(()=>{
                const menu=document.createElement('ul'); menu.id='active-menu';
                for(const text of config.options) {
                  const option=document.createElement('li');
                  option.className='next-select-menu-item'; option.textContent=text;
                  option.onclick=e=>{
                    events.options.push(text); events.trusted.push(e.isTrusted);
                    setTimeout(()=>{wallet.querySelector('em').textContent=text;menu.remove();},config.commitDelay);
                  };
                  menu.append(option);
                }
                document.querySelector('#menus').append(menu);
              },config.menuDelay);
            };
            document.querySelector('#search').onclick=()=>events.searches++;
            </script></body></html>""".replace("SETTINGS", settings)
        self.page.route("**/*", lambda route: route.fulfill(status=200, content_type="text/html", body=html))
        self.page.goto("https://sellercenter.lazada.com.ph/sponsor/solutions/ads/sd-account/#!/ads/1")
        self.adapter = _ShortWaitAdapter(_LocalBrowser(self.page), "fixture-store", "PH")
        self.adapter.coupon_scope = "#panel"
        return self.adapter

    def events(self):
        return self.page.evaluate("window.events")

    def select_wallet(self):
        return self.adapter._filter(["钱包", "Wallet"], ["优惠券", "Coupon", "Voucher"])

    def test_ph_voucher_flows_through_search_and_verified_empty_result(self):
        adapter = self.fixture()
        screenshot = Path(self.directory.name) / "coupons.png"
        result = adapter.prepare_and_search_coupons("2026-11-01", "2026-11-30", screenshot)
        self.assertEqual(result["state"]["filters"], ["Voucher", "Top up", "All"])
        self.assertEqual((result["country"], result["currency"]), ("PH", "PHP"))
        self.assertTrue(result["filters_verified"] and result["all_pages_verified"])
        self.assertTrue(result["is_empty"])
        self.assertEqual(result["expected_count"], 0)
        self.assertEqual(self.events()["options"], ["Voucher"])
        self.assertEqual(self.events()["searches"], 1)
        self.assertTrue(all(self.events()["trusted"]))
        self.assertTrue(screenshot.is_file())

    def test_hidden_old_option_does_not_end_wait_before_new_menu_arrives(self):
        self.fixture(hidden_old=True, menu_delay=150)
        self.assertEqual(self.select_wallet(), "Voucher")
        self.assertEqual(self.events()["opens"], 1)
        self.assertEqual(self.events()["options"], ["Voucher"])
        self.assertEqual(self.events()["hidden"], 0)

    def test_duplicate_visible_options_are_rejected_without_selection(self):
        self.fixture(options=["Voucher", "Voucher"])
        with self.assertRaisesRegex(ZiniaoBrowserError, "匹配数量 2"):
            self.select_wallet()
        self.assertEqual(self.events()["options"], [])
        self.assertEqual(self.events()["opens"], 1)
        self.assertEqual(self.page.locator("#wallet em").inner_text(), "All")

    def test_delayed_selected_value_is_read_back_without_replaying_click(self):
        self.fixture(commit_delay=150)
        self.assertEqual(self.select_wallet(), "Voucher")
        self.assertEqual(self.events()["options"], ["Voucher"])
        self.assertEqual(self.events()["opens"], 1)
        self.assertEqual(self.page.locator("#wallet em").inner_text(), "Voucher")

    def test_already_selected_voucher_never_opens_or_selects_again(self):
        self.fixture(selected="Voucher")
        self.assertEqual(self.select_wallet(), "Voucher")
        self.assertEqual(self.events()["opens"], 0)
        self.assertEqual(self.events()["options"], [])

    def test_other_wallet_is_not_selected_when_coupon_option_is_missing(self):
        self.fixture(options=["Prepaid", "Postpaid", "Points"])
        with self.assertRaisesRegex(ZiniaoBrowserError, "筛选选项未就绪"):
            self.select_wallet()
        self.assertEqual(self.events()["options"], [])
        self.assertEqual(self.page.locator("#wallet em").inner_text(), "All")


if __name__ == "__main__":
    unittest.main()
