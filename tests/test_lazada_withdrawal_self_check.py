"""Frozen withdrawal checks must verify artifacts without business side effects."""
from __future__ import annotations

from contextlib import ExitStack, redirect_stdout
import io
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from launcher import main as launcher
from backend.services.lazada_withdrawal_evidence import validate_evidence_manifest


class LazadaWithdrawalSelfCheckTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="withdrawal-self-check-test-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        for target in (
            "backend.config_store.ConfigStore.load", "backend.config_store.ConfigStore.save",
            "requests.sessions.Session.request", "socket.create_connection",
            "backend.core.ziniao_browser.ZiniaoBrowser.__init__",
            "backend.services.lazada_withdrawal_statistics._create_drive_client",
            "backend.services.lazada_withdrawal_monthly.MonthlyWithdrawalRegistrar.prepare",
            "backend.services.lazada_withdrawal_monthly.MonthlyWithdrawalRegistrar.register",
        ):
            self.stack.enter_context(patch(target, side_effect=AssertionError("self-check must not call " + target)))

    def test_offline_self_check_verifies_bundled_page_scope_and_real_png_manifest_integrity(self):
        output = io.StringIO()
        with redirect_stdout(output):
            launcher._self_check_lazada_withdrawal(self.root)
        self.assertIn("LAZADA_WITHDRAWAL_SELF_CHECK=passed", output.getvalue())
        self.assertEqual(launcher.resolve_entry_html(["--page=lazada-withdrawal-statistics"]).name,
                         "lazada-withdrawal-statistics.html")
        manifest = validate_evidence_manifest(self.root / "withdrawal" / "evidence-manifest.json")
        self.assertEqual(manifest["scope"]["month"], "2026-12")
        self.assertEqual(manifest["record_count"], 0)
        self.assertTrue(manifest["complete"])
        self.assertEqual({item["phase"] for item in manifest["screenshots"]}, {"query", "empty", "final"})

    def test_missing_page_script_is_rejected(self):
        page = self.root / "frontend" / "pages" / "lazada-withdrawal-statistics.html"
        page.parent.mkdir(parents=True)
        page.write_text("Lazada跨境店铺提现统计", encoding="utf-8")
        with patch.object(launcher, "ROOT", self.root):
            with self.assertRaisesRegex(RuntimeError, "frontend resources"):
                launcher._self_check_lazada_withdrawal(self.root)

    def test_missing_archive_entry_point_is_rejected_before_business_access(self):
        with patch("backend.services.lazada_withdrawal_archive.archive_withdrawal_evidence", None):
            with self.assertRaisesRegex(RuntimeError, "module entry point"):
                launcher._self_check_lazada_withdrawal(self.root)

    def test_old_runtime_without_evidence_callback_cannot_pass(self):
        old_runtime = SimpleNamespace(_collect_all_withdrawal_transaction_records=lambda driver: [])
        with patch("backend.services.lazada_withdrawal_statistics._reference_modules", return_value=(None, old_runtime, None, None)):
            with self.assertRaisesRegex(RuntimeError, "evidence callbacks"):
                launcher._self_check_lazada_withdrawal(self.root)

    def test_catalog_scope_regression_cannot_pass(self):
        with patch("backend.services.lazada_withdrawal_catalog.build_crossborder_catalog", return_value={"counts": {}}):
            with self.assertRaisesRegex(RuntimeError, "catalog contract"):
                launcher._self_check_lazada_withdrawal(self.root)

    def test_manifest_validator_that_accepts_corruption_cannot_pass(self):
        with patch("backend.services.lazada_withdrawal_evidence.validate_evidence_manifest", return_value={"complete": True}):
            with self.assertRaisesRegex(RuntimeError, "changed screenshot"):
                launcher._self_check_lazada_withdrawal(self.root)


if __name__ == "__main__":
    unittest.main()
