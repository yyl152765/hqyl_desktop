"""Owner labels coexist with task status in a browser without Git or a native bridge."""

from __future__ import annotations

import functools
import json
import threading
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

try:
    from playwright.sync_api import Error as PlaywrightError, expect, sync_playwright
except ImportError:
    sync_playwright = None


FRONTEND = Path(__file__).resolve().parents[1] / "frontend"


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, *_args):
        pass


class FeatureOwnerBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if sync_playwright is None:
            raise unittest.SkipTest("Playwright is unavailable")
        cls.playwright = sync_playwright().start()
        cls.addClassCleanup(cls.playwright.stop)
        for options in ({"channel": "msedge"}, {}):
            try:
                cls.browser = cls.playwright.chromium.launch(headless=True, **options)
                break
            except PlaywrightError:
                continue
        else:
            raise unittest.SkipTest("Chromium/Edge is unavailable")
        cls.addClassCleanup(cls.browser.close)
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(QuietHandler, directory=str(FRONTEND)))
        cls.server.daemon_threads = True
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.addClassCleanup(cls.server.server_close)
        cls.addClassCleanup(cls.server.shutdown)
        cls.base = f"http://127.0.0.1:{cls.server.server_port}/pages/"

    def setUp(self):
        self.context = self.browser.new_context(viewport={"width": 1180, "height": 760})
        self.addCleanup(self.context.close)
        self.page = self.context.new_page()
        self.page.set_default_timeout(5000)
        self.owners = {
            "lazada-ads-data.html": "A1001",
            "lazada-monthly-report.html": "A2002",
            "dashboard.html": "A1001",
            "settings.html": "A1001",
        }
        self.status = 200
        self.page.route("**/feature-owners.generated.js", lambda route: route.fulfill(
            status=self.status, content_type="application/javascript",
            body="window.HQYL_FEATURE_OWNERS = " + json.dumps({"schema": 1, "owners": self.owners}) + ";",
        ))

    def open(self, filename):
        self.page.goto(self.base + filename + "?preview=1")
        expect(self.page.locator("#navSearch")).to_be_visible()

    def run_fixture_task(self, status):
        self.page.evaluate("""async status => {
            const task = {ok: true, id: 'owner-label-fixture', status, logs: [], result: {}};
            window.pywebview.api.get_task_status = async () => task;
            await HQYL.startTask(async () => task);
        }""", status)

    def test_owner_appears_left_of_independent_task_status(self):
        self.open("lazada-ads-data.html")
        owner = self.page.locator("#featureOwnerBadge")
        expect(owner).to_have_text("负责人工号 A1001")
        self.run_fixture_task("running")
        task = self.page.locator("#taskBadge")
        expect(task).to_have_text("运行中")
        expect(owner).to_have_text("负责人工号 A1001")
        owner_box, task_box = owner.bounding_box(), task.bounding_box()
        self.assertLessEqual(owner_box["x"] + owner_box["width"], task_box["x"])
        self.open("lazada-monthly-report.html")
        expect(self.page.locator("#featureOwnerBadge")).to_have_text("负责人工号 A2002")

    def test_narrow_header_keeps_both_labels_visible(self):
        self.page.set_viewport_size({"width": 390, "height": 844})
        self.open("lazada-monthly-report.html")
        expect(self.page.locator("#featureOwnerBadge")).to_be_visible()
        expect(self.page.locator("#taskBadge")).to_be_visible()
        for selector in ("#featureOwnerBadge", "#taskBadge"):
            box = self.page.locator(selector).bounding_box()
            self.assertGreaterEqual(box["x"], 0)
            self.assertLessEqual(box["x"] + box["width"], 390)

    def test_missing_or_invalid_owner_data_does_not_break_page(self):
        for status, value in ((404, "A1001"), (200, "<img src=x onerror=alert(1)>")):
            with self.subTest(status=status):
                self.status = status
                self.owners["lazada-ads-data.html"] = value
                self.open("lazada-ads-data.html")
                self.run_fixture_task("success")
                expect(self.page.locator("#taskBadge")).to_have_text("已完成")
                expect(self.page.locator("#featureOwnerBadge")).to_have_count(0)

    def test_home_and_settings_have_no_business_owner(self):
        for name in ("dashboard.html", "settings.html"):
            with self.subTest(page=name):
                self.open(name)
                expect(self.page.locator("#featureOwnerBadge")).to_have_count(0)


if __name__ == "__main__":
    unittest.main()
