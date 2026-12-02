from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

from openpyxl import Workbook
from PIL import Image

from backend.services import lazada_withdrawal_archive as archive
from backend.services.lazada_withdrawal_evidence import (
    WithdrawalEvidenceRecorder, _png_info, record_identity,
)


class FakeDrive:
    """Records all remote effects; no SDK, credentials or network are used."""
    def __init__(self, *, wrong_size=False, wrong_name=False, folder_uuid="FixtureArchiveNode_123", on_upload=None):
        self.paths = []
        self.folders = []
        self.uploads = []
        self.metadata = {}
        self.wrong_size = wrong_size
        self.wrong_name = wrong_name
        self.folder_uuid = folder_uuid
        self.on_upload = on_upload

    def ensure_folder(self, parent, name):
        self.folders.append((str(parent), name))
        return SimpleNamespace(id="country-folder")

    def ensure_path(self, parts, *, parent_id):
        self.paths.append((str(parent_id), tuple(parts)))
        identity = "folder-" + str(len(self.paths))
        self.metadata[identity] = SimpleNamespace(id=identity, uuid=self.folder_uuid)
        return SimpleNamespace(id=identity)

    def upload_file(self, path, parent_id, *, file_name, overwrite):
        path = Path(path)
        self.uploads.append({"path": path, "parent_id": parent_id,
                             "file_name": file_name, "overwrite": overwrite})
        identity = "uploaded-" + str(len(self.uploads))
        self.metadata[identity] = SimpleNamespace(
            name=("renamed-" + file_name) if self.wrong_name else file_name,
            size=path.stat().st_size + int(self.wrong_size),
        )
        if self.on_upload:
            self.on_upload(path)
        return SimpleNamespace(id=identity)


class WithdrawalArchiveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "store-1"
        self.root.mkdir()
        self.job = SimpleNamespace(store_id="fixture-store-1", country="PH",
                                   start_date="2026-11-01", end_date="2026-11-30")
        self.record = {"transaction_number": "502611021301398293700265", "time": "2026-11-02 10:00:00",
                       "raw_amount": "-12.50", "amount_abs": "12.50", "currency": "PHP",
                       "raw_remark": "Bank Ref. FIXTURE-001 Paid 0.25USD", "remark": "0.25USD"}
        self.collection = {"outcome": "complete", "collection_complete": True, "empty_confirmed": False,
            "record_count": 1, "amount": "12.50", "currency": "PHP", "transaction_records": [self.record],
            "store_id": self.job.store_id, "store_name": "Fixture Store", "country": "PH",
            "start_date": self.job.start_date, "end_date": self.job.end_date, "merchant_id": "1234567"}
        recorder = WithdrawalEvidenceRecorder(Mock(), self.root, store_id=self.job.store_id,
            store_name="Fixture Store", country="PH", start_date=self.job.start_date, end_date=self.job.end_date)
        recorder.scope["merchant_id"] = "1234567"
        for phase in ("query", "window", "final"):
            picture = self.root / "screenshots" / (phase + ".png")
            Image.new("RGB", (120, 70), "white").save(picture)
            recorder.screenshots.append({"path": picture.relative_to(self.root).as_posix(), **_png_info(picture),
                "phase": phase, "record_identity": record_identity(self.record) if phase == "window" else "",
                "fields": ["transaction_number", "time", "raw_amount", "raw_remark"] if phase == "window" else []})
        evidence = recorder.finalize(self.collection)
        detail = self.root / "withdrawal-collection.json"
        detail.write_text(json.dumps(self.collection), encoding="utf-8")
        workbook = self.root / "withdrawal.xlsx"
        book = Workbook()
        book.active.append(["Transaction Number", "Amount"])
        book.active.append([self.record["transaction_number"], 12.5])
        book.save(workbook)
        book.close()
        self.result = SimpleNamespace(evidence_manifest=evidence["manifest_path"], evidence_complete=True,
            store_id=self.job.store_id, store_name="Fixture Store", country="PH",
            start_date=self.job.start_date, end_date=self.job.end_date, merchant_id="1234567",
            collection_file=str(detail), local_files=[str(workbook)])

    def publish(self, client=None, *, diagnostic=False, run_id="20261202_120000_fixture"):
        client = client or FakeDrive()
        function = archive.archive_withdrawal_diagnostics if diagnostic else archive.archive_withdrawal_evidence
        with patch.object(archive, "_metadata", side_effect=lambda supplied, identity: supplied.metadata[str(identity)]):
            return function(self.job, self.result, run_id=run_id, client=client)

    def edit_manifest(self, edit):
        path = Path(self.result.evidence_manifest)
        payload = json.loads(path.read_text(encoding="utf-8"))
        edit(payload)
        path.write_text(json.dumps(payload), encoding="utf-8")

    def diagnostic_only(self):
        def edit(payload):
            payload["complete"] = False
            payload["failures"] = ["fixture login failure"]
            payload["screenshots"] = [payload["screenshots"][-1]]
            payload["screenshots"][0]["phase"] = "diagnostic"
            payload.pop("records", None)
        self.edit_manifest(edit)
        self.result.evidence_complete = False
        self.result.collection_file = ""
        self.result.local_files = []

    def test_archives_every_bundle_file_in_year_month_store_run_paths_without_overwrite(self):
        client = FakeDrive()
        receipt = self.publish(client)
        self.assertEqual(client.paths[0][1], ("2026-11", "fixture-store-1_Fixture Store", "20261202_120000_fixture"))
        self.assertTrue(any(parts == ("screenshots",) for _, parts in client.paths))
        expected = {"evidence-manifest.json", "withdrawal-collection.json", "withdrawal.xlsx",
                    "screenshots/query.png", "screenshots/window.png", "screenshots/final.png"}
        self.assertEqual({item["path"] for item in receipt["files"]}, expected)
        self.assertEqual(len(client.uploads), len(expected))
        self.assertTrue(all(item["overwrite"] is False for item in client.uploads))
        for item in receipt["files"]:
            path = self.root / item["path"]
            self.assertEqual(item["bytes"], path.stat().st_size)
            self.assertEqual(item["sha256"], hashlib.sha256(path.read_bytes()).hexdigest())
        saved = json.loads((self.root / "archive-receipt.json").read_text(encoding="utf-8"))
        self.assertEqual(saved, receipt)

    def test_long_term_https_link_uses_returned_uuid_without_signature_parameters(self):
        receipt = self.publish(FakeDrive(folder_uuid="Fixture_Node-123"))
        parsed = urlsplit(receipt["evidence_url"])
        self.assertEqual((parsed.scheme, parsed.netloc, parsed.path, parsed.query, parsed.fragment),
            ("https", "alidocs.dingtalk.com", "/i/nodes/Fixture_Node-123", "", ""))
        self.assertNotIn(receipt["folder_id"], parsed.path)

    def test_remote_size_mismatch_blocks_receipt(self):
        with self.assertRaisesRegex(RuntimeError, "大小不一致"):
            self.publish(FakeDrive(wrong_size=True))
        self.assertFalse((self.root / "archive-receipt.json").exists())

    def test_remote_auto_rename_is_detected_instead_of_assuming_upload_succeeded(self):
        with self.assertRaisesRegex(RuntimeError, "文件名"):
            self.publish(FakeDrive(wrong_name=True))

    def test_missing_or_unsafe_uuid_never_falls_back_to_numeric_dentry_id(self):
        for node in ("", None, "../bad", "bad?token=secret", "https://example.invalid/"):
            with self.subTest(node=node), self.assertRaisesRegex(RuntimeError, "长期文件夹节点"):
                self.publish(FakeDrive(folder_uuid=node))
        self.assertFalse((self.root / "archive-receipt.json").exists())

    def test_collection_outside_store_root_is_rejected_before_upload(self):
        outside = self.root.parent / "another-store.json"
        outside.write_text("{}", encoding="utf-8")
        self.result.collection_file = str(outside)
        client = FakeDrive()
        with self.assertRaisesRegex(ValueError, "本店铺证据目录"):
            self.publish(client)
        self.assertEqual(client.uploads, [])
        self.assertEqual(client.paths, [])

    def test_report_outside_store_root_is_rejected_before_upload(self):
        outside = self.root.parent / "another-store.xlsx"
        outside.write_bytes(b"fixture")
        self.result.local_files.append(str(outside))
        client = FakeDrive()
        with self.assertRaisesRegex(ValueError, "本店铺证据目录"):
            self.publish(client)
        self.assertEqual(client.uploads, [])

    def test_corrupted_source_png_blocks_all_remote_effects(self):
        (self.root / "screenshots" / "window.png").write_bytes(b"not a PNG")
        client = FakeDrive()
        with self.assertRaises(RuntimeError):
            self.publish(client)
        self.assertEqual(client.uploads, [])
        self.assertEqual(client.paths, [])

    def test_incomplete_evidence_and_missing_store_id_are_rejected(self):
        self.result.evidence_complete = False
        client = FakeDrive()
        with self.assertRaisesRegex(ValueError, "完整来源凭证"):
            self.publish(client)
        self.result.evidence_complete = True
        self.job.store_id = ""
        with self.assertRaisesRegex(ValueError, "稳定店铺身份"):
            self.publish(client)
        self.assertEqual(client.uploads, [])

    def test_scope_mismatch_between_job_result_and_manifest_blocks_all_remote_effects(self):
        for field, value in (("store_id", "another-store"), ("store_name", "Other Store"),
                             ("country", "MY"), ("start_date", "2026-10-01"), ("end_date", "2026-10-31")):
            with self.subTest(field=field):
                original = getattr(self.result, field)
                setattr(self.result, field, value)
                client = FakeDrive()
                with self.assertRaisesRegex(ValueError, "统计范围不一致"):
                    self.publish(client)
                self.assertEqual(client.paths, [])
                setattr(self.result, field, original)
        self.edit_manifest(lambda payload: payload["scope"].update(store_id="another-store"))
        with self.assertRaisesRegex(ValueError, "统计范围不一致"):
            self.publish()

    def test_same_period_collection_from_another_store_is_rejected(self):
        self.collection["store_id"] = "another-store"
        Path(self.result.collection_file).write_text(json.dumps(self.collection), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "逐笔明细.*统计范围"):
            self.publish()

    def test_collection_record_and_amount_must_match_the_evidence_snapshot(self):
        original = json.dumps(self.collection)
        for field, value in (("amount", "13.00"), ("currency", "MYR"), ("record_count", 2)):
            with self.subTest(field=field):
                payload = json.loads(original)
                payload[field] = value
                Path(self.result.collection_file).write_text(json.dumps(payload), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "汇总金额|采集状态"):
                    self.publish()
        payload = json.loads(original)
        payload["transaction_records"][0]["raw_remark"] = "Bank Ref. ANOTHER Paid 0.25USD"
        Path(self.result.collection_file).write_text(json.dumps(payload), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "逐笔明细.*截图凭证"):
            self.publish()

    def test_source_merchant_must_be_bound_to_manifest_collection_and_result(self):
        self.edit_manifest(lambda payload: payload["scope"].update(merchant_id="7654321"))
        with self.assertRaisesRegex(ValueError, "商户身份"):
            self.publish()

    def test_receipt_returns_the_validated_collection_not_a_later_file_read(self):
        receipt = self.publish()
        self.assertEqual(receipt["collection"], self.collection)
        self.collection["amount"] = "999.00"
        Path(self.result.collection_file).write_text(json.dumps(self.collection), encoding="utf-8")
        self.assertEqual(receipt["collection"]["amount"], "12.50")
        self.assertFalse(receipt["diagnostic"])
        self.assertTrue(receipt["evidence_complete"])

    def test_same_size_change_during_upload_is_detected_by_sha256(self):
        changed = False
        def mutate(path):
            nonlocal changed
            if not changed:
                content = path.read_bytes()
                path.write_bytes(bytes([content[0] ^ 1]) + content[1:])
                changed = True
        with self.assertRaisesRegex(RuntimeError, "归档期间发生变化"):
            self.publish(FakeDrive(on_upload=mutate))
        self.assertFalse((self.root / "archive-receipt.json").exists())

    def test_already_uploaded_manifest_change_is_caught_before_receipt(self):
        manifest = Path(self.result.evidence_manifest)
        def mutate(path):
            if path.name == "withdrawal.xlsx":
                manifest.write_text(manifest.read_text(encoding="utf-8") + " ", encoding="utf-8")
        with self.assertRaisesRegex(RuntimeError, "归档期间发生变化"):
            self.publish(FakeDrive(on_upload=mutate))
        self.assertFalse((self.root / "archive-receipt.json").exists())

    def test_diagnostic_bundle_has_a_separate_folder_and_cannot_authorize_registration(self):
        self.diagnostic_only()
        client = FakeDrive()
        receipt = self.publish(client, diagnostic=True)
        self.assertTrue(receipt["diagnostic"])
        self.assertFalse(receipt["evidence_complete"])
        self.assertNotIn("collection", receipt)
        self.assertTrue(client.paths[0][1][-1].endswith("_diagnostic"))
        self.assertEqual({item["path"] for item in receipt["files"]},
                         {"evidence-manifest.json", "screenshots/final.png"})
        self.assertTrue(receipt["evidence_url"].startswith("https://alidocs.dingtalk.com/i/nodes/"))
        self.assertTrue((self.root / "diagnostic-archive-receipt.json").is_file())
        self.assertFalse((self.root / "archive-receipt.json").exists())

    def test_diagnostics_also_require_scope_and_valid_pngs(self):
        self.diagnostic_only()
        self.result.country = "TH"
        with self.assertRaisesRegex(ValueError, "统计范围不一致"):
            self.publish(diagnostic=True)
        self.result.country = "PH"
        (self.root / "screenshots" / "final.png").write_bytes(b"not an image")
        with self.assertRaises(RuntimeError):
            self.publish(diagnostic=True)

    def test_diagnostic_manifest_without_any_image_is_not_a_source_receipt(self):
        self.diagnostic_only()
        self.edit_manifest(lambda payload: payload.update(screenshots=[]))
        with self.assertRaisesRegex(ValueError, "真实来源截图"):
            self.publish(diagnostic=True)

    def test_invalid_run_path_is_rejected_before_any_remote_effect(self):
        client = FakeDrive()
        with self.assertRaisesRegex(ValueError, "批次标识"):
            self.publish(client, run_id="../other-store")
        self.assertEqual(client.paths, [])

    def test_complete_bundle_without_excel_is_rejected(self):
        self.result.local_files = []
        client = FakeDrive()
        with self.assertRaisesRegex(ValueError, "提现 Excel"):
            self.publish(client)
        self.assertEqual(client.paths, [])


if __name__ == "__main__":
    unittest.main()
