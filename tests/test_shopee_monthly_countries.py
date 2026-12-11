from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import sys
import zipfile
from tempfile import TemporaryDirectory
from types import ModuleType
from unittest import TestCase
from unittest.mock import Mock, patch

from backend.services import shopee_id_monthly_invoice as service
from backend.services import shopee_id_income_report as income_module
from backend.services.shopee_id_income_report import validate_income_xlsx
from backend.services.shopee_id_invoice_gateway import validate_pdf
from tests.shopee_id_fixtures import income_file
from tests.test_shopee_id_monthly_invoice import FakeInvoiceGateway, make_valid_pdf


def delivery_result(path, record):
    stores = []
    for store in record["stores"]:
        files = [dict(f, source_path=f["path"]) for f in store.get("files", [])]
        stores.append({**{k: store[k] for k in ("store_id", "month", "country")},
                       "delivery_dir": str(path.parent / "财务交付"), "delivery_files": files,
                       "delivery_status": "complete", "delivery_error": ""})
    return {"delivery_dir": str(path.parent / "财务交付"), "delivery_status": "complete",
            "delivery_error": "", "delivery_files": [f for s in stores for f in s["delivery_files"]],
            "stores": stores}


class ShopeeMonthlyCountriesTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.catalog = [
            {"store_id": "101", "store_name": "测试-SP印尼005", "platform_name": "Shopee"},
            {"store_id": "102", "store_name": "测试-SP越南005", "platform_name": "Shopee"},
            {"store_id": "103", "store_name": "测试-SP越南0050", "platform_name": "Shopee"},
            {"store_id": "104", "store_name": "测试-LZ越南005", "platform_name": "Lazada"},
        ]
        self.builder = Mock(side_effect=delivery_result)
        module = ModuleType("backend.services.shopee_monthly_delivery")
        module.build_finance_delivery = self.builder
        mock_module = patch.dict(sys.modules, {module.__name__: module})
        mock_module.start()
        self.addCleanup(mock_module.stop)

    def test_country_defaults_and_conflicting_payloads(self):
        self.assertEqual(service.validate_countries({}), ["ID"])
        self.assertEqual(service.validate_countries({"countries": ["vn", "ID", "VN"]}), ["ID", "VN"])
        for payload in ({"countries": []}, {"countries": "VN"}, {"countries": ["TH"]},
                        {"countries": [None]}, {"countries": ["VN"], "country": "ID"},
                        {"countries": ["VN"], "store_scope": "all_indonesia"}):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                service.validate_store_selection({"store_scope": "all_selected", **payload})

    def test_both_countries_have_unique_shorthand_and_all_modes(self):
        result = service.match_stores(["印尼005", "越南005"], self.catalog, countries=["ID", "VN"])
        self.assertTrue(result["can_start"], result)
        self.assertEqual([(s["country"], s["store_id"]) for s in result["stores"]], [("ID", "101"), ("VN", "102")])
        self.assertFalse(service.match_stores(["越南005"], self.catalog)["can_start"])
        selected = service.select_stores({"countries": ["VN"], "store_scope": "all_selected"}, self.catalog)
        self.assertEqual([s["store_id"] for s in selected["stores"]], ["102", "103"])
        old = service.select_stores({"store_scope": "all_indonesia"}, self.catalog)
        self.assertEqual([s["store_id"] for s in old["stores"]], ["101"])
        duplicate = {**self.catalog[1], "store_id": "201", "store_name": "另一个-SP越南005"}
        self.assertFalse(service.match_stores(["越南005"], self.catalog + [duplicate], countries=["VN"])["can_start"])

    def test_country_conflicts_are_not_silently_selected(self):
        bad = {**self.catalog[1], "site": "ID"}
        self.assertEqual(service.classify_store_country(bad), "CONFLICT")
        self.assertFalse(service.match_stores([bad["store_name"]], [bad], countries=["VN"])["can_start"])
        for scope, countries in (("all_indonesia", ["ID"]), ("all_selected", ["ID"]),
                                 ("all_selected", ["VN"]), ("all_selected", ["ID", "VN"])):
            with self.subTest(scope=scope, countries=countries):
                selection = {"store_scope": scope, "countries": countries}
                result = service.select_stores(selection, self.catalog + [{**bad, "store_id": "999"}])
                self.assertTrue(result["can_start"], result)
                self.assertNotIn("999", {s["store_id"] for s in result["stores"]})
                self.assertEqual(result["excluded_count"], 1)
                self.assertIn("国家信息冲突", result["excluded_stores"][0]["reason"])
                self.assertEqual(result["issues"], [])
                only_conflict = service.select_stores(selection, [bad])
                self.assertFalse(only_conflict["can_start"])
                self.assertEqual(only_conflict["stores"], [])
        for name in ("甲-SPVN005", "甲-VN005", "甲-ShopeeVN005", "甲-越南005"):
            self.assertEqual(service.classify_store_country({"store_name": name, "platform_name": "Shopee"}), "VN")
            self.assertEqual(service.extract_shop_numbers(name, "VN"), {5})
        self.assertEqual(service.extract_shop_numbers("运营-越南005-VN002", "VN"), {5})
        self.assertEqual(service.extract_shop_numbers("运营-越南077-VN003 -母婴", "VN"), {77})

    def test_vietnam_china_seller_platform_is_excluded_without_changing_id_scope(self):
        cross = {"store_id": "205", "store_name": "仓发越南003", "platform_name": "Shopee-中国卖家中心"}
        old_id = {"store_id": "206", "store_name": "仓发印尼003", "platform_name": "Shopee-中国卖家中心"}
        result = service.select_stores({"store_scope": "all_selected", "countries": ["ID", "VN"]},
                                       [*self.catalog, cross, old_id])
        self.assertTrue(result["can_start"], result)
        self.assertNotIn("205", {s["store_id"] for s in result["stores"]})
        self.assertIn("206", {s["store_id"] for s in result["stores"]})
        self.assertEqual(result["excluded_count"], 1)
        self.assertIn("1 家", result["selection_notice"])
        for name in ("越南003", cross["store_name"]):
            found = service.match_stores([name], [cross], countries=["VN"])
            self.assertFalse(found["can_start"])
            self.assertIn("中国卖家中心", found["issues"][0]["error"])

    def create(self, countries=None, months=None):
        countries = countries or ["ID"]
        selected = service.match_stores([("印尼" if c == "ID" else "越南") + "005" for c in countries],
                                       self.catalog, countries=countries)
        return service.create_batch(self.root, "fixture", "2026-10", selected["stores"],
                                    countries=countries, months=months, store_scope="all_selected")

    def test_v5_migration_preserves_original_and_rejects_conflicting_country(self):
        path = self.create()
        old = json.loads(path.read_text("utf-8"))
        old["schema"] = service.V5_SCHEMA
        old.pop("countries")
        old["stores"][0].pop("country")
        service.write_json(path, old)
        raw = path.read_bytes()
        migrated = service.load_batch(path, "fixture")
        self.assertEqual(migrated["countries"], ["ID"])
        self.assertEqual(migrated["stores"][0]["country"], "ID")
        self.assertEqual(path.read_bytes(), raw)
        service.rebuild_finance_delivery(path, "fixture")
        self.assertEqual(path.with_name("manifest.v5.json").read_bytes(), raw)
        self.assertEqual(service.load_batch(path)["schema"], service.SCHEMA)
        for field in ("countries", "store"):
            broken = copy.deepcopy(old)
            if field == "countries":
                broken["countries"] = ["VN"]
            else:
                broken["stores"][0]["country"] = "VN"
            service.write_json(path, broken)
            with self.assertRaises(ValueError):
                service.load_batch(path)

    def test_v6_requires_explicit_consistent_country(self):
        path = self.create(["ID", "VN"])
        original = service.load_batch(path)
        for mutation in (lambda r: r.pop("countries"), lambda r: r["stores"][0].pop("country"),
                         lambda r: r["stores"][0].update(country="VN"),
                         lambda r: r["stores"][1].update(store_id=r["stores"][0]["store_id"])):
            record = copy.deepcopy(original)
            mutation(record)
            service.write_json(path, record)
            with self.assertRaises(ValueError):
                service.load_batch(path)

    def test_master_only_requires_explicit_vietnam_policy(self):
        files = [{"invoice_type": "income_report", "row_index": 0, "path": "income.xlsx"},
                 {"invoice_type": "master_invoice", "row_index": 1, "path": "master.pdf"}]
        policy = {"tax_invoice_policy": "not_applicable"}
        service._validate_completeness(files, 1, policy, "2026-10", "VN")
        for country, evidence in (("ID", policy), ("VN", {}), ("VN", {"tax_invoice_policy": "unknown"}),
                                  ("VN", {**policy, "unavailable_documents": [{"row_index": 1}]})):
            with self.subTest(country=country, evidence=evidence), self.assertRaises(ValueError):
                service._validate_completeness(files, 1, evidence, "2026-10", country)

    def test_mixed_batch_passes_country_and_keeps_originals_during_delivery(self):
        path = self.create(["ID", "VN"], ["2026-09", "2026-10"])
        observed = []
        def export(store, month, folder):
            observed.append((store["country"], month))
            files = [income_file(folder / "Income_Report", month)]
            types = ["master_invoice", "tax_invoice"] if store["country"] == "ID" else ["master_invoice"]
            for kind in types:
                files.append({**make_valid_pdf(folder / (kind + ".pdf")), "invoice_type": kind, "row_index": 1})
            return {"row_count": 1, "files": files,
                    "evidence": {"tax_invoice_policy": "not_applicable"} if store["country"] == "VN" else {}}
        gateway = FakeInvoiceGateway("fixture", {"101": export, "102": export})
        # Country-specific workbook semantics are covered by the gateway/income integration.
        # This test isolates routing through each month's country and the delivery boundary.
        with patch.object(service, "validate_income_xlsx", side_effect=lambda p, m, **kw: validate_income_xlsx(p, m)) as validate, \
                patch.object(service, "validate_pdf", side_effect=lambda p, **kw: validate_pdf(p)) as pdf_validate:
            result = service.run_batch(path, gateway)
        self.assertTrue(result["is_complete"], result)
        self.assertEqual(observed, [("ID", "2026-09"), ("ID", "2026-10"), ("VN", "2026-09"), ("VN", "2026-10")])
        self.assertTrue(any(c.kwargs.get("country") == "VN" for c in validate.call_args_list))
        self.assertTrue(any(c.kwargs.get("country") == "VN" for c in pdf_validate.call_args_list))
        self.assertEqual(result["delivery_status"], "complete")
        self.assertTrue(all(Path(p).is_file() for p in result["output_files"]))
        self.assertEqual(result["tax_invoice_count"], 2)

    def partial_batch(self):
        path = self.create()
        record = service.load_batch(path)
        folder = path.parent / "invoices" / "synthetic" / "2026-10" / "attempt_1"
        files = [income_file(folder / "Income_Report", "2026-10"),
                 {**make_valid_pdf(folder / "master.pdf"), "invoice_type": "master_invoice", "row_index": 1}]
        normalized = service._normalize_store_files(path.parent, folder, files, "2026-10")
        record["status"] = "incomplete"
        record["stores"][0].update(status="failed", attempts=1, error="Tax download failed", files=normalized,
                                   **service._file_counts(normalized))
        service.write_json(path, record)
        return path, record

    def test_local_delivery_allows_verified_partial_and_preserves_download_status(self):
        path, record = self.partial_batch()
        result = service.rebuild_finance_delivery(path, "fixture")
        after = service.load_batch(path)
        self.assertEqual(after["status"], record["status"])
        self.assertEqual(after["stores"][0]["files"], record["stores"][0]["files"])
        self.assertEqual(after["stores"][0]["attempts"], 1)
        self.assertEqual(result["delivery_status"], "complete")
        self.assertEqual(len(self.builder.call_args.args[1]["stores"][0]["files"]), 2)
        self.assertTrue(result["can_build_delivery"])
        with self.assertRaisesRegex(ValueError, "账号"):
            service.rebuild_finance_delivery(path, "other-profile")

    def test_invalid_original_is_excluded_but_error_cannot_be_hidden_by_builder(self):
        path, record = self.partial_batch()
        pdf = path.parent / record["stores"][0]["files"][1]["path"]
        pdf.write_bytes(b"<html>expired</html>")
        result = service.rebuild_finance_delivery(path, "fixture")
        self.assertEqual(len(self.builder.call_args.args[1]["stores"][0]["files"]), 1)
        self.assertEqual(result["delivery_status"], "partial")
        self.assertEqual(result["stores"][0]["delivery_status"], "failed")
        self.assertIn("master.pdf", result["stores"][0]["delivery_error"])
        self.assertEqual(service.load_batch(path)["stores"][0]["files"], record["stores"][0]["files"])

    def test_builder_failure_is_separate_from_download_state_and_lock_protects_writes(self):
        path, record = self.partial_batch()
        self.builder.side_effect = OSError("copy denied")
        result = service.rebuild_finance_delivery(path, "fixture")
        self.assertEqual(result["delivery_status"], "failed")
        self.assertIn("copy denied", result["delivery_error"])
        self.assertEqual(service.load_batch(path)["stores"][0]["status"], "failed")
        with service.batch_lock(path), self.assertRaises(ValueError):
            service.rebuild_finance_delivery(path, "fixture")

    def bundle_item(self, folder, month="2026-10"):
        main = income_file(folder / "Income_Report", month)
        main_path = Path(main["path"])
        xi_path = main_path.with_name("shopee_xi_" + main_path.name)
        xi_path.write_bytes(main_path.read_bytes())
        components = []
        for label, p in (("main", main_path), ("shopee_xi", xi_path)):
            components.append({"component": label, "path": str(p), "filename": p.name,
                               "size": p.stat().st_size, "sha256": hashlib.sha256(p.read_bytes()).hexdigest(),
                               "month": month, "period_start": main["period_start"],
                               "period_end": main["period_end"], "currency": main["currency"]})
        archive = folder / "Income_Report" / "source.zip"
        with zipfile.ZipFile(archive, "w") as z:
            for item in components:
                z.write(item["path"], item["filename"])
        return {**main, "income_components": components,
                "source_archive": {"path": str(archive), "filename": archive.name,
                                   "size": archive.stat().st_size, "sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
                                   "members": [c["filename"] for c in components]},
                "income_delivery_mode": "pending"}

    def validate_bundle_stub(self, entry, month, country, root):
        # The adapter's separate integration tests cover workbook/ZIP business
        # validation. Here a strict byte verifier catches any batch path that
        # accidentally drops or bypasses the additional source documents.
        self.assertEqual(country, "VN")
        result = copy.deepcopy(entry)
        for doc in [result, *result["income_components"], result["source_archive"]]:
            raw = Path(doc["path"])
            p = raw if raw.is_absolute() else root / raw
            digest = hashlib.sha256(p.read_bytes()).hexdigest()
            if digest != doc["sha256"] or p.stat().st_size != doc["size"]:
                raise ValueError("income bundle source SHA-256 mismatch")
            doc["path"] = str(p.resolve())
        return {**result, **validate_income_xlsx(result["path"], month)}

    def test_income_bundle_normalization_preserves_all_sources_and_public_paths(self):
        path = self.create(["VN"])
        folder = path.parent / "invoices" / "vn" / "2026-10" / "attempt_1"
        item = self.bundle_item(folder)
        with patch.object(income_module, "validate_income_bundle", create=True, side_effect=self.validate_bundle_stub) as validator:
            files = service._normalize_store_files(path.parent, folder, [item], "2026-10", "VN")
        validator.assert_called_once()
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0]["income_delivery_mode"], "merged_workbook")
        self.assertEqual({c["component"] for c in files[0]["income_components"]}, {"main", "shopee_xi"})
        for nested in [*files[0]["income_components"], files[0]["source_archive"]]:
            self.assertFalse(Path(nested["path"]).is_absolute())
            self.assertTrue((path.parent / nested["path"]).is_file())
        record = service.load_batch(path)
        record["stores"][0].update(files=files, status="success", row_count=0,
                                   evidence={"empty_text": "No receipt found", "tax_invoice_policy": "not_applicable"},
                                   **service._file_counts(files))
        record["status"] = "complete"
        service.write_json(path, record)
        result = service.public_result(path)
        self.assertEqual(result["income_report_count"], 1)
        self.assertEqual(len(result["output_files"]), 3)
        self.assertTrue(all(Path(p).is_absolute() for p in result["output_files"]))
        self.assertFalse(Path(service.load_batch(path)["stores"][0]["files"][0]["income_components"][0]["path"]).is_absolute())

    def test_bundle_restore_and_delivery_reverify_xi_and_archive(self):
        path = self.create(["VN"])
        folder = path.parent / "invoices" / "vn" / "2026-10" / "attempt_1"
        item = self.bundle_item(folder)
        with patch.object(income_module, "validate_income_bundle", create=True, side_effect=self.validate_bundle_stub) as validator:
            files = service._normalize_store_files(path.parent, folder, [item], "2026-10", "VN")
            record = service.load_batch(path)
            store = record["stores"][0]
            store.update(files=files, status="success", row_count=0,
                         evidence={"empty_text": "No receipt found", "tax_invoice_policy": "not_applicable"},
                         **service._file_counts(files))
            record["status"] = "complete"
            service.write_json(path, record)
            service._verify_saved_store_files(path.parent, store, "2026-10")
            xi = Path(item["income_components"][1]["path"])
            xi.write_bytes(b"tampered xi")
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                service._verify_saved_store_files(path.parent, store, "2026-10")
            result = service.rebuild_finance_delivery(path, "fixture")
        self.assertGreaterEqual(validator.call_count, 4)
        self.assertEqual(self.builder.call_args.args[1]["stores"][0]["files"], [])
        self.assertEqual(result["delivery_status"], "failed")
        self.assertEqual(service.load_batch(path)["stores"][0]["status"], "success")
        self.assertEqual(len(service.load_batch(path)["stores"][0]["files"][0]["income_components"]), 2)

    def test_bundle_nested_paths_never_escape_current_attempt_or_manifest(self):
        path = self.create(["VN"])
        folder = path.parent / "invoices" / "vn" / "2026-10" / "attempt_1"
        item = self.bundle_item(folder)
        outsider = self.root / "outside.xlsx"
        outsider.write_bytes(b"outside")
        bad = copy.deepcopy(item)
        bad["income_components"][1]["path"] = str(outsider)
        with patch.object(income_module, "validate_income_bundle", create=True) as validator:
            with self.assertRaisesRegex(ValueError, "本次尝试"):
                service._normalize_store_files(path.parent, folder, [bad], "2026-10", "VN")
            validator.assert_not_called()
        with patch.object(income_module, "validate_income_bundle", create=True, side_effect=self.validate_bundle_stub):
            files = service._normalize_store_files(path.parent, folder, [item], "2026-10", "VN")
        for field in ("income_components", "source_archive"):
            record = service.load_batch(path)
            record["stores"][0]["files"] = copy.deepcopy(files)
            target = record["stores"][0]["files"][0][field]
            target = target[1] if isinstance(target, list) else target
            target["path"] = str(outsider)
            service.write_json(path, record)
            with self.assertRaisesRegex(ValueError, "超出"):
                service.load_batch(path)
            # Restore the unmodified record for the next mutation.
            record["stores"][0]["files"] = files
            service.write_json(path, record)

    def test_bundle_validator_cannot_silently_return_only_main(self):
        path = self.create(["VN"])
        folder = path.parent / "invoices" / "vn" / "2026-10" / "attempt_1"
        item = self.bundle_item(folder)
        with patch.object(income_module, "validate_income_bundle", create=True,
                          return_value=validate_income_xlsx(item["path"], "2026-10")):
            with self.assertRaisesRegex(ValueError, "退化为仅主报表"):
                service._normalize_store_files(path.parent, folder, [item], "2026-10", "VN")

    def test_unsupported_bundle_mode_is_pending_and_never_passes_only_main_to_writer(self):
        path = self.create(["VN"])
        folder = path.parent / "invoices" / "vn" / "2026-10" / "attempt_1"
        item = self.bundle_item(folder)
        pdf = {**make_valid_pdf(folder / "master.pdf"), "invoice_type": "master_invoice", "row_index": 1}
        for mode in ("one_workbook", "unsupported"):
            with self.subTest(mode=mode), patch.object(income_module, "validate_income_bundle", create=True,
                                                      side_effect=self.validate_bundle_stub), \
                    patch.object(service, "validate_pdf", side_effect=lambda p, **kw: validate_pdf(p)):
                source = copy.deepcopy(item)
                if mode is None:
                    source.pop("income_delivery_mode", None)
                else:
                    source["income_delivery_mode"] = mode
                files = service._normalize_store_files(path.parent, folder, [source, pdf], "2026-10", "VN")
                files[0]["income_delivery_mode"] = mode
                record = service.load_batch(path)
                record["stores"][0].update(files=files, status="success", row_count=1,
                                           evidence={"tax_invoice_policy": "not_applicable"},
                                           **service._file_counts(files))
                record["status"] = "complete"
                service.write_json(path, record)
                result = service.rebuild_finance_delivery(path, "fixture")
                supplied = self.builder.call_args.args[1]["stores"][0]["files"]
                self.assertEqual([f["invoice_type"] for f in supplied], ["master_invoice"])
                self.assertEqual(result["delivery_status"], "pending")
                self.assertEqual(result["stores"][0]["delivery_status"], "pending")
                self.assertIn("两套", result["delivery_error"])
                self.assertEqual(result["status"], "complete")
                self.assertEqual(len(service.load_batch(path)["stores"][0]["files"][0]["income_components"]), 2)

    def test_approved_bundle_mode_is_passed_intact_to_finance_writer(self):
        path = self.create(["VN"])
        folder = path.parent / "invoices" / "vn" / "2026-10" / "attempt_1"
        item = self.bundle_item(folder)
        with patch.object(income_module, "validate_income_bundle", create=True, side_effect=self.validate_bundle_stub):
            files = service._normalize_store_files(path.parent, folder, [item], "2026-10", "VN")
            record = service.load_batch(path)
            record["stores"][0].update(files=files, status="success", row_count=0,
                                       evidence={"empty_text": "No receipt found", "tax_invoice_policy": "not_applicable"},
                                       **service._file_counts(files))
            record["status"] = "complete"
            service.write_json(path, record)
            result = service.rebuild_finance_delivery(path, "fixture")
        passed = self.builder.call_args.args[1]["stores"][0]["files"][0]
        self.assertEqual(passed["income_delivery_mode"], "merged_workbook")
        self.assertEqual(len(passed["income_components"]), 2)
        self.assertIn("source_archive", passed)
        self.assertEqual(result["delivery_status"], "complete")
