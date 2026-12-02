from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image

from backend.services.lazada_withdrawal_evidence import (
    EvidenceCaptureError, WithdrawalEvidenceRecorder, _png_info,
    record_identity, validate_evidence_manifest,
)


def transaction(number="TX-001", amount="12.50"):
    return {"transaction_number": number, "time": "2026-11-02 10:00:00",
            "raw_amount": f"-{amount}", "amount_abs": amount,
            "currency": "PHP", "raw_remark": "Bank Ref. TEST-001 Paid 0.25USD", "remark": "0.25USD"}


def collection(records=None):
    records = [transaction()] if records is None else records
    return {"outcome": "complete" if records else "confirmed_empty",
            "collection_complete": True, "empty_confirmed": not records,
            "record_count": len(records), "amount": "12.50" if records else "0.00",
            "currency": "PHP", "transaction_records": records}


class ManifestTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.recorder = WithdrawalEvidenceRecorder(Mock(), self.root, store_id="fixture-1", store_name="Fixture",
            country="PH", start_date="2026-11-01", end_date="2026-11-30")

    def entry(self, phase, *, fields=(), identity=""):
        path = self.root / "screenshots" / f"{len(self.recorder.screenshots)}.png"
        Image.new("RGB", (60, 30), "white").save(path)
        entry = {"path": path.relative_to(self.root).as_posix(), **_png_info(path),
                 "phase": phase, "record_identity": identity, "fields": list(fields)}
        self.recorder.screenshots.append(entry)
        return path

    def complete(self):
        self.entry("query")
        self.entry("window", fields=("transaction_number", "time", "raw_amount", "raw_remark"),
                   identity=record_identity(transaction()))
        self.entry("final")
        return self.recorder.finalize(collection())

    def test_complete_manifest_is_revalidated_and_image_change_is_blocked(self):
        manifest = self.complete()
        self.assertTrue(validate_evidence_manifest(manifest["manifest_path"])["complete"])
        (self.root / manifest["screenshots"][1]["path"]).write_bytes(b"corrupt")
        with self.assertRaises(EvidenceCaptureError):
            validate_evidence_manifest(manifest["manifest_path"])

    def test_matching_count_does_not_replace_exact_transaction_coverage(self):
        self.entry("query")
        self.entry("final")
        self.entry("window", fields=("transaction_number", "time", "raw_amount", "raw_remark"),
                   identity=record_identity(transaction("different")))
        with self.assertRaisesRegex(EvidenceCaptureError, "截图覆盖"):
            self.recorder.finalize(collection())
        self.assertFalse(json.loads(self.recorder.manifest_path.read_text(encoding="utf-8"))["complete"])

    def test_remark_missing_from_photographic_coverage_blocks_write(self):
        self.entry("query")
        self.entry("final")
        self.entry("window", fields=("transaction_number", "time", "raw_amount"),
                   identity=record_identity(transaction()))
        with self.assertRaisesRegex(EvidenceCaptureError, "截图覆盖"):
            self.recorder.finalize(collection())

    def test_confirmed_empty_requires_empty_screenshot(self):
        self.entry("query")
        self.entry("final")
        with self.assertRaisesRegex(EvidenceCaptureError, "空态截图"):
            self.recorder.finalize(collection([]))
        self.entry("empty")
        self.assertTrue(self.recorder.finalize(collection([]))["complete"])

    def test_repeated_number_with_different_payload_has_different_identity(self):
        self.assertNotEqual(record_identity(transaction()), record_identity(transaction(amount="14.00")))

    def test_sum_mismatch_is_blocked(self):
        self.complete()
        value = collection()
        value["amount"] = "99.00"
        with self.assertRaisesRegex(EvidenceCaptureError, "合计"):
            self.recorder.finalize(value)

    def test_prior_capture_failure_prevents_completion(self):
        self.recorder.failures.append("截图窗口变化")
        with self.assertRaisesRegex(EvidenceCaptureError, "未完整"):
            self.complete()

    def test_path_escape_and_forged_complete_are_blocked(self):
        manifest = self.complete()
        path = Path(manifest["manifest_path"])
        payload = json.loads(path.read_text(encoding="utf-8"))
        payload["screenshots"][0]["path"] = "../outside.png"
        path.write_text(json.dumps(payload), encoding="utf-8")
        with self.assertRaisesRegex(EvidenceCaptureError, "越界"):
            validate_evidence_manifest(path)


def runtime_module():
    from backend.runtime_paths import ensure_superbrowser_import_path
    ensure_superbrowser_import_path()
    from implement.lazada import lazada_balance_withdrawal
    return lazada_balance_withdrawal


class CollectorCallbackTests(unittest.TestCase):
    def test_each_window_is_captured_before_scroll_and_page_navigation(self):
        runtime = runtime_module()
        driver = Mock()
        events = []
        row = transaction("502611021301398293700265")
        row["_source_key"] = "fixture-source"
        snapshots = [{"records": [row], "candidate_keys": ["fixture-source"], "root_found": True},
                     {"records": [row], "candidate_keys": ["fixture-source"], "root_found": True}]
        def callback(**kwargs):
            events.append(kwargs["phase"])
        def scroll(_):
            events.append("scroll")
            return {"status": "end"}
        with patch.object(runtime, "_reset_and_wait_balance_transactions_scroll", side_effect=[(True, snapshots[0]), (True, snapshots[1])]), \
             patch.object(runtime, "_advance_balance_transactions_virtual_scroll", side_effect=scroll), \
             patch.object(runtime, "_balance_transactions_page_signature", side_effect=["page1", "page2"]), \
             patch.object(runtime, "_click_next_balance_transactions_page", side_effect=[{"status": "clicked"}, {"status": "end"}]), \
             patch.object(runtime, "_wait_for_balance_transactions_page_change", return_value=True):
            _, metadata = runtime._collect_all_withdrawal_transaction_records(driver, country="PH", evidence_callback=callback)
        self.assertTrue(metadata["complete"])
        self.assertEqual(events, ["window", "scroll", "window", "scroll", "final"])

    def test_callback_failure_stops_before_navigation(self):
        runtime = runtime_module()
        snapshot = {"records": [], "candidate_keys": [], "root_found": True}
        callback = Mock(side_effect=EvidenceCaptureError("fixture failure"))
        with patch.object(runtime, "_reset_and_wait_balance_transactions_scroll", return_value=(True, snapshot)), \
             patch.object(runtime, "_advance_balance_transactions_virtual_scroll") as scroll:
            with self.assertRaises(EvidenceCaptureError):
                runtime._collect_all_withdrawal_transaction_records(Mock(), country="PH", evidence_callback=callback)
            scroll.assert_not_called()


class _FixtureDriver:
    def __init__(self, page):
        self.page = page

    def execute_script(self, script, *args):
        return self.page.evaluate("args => (function(){" + script + "}).apply(null,args)", list(args))

    def save_screenshot(self, path):
        self.page.screenshot(path=path)
        return True


class RenderedEvidenceTests(unittest.TestCase):
    """Actual local HTML, headless browser and PNGs; no business site access."""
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
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.page = self.browser.new_page(viewport={"width": 900, "height": 400})
        self.addCleanup(self.page.close)
        self.driver = _FixtureDriver(self.page)
        self.recorder = WithdrawalEvidenceRecorder(self.driver, self.tmp.name, store_id="fixture-1", store_name="Fixture",
            country="PH", start_date="2026-11-01", end_date="2026-11-30")

    def fixture(self, *, clipped=False):
        rows = ''.join(f'<tr><td>50261102130139829370026{i}</td><td>2026-11-02 10:00:00</td><td>Withdrawal</td>'
                       f'<td>-12.50</td><td><span class="remark">Bank Ref. TEST-{i} Paid 0.25USD</span></td></tr>' for i in range(8))
        self.page.set_content('<style>body{font:14px Arial}td,th{padding:12px;border:1px solid #ddd;white-space:nowrap}'
            '.scroller{height:180px;overflow:auto;width:800px}.remark{display:block;'+
            ('width:35px;overflow:hidden;text-overflow:ellipsis' if clipped else '')+
            '}</style><h2>Balance Transactions</h2><div class="scroller"><table><thead><tr>'
            '<th>Transaction Number</th><th>Transaction Time</th><th>Type</th><th>Amount</th><th>Remarks</th>'
            '</tr></thead><tbody>'+rows+'</tbody></table></div>')
        return runtime_module()._extract_withdrawal_transaction_dom_snapshot(self.driver, "PH")

    def test_offscreen_dom_rows_are_scrolled_into_real_screenshots_and_restored(self):
        snapshot = self.fixture()
        self.assertEqual(len(snapshot["records"]), 8)
        self.recorder(phase="window", driver=self.driver, country="PH", snapshot=snapshot, page_index=1, segment_index=1)
        self.assertEqual(len(self.recorder.coverage), 8)
        self.assertEqual(self.page.locator('.scroller').evaluate('el=>el.scrollTop'), 0)
        self.assertGreater(len(self.recorder.screenshots), 1)
        for entry in self.recorder.screenshots:
            self.assertTrue((Path(self.tmp.name) / entry["path"]).is_file())

    def test_dom_text_hidden_by_ellipsis_is_not_accepted_as_screenshot_coverage(self):
        snapshot = self.fixture(clipped=True)
        self.assertIn("0.25USD", snapshot["records"][0]["raw_remark"])
        with self.assertRaisesRegex(EvidenceCaptureError, "截断"):
            self.recorder(phase="window", driver=self.driver, country="PH", snapshot=snapshot, page_index=1, segment_index=1)
        self.assertTrue(self.recorder.failures)

    def test_content_change_during_screenshot_is_detected(self):
        self.fixture()
        original = self.driver.save_screenshot
        def changed(path):
            result = original(path)
            self.page.locator('tbody td').first.evaluate("el=>el.textContent='CHANGED'")
            return result
        self.driver.save_screenshot = changed
        with self.assertRaisesRegex(EvidenceCaptureError, "窗口发生变化"):
            self.recorder._save("changed")

    def test_query_screenshots_show_the_selected_control_and_both_dates(self):
        self.fixture()
        self.page.locator('h2').evaluate("el=>el.insertAdjacentHTML('afterend', '<div><input value=\"2026-11-01\"><input value=\"2026-11-30\"><label><input type=\"checkbox\" checked>Withdrawal</label></div>')")
        runtime = runtime_module()
        with patch.object(runtime, "_is_expected_lazada_country_page", return_value=True), \
             patch.object(runtime, "_verify_balance_date_range", return_value=True):
            self.recorder(phase="query", driver=self.driver, country="PH")
        self.assertIn("query", self.recorder.phases)
        self.assertEqual(len(self.recorder.screenshots), 3)

    def test_table_type_text_cannot_replace_selected_filter_control(self):
        self.fixture()
        self.assertFalse(self.recorder._view("query-filter")["target_found"])

    def test_empty_state_change_during_capture_is_not_accepted(self):
        self.fixture()
        self.page.locator('tbody').evaluate("el=>el.innerHTML='<tr><td colspan=\"5\">No data</td></tr>'")
        original = self.driver.save_screenshot
        def changed(path):
            result = original(path)
            self.page.locator('tbody td').evaluate("el=>el.textContent='Loading'")
            return result
        self.driver.save_screenshot = changed
        with self.assertRaisesRegex(EvidenceCaptureError, "窗口发生变化"):
            self.recorder(phase="empty", driver=self.driver, country="PH")


if __name__ == "__main__":
    unittest.main()
