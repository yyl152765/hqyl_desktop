"""Offline contracts for monthly parameters, evidence delivery and worker recovery."""
from __future__ import annotations

import copy
import hashlib
import json
import tempfile
import unittest
from dataclasses import replace
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from backend.services import lazada_withdrawal_archive as archive
from backend.services import lazada_withdrawal_batch as batch
from backend.services import lazada_withdrawal_statistics as service


COUNTRIES = ("PH", "MY", "TH", "VN")
LABELS = dict(zip(COUNTRIES, ("菲律宾", "马来西亚", "泰国", "越南")))
CURRENCIES = dict(zip(COUNTRIES, ("PHP", "MYR", "THB", "VND")))


def catalog_row(identity="1", country="PH"):
    return {"store_id": identity, "store_name": f"合成-LZ跨境{LABELS[country]}{identity}",
            "platform_name": "Lazada - 全球(CN)"}


def query(root="", **changes):
    payload = {"username": "synthetic-user", "password": "synthetic-password", "account_id": "test-account",
               "month": "2026-11", "countries": list(COUNTRIES), "store_scope": "all_crossborder",
               "output_root": str(root), "max_concurrent_stores": 1}
    payload.update(changes)
    return service.validate_lazada_withdrawal_payload(payload, today=date(2026, 12, 2))


class MonthlyParameterTests(unittest.TestCase):
    def test_default_previous_month_crosses_year_without_manual_shop_names(self):
        job = service.validate_lazada_withdrawal_payload(
            {"username": "synthetic", "password": "synthetic", "store_scope": "all_crossborder"},
            today=date(2027, 1, 1))
        self.assertEqual((job.month, job.start_date, job.end_date), ("2026-12", "2026-12-01", "2026-12-31"))
        self.assertEqual(job.countries, COUNTRIES)
        self.assertEqual(job.store_names, ())
        self.assertTrue(job.collect_evidence and job.defer_archive)

    def test_month_normalizes_four_sites_and_supersedes_legacy_dates(self):
        job = query(countries=["vn", "PH", "MY", "TH", "VN"], start_date="2025-01-01", end_date="2025-01-01")
        self.assertEqual(job.countries, ("VN", "PH", "MY", "TH"))
        self.assertEqual((job.start_date, job.end_date), ("2026-11-01", "2026-11-30"))

    def test_current_future_and_malformed_months_are_rejected(self):
        for month in ("2026-12", "2027-01", "2026-13", "2026-2", "not-a-month"):
            with self.subTest(month=month), self.assertRaises(ValueError):
                query(month=month)

    def test_invalid_country_scope_and_unidentified_retry_are_rejected(self):
        for changes in ({"countries": ["ID"]}, {"countries": "PH"}, {"store_scope": "unknown"},
                        {"store_scope": "selected", "store_names": "", "store_ids": []}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                query(**changes)

    def test_selected_retry_accepts_stable_ids_without_manual_names(self):
        job = query(store_scope="selected", store_ids=["123", "123"])
        self.assertEqual(job.store_ids, ("123",))
        self.assertEqual(job.store_names, ())

    def test_legacy_single_country_payload_keeps_its_manual_name_contract(self):
        payload = {"username": "synthetic", "password": "synthetic", "country": "PH", "store_names": "菲律宾1",
                   "start_date": "2026-11-02", "end_date": "2026-11-07"}
        job = service.validate_lazada_withdrawal_payload(payload, today=date(2026, 12, 2))
        self.assertEqual(job.month, "")
        self.assertEqual((job.start_date, job.end_date), ("2026-11-02", "2026-11-07"))
        self.assertFalse(job.collect_evidence)


class FakeBrowser:
    def __init__(self, rows):
        self.rows = copy.deepcopy(rows)
        self.profile = "synthetic-account-fingerprint"
        self.auth_failed = self.cleanup_failed = self.closed = False
        self.prepared = False
        self.prepare_calls = self.ready_calls = 0

    def ready(self):
        self.ready_calls += 1

    def prepare_task(self, **kwargs):
        self.prepared = True
        self.prepare_calls += 1

    def list_stores(self):
        return copy.deepcopy(self.rows)

    def close(self):
        self.closed = True


class FakeRegistrar:
    def __init__(self):
        self.prepared = []
        self.partial_scope = None
        self.registered = []
        self.failures = []
        self.errors = []
        self.blocked_ids = set()
        self.outcome = {"status": "written", "amount": "100.00", "usd_total": "3.00"}

    def prepare(self, stores, *, partial_scope=False):
        self.prepared = copy.deepcopy(stores)
        self.partial_scope = partial_scope
        return {row["store_id"]: row for row in stores if row["store_id"] not in self.blocked_ids}

    def register(self, store, collection, **kwargs):
        self.registered.append((copy.deepcopy(store), copy.deepcopy(collection), kwargs))
        return dict(self.outcome)

    def record_failure(self, store, reason, **kwargs):
        self.failures.append((store["store_id"], reason, kwargs))

    def summary(self):
        return {"partial_scope": self.partial_scope, "errors": list(self.errors)}


class MonthlyBatchTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.rows = [catalog_row()]
        self.browsers = []
        self.registrar = FakeRegistrar()
        self.operator = SimpleNamespace(DINGTALK_DOC_NODE="https://alidocs.dingtalk.com/i/nodes/synthetic-sheet")
        self.runtime = SimpleNamespace(configure_runtime=mock.Mock())
        self.collect_calls, self.archive_calls = [], []
        for patcher in (
            mock.patch.object(service, "_reference_modules", return_value=(self.operator, self.runtime, None, None)),
            mock.patch.object(service, "_resolve_drive_credentials", return_value=("synthetic-app", "synthetic-secret", "synthetic-user")),
            mock.patch("requests.sessions.Session.request", side_effect=AssertionError("Offline test attempted network")),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def browser(self, request):
        transport = FakeBrowser(self.rows)
        self.browsers.append(transport)
        return transport

    def collect(self, transport, store, job, run_dir, logger):
        self.collect_calls.append(store["store_id"])
        current = replace(job, store_id=store["store_id"], country=store["country"], store_names=(store["store_name"],))
        directory = Path(run_dir) / store["country"] / store["store_id"]
        directory.mkdir(parents=True)
        collection = {"country": store["country"], "store_name": store["store_name"], "start_date": job.start_date,
                      "end_date": job.end_date, "amount": "100.00", "currency": CURRENCIES[store["country"]]}
        detail = directory / "collection.json"
        detail.write_text(json.dumps(collection), encoding="utf-8")
        manifest = directory / "evidence-manifest.json"
        manifest.write_text('{"synthetic": true}', encoding="utf-8")
        screenshot = directory / "source.png"
        screenshot.write_bytes(b"synthetic source screenshot")
        return current, service.StoreResult(store["country"], store["store_name"], store["store_name"],
            job.start_date, job.end_date, status="success", message="synthetic complete collection", store_id=store["store_id"],
            evidence_complete=True, evidence_dir=str(directory), evidence_manifest=str(manifest),
            collection_file=str(detail), local_files=[str(screenshot)], merchant_id="synthetic-merchant-" + store["store_id"])

    def archive(self, current, result, **kwargs):
        self.archive_calls.append(result.store_id)
        return {"evidence_url": "https://alidocs.dingtalk.com/i/nodes/synthetic-evidence", "files": [{}],
                "manifest_sha256": "synthetic-manifest-hash",
                "collection": json.loads(Path(result.collection_file).read_text(encoding="utf-8"))}

    def run_batch(self, *, job=None, **kwargs):
        options = {"browser_factory": self.browser, "registrar_factory": lambda *args, **kwargs: self.registrar,
                   "collect_func": self.collect, "archive_func": self.archive,
                   "diagnostic_archive_func": lambda *args, **kwargs: {
                       "evidence_url": "https://alidocs.dingtalk.com/i/nodes/synthetic-diagnostic", "files": [{}]}}
        options.update(kwargs)
        return batch.run_monthly_withdrawal(job or query(self.root), **options)

    def test_four_sites_finish_only_after_archive_and_verified_registration(self):
        self.rows = [catalog_row(str(index), country) for index, country in enumerate(COUNTRIES, 1)]
        result = self.run_batch(job=query(self.root, max_concurrent_stores=2))
        self.assertTrue(result["success"], result)
        self.assertEqual(result["success_store_count"], 4)
        self.assertEqual(set(self.collect_calls), {"1", "2", "3", "4"})
        self.assertEqual(set(self.archive_calls), set(self.collect_calls))
        self.assertEqual({row["country"] for row in result["stores"]}, set(COUNTRIES))
        self.assertTrue(all(row["sheet_write_status"] == "written" and row["evidence_url"] for row in result["stores"]))
        self.assertTrue(all(browser.closed for browser in self.browsers))
        self.assertTrue(self.browsers[0].prepared)
        self.assertEqual(sum(browser.prepare_calls for browser in self.browsers), 1,
                         "The shared automation client must only restart once across workers")
        self.assertEqual(json.loads(Path(result["output_file"]).read_text(encoding="utf-8")), result)

    def test_catalog_preview_uses_ready_without_restarting_shared_browser_client(self):
        self.rows = [catalog_row(str(index), country) for index, country in enumerate(COUNTRIES, 1)]
        result = batch.get_withdrawal_catalog({"countries": list(COUNTRIES)}, browser_factory=self.browser)
        self.assertTrue(result["ok"])
        self.assertEqual(result["counts"], dict.fromkeys(COUNTRIES, 1))
        self.assertEqual(len(result["stores"]), 4)
        self.assertEqual(self.browsers[0].ready_calls, 1)
        self.assertEqual(self.browsers[0].prepare_calls, 0)
        self.assertTrue(self.browsers[0].closed)

    def test_catalog_preview_closes_transport_if_catalog_read_fails(self):
        transport = FakeBrowser(self.rows)
        transport.list_stores = mock.Mock(side_effect=RuntimeError("synthetic catalog unavailable"))
        with self.assertRaises(RuntimeError):
            batch.get_withdrawal_catalog({}, browser_factory=lambda request: transport)
        self.assertEqual(transport.prepare_calls, 0)
        self.assertTrue(transport.closed)

    def test_failed_or_incomplete_collection_never_archives_or_registers(self):
        for status, complete in (("failed", True), ("page_unavailable", False), ("success", False)):
            with self.subTest(status=status, evidence_complete=complete):
                self.registrar = FakeRegistrar()
                def collect(*args):
                    current, result = self.collect(*args)
                    result.status, result.evidence_complete = status, complete
                    return current, result
                result = self.run_batch(collect_func=collect)
                self.assertFalse(result["success"])
                self.assertEqual(result["success_store_count"], 0)
                self.assertEqual(self.registrar.registered, [])
                self.assertEqual(self.archive_calls, [])

    def test_archive_failure_preserves_local_collection_and_prevents_money_registration(self):
        def fail_archive(*args, **kwargs):
            raise RuntimeError("synthetic upload failed")
        result = self.run_batch(archive_func=fail_archive)
        row = result["stores"][0]
        self.assertFalse(result["success"])
        self.assertEqual(self.registrar.registered, [])
        self.assertEqual(row["evidence_upload_status"], "failed")
        self.assertNotEqual(row["sheet_write_status"], "written")
        self.assertTrue(Path(row["collection_file"]).is_file())
        self.assertTrue(Path(row["evidence_manifest"]).is_file())
        self.assertTrue(all(Path(path).is_file() for path in row["local_files"]))

    def test_catalog_pending_prevents_whole_batch_success(self):
        self.rows.append({"store_id": "99", "store_name": "合成-未识别Lazada店铺", "platform_name": "Lazada - 全球(CN)"})
        result = self.run_batch()
        self.assertFalse(result["success"])
        self.assertEqual(result["success_store_count"], 1)
        self.assertEqual([row["store_id"] for row in result["pending"]], ["99"])
        self.assertEqual(self.collect_calls, ["1"])

    def test_sheet_roster_conflicts_prevent_whole_batch_success_even_if_collected_shop_was_written(self):
        self.registrar.errors = [{"reason": "synthetic unmapped legacy row"}]
        result = self.run_batch()
        self.assertFalse(result["success"])
        self.assertEqual(result["success_store_count"], 1)
        self.assertTrue(result["errors"])

    def test_legacy_row_review_counts_do_not_double_count_blocked_store_ids(self):
        self.rows.append({"store_id": "99", "store_name": "合成-未识别Lazada店铺", "platform_name": "Lazada - 全球(CN)"})
        legacy = {"country": "PH", "sheet_id": "synthetic-sheet", "row_number": 2,
                  "store_name": "旧负责人-LZ跨境菲律宾1", "reason": "旧表店铺行无法建立唯一稳定身份"}
        self.registrar.errors = [legacy, dict(legacy), {"country": "PH", "store_id": "1", "reason": "禁止追加"}]
        self.registrar.blocked_ids.add("1")
        result = self.run_batch()
        self.assertFalse(result["success"])
        self.assertEqual(result["legacy_unbound_row_count"], 1)
        self.assertEqual(result["legacy_unbound_rows"], [legacy])
        self.assertEqual(result["pending_review_count"], 2)
        self.assertIn("目录待核对 1，旧表待核对 1 行", result["message"])
        self.assertEqual(result["failed_store_count"], 1)
        self.assertEqual(self.collect_calls, [])

    def test_vietnam_paid_vnd_is_successful_without_inventing_usd(self):
        self.rows = [catalog_row("1", "VN")]
        self.registrar.outcome = {"status": "written", "amount": "100.00", "currency": "VND", "usd_total": ""}
        result = self.run_batch()
        self.assertTrue(result["success"], result)
        row = result["stores"][0]
        self.assertEqual((row["amount"], row["usd_total"]), ("100.00", ""))
        self.assertIn("按越南盾 VND 登记，美元实付未确认", row["message"])

    def test_unavailable_stores_have_separate_durable_record_and_remain_incomplete(self):
        self.rows = [catalog_row("1", "VN"), catalog_row("2", "MY")]
        def collect(transport, store, *args):
            current, result = self.collect(transport, store, *args)
            if store["store_id"] == "1":
                result.status = "page_unavailable"
                result.balance_page_unavailable = True
                result.evidence_complete = False
                result.message = "My Balance 尚未开放，未取得提现流水"
            else:
                result.status, result.evidence_complete = "failed", False
                result.message = "synthetic login failed"
            return current, result
        result = self.run_batch(collect_func=collect)
        self.assertFalse(result["success"])
        self.assertEqual((result["success_store_count"], result["failed_store_count"]), (0, 2))
        self.assertEqual(result["unavailable_store_count"], 1)
        self.assertEqual(self.registrar.registered, [])
        saved = json.loads(Path(result["unavailable_stores_file"]).read_text(encoding="utf-8"))
        self.assertEqual(saved["month"], "2026-11")
        self.assertEqual(saved["stores"], result["unavailable_stores"])
        row = saved["stores"][0]
        self.assertEqual((row["store_id"], row["country"], row["month"]), ("1", "VN", "2026-11"))
        self.assertEqual(row["store_name"], self.rows[0]["store_name"])
        self.assertEqual(row["reason"], "My Balance 尚未开放，未取得提现流水")
        self.assertIn("My Balance 未开放 1 家", result["message"])

    def test_failure_diagnostics_are_exposed_without_authorizing_money_registration(self):
        def collect(*args):
            current, result = self.collect(*args)
            result.status, result.evidence_complete = "page_unavailable", False
            return current, result
        result = self.run_batch(collect_func=collect)
        row = result["stores"][0]
        self.assertFalse(result["success"])
        self.assertEqual(row["evidence_upload_status"], "diagnostic_uploaded")
        self.assertEqual(row["evidence_url"], "https://alidocs.dingtalk.com/i/nodes/synthetic-diagnostic")
        self.assertEqual(self.registrar.registered, [])
        self.assertEqual(self.registrar.failures[0][2]["evidence_url"], row["evidence_url"])

    def test_selected_retry_passes_partial_scope_and_only_selected_stable_ids(self):
        self.rows.append(catalog_row("2"))
        result = self.run_batch(job=query(self.root, store_scope="selected", store_ids=["2"]))
        self.assertTrue(result["success"], result)
        self.assertEqual(self.collect_calls, ["2"])
        self.assertTrue(self.registrar.partial_scope, "Partial retry must not mark other monthly shops as removed")

    def test_unconfirmed_sheet_response_is_not_success_or_blindly_retried(self):
        self.registrar.outcome = {"status": "blocked_registration", "reason": "写入后无法回读"}
        result = self.run_batch()
        self.assertFalse(result["success"])
        self.assertEqual(result["success_store_count"], 0)
        self.assertEqual(len(self.registrar.registered), 1)
        self.assertEqual(self.archive_calls, ["1"])
        self.assertEqual(result["stores"][0]["sheet_write_status"], "blocked_registration")
        self.assertEqual(result["stores"][0]["evidence_upload_status"], "uploaded")

    def test_unprepared_row_is_never_collected_or_registered(self):
        self.registrar.blocked_ids.add("1")
        result = self.run_batch()
        self.assertFalse(result["success"])
        self.assertEqual(self.collect_calls, [])
        self.assertEqual(self.registrar.registered, [])

    def test_worker_crash_recovers_prior_success_from_checkpoint_and_retains_remaining_failures(self):
        self.rows.extend([catalog_row("2"), catalog_row("3")])
        def collect(transport, store, *args):
            if store["store_id"] == "2":
                raise RuntimeError("synthetic worker failure")
            return self.collect(transport, store, *args)
        result = self.run_batch(collect_func=collect)
        self.assertFalse(result["success"])
        self.assertEqual((result["success_store_count"], result["failed_store_count"]), (1, 2))
        self.assertEqual({row["store_id"] for row in result["stores"]}, {"1", "2", "3"})
        successful = next(row for row in result["stores"] if row["store_id"] == "1")
        self.assertEqual(successful["sheet_write_status"], "written")
        checkpoint = Path(result["output_dir"]) / "checkpoints" / "1.json"
        self.assertEqual(json.loads(checkpoint.read_text(encoding="utf-8"))["sheet_write_status"], "written")
        self.assertEqual(self.collect_calls, ["1"])
        self.assertTrue(all(browser.closed for browser in self.browsers))

    def test_browser_auth_failure_stops_next_store_without_losing_completed_one(self):
        self.rows.append(catalog_row("2"))
        def collect(transport, *args):
            result = self.collect(transport, *args)
            transport.auth_failed = True
            return result
        result = self.run_batch(collect_func=collect)
        self.assertFalse(result["success"])
        self.assertEqual(self.collect_calls, ["1"])
        self.assertEqual((result["success_store_count"], result["failed_store_count"]), (1, 1))
        self.assertTrue(result["errors"])

    def run_with_memory_sheet(self, *, after_write=None, unknown_readback=False, **options):
        # Reuse the synthetic spreadsheet API from the registrar's own offline
        # tests; exercise the real registrar here instead of faking money safety.
        from backend.runtime_paths import ensure_superbrowser_import_path
        from backend.services.lazada_withdrawal_monthly import MonthlyWithdrawalRegistrar
        from tests.test_lazada_withdrawal_monthly import SheetAPI, collection
        ensure_superbrowser_import_path()
        from main.lazada import lazada_balance_withdrawal_operator_service as operator

        api = SheetAPI()
        entry = batch.build_crossborder_catalog(self.rows)["selected"][0]
        original = MonthlyWithdrawalRegistrar(api, operator, month="2026-11", artifact_dir=self.root / "prior", run_id="prior")
        mapping = original.prepare([entry])[entry["store_id"]]
        prior_collection = collection(entry)
        prior_collection.update(store_id=entry["store_id"], merchant_id="synthetic-merchant-" + entry["store_id"])
        registered = original.register(entry, prior_collection, evidence_complete=True,
            evidence_url="https://alidocs.dingtalk.com/i/nodes/synthetic-prior-evidence",
            evidence_id="synthetic-prior-manifest", merchant_id="synthetic-merchant-" + entry["store_id"])
        self.assertEqual(registered["status"], "written", registered)
        sheet_id = mapping["sheet_id"]
        before = api.read(sheet_id, "A2:H2")[0]
        initial_writes = len(api.writes)
        state = {"armed": False, "money_writes": 0}
        read = api.read

        def write_hook(identity, target):
            left, top, right, bottom = api.coordinates(target)
            if identity == sheet_id and top <= 1 <= bottom and left <= 2 <= right:
                state["money_writes"] += 1
                if unknown_readback and state["money_writes"] == 1:
                    state["armed"] = True
                if after_write:
                    after_write()

        def read_hook(identity, target):
            if state["armed"]:
                state["armed"] = False
                raise TimeoutError("synthetic readback unavailable")
            return read(identity, target)

        api.after_write, api.read = write_hook, read_hook
        registrars = []
        def registrar_factory(*args, **kwargs):
            registrar = MonthlyWithdrawalRegistrar(api, operator, month=kwargs["month"],
                artifact_dir=kwargs["artifact_dir"], run_id=kwargs["run_id"])
            registrars.append(registrar)
            return registrar

        def collect(*args):
            current, result = self.collect(*args)
            data = collection(entry)
            data.update(store_id=entry["store_id"], merchant_id=result.merchant_id)
            data["amount"] = "200.00"
            data["remark"] = "6.00USD(1PHP = 0.03000000USD)"
            data["transaction_records"][0].update(raw_amount="-200.00", amount_abs="200.00",
                raw_remark="提现成功\n" + data["remark"], remark=data["remark"])
            Path(result.collection_file).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            return current, result

        result = self.run_batch(registrar_factory=registrar_factory, collect_func=collect, **options)
        return result, api, sheet_id, before, api.writes[initial_writes:], registrars[-1], state

    def test_archive_failure_keeps_existing_money_evidence_and_success_timestamp_in_actual_registrar(self):
        def failed_archive(*args, **kwargs):
            raise RuntimeError("synthetic upload failed")
        result, api, sheet_id, before, writes, _, _ = self.run_with_memory_sheet(archive_func=failed_archive)
        self.assertFalse(result["success"])
        after = api.read(sheet_id, "A2:H2")[0]
        self.assertEqual(after[:5], before[:5])
        self.assertEqual(after[6:8], before[6:8])
        self.assertTrue(Path(result["stores"][0]["collection_file"]).is_file())
        self.assertIn("synthetic upload failed", after[5])

    def test_applied_sheet_write_with_transport_timeout_succeeds_only_after_readback(self):
        def timeout():
            raise TimeoutError("synthetic response lost after applying money")
        result, api, sheet_id, _, _, registrar, state = self.run_with_memory_sheet(after_write=timeout)
        self.assertTrue(result["success"], result)
        self.assertEqual(api.read(sheet_id, "C2:E2")[0][::2], ["200.00", "6.00"])
        self.assertEqual(state["money_writes"], 1)
        receipts = json.loads(registrar.receipt_file.read_text(encoding="utf-8"))
        self.assertTrue(any(row["status"] == "verified" and row.get("transport_error_type") == "TimeoutError" for row in receipts))

    def test_unknown_money_readback_retains_receipt_and_never_blindly_replays_write(self):
        result, api, sheet_id, _, writes, registrar, state = self.run_with_memory_sheet(unknown_readback=True)
        self.assertFalse(result["success"])
        self.assertEqual(result["success_store_count"], 0)
        applied_new_money = []
        for identity, target, values in writes:
            left, top, right, bottom = api.coordinates(target)
            if identity == sheet_id and top <= 1 <= bottom and left <= 2 <= right:
                if values[1 - top][2 - left] == "200.00":
                    applied_new_money.append(target)
        self.assertEqual(len(applied_new_money), 1)
        self.assertEqual(api.read(sheet_id, "C2:E2")[0][::2], ["100.00", "3.00"])
        receipts = json.loads(registrar.receipt_file.read_text(encoding="utf-8"))
        self.assertTrue(any(row["status"] == "readback_unknown" for row in receipts))
        self.assertTrue(any(row["stage"] == "restore_failed_registration" and row["status"] == "verified" for row in receipts))
        self.assertTrue(Path(result["stores"][0]["collection_file"]).is_file())


class EvidenceArchiveTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "store"
        self.root.mkdir()
        self.manifest = self.root / "evidence-manifest.json"
        self.collection = self.root / "collection.json"
        self.workbook = self.root / "withdrawal.xlsx"
        from openpyxl import Workbook
        workbook = Workbook()
        workbook.active.append(["Synthetic withdrawal fixture", "0.00", "VND"])
        workbook.save(self.workbook)
        workbook.close()
        screenshots = self.root / "screenshots"
        screenshots.mkdir()
        self.screenshot = screenshots / "source.png"
        from PIL import Image
        Image.new("RGB", (16, 16), color="white").save(self.screenshot)
        self.job = replace(query(self.temp.name), country="VN", store_id="1")
        self.result = service.StoreResult("VN", "合成店铺", "合成店铺", self.job.start_date, self.job.end_date,
            store_id="1", evidence_complete=True, evidence_manifest=str(self.manifest),
            collection_file=str(self.collection), local_files=[str(self.collection), str(self.workbook)], merchant_id="1001")
        scope = {"country": "VN", "store_id": "1", "store_name": "合成店铺", "merchant_id": "1001",
                 "start_date": self.job.start_date, "end_date": self.job.end_date, "month": self.job.month}
        values = {"amount": "0.00", "currency": "VND", "record_count": 0, "collection_complete": True,
                  "empty_confirmed": True, "collection_outcome": "confirmed_empty"}
        self.collection.write_text(json.dumps({**scope, **values, "transaction_records": []}), encoding="utf-8")
        self.manifest.write_text(json.dumps({"scope": scope, **values, "records": [], "screenshots": [{
            "path": "screenshots/source.png", "size": self.screenshot.stat().st_size, "width": 16, "height": 16,
            "sha256": hashlib.sha256(self.screenshot.read_bytes()).hexdigest()}]}), encoding="utf-8")
        self.uploads, self.paths, self.metadata = [], [], {}
        self.client = SimpleNamespace(ensure_folder=mock.Mock(return_value=SimpleNamespace(id="country-folder")),
                                      ensure_path=self.ensure_path, upload_file=self.upload)
        for patcher in (
            mock.patch("backend.services.lazada_withdrawal_evidence.validate_evidence_manifest"),
            mock.patch.object(archive, "_metadata", side_effect=lambda client, identity: self.metadata[identity]),
            mock.patch("requests.sessions.Session.request", side_effect=AssertionError("Offline test attempted network")),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def ensure_path(self, parts, *, parent_id):
        self.paths.append((list(parts), parent_id))
        identity = "folder-" + str(len(self.paths))
        self.metadata[identity] = SimpleNamespace(uuid="synthetic-permanent-node")
        return SimpleNamespace(id=identity)

    def upload(self, path, destination, *, file_name, overwrite):
        self.uploads.append((path, destination, file_name, overwrite))
        identity = "file-" + str(len(self.uploads))
        self.metadata[identity] = SimpleNamespace(name=file_name, size=Path(path).stat().st_size)
        return SimpleNamespace(id=identity)

    def run_archive(self):
        return archive.archive_withdrawal_evidence(self.job, self.result, run_id="synthetic-run", client=self.client)

    def test_archive_keeps_year_store_and_run_and_verifies_every_nonoverwriting_upload(self):
        receipt = self.run_archive()
        self.assertEqual(self.paths[0][0], ["2026-11", "1_合成店铺", "synthetic-run"])
        self.assertEqual({item[2] for item in self.uploads},
                         {self.manifest.name, self.collection.name, self.screenshot.name, self.workbook.name})
        self.assertFalse(any(item[3] for item in self.uploads))
        self.assertEqual(receipt["evidence_url"], "https://alidocs.dingtalk.com/i/nodes/synthetic-permanent-node")
        self.assertEqual(receipt["manifest_sha256"], hashlib.sha256(self.manifest.read_bytes()).hexdigest())
        self.assertEqual(json.loads((self.root / "archive-receipt.json").read_text(encoding="utf-8")), receipt)

    def test_file_outside_evidence_root_is_rejected_before_upload(self):
        outside = self.root.parent / "outside.xlsx"
        outside.write_bytes(b"unrelated business file")
        self.result.local_files.append(str(outside))
        with self.assertRaises(ValueError):
            self.run_archive()
        self.assertEqual(self.uploads, [])

    def test_complete_archive_requires_the_collected_workbook(self):
        self.result.local_files = [str(self.collection)]
        with self.assertRaises(ValueError):
            self.run_archive()
        self.assertEqual(self.uploads, [])

    def test_readback_size_mismatch_keeps_local_bundle_and_no_success_receipt(self):
        original = self.client.upload_file
        def upload(*args, **kwargs):
            entry = original(*args, **kwargs)
            self.metadata[entry.id].size += 1
            return entry
        self.client.upload_file = upload
        with self.assertRaises(RuntimeError):
            self.run_archive()
        self.assertTrue(self.manifest.is_file() and self.collection.is_file() and self.screenshot.is_file())
        self.assertFalse((self.root / "archive-receipt.json").exists())

    def test_missing_permanent_node_never_falls_back_to_numeric_folder_id(self):
        original = self.client.ensure_path
        def ensure_path(*args, **kwargs):
            entry = original(*args, **kwargs)
            self.metadata[entry.id].uuid = ""
            return entry
        self.client.ensure_path = ensure_path
        with self.assertRaises(RuntimeError):
            self.run_archive()
        self.assertFalse((self.root / "archive-receipt.json").exists())

    def test_mismatched_collection_identity_or_totals_never_uploads(self):
        original = self.collection.read_text(encoding="utf-8")
        for field, value in (("store_id", "2"), ("country", "PH"), ("start_date", "2026-10-01"),
                             ("merchant_id", "2002"), ("amount", "123.00"), ("transaction_records", [{"unexpected": True}])):
            with self.subTest(field=field):
                data = json.loads(original)
                data[field] = value
                self.collection.write_text(json.dumps(data), encoding="utf-8")
                with self.assertRaises(ValueError):
                    self.run_archive()
                self.assertEqual(self.uploads, [])
        self.collection.write_text(original, encoding="utf-8")

    def test_file_changed_during_upload_never_returns_registerable_receipt(self):
        original = self.client.upload_file
        def upload(path, *args, **kwargs):
            entry = original(path, *args, **kwargs)
            Path(path).write_bytes(Path(path).read_bytes() + b" changed")
            return entry
        self.client.upload_file = upload
        with self.assertRaises(RuntimeError):
            self.run_archive()
        self.assertFalse((self.root / "archive-receipt.json").exists())

    def test_diagnostic_receipt_cannot_be_used_as_complete_collection(self):
        self.result.evidence_complete = False
        receipt = archive.archive_withdrawal_diagnostics(self.job, self.result,
            run_id="synthetic-run", client=self.client)
        self.assertFalse(receipt["evidence_complete"])
        self.assertTrue(receipt["diagnostic"])
        self.assertNotIn("collection", receipt)
        self.assertEqual(self.paths[0][0][-1], "synthetic-run_diagnostic")
        self.assertTrue((self.root / "diagnostic-archive-receipt.json").exists())
        self.assertFalse((self.root / "archive-receipt.json").exists())


if __name__ == "__main__":
    unittest.main()
