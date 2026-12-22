from __future__ import annotations

import copy
import json
import re
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import zipfile

from backend.services import shopee_id_income_report as income
from tests.shopee_id_fixtures import income_file


def history_row(month="2026-10", status="Download", index=1):
    return {
        "row_index": index, "cell_count": 5, "report_type": "released",
        "request_time": "2026-11-01 00:00:00", "report_name": income.month_date_bounds(month)["expected_filename"],
        "action_text": status, "has_download_button": status == "Download",
        "download_text": status, "download_disabled": status != "Download",
        "download_selector": f"#download-{index}",
    }


class ReportBrowser:
    def __init__(self, pages=None):
        self.pages = copy.deepcopy(pages if pages is not None else [[history_row()]])
        self.page = 1
        self.url = income.MY_REPORTS_INCOME_URL
        self.clicks = []
        self.navigations = []
        self.download_dir = None
        self.refreshes = 0
        self.ready_on_refresh = 1
        self.generated = False
        self.stale_page = False
        self.empty_confirmed = True
        self.wrong_range = False
        self.driver = Mock()
        self.driver.get.side_effect = self.navigate
        self.driver.execute_cdp_cmd.side_effect = self.cdp

    def _driver(self, store_id):
        return self.driver

    def navigate(self, url):
        self.navigations.append(url)
        self.url, self.page = url, 1
        if url == income.MY_REPORTS_INCOME_URL:
            self.refreshes += 1
            if self.refreshes >= self.ready_on_refresh:
                for page in self.pages:
                    for row in page:
                        if row["report_name"] == history_row()["report_name"]:
                            row.update(history_row(index=row["row_index"]))

    def cdp(self, command, options):
        self.download_dir = Path(options["downloadPath"]) if options["behavior"] == "allow" else None

    def click(self, store_id, selector):
        self.clicks.append(selector)
        if selector == "#next":
            if not self.stale_page:
                self.page += 1
        elif selector == "#export":
            self.generated = True
            self.pages = [[history_row(status="Processing")]]
        elif selector.startswith("#download-"):
            income_file(self.download_dir)
        else:
            raise AssertionError(selector)

    def evaluate(self, store_id, script):
        assert script == income.INCOME_PAGE_STATE
        return {
            "url": self.url, "busy": False, "challenge": False, "login_page": False,
            "password_dialog": {"password_visible": False},
            "history_grid": {
                "grid_count": 1, "header_columns": list(income.EXPECTED_HISTORY_HEADERS),
                "body_present": True, "rows": copy.deepcopy(self.pages[self.page - 1]),
                "empty_state_confirmed": self.empty_confirmed,
                "pagination": {"active_page_count": 1, "active_page_text": str(self.page),
                               "next_count": 1, "next_disabled": self.page == len(self.pages),
                               "next_selector": "#next"},
            },
            "income_page": {
                "active_tab_count": 1, "active_tab_text": "Released", "date_range_count": 1,
                "date_range_text": "16/10/2026 - 31/10/2026" if self.wrong_range else "01/10/2026 - 31/10/2026",
                "export_button_count": 1, "export_button_text": "Export",
                "export_button_disabled": False, "export_button_selector": "#export",
                "exporter_container": {"items": [{"name": history_row()["report_name"]}] if self.generated else []},
            },
        }


class IncomeReportTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def run_export(self, browser, **kwargs):
        return income.export_monthly_income_report(
            browser, "synthetic", "2026-10", self.root / "download", timeout=.12,
            generation_timeout=.15, download_timeout=.12, poll_interval=.01,
            refresh_interval=.01, **kwargs,
        )

    def test_calendar_and_exact_filename(self):
        self.assertEqual(income.month_date_bounds("2024-02")["end_iso"], "2024-02-29")
        self.assertEqual(income.month_date_bounds("2025-02")["end_iso"], "2025-02-28")
        self.assertEqual(income.month_date_bounds("2025-12")["date_range_param"], "2025120120251231")
        self.assertTrue(income.is_matching_monthly_income_filename(history_row()["report_name"], "2026-10"))
        for name in ["Income.pending.id.20261001_20261031.xlsx", "Income.released.my.20261001_20261031.xlsx",
                     "Income.released.id.20261016_20261031.xlsx", "Income.released.id.20261001_20261231.xlsx",
                     "Income.released.id.20260101_20261231.xlsx", "Income.released.id.20261001_20261031 (1).xlsx"]:
            self.assertFalse(income.is_matching_monthly_income_filename(name, "2026-10"), name)

    def test_slow_verification_keeps_history_and_released_render_time(self):
        for history in (True, False):
            with self.subTest(history=history):
                browser = ReportBrowser()
                if not history:
                    browser.navigate(income.month_date_bounds("2026-10")["income_url"])
                ready = browser.evaluate("synthetic", income.INCOME_PAGE_STATE)
                dialog = {**ready, "password_dialog": {"password_visible": True}}
                now = 0.0

                def advance(seconds):
                    nonlocal now
                    now += seconds

                verify = Mock(side_effect=lambda: advance(120))
                with patch.object(browser, "evaluate", side_effect=[dialog, ready, ready]), \
                        patch.object(income.time, "monotonic", side_effect=lambda: now), \
                        patch.object(income.time, "sleep", side_effect=advance):
                    opts = dict(timeout=1, poll_interval=.1, verify_password=verify)
                    if history:
                        result = income._wait_settled_history_page(
                            browser, "synthetic", expected_page=1, previous_rows_sig=None, **opts)
                    else:
                        result = income._wait_income_export_page_ready(browser, "synthetic", "2026-10", **opts)
                self.assertEqual(result, ready)
                verify.assert_called_once_with()

    def test_reappearing_dialog_in_history_wait_and_download_recheck_stops_without_double_submission(self):
        browser = ReportBrowser()
        state = browser.evaluate("synthetic", income.INCOME_PAGE_STATE)
        state["password_dialog"] = {"password_visible": True}
        for recheck in (False, True):
            with self.subTest(recheck=recheck), patch.object(browser, "evaluate", side_effect=[state, state]):
                verify = Mock()
                with self.assertRaisesRegex(ValueError, "再次要求密码验证"):
                    if recheck:
                        income._revalidate_history_download_before_click(
                            browser, "synthetic", "2026-10", 1, history_row(), verify)
                    else:
                        income._wait_settled_history_page(browser, "synthetic", expected_page=1,
                            previous_rows_sig=None, timeout=.1, poll_interval=.01, verify_password=verify)
                verify.assert_called_once_with()
                self.assertEqual(browser.clicks, [])

    def test_post_export_verification_discards_stale_result_and_waits_for_fresh_ack(self):
        browser = ReportBrowser([[]])
        original_read = browser.evaluate
        fresh_reads = 0
        elapsed = 0.0
        monotonic = income.time.monotonic

        def verify():
            nonlocal elapsed
            elapsed += 120.0

        def read(store_id, script):
            nonlocal fresh_reads
            state = original_read(store_id, script)
            page = state["income_page"]
            page.update(transaction_table_count=1, transaction_body_present=True,
                        transaction_row_count=0, transaction_empty_text="No Data")
            if browser.generated:
                if not elapsed:
                    # The matching popover item below the password overlay is stale.
                    state["password_dialog"] = {"password_visible": True}
                else:
                    page["exporter_container"]["items"] = []
                    fresh_reads += 1
                    if fresh_reads >= 2:
                        page["export_notices"] = [income.NO_DOWNLOAD_DATA_NOTICE]
            return state

        with patch.object(browser, "evaluate", side_effect=read), \
                patch.object(income.time, "monotonic", side_effect=lambda: monotonic() + elapsed):
            result = self.run_export(browser, verify_password=verify)
        self.assertTrue(result["no_data"])
        self.assertEqual(fresh_reads, 2)
        self.assertEqual(browser.clicks, ["#export"])

    def test_page_navigation_retries_only_transient_connection_failure(self):
        browser = ReportBrowser()
        browser.driver.get.side_effect = [RuntimeError("net::ERR_CONNECTION_CLOSED"), None]
        with patch.object(income.time, "sleep"):
            income._navigate_url(browser, "synthetic", income.MY_REPORTS_INCOME_URL)
        self.assertEqual(browser.driver.get.call_count, 2)
        self.assertEqual(browser.clicks, [])
        browser.driver.get.reset_mock(side_effect=True)
        browser.driver.get.side_effect = RuntimeError("access denied")
        with self.assertRaisesRegex(RuntimeError, "access denied"):
            income._navigate_url(browser, "synthetic", income.MY_REPORTS_INCOME_URL)
        self.assertEqual(browser.driver.get.call_count, 1)

    def test_second_history_page_download_without_export(self):
        browser = ReportBrowser([[history_row("2026-09")], [history_row()]])
        result = self.run_export(browser)
        self.assertEqual(result["source"], "history")
        self.assertEqual(result["history_page"], 2)
        self.assertEqual(browser.clicks, ["#next", "#download-1"])
        self.assertIsNone(browser.download_dir)

    def test_processing_history_refreshes_until_ready_without_export(self):
        browser = ReportBrowser([[history_row(status="Processing")]])
        browser.ready_on_refresh = 2
        result = self.run_export(browser)
        self.assertEqual(result["source"], "history")
        self.assertEqual(browser.refreshes, 2)
        self.assertEqual(browser.clicks, ["#download-1"])

    def test_missing_after_all_pages_exports_once_and_downloads(self):
        browser = ReportBrowser([[history_row("2026-09")], [history_row("2026-08")]])
        result = self.run_export(browser)
        self.assertEqual(result["source"], "generated")
        self.assertEqual(browser.clicks, ["#next", "#export", "#download-1"])
        self.assertIn(income.month_date_bounds("2026-10")["income_url"], browser.navigations)

    def test_generation_timeout_never_resubmits(self):
        browser = ReportBrowser([[]])
        browser.ready_on_refresh = 1000
        with self.assertRaisesRegex(ValueError, "未重复点击 Export"):
            self.run_export(browser)
        self.assertEqual(browser.clicks, ["#export"])

    def test_stale_paging_transient_empty_and_wrong_range_fail_without_export(self):
        for kind in ("stale", "empty", "range", "limit"):
            with self.subTest(kind=kind):
                browser = ReportBrowser([[history_row("2026-09")], [history_row("2026-08")]])
                if kind == "stale":
                    browser.stale_page = True
                elif kind == "empty":
                    browser.pages, browser.empty_confirmed = [[]], False
                elif kind == "range":
                    browser.wrong_range = True
                with self.assertRaises(ValueError):
                    self.run_export(browser, max_history_pages=1 if kind == "limit" else 10)
                self.assertNotIn("#export", browser.clicks)

    def test_zip_period_currency_and_bad_dimensions(self):
        info = income_file(self.root / "good")
        path = Path(info["path"])
        with zipfile.ZipFile(path) as original:
            members = {name: original.read(name) for name in original.namelist()}
        members["xl/worksheets/sheet4.xml"] = re.sub(rb'<dimension ref="[^"]+"', b'<dimension ref="A1:A1"', members["xl/worksheets/sheet4.xml"])
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as edited:
            for name, content in members.items():
                edited.writestr(name, content)
        self.assertEqual(income.validate_income_xlsx(path, "2026-10")["currency"], "Rp")
        for label, content in (("html", b"<!doctype html><html>login</html>"), ("truncated", path.read_bytes()[:-70])):
            candidate = self.root / label / path.name
            candidate.parent.mkdir()
            candidate.write_bytes(content)
            with self.assertRaises(ValueError):
                income.validate_income_xlsx(candidate, "2026-10")
        for changed in ({"B7": "2026-10-16"}, {"D10": "MYR"}):
            bad = income_file(self.root / str(len(changed)) / next(iter(changed)), **changed)
            with self.assertRaises(ValueError):
                income.validate_income_xlsx(bad["path"], "2026-10")

    def test_large_workbook_numbered_sheets_and_missing_partition(self):
        from openpyxl import load_workbook
        info = income_file(self.root)
        path = Path(info["path"])
        wb = load_workbook(path)
        for base in ("Income", "Seller Fee"):
            ws = wb[base]
            ws.title = base + " - 1"
            wb.copy_worksheet(ws).title = base + " - 2"
        wb.save(path)
        self.assertEqual(income.validate_income_xlsx(path, "2026-10")["month"], "2026-10")
        wb["Income - 2"].title = "Income - 3"
        wb.save(path)
        wb.close()
        with self.assertRaisesRegex(ValueError, "不连续"):
            income.validate_income_xlsx(path, "2026-10")

    def test_pending_spinner_is_not_page_loading_and_selector_is_button(self):
        from playwright.sync_api import sync_playwright
        edge = Path("C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe")
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=str(edge), headless=True)
            try:
                page = browser.new_page()
                page.set_content('''<style>.grid-table-row {display:contents}</style><div class="grid-table">
                  <div class="grid-table-header"><div class="grid-table-row"><div>Report Type</div><div>Request Time</div><div>Request Account</div><div>Report name</div><div>Action</div></div></div>
                  <div class="grid-table-body"><div class="grid-table-grid">
                    <div class="grid-table-row"><div>released</div><div>time</div><div>synthetic</div><div>Income.released.id.20261001_20261031.xlsx</div><div><div class="operation"><div class="processing"><span class="eds-spin">◌</span>Processing</div></div></div></div>
                    <div class="grid-table-row"><div>released</div><div>time</div><div>synthetic</div><div>Income.released.id.20260901_20260930.xlsx</div><div><div class="operation"><div class="download"><button>Download</button></div></div></div></div>
                  </div></div></div><span class="eds-pager__page active">1</span><button class="eds-pager__button-next" disabled>Next</button>''')
                state = json.loads(page.evaluate(income.INCOME_PAGE_STATE))
                self.assertFalse(state["busy"])
                rows = state["history_grid"]["rows"]
                self.assertEqual(len(rows), 2)
                self.assertTrue(income._validate_history_headers(state["history_grid"]["header_columns"]))
                self.assertEqual(income._classify_history_row_status(rows[0]), "processing")
                selector = rows[1]["download_selector"]
                self.assertEqual(page.locator(selector).count(), 1)
                self.assertEqual(page.locator(selector).evaluate("e => e.tagName"), "BUTTON")
                page.evaluate("document.body.insertAdjacentHTML('beforeend','<div class=eds-spin>loading</div>')")
                self.assertTrue(json.loads(page.evaluate(income.INCOME_PAGE_STATE))["busy"])
            finally:
                browser.close()

    def test_download_income_xlsx_survives_crdownload_rename_race_and_transient_permission_error(self):
        download_dir = self.root / "race_download"
        expected_name = history_row()["report_name"]
        crdownload_name = expected_name + ".crdownload"

        class RaceBrowser(ReportBrowser):
            def click(self, store_id, selector):
                self.clicks.append(selector)
                (self.download_dir / crdownload_name).write_bytes(b"partial")

        browser = RaceBrowser()
        orig_stat = Path.stat
        cr_stat_calls = 0
        xlsx_stat_calls = 0

        def racing_stat(path_self, *args, **kwargs):
            nonlocal cr_stat_calls, xlsx_stat_calls
            if path_self.name == crdownload_name and path_self.parent == download_dir.resolve():
                cr_stat_calls += 1
                if cr_stat_calls == 2:
                    path_self.unlink()
                    income_file(download_dir, "2026-10")
                    raise FileNotFoundError(2, "No such file or directory", str(path_self))
            if path_self.name == expected_name and path_self.parent == download_dir.resolve():
                xlsx_stat_calls += 1
                if xlsx_stat_calls == 2:
                    raise PermissionError(13, "Sharing violation", str(path_self))
            return orig_stat(path_self, *args, **kwargs)

        with patch.object(Path, "stat", racing_stat):
            verified = income.download_income_xlsx(
                browser, "synthetic", "#download-1", download_dir,
                target_month="2026-10", timeout=2.0, poll_interval=0.01,
            )
        self.assertEqual(verified["filename"], expected_name)
        self.assertGreaterEqual(cr_stat_calls, 2)
        self.assertGreaterEqual(xlsx_stat_calls, 2)

    def test_transient_toast_clears_before_export_and_undispatched_export_retries_once(self):
        from backend.core.ziniao_browser import ZiniaoClickNotDispatchedError

        browser = ReportBrowser([[]])
        eval_calls = {"income": 0}
        original_evaluate = browser.evaluate
        original_click = browser.click
        export_failed_once = {"done": False}

        def flaky_evaluate(store_id, script):
            state = original_evaluate(store_id, script)
            if "/portal/finance/income" in state["url"]:
                eval_calls["income"] += 1
                state["income_page"]["export_notices"] = ["Verified"] if eval_calls["income"] <= 2 else []
            return state

        def flaky_click(store_id, selector):
            if selector == "#export" and not export_failed_once["done"]:
                export_failed_once["done"] = True
                raise ZiniaoClickNotDispatchedError("页面控件仍在移动，尚未执行点击")
            original_click(store_id, selector)

        browser.evaluate = flaky_evaluate
        browser.click = flaky_click
        result = self.run_export(browser)
        self.assertEqual(result["source"], "generated")
        self.assertTrue(export_failed_once["done"])
        self.assertEqual(browser.clicks.count("#export"), 1)
        self.assertGreaterEqual(eval_calls["income"], 3)

    def test_stuck_busy_on_history_page_1_reloads_once_and_recovers(self):
        browser = ReportBrowser([[history_row()]])
        now = {"t": 0.0}
        reloaded = {"done": False}
        original_navigate = browser.navigate
        original_evaluate = browser.evaluate

        def tracked_nav(url):
            reloaded["done"] = True
            original_navigate(url)

        def busy_until_reload(store_id, script):
            state = original_evaluate(store_id, script)
            if not reloaded["done"]:
                state["busy"] = True
            return state

        def advance(seconds):
            now["t"] += seconds

        browser.driver.get.side_effect = tracked_nav
        browser.evaluate = busy_until_reload
        with patch.object(income.time, "monotonic", side_effect=lambda: now["t"]), \
                patch.object(income.time, "sleep", side_effect=advance):
            state = income._wait_settled_history_page(
                browser, "synthetic", expected_page=1, previous_rows_sig=None,
                timeout=45.0, poll_interval=5.0, verify_password=None,
            )
        self.assertTrue(reloaded["done"])
        self.assertEqual(len(browser.navigations), 1)
        self.assertEqual(len(state["history_grid"]["rows"]), 1)
