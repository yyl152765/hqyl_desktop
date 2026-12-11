from __future__ import annotations

import calendar
import copy
import csv
import hashlib
import io
import json
import os
import shutil
import subprocess
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from openpyxl import Workbook, load_workbook

from backend.services import shopee_monthly_delivery as service
from backend.services.shopee_id_income_report import NO_DOWNLOAD_DATA_NOTICE
from backend.services import shopee_id_income_report as income_module
from backend.services import shopee_id_monthly_invoice as batch_service
from backend.services.shopee_monthly_paths import io_path


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _bounds(month: str) -> tuple[str, str, str, str]:
    year, number = (int(part) for part in month.split("-"))
    last = calendar.monthrange(year, number)[1]
    return (
        f"{year:04d}-{number:02d}-01",
        f"{year:04d}-{number:02d}-{last:02d}",
        f"{year:04d}{number:02d}01",
        f"{year:04d}{number:02d}{last:02d}",
    )


def absence(month="2026-10"):
    _, _, start, end = _bounds(month)
    return {"month": month, "date_range": start + end, "history_checked": True,
            "reason": "export_no_data", "export_notice": NO_DOWNLOAD_DATA_NOTICE,
            "transaction_row_count": 0, "transaction_empty_text": "No data"}


class FakeBatch:
    """Synthetic manifest and original files; never real account data."""

    def __init__(self, root: Path) -> None:
        self.root = root
        (self.root / "invoices").mkdir(parents=True, exist_ok=True)
        self.stores: list[dict] = []

    def relative(self, path: Path) -> str:
        return path.relative_to(self.root).as_posix()

    def add_store(
        self,
        store_id: str,
        month: str,
        *,
        country: str = "ID",
        store_name: str | None = None,
        requested_name: str | None = None,
        finance_store_name: str | None = None,
        status: str = "success",
        rows: list[dict] | None = None,
        incomes: list[bytes] | None = None,
        invoices: list[dict] | None = None,
        evidence: dict | None = None,
        row_count: int | None = None,
        include_country: bool = True,
    ) -> dict:
        rows = rows or []
        if incomes is None:
            incomes = [f"income:{store_id}:{month}".encode("utf-8")]
        invoices = invoices or []
        base = self.root / "invoices" / store_id / month / "attempt_1"
        files: list[dict] = []
        start_iso, end_iso, start_ymd, end_ymd = _bounds(month)

        for index, data in enumerate(incomes, 1):
            filename = f"Income.released.{country.lower()}.{start_ymd}_{end_ymd}.xlsx"
            path = base / "Income_Report" / (filename if index == 1 else f"{index}_{filename}")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            files.append({
                "row_index": 0,
                "description": f"Income Report ({start_iso} to {end_iso})",
                "amount": "",
                "date": month,
                "invoice_type": "income_report",
                "invoice_label": "Income Report",
                "filename": path.name,
                "path": self.relative(path),
                "size": len(data),
                "sha256": _sha(data),
                "period_start": start_iso,
                "period_end": end_iso,
                "currency": "Rp",
                "report_source": "history",
            })

        for index, item in enumerate(invoices, 1):
            invoice_type = item.get("invoice_type", "master_invoice")
            row_index = int(item.get("row_index", 1))
            folder = "Master_Invoice" if invoice_type == "master_invoice" else "Tax_Invoice"
            data = item.get("data", f"{invoice_type}:{store_id}:{row_index}:{index}".encode("utf-8"))
            filename = item.get("filename") or f"{invoice_type}-{row_index:02d}-{index}.pdf"
            path = base / folder / f"row_{row_index:02d}" / filename
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            entry = {
                "row_index": row_index,
                "description": item.get("description", "Shopee invoices"),
                "amount": item.get("amount", "Rp 100.000"),
                "date": item.get("date", "October 2026"),
                "invoice_type": invoice_type,
                "invoice_label": item.get("invoice_label", "Master Invoice"),
                "filename": path.name,
                "path": self.relative(path),
                "size": len(data),
                "sha256": _sha(data),
            }
            for key in ("invoice_no", "invoice_number", "tax_invoice_no"):
                if key in item:
                    entry[key] = item[key]
            files.append(entry)

        store = {
            "store_id": store_id,
            "month": month,
            "store_name": store_name or f"运营-{country}店铺{store_id}",
            "requested_name": requested_name or (store_name or f"运营-{country}店铺{store_id}"),
            "platform_name": "Shopee",
            "status": status,
            "attempts": 1,
            "row_count": len(rows) if row_count is None else row_count,
            "file_count": len(files),
            "income_report_count": len(incomes),
            "master_invoice_count": sum(f["invoice_type"] == "master_invoice" for f in files),
            "tax_invoice_count": sum(f["invoice_type"] == "tax_invoice" for f in files),
            "files": files,
            "rows": rows,
            "evidence": evidence or {},
            "error": "",
        }
        if include_country:
            store["country"] = country
        if finance_store_name is not None:
            store["finance_store_name"] = finance_store_name
        self.stores.append(store)
        return store

    def save(self) -> Path:
        months = sorted({store["month"] for store in self.stores})
        record = {
            "schema": "shopee_id_monthly_invoice_v5",
            "run_id": "run-fixture",
            "month": months[0] if months else "2026-10",
            "months": months,
            "status": "complete",
            "stores": self.stores,
        }
        path = self.root / "manifest.json"
        path.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
        return path

    def record(self) -> dict:
        months = sorted({store["month"] for store in self.stores})
        return {
            "schema": "shopee_id_monthly_invoice_v5",
            "run_id": "run-fixture",
            "month": months[0] if months else "2026-10",
            "months": months,
            "status": "complete",
            "stores": self.stores,
        }


class ShopeeMonthlyDeliveryTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def rows(self, *descriptions: str, month: str = "October 2026") -> list[dict]:
        return [
            {"row_index": index, "description": description, "amount": "Rp 100.000", "date": month}
            for index, description in enumerate(descriptions, 1)
        ]

    def invoices(self, *descriptions: str, month: str = "October 2026") -> list[dict]:
        output: list[dict] = []
        for index, description in enumerate(descriptions, 1):
            output.append({"invoice_type": "master_invoice", "row_index": index,
                           "description": description, "date": month, "invoice_label": "Master Invoice"})
            output.append({"invoice_type": "tax_invoice", "row_index": index,
                           "description": description, "date": month, "invoice_label": "Tax Invoice"})
        return output

    def read_csv(self) -> list[list[str]]:
        raw = (self.root / "财务交付" / "下载清单.csv").read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"), "CSV must use UTF-8 BOM")
        return list(csv.reader(io.StringIO(raw.decode("utf-8-sig"))))

    def test_full_delivery_multi_country_and_multi_month(self) -> None:
        batch = FakeBatch(self.root)
        batch.add_store(
            "id-1", "2026-10", country="ID", store_name="运营甲-SP印尼046-本土",
            rows=self.rows("Affiliate M.S.", "Shopee invoices"),
            invoices=self.invoices("Affiliate M.S.", "Shopee invoices"),
        )
        batch.add_store(
            "id-2", "2026-10", country="ID", store_name="运营乙-SP印尼047",
            rows=self.rows("SVS invoices", month="October 2026"),
            invoices=[{"invoice_type": "master_invoice", "row_index": 1,
                       "description": "SVS invoices", "date": "October 2026"},
                      {"invoice_type": "tax_invoice", "row_index": 1,
                       "description": "SVS invoices", "date": "October 2026"}],
        )
        batch.add_store(
            "vn-1", "2026-09", country="VN", store_name="运营丙-越南012-本土",
            rows=self.rows("广告费", month="September 2026"),
            invoices=[{"invoice_type": "master_invoice", "row_index": 1,
                       "description": "广告费", "date": "September 2026"},
                      {"invoice_type": "tax_invoice", "row_index": 1,
                       "description": "广告费", "date": "September 2026"}],
        )
        manifest = batch.save()
        result = service.build_finance_delivery(manifest, batch.record())

        self.assertEqual(result["delivery_status"], "complete", result["delivery_error"])
        self.assertEqual(len(result["stores"]), 3)
        paths = {entry["relative_path"] for entry in result["delivery_files"]}
        self.assertIn("2026-10/印尼/月度账单/印尼046.xlsx", paths)
        self.assertIn("2026-10/印尼/月度账单/印尼047.xlsx", paths)
        self.assertIn("2026-09/越南/月度账单/越南012.xlsx", paths)
        self.assertIn("2026-10/印尼/费用账单/印尼046-（Affiliate M.S.）.pdf", paths)
        self.assertIn("2026-10/印尼/税务发票/印尼046-（Affiliate M.S.）-Tax Invoice.pdf", paths)
        self.assertIn("2026-09/越南/费用账单/越南012-（广告费）.pdf", paths)

        for entry in result["delivery_files"]:
            delivered = Path(entry["path"])
            self.assertTrue(delivered.is_file())
            source = self.root / entry["source_relative_path"]
            self.assertEqual(delivered.read_bytes(), source.read_bytes())
            self.assertEqual(service._sha256_file(delivered), (entry["sha256"], entry["size"]))
        for store in result["stores"]:
            self.assertEqual(store["delivery_status"], "complete")
            self.assertIn("delivery_dir", store)
            self.assertIn("delivery_files", store)
            self.assertIn("delivery_error", store)
            self.assertIn(store["country"], {"ID", "VN"})

        csv_rows = self.read_csv()
        self.assertEqual(tuple(csv_rows[0]), service.CSV_HEADERS)
        statuses = {row[5] for row in csv_rows[1:]}
        self.assertIn(service.STATUS_SUCCESS, statuses)
        self.assertEqual((self.root / "财务交付" / "下载清单.csv").read_bytes()[:3], b"\xef\xbb\xbf")

    def test_rebuild_is_idempotent_and_csv_is_stable(self) -> None:
        batch = FakeBatch(self.root)
        batch.add_store(
            "id-1", "2026-10", store_name="运营甲-SP印尼046",
            rows=self.rows("Shopee invoices"),
            invoices=self.invoices("Shopee invoices"),
        )
        manifest = batch.save()
        first = service.build_finance_delivery(manifest, batch.record())
        self.assertEqual(first["delivery_status"], "complete")
        first_paths = sorted(entry["relative_path"] for entry in first["delivery_files"])
        first_csv = (self.root / "财务交付" / "下载清单.csv").read_bytes()

        record = batch.record()
        record["finance_delivery"] = first
        second = service.build_finance_delivery(manifest, record)

        self.assertEqual(second["delivery_status"], "complete")
        self.assertEqual(sorted(entry["relative_path"] for entry in second["delivery_files"]), first_paths)
        self.assertEqual(len(second["delivery_files"]), len(first["delivery_files"]))
        self.assertEqual((self.root / "财务交付" / "下载清单.csv").read_bytes(), first_csv)
        self.assertTrue(all(entry["status"] in {"reused", "delivered"} for entry in second["delivery_files"]))

    def test_conflict_keeps_old_copy_and_reports_failure(self) -> None:
        batch = FakeBatch(self.root)
        store = batch.add_store(
            "id-1", "2026-10", store_name="运营甲-SP印尼046",
            rows=self.rows("Shopee invoices"),
            invoices=self.invoices("Shopee invoices"),
        )
        manifest = batch.save()
        first = service.build_finance_delivery(manifest, batch.record())
        master = next(entry for entry in first["delivery_files"]
                      if entry["invoice_type"] == "master_invoice")
        old_bytes = Path(master["path"]).read_bytes()

        source = self.root / store["files"][1]["path"]
        source.write_bytes(b"%PDF-1.7\nchanged identical identity\n%%EOF\n")
        store["files"][1]["sha256"] = _sha(source.read_bytes())
        store["files"][1]["size"] = source.stat().st_size

        record = batch.record()
        record["finance_delivery"] = first
        second = service.build_finance_delivery(manifest, record)

        self.assertEqual(Path(master["path"]).read_bytes(), old_bytes)
        self.assertEqual(second["delivery_status"], "partial")
        conflicted = next(entry for entry in second["delivery_files"] if entry["conflict"])
        self.assertEqual(conflicted["relative_path"], master["relative_path"])
        self.assertEqual(conflicted["sha256"], _sha(old_bytes))
        failed_rows = [row for row in self.read_csv()[1:] if row[5] == service.STATUS_FAILED]
        self.assertTrue(any("不同内容" in row[6] for row in failed_rows), failed_rows)

    def test_multiple_same_fee_invoices_are_stable_and_not_deduplicated(self) -> None:
        batch = FakeBatch(self.root)
        rows = [
            {"row_index": 1, "description": "SVS invoices", "amount": "Rp 1", "date": "October 2026"},
            {"row_index": 2, "description": "SVS invoices", "amount": "Rp 1", "date": "October 2026"},
        ]
        invoices = [
            {"invoice_type": "master_invoice", "row_index": 1, "description": "SVS invoices",
             "date": "October 2026", "invoice_no": "MASTER-1", "data": b"%PDF-1.7\nsame-bytes\n%%EOF\n"},
            {"invoice_type": "master_invoice", "row_index": 2, "description": "SVS invoices",
             "date": "October 2026", "invoice_no": "MASTER-2", "data": b"%PDF-1.7\nsame-bytes\n%%EOF\n"},
        ]
        batch.add_store("id-1", "2026-10", store_name="运营甲-SP印尼046",
                        rows=rows, invoices=invoices)
        manifest = batch.save()
        first = service.build_finance_delivery(manifest, batch.record())
        masters = [entry for entry in first["delivery_files"] if entry["invoice_type"] == "master_invoice"]
        self.assertEqual(len(masters), 2)
        self.assertEqual(len({entry["relative_path"] for entry in masters}), 2)
        for entry in masters:
            self.assertTrue(entry["relative_path"].endswith(".pdf"))
            self.assertIn("SVS invoices", entry["relative_path"])

        record = batch.record()
        record["finance_delivery"] = first
        second = service.build_finance_delivery(manifest, record)
        second_masters = sorted(entry["relative_path"] for entry in second["delivery_files"]
                                if entry["invoice_type"] == "master_invoice")
        self.assertEqual(second_masters, sorted(entry["relative_path"] for entry in masters))

    def test_sanitize_collision_is_disambiguated(self) -> None:
        batch = FakeBatch(self.root)
        rows = [
            {"row_index": 1, "description": "A/B", "amount": "Rp 1", "date": "October 2026"},
            {"row_index": 2, "description": "A:B", "amount": "Rp 1", "date": "October 2026"},
        ]
        invoices = [
            {"invoice_type": "master_invoice", "row_index": 1, "description": "A/B", "date": "October 2026"},
            {"invoice_type": "master_invoice", "row_index": 2, "description": "A:B", "date": "October 2026"},
        ]
        batch.add_store("id-1", "2026-10", store_name="运营甲-SP印尼046",
                        rows=rows, invoices=invoices)
        manifest = batch.save()
        result = service.build_finance_delivery(manifest, batch.record())
        masters = [entry for entry in result["delivery_files"] if entry["invoice_type"] == "master_invoice"]
        self.assertEqual(len(masters), 2)
        self.assertEqual(len({entry["relative_path"] for entry in masters}), 2)
        for entry in masters:
            self.assertIn("A_B", entry["relative_path"])
            self.assertTrue(Path(entry["path"]).is_file())

    def test_source_hash_corruption_fails_only_that_store(self) -> None:
        batch = FakeBatch(self.root)
        bad = batch.add_store("id-1", "2026-10", store_name="运营甲-SP印尼046",
                              rows=self.rows("Shopee invoices"), invoices=self.invoices("Shopee invoices"))
        batch.add_store("id-2", "2026-10", store_name="运营乙-SP印尼047",
                        rows=self.rows("Shopee invoices"), invoices=self.invoices("Shopee invoices"))
        manifest = batch.save()
        source = self.root / bad["files"][1]["path"]
        source.write_bytes(b"%PDF-1.7\ntampered\n%%EOF\n")

        result = service.build_finance_delivery(manifest, batch.record())
        self.assertEqual(result["delivery_status"], "partial")
        first, second = result["stores"]
        self.assertEqual(first["delivery_status"], "partial")
        self.assertIn("SHA-256", first["delivery_error"])
        self.assertEqual(second["delivery_status"], "complete")
        self.assertTrue(any("SHA-256" in row[6] for row in self.read_csv()[1:] if row[5] == service.STATUS_FAILED))
        corrupted = self.root / bad["files"][1]["path"]
        self.assertNotIn(
            corrupted.relative_to(self.root).as_posix(),
            {entry["source_relative_path"] for entry in result["delivery_files"]},
        )

    def test_source_path_escape_is_rejected(self) -> None:
        batch = FakeBatch(self.root)
        store = batch.add_store("id-1", "2026-10", store_name="运营甲-SP印尼046",
                                rows=self.rows("Shopee invoices"), incomes=[], invoices=[])
        outside = self.root.parent / f"escaped-original-{self.root.name}.pdf"
        outside.write_bytes(b"%PDF-1.7\nescape\n%%EOF\n")
        self.addCleanup(lambda: outside.unlink(missing_ok=True))
        store["files"].append({
            "row_index": 1,
            "description": "Escaped",
            "date": "October 2026",
            "invoice_type": "master_invoice",
            "invoice_label": "Master Invoice",
            "filename": "escaped.pdf",
            "path": "../escaped-original.pdf",
            "size": outside.stat().st_size,
            "sha256": _sha(outside.read_bytes()),
        })
        manifest = batch.save()
        result = service.build_finance_delivery(manifest, batch.record())
        self.assertEqual(result["delivery_status"], "failed")
        self.assertIn("invoices", result["stores"][0]["delivery_error"])
        self.assertFalse(any((self.root / "财务交付" / "2026-10").rglob("escaped*")))

    def test_source_symlink_escape_is_rejected_when_supported(self) -> None:
        batch = FakeBatch(self.root)
        store = batch.add_store("id-1", "2026-10", store_name="运营甲-SP印尼046",
                                rows=self.rows("Shopee invoices"), invoices=[])
        outside = self.root.parent / "symlink-target.pdf"
        outside.write_bytes(b"%PDF-1.7\nsymlink\n%%EOF\n")
        self.addCleanup(lambda: outside.unlink(missing_ok=True))
        link = self.root / "invoices" / "link.pdf"
        try:
            os.symlink(outside, link)
        except (OSError, NotImplementedError):
            self.skipTest("symlink not permitted on this host")
        store["files"].append({
            "row_index": 1, "description": "Symlink", "date": "October 2026",
            "invoice_type": "master_invoice", "invoice_label": "Master Invoice",
            "filename": "link.pdf", "path": "invoices/link.pdf",
            "size": outside.stat().st_size, "sha256": _sha(outside.read_bytes()),
        })
        manifest = batch.save()
        result = service.build_finance_delivery(manifest, batch.record())
        self.assertIn("invoices", result["stores"][0]["delivery_error"])
        self.assertFalse(any((self.root / "财务交付").rglob("link.pdf")))

    def test_csv_formula_injection_is_neutralized(self) -> None:
        batch = FakeBatch(self.root)
        batch.add_store(
            "id-1", "2026-10", store_name="运营甲-SP印尼046",
            rows=self.rows('=HYPERLINK("http://example.invalid")'),
            invoices=[{
                "invoice_type": "master_invoice", "row_index": 1,
                "description": '=HYPERLINK("http://example.invalid")', "date": "October 2026",
            }],
        )
        manifest = batch.save()
        service.build_finance_delivery(manifest, batch.record())
        rows = self.read_csv()
        injected = [row for row in rows[1:] if "HYPERLINK" in row[3]]
        self.assertTrue(injected)
        for row in injected:
            self.assertFalse(row[3].startswith("="))
            self.assertTrue(row[3].startswith("'="))

    def test_unavailable_tax_is_partial_and_reported(self) -> None:
        batch = FakeBatch(self.root)
        batch.add_store(
            "id-1", "2026-10", store_name="运营甲-SP印尼046", status="unavailable",
            rows=self.rows("Shopee invoices"),
            invoices=[{"invoice_type": "master_invoice", "row_index": 1,
                       "description": "Shopee invoices", "date": "October 2026"}],
            evidence={"unavailable_documents": [{
                "row_index": 1, "invoice_type": "tax_invoice", "reason": "not_provided",
                "observed_actions": ["Master Invoice"],
            }]},
        )
        manifest = batch.save()
        result = service.build_finance_delivery(manifest, batch.record())
        self.assertEqual(result["delivery_status"], "partial")
        self.assertNotEqual(result["delivery_status"], "complete")
        self.assertEqual(result["stores"][0]["delivery_status"], "partial")
        pending = [row for row in self.read_csv()[1:] if row[5] == service.STATUS_PENDING]
        self.assertTrue(any("平台未提供 Tax Invoice" in row[6] for row in pending), pending)

    def test_empty_month_generates_no_fake_file(self) -> None:
        batch = FakeBatch(self.root)
        batch.add_store(
            "id-1", "2026-10", store_name="运营甲-SP印尼046", status="empty_month",
            rows=[], incomes=[], invoices=[],
            evidence={"empty_text": "No receipt found", "selected_month": "October 2026", "income_no_data": absence()},
        )
        manifest = batch.save()
        result = service.build_finance_delivery(manifest, batch.record())
        self.assertEqual(result["delivery_status"], "complete")
        self.assertEqual(result["delivery_files"], [])
        self.assertFalse(any((self.root / "财务交付").rglob("*.xlsx")))
        self.assertFalse(any((self.root / "财务交付").rglob("*.pdf")))
        self.assertTrue(any(row[5] == service.STATUS_EMPTY for row in self.read_csv()[1:]))

    def test_income_zero_without_evidence_is_not_faked(self) -> None:
        batch = FakeBatch(self.root)
        batch.add_store(
            "id-1", "2026-10", store_name="运营甲-SP印尼046",
            rows=[], incomes=[], invoices=[], evidence={}, row_count=0,
        )
        manifest = batch.save()
        result = service.build_finance_delivery(manifest, batch.record())
        self.assertNotEqual(result["delivery_status"], "complete")
        self.assertFalse(any((self.root / "财务交付").rglob("*.xlsx")))
        self.assertTrue(any(row[5] == service.STATUS_PENDING for row in self.read_csv()[1:]))

    def test_missing_shorthand_fails_only_that_store(self) -> None:
        batch = FakeBatch(self.root)
        batch.add_store("id-1", "2026-10", store_name="测试品牌店",
                        rows=self.rows("Shopee invoices"), invoices=self.invoices("Shopee invoices"))
        batch.add_store("id-2", "2026-10", store_name="运营乙-SP印尼047",
                        rows=self.rows("Shopee invoices"), invoices=self.invoices("Shopee invoices"))
        manifest = batch.save()
        result = service.build_finance_delivery(manifest, batch.record())
        self.assertEqual(result["delivery_status"], "partial")
        self.assertEqual(result["stores"][0]["delivery_status"], "failed")
        self.assertIn("店号", result["stores"][0]["delivery_error"])
        self.assertEqual(result["stores"][1]["delivery_status"], "complete")

    def test_same_shorthand_across_different_ids_conflicts(self) -> None:
        batch = FakeBatch(self.root)
        batch.add_store("id-1", "2026-10", store_name="运营甲-SP印尼046",
                        rows=self.rows("Shopee invoices"), invoices=self.invoices("Shopee invoices"))
        batch.add_store("id-2", "2026-11", store_name="运营乙-SP印尼046",
                        rows=self.rows("Shopee invoices", month="November 2026"),
                        invoices=[{"invoice_type": "master_invoice", "row_index": 1,
                                   "description": "Shopee invoices", "date": "November 2026"}])
        manifest = batch.save()
        result = service.build_finance_delivery(manifest, batch.record())
        self.assertEqual(result["delivery_status"], "failed")
        self.assertTrue(all(store["delivery_status"] == "failed" for store in result["stores"]))
        self.assertTrue(all("简称冲突" in store["delivery_error"] for store in result["stores"]))
        self.assertEqual(result["delivery_files"], [])

    def test_validated_finance_store_name_overrides_name_parsing(self) -> None:
        batch = FakeBatch(self.root)
        batch.add_store(
            "id-1", "2026-10", store_name="测试品牌店", finance_store_name="印尼046",
            rows=self.rows("Shopee invoices"), invoices=self.invoices("Shopee invoices"),
        )
        manifest = batch.save()
        result = service.build_finance_delivery(manifest, batch.record())
        self.assertEqual(result["delivery_status"], "complete")
        self.assertIn(
            "2026-10/印尼/月度账单/印尼046.xlsx",
            {entry["relative_path"] for entry in result["delivery_files"]},
        )

    def test_invalid_country_and_chinese_folder_rules(self) -> None:
        batch = FakeBatch(self.root)
        batch.add_store("id-1", "2026-10", country="TH", store_name="运营甲-SP泰国046",
                        rows=self.rows("Shopee invoices"), invoices=[])
        manifest = batch.save()
        result = service.build_finance_delivery(manifest, batch.record())
        self.assertEqual(result["delivery_status"], "failed")
        self.assertIn("仅支持 ID 或 VN", result["stores"][0]["delivery_error"])
        self.assertEqual(result["delivery_files"], [])

    def test_unknown_invoice_type_is_rejected(self) -> None:
        batch = FakeBatch(self.root)
        store = batch.add_store(
            "id-1", "2026-10", store_name="运营甲-SP印尼046",
            rows=self.rows("Shopee invoices"), invoices=self.invoices("Shopee invoices"),
        )
        store["files"].append({
            "row_index": 1, "description": "Itemised", "date": "October 2026",
            "invoice_type": "itemised_billing", "invoice_label": "Itemised Billing",
            "filename": "itemised.xlsx", "path": store["files"][0]["path"],
            "size": 1, "sha256": "0" * 64,
        })
        manifest = batch.save()
        result = service.build_finance_delivery(manifest, batch.record())
        self.assertEqual(result["delivery_status"], "partial")
        self.assertIn("未知文件类型", result["stores"][0]["delivery_error"])
        self.assertFalse(any("itemised" in entry["relative_path"].casefold()
                             for entry in result["delivery_files"]))

    def test_month_metadata_mismatch_is_rejected(self) -> None:
        batch = FakeBatch(self.root)
        store = batch.add_store(
            "id-1", "2026-10", store_name="运营甲-SP印尼046",
            rows=self.rows("Shopee invoices"),
            invoices=[{"invoice_type": "master_invoice", "row_index": 1,
                       "description": "Shopee invoices", "date": "September 2026"}],
        )
        manifest = batch.save()
        result = service.build_finance_delivery(manifest, batch.record())
        self.assertNotEqual(result["delivery_status"], "complete")
        self.assertIn("期望月份", result["stores"][0]["delivery_error"])
        self.assertFalse(any(entry["relative_path"].endswith(".pdf") for entry in result["delivery_files"]))

    def test_income_period_mismatch_is_rejected(self) -> None:
        batch = FakeBatch(self.root)
        store = batch.add_store("id-1", "2026-10", store_name="运营甲-SP印尼046",
                                rows=[], invoices=[], evidence={})
        store["files"][0]["period_start"] = "2026-09-01"
        store["files"][0]["period_end"] = "2026-09-30"
        manifest = batch.save()
        result = service.build_finance_delivery(manifest, batch.record())
        self.assertEqual(result["delivery_status"], "failed")
        self.assertIn("账期", result["stores"][0]["delivery_error"])

    def test_repairs_corrupted_delivered_copy_after_ownership_check(self) -> None:
        batch = FakeBatch(self.root)
        batch.add_store("id-1", "2026-10", store_name="运营甲-SP印尼046",
                        rows=self.rows("Shopee invoices"), invoices=self.invoices("Shopee invoices"))
        manifest = batch.save()
        first = service.build_finance_delivery(manifest, batch.record())
        target = next(Path(entry["path"]) for entry in first["delivery_files"]
                      if entry["invoice_type"] == "master_invoice")
        original = target.read_bytes()
        target.write_bytes(b"corrupted")

        record = batch.record()
        record["finance_delivery"] = first
        second = service.build_finance_delivery(manifest, record)
        self.assertEqual(second["delivery_status"], "complete")
        self.assertEqual(target.read_bytes(), original)
        repaired = next(entry for entry in second["delivery_files"] if entry["path"] == str(target))
        self.assertIn(repaired["status"], {"repaired", "reused"})
        self.assertFalse(repaired["conflict"])

    def test_multiple_months_same_store_are_not_a_conflict(self) -> None:
        batch = FakeBatch(self.root)
        for month in ("2026-09", "2026-10"):
            month_label = "September 2026" if month == "2026-09" else "October 2026"
            batch.add_store(
                "id-1", month, store_name="运营甲-SP印尼046",
                rows=self.rows("Shopee invoices", month=month_label),
                invoices=self.invoices("Shopee invoices", month=month_label),
            )
        manifest = batch.save()
        result = service.build_finance_delivery(manifest, batch.record())
        self.assertEqual(result["delivery_status"], "complete")
        self.assertEqual(len(result["stores"]), 2)
        self.assertIn("2026-09/印尼/月度账单/印尼046.xlsx",
                      {entry["relative_path"] for entry in result["delivery_files"]})
        self.assertIn("2026-10/印尼/月度账单/印尼046.xlsx",
                      {entry["relative_path"] for entry in result["delivery_files"]})

    def test_parameter_validation_and_legacy_schema(self) -> None:
        with self.assertRaises(ValueError):
            service.build_finance_delivery(self.root / "missing.json", {})

        manifest = self.root / "manifest.json"
        manifest.write_text("{}", encoding="utf-8")
        with self.assertRaises(ValueError):
            service.build_finance_delivery(manifest, {"stores": []})
        with self.assertRaises(ValueError):
            service.build_finance_delivery(manifest, {
                "schema": service.LEGACY_TAX_ONLY_SCHEMA,
                "stores": [{"store_id": "1", "month": "2026-10"}],
            })
        with self.assertRaises(ValueError):
            service.build_finance_delivery(manifest, {
                "schema": "shopee_id_monthly_invoice_v5",
                "stores": [
                    {"store_id": "1", "month": "2026-10"},
                    {"store_id": "1", "month": "2026-10"},
                ],
            })

    def test_default_country_is_id_when_absent(self) -> None:
        batch = FakeBatch(self.root)
        batch.add_store("id-1", "2026-10", store_name="运营甲-SP印尼046",
                        rows=self.rows("Shopee invoices"), invoices=self.invoices("Shopee invoices"),
                        include_country=False)
        manifest = batch.save()
        result = service.build_finance_delivery(manifest, batch.record())
        self.assertEqual(result["delivery_status"], "complete")
        self.assertEqual(result["stores"][0]["country"], "ID")
        self.assertTrue(any(entry["relative_path"].startswith("2026-10/印尼/")
                            for entry in result["delivery_files"]))

    def test_v6_vietnam_master_only_and_indonesia_policy_forgery(self):
        batch = FakeBatch(self.root)
        store = batch.add_store("vn-1", "2026-10", country="VN", store_name="测试-越南005-VN002",
                                rows=self.rows("Shopee - Platform Fee"),
                                invoices=[{"description": "Shopee - Platform Fee"}],
                                evidence={"tax_invoice_policy": "not_applicable"})
        manifest = batch.save()
        record = batch.record()
        record["schema"] = "shopee_monthly_invoice_v6"
        first = service.build_finance_delivery(manifest, record)
        self.assertEqual(first["delivery_status"], "complete", first["delivery_error"])
        self.assertEqual(first["stores"][0]["finance_store_name"], "越南005")
        self.assertFalse(any(row[2] == service.CATEGORY_DIR[service.TAX_TYPE] for row in self.read_csv()[1:]))
        store.update(country="ID", store_name="测试-印尼005", requested_name="印尼005")
        second = service.build_finance_delivery(manifest, batch.record())
        self.assertNotEqual(second["delivery_status"], "complete")
        self.assertIn("策略无效", second["delivery_error"])

    def test_empty_income_evidence_must_be_valid_not_a_present_key(self):
        batch = FakeBatch(self.root)
        store = batch.add_store("id-1", "2026-10", store_name="测试-印尼005", status="empty_month",
                                incomes=[], evidence={"empty_text": "No receipt found", "selected_month": "October 2026"})
        manifest = batch.save()
        for value in (None, False, {}, {"month": "2026-10"}, absence("2026-09")):
            with self.subTest(value=value):
                store["evidence"]["income_no_data"] = value
                result = service.build_finance_delivery(manifest, batch.record())
                self.assertEqual(result["delivery_status"], "failed")
                self.assertIn("证据无效", result["delivery_error"])
        store["evidence"]["income_no_data"] = absence()
        self.assertEqual(service.build_finance_delivery(manifest, batch.record())["delivery_status"], "complete")

    def test_root_junction_escape_is_rejected_before_any_write(self):
        for name in ("invoices", "财务交付"):
            with self.subTest(name=name):
                root = self.root / name
                batch = FakeBatch(root / "batch")
                batch.add_store("id-1", "2026-10", store_name="测试-印尼005")
                manifest = batch.save()
                outside = root / "outside"
                outside.mkdir()
                sentinel = outside / "unchanged.txt"
                sentinel.write_text("sentinel", encoding="utf-8")
                link = batch.root / name
                if link.exists():
                    link.rename(batch.root / "saved-originals")
                if os.name == "nt":
                    result = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)],
                                            capture_output=True, timeout=10)
                    self.assertEqual(result.returncode, 0, result.stderr)
                else:
                    link.symlink_to(outside, target_is_directory=True)
                try:
                    with self.assertRaisesRegex(ValueError, "超出批次"):
                        service.build_finance_delivery(manifest, batch.record())
                    self.assertEqual([p.name for p in outside.iterdir()], ["unchanged.txt"])
                    self.assertEqual(sentinel.read_text("utf-8"), "sentinel")
                finally:
                    if os.name == "nt":
                        os.rmdir(link)
                    else:
                        link.unlink()

    def test_changed_original_and_damaged_or_missing_copy_are_conflicts(self):
        batch = FakeBatch(self.root)
        store = batch.add_store("id-1", "2026-10", store_name="测试-印尼005",
                                rows=self.rows("Shopee invoices"), invoices=self.invoices("Shopee invoices"))
        manifest = batch.save()
        first = service.build_finance_delivery(manifest, batch.record())
        master = next(f for f in first["delivery_files"] if f["invoice_type"] == service.MASTER_TYPE)
        target = Path(master["path"])
        source = self.root / store["files"][1]["path"]
        source.write_bytes(b"new source bytes")
        store["files"][1].update(sha256=_sha(source.read_bytes()), size=source.stat().st_size)
        record = batch.record()
        record["delivery_files"] = first["delivery_files"]
        target.write_bytes(b"damaged old copy")
        second = service.build_finance_delivery(manifest, record)
        self.assertEqual(target.read_bytes(), b"damaged old copy")
        self.assertIn("原件证据已变化", second["delivery_error"])
        target.unlink()
        third = service.build_finance_delivery(manifest, record)
        self.assertFalse(target.exists())
        self.assertIn("原件证据已变化", third["delivery_error"])

    def test_store_level_prior_mapping_repairs_a_copy(self):
        batch = FakeBatch(self.root)
        store = batch.add_store("id-1", "2026-10", store_name="测试-印尼005",
                                rows=self.rows("Shopee invoices"), invoices=self.invoices("Shopee invoices"))
        manifest = batch.save()
        first = service.build_finance_delivery(manifest, batch.record())
        target = Path(first["delivery_files"][0]["path"])
        original = target.read_bytes()
        store["delivery_files"] = first["stores"][0]["delivery_files"]
        target.write_bytes(b"broken")
        second = service.build_finance_delivery(manifest, batch.record())
        self.assertEqual(second["delivery_status"], "complete", second["delivery_error"])
        self.assertEqual(target.read_bytes(), original)

    def test_document_numbers_and_metadata_identity_survive_reordered_rows(self):
        batch = FakeBatch(self.root)
        invoices = [{"row_index": 1, "description": "Fee", "invoice_no": "DOC-A", "data": b"A"},
                    {"row_index": 2, "description": "Fee", "invoice_no": "DOC-B", "data": b"B"}]
        store = batch.add_store("vn-1", "2026-10", country="VN", store_name="测试-越南005",
                                rows=self.rows("Fee", "Fee"), invoices=invoices,
                                evidence={"tax_invoice_policy": "not_applicable"})
        manifest = batch.save()
        first = service.build_finance_delivery(manifest, batch.record())
        for item in store["files"][1:]:
            item["row_index"] = 3 - item["row_index"]
        record = batch.record()
        record["delivery_files"] = first["delivery_files"]
        second = service.build_finance_delivery(manifest, record)
        self.assertEqual(second["delivery_status"], "complete", second["delivery_error"])
        self.assertEqual({(f["identity"], f["relative_path"], f["sha256"]) for f in first["delivery_files"]},
                         {(f["identity"], f["relative_path"], f["sha256"]) for f in second["delivery_files"]})
        entry = {"invoice_type": service.MASTER_TYPE, "description": "Fee", "amount": "1", "date": "October 2026"}
        self.assertEqual(service._invoice_identity({**entry, "row_index": 1}),
                         service._invoice_identity({**entry, "row_index": 8}))

    def test_no_number_ambiguous_duplicate_is_not_guessed_from_row(self):
        batch = FakeBatch(self.root)
        batch.add_store("id-1", "2026-10", store_name="测试-印尼005", rows=self.rows("Fee", "Fee"),
                        invoices=[{"row_index": 1, "description": "Fee"}, {"row_index": 2, "description": "Fee"}])
        result = service.build_finance_delivery(batch.save(), batch.record())
        self.assertIn("无法唯一确认", result["delivery_error"])
        self.assertFalse(any(f["invoice_type"] == service.MASTER_TYPE for f in result["delivery_files"]))

    def test_casefold_and_sanitization_collisions_keep_every_distinct_invoice(self):
        batch = FakeBatch(self.root)
        batch.add_store("vn-1", "2026-10", country="VN", store_name="测试-越南005",
                        rows=self.rows("A/B", "a:b"),
                        invoices=[{"row_index": 1, "description": "A/B", "invoice_no": "one"},
                                  {"row_index": 2, "description": "a:b", "invoice_no": "TWO"}],
                        evidence={"tax_invoice_policy": "not_applicable"})
        result = service.build_finance_delivery(batch.save(), batch.record())
        masters = [f for f in result["delivery_files"] if f["invoice_type"] == service.MASTER_TYPE]
        self.assertEqual(len(masters), 2)
        self.assertEqual(len({f["relative_path"].casefold() for f in masters}), 2)
        self.assertEqual(result["delivery_status"], "complete", result["delivery_error"])

    def test_primary_store_number_wins_group_number_and_provided_name_must_agree(self):
        self.assertEqual(service._extract_shop_number("测试-越南077-VN003 -母婴", "VN"), 77)
        self.assertEqual(service._extract_shop_number("测试-印尼046-ID009", "ID"), 46)
        with self.assertRaisesRegex(service._StoreIssue, "真实主店号"):
            service._resolve_finance_name({"store_name": "测试-越南005-VN002", "finance_store_name": "越南002"}, "VN")

    def test_copy_failure_isolated_to_one_store_and_never_changes_originals_or_manifest(self):
        batch = FakeBatch(self.root)
        for number in (5, 6):
            batch.add_store(str(number), "2026-10", store_name=f"测试-印尼{number:03d}",
                            rows=self.rows("Fee"), invoices=self.invoices("Fee"))
        manifest = batch.save()
        before = manifest.read_bytes()
        original_hashes = {str(p): service._sha256_file(p) for p in (self.root / "invoices").rglob("*") if p.is_file()}
        copy_file = service._atomic_copy
        def copy_or_fail(source, target, *args):
            if "印尼005" in target.name:
                raise PermissionError("simulated copy denied")
            return copy_file(source, target, *args)
        with patch.object(service, "_atomic_copy", side_effect=copy_or_fail):
            result = service.build_finance_delivery(manifest, batch.record())
        self.assertEqual(result["stores"][0]["delivery_status"], "failed")
        self.assertEqual(result["stores"][1]["delivery_status"], "complete")
        self.assertEqual(manifest.read_bytes(), before)
        self.assertTrue(all(service._sha256_file(Path(p)) == info for p, info in original_hashes.items()))

    def test_conflicting_prior_proofs_reject_repair(self):
        batch = FakeBatch(self.root)
        store = batch.add_store("id-1", "2026-10", store_name="测试-印尼005",
                                rows=self.rows("Fee"), invoices=self.invoices("Fee"))
        manifest = batch.save()
        first = service.build_finance_delivery(manifest, batch.record())
        record = batch.record()
        record["delivery_files"] = first["delivery_files"]
        store["delivery_files"] = [{**first["delivery_files"][0], "source_sha256": "0" * 64}]
        with self.assertRaisesRegex(ValueError, "历史交付映射冲突"):
            service.build_finance_delivery(manifest, record)

    def merged_fixture(self):
        batch = FakeBatch(self.root)
        store = batch.add_store("vn-1", "2026-10", country="VN", store_name="测试-越南005",
                                rows=[], invoices=[], evidence={"empty_text": "No receipt found", "tax_invoice_policy": "not_applicable"})
        main_entry = store["files"][0]
        main_path = self.root / main_entry["path"]
        xi_path = main_path.with_name("shopee_xi_" + main_path.name)
        components = []
        for component, path in (("main", main_path), ("shopee_xi", xi_path)):
            workbook = Workbook()
            workbook.active.title = "Summary"
            workbook.active.append([component, 123, "00123"])
            workbook.create_sheet("Income").append(["Order", 456])
            if component == "main":
                workbook.create_sheet("Adjustment").append(["Adjustment", -9])
            workbook.save(path)
            components.append({"component": component, "path": str(path), "filename": path.name,
                               "sha256": _sha(path.read_bytes()), "size": path.stat().st_size,
                               "month": "2026-10", "period_start": "2026-10-01", "period_end": "2026-10-31", "currency": "đ"})
        archive = main_path.with_name("source.zip")
        with ZipFile(archive, "w") as z:
            for component in components:
                z.write(component["path"], component["filename"])
        main_entry.update(sha256=components[0]["sha256"], size=components[0]["size"],
                          income_components=components, income_delivery_mode="merged_workbook",
                          source_archive={"path": str(archive), "filename": archive.name, "sha256": _sha(archive.read_bytes()),
                                          "size": archive.stat().st_size, "members": [c["filename"] for c in components]})
        return batch, store, batch.save()

    def bundle_validator(self, entry, month, country, root):
        for source in [*entry["income_components"], entry["source_archive"]]:
            path = Path(source["path"])
            if not path.is_absolute():
                path = root / path
            if service._sha256_file(path) != (source["sha256"], source["size"]):
                raise ValueError("bundle source changed")
        return entry

    def test_merged_bundle_records_derived_identity_and_reuses_or_repairs_owned_copy(self):
        batch, store, manifest = self.merged_fixture()
        with patch.object(income_module, "validate_income_bundle", create=True, side_effect=self.bundle_validator):
            first = service.build_finance_delivery(manifest, batch.record())
            self.assertEqual(first["delivery_status"], "complete", first["delivery_error"])
            self.assertEqual(len(first["delivery_files"]), 1)
            entry = first["delivery_files"][0]
            self.assertTrue(entry["generated"])
            self.assertEqual(entry["transform"], "merged_workbook")
            self.assertNotIn("source_sha256", entry)
            self.assertNotEqual(entry["sha256"], store["files"][0]["sha256"])
            self.assertEqual(entry["row_index"], 0)
            self.assertEqual(len(entry["source_components"]), 2)
            self.assertEqual(len(entry["sheet_mapping"]), 5)
            self.assertEqual(entry["relative_path"], "2026-10/越南/月度账单/越南005.xlsx")
            workbook = load_workbook(entry["path"])
            self.assertEqual(workbook.sheetnames, ["Summary", "Income", "Adjustment", "XI Summary", "XI Income"])
            record = batch.record()
            record["delivery_files"] = first["delivery_files"]
            second = service.build_finance_delivery(manifest, record)
            self.assertEqual(second["delivery_files"][0]["status"], "reused")
            Path(entry["path"]).write_bytes(b"damaged generated file")
            third = service.build_finance_delivery(manifest, record)
            self.assertEqual(third["delivery_files"][0]["status"], "repaired")
            self.assertEqual(third["delivery_status"], "complete")

    def test_changed_bundle_never_silently_overwrites_existing_merged_workbook(self):
        batch, store, manifest = self.merged_fixture()
        with patch.object(income_module, "validate_income_bundle", create=True, side_effect=self.bundle_validator):
            first = service.build_finance_delivery(manifest, batch.record())
            target = Path(first["delivery_files"][0]["path"])
            old = target.read_bytes()
            xi = store["files"][0]["income_components"][1]
            workbook = load_workbook(xi["path"])
            workbook["Summary"]["B1"] = 789
            workbook.save(xi["path"])
            xi.update(sha256=_sha(Path(xi["path"]).read_bytes()), size=Path(xi["path"]).stat().st_size)
            record = batch.record()
            record["delivery_ownership_files"] = first["delivery_files"]
            record["delivery_files"] = []
            second = service.build_finance_delivery(manifest, record)
            self.assertEqual(target.read_bytes(), old)
            self.assertTrue(second["delivery_files"][0]["conflict"])
            self.assertNotEqual(second["delivery_status"], "complete")

    def test_identical_bundle_in_new_attempt_rebinds_reused_sheet_source_paths(self):
        batch, store, manifest = self.merged_fixture()
        with patch.object(income_module, "validate_income_bundle", create=True, side_effect=self.bundle_validator):
            first = service.build_finance_delivery(manifest, batch.record())
            income = store["files"][0]
            attempt = self.root / "invoices" / "new-attempt"
            attempt.mkdir()
            for source in [*income["income_components"], income["source_archive"]]:
                destination = attempt / source["filename"]
                destination.write_bytes(Path(source["path"]).read_bytes())
                source["path"] = str(destination)
            income["path"] = str(Path(income["income_components"][0]["path"]).relative_to(self.root))
            record = batch.record()
            record["delivery_files"] = first["delivery_files"]
            second = service.build_finance_delivery(manifest, record)
            entry = second["delivery_files"][0]
            self.assertEqual(entry["status"], "reused")
            self.assertEqual(entry["sha256"], first["delivery_files"][0]["sha256"])
            sources = {s["component"]: s["path"] for s in entry["source_components"]}
            for mapping in entry["sheet_mapping"]:
                self.assertEqual(mapping["source_path"], sources[mapping["component"]])
                self.assertEqual(Path(mapping["source_path"]).parent, attempt)

    def test_batch_retains_owned_merged_file_across_io_failure_and_repairs_after_recovery(self):
        batch, _, manifest = self.merged_fixture()
        record = batch.record()
        with patch.object(income_module, "validate_income_bundle", create=True, side_effect=self.bundle_validator), \
                patch.object(batch_service, "_validate_income_entry", side_effect=self.bundle_validator):
            batch_service._build_delivery_in_record(manifest, record)
            self.assertEqual(record["delivery_status"], "complete", record["delivery_error"])
            previous = record["delivery_files"][0]
            with patch.object(service, "build_finance_delivery", side_effect=PermissionError("synthetic temporary IO")):
                batch_service._build_delivery_in_record(manifest, record)
            self.assertEqual(record["delivery_status"], "failed")
            self.assertEqual(record["delivery_files"], [])
            record = json.loads(json.dumps(record))  # The failure survives a persisted batch/reopen.
            self.assertEqual(len(record["delivery_ownership_files"]), 1)
            Path(previous["path"]).write_bytes(b"damaged derived workbook")
            batch_service._build_delivery_in_record(manifest, record)
            self.assertEqual(record["delivery_status"], "complete", record["delivery_error"])
            self.assertEqual(record["delivery_files"][0]["status"], "repaired")
            self.assertEqual(len(record["delivery_ownership_files"]), 1)
            self.assertEqual(record["delivery_ownership_files"][0]["sha256"], record["delivery_files"][0]["sha256"])
            # Once migrated, a legacy snapshot must not reintroduce an old
            # output digest after the canonical ownership proof was refreshed.
            record["finance_delivery_files"] = [{**previous, "sha256": "0" * 64}]
            batch_service._build_delivery_in_record(manifest, record)
            self.assertEqual(record["delivery_status"], "complete", record["delivery_error"])
            self.assertEqual(record["delivery_files"][0]["status"], "reused")

    def test_batch_source_failure_keeps_ownership_but_never_authorizes_unknown_target(self):
        batch, _, manifest = self.merged_fixture()
        record = batch.record()
        with patch.object(income_module, "validate_income_bundle", create=True, side_effect=self.bundle_validator), \
                patch.object(batch_service, "_validate_income_entry", side_effect=self.bundle_validator):
            batch_service._build_delivery_in_record(manifest, record)
            previous = record["delivery_files"][0]
            component = record["stores"][0]["files"][0]["income_components"][1]
            source = Path(component["path"])
            saved = source.read_bytes()
            source.write_bytes(b"broken source")
            batch_service._build_delivery_in_record(manifest, record)
            self.assertNotEqual(record["delivery_status"], "complete")
            self.assertEqual(record["delivery_files"], [])
            source.write_bytes(saved)
            Path(previous["path"]).write_bytes(b"broken target")
            record = json.loads(json.dumps(record))
            batch_service._build_delivery_in_record(manifest, record)
            self.assertEqual(record["delivery_status"], "complete", record["delivery_error"])
            self.assertEqual(record["delivery_files"][0]["status"], "repaired")
            # An unowned existing target must remain rejected, even with the
            # same verified originals and an unsuccessful previous delivery.
            record.pop("delivery_ownership_files", None)
            record["delivery_files"] = []
            record["stores"][0]["delivery_files"] = []
            before = Path(previous["path"]).read_bytes()
            batch_service._build_delivery_in_record(manifest, record)
            self.assertNotEqual(record["delivery_status"], "complete")
            self.assertTrue(record["delivery_files"][0]["conflict"])
            self.assertEqual(Path(previous["path"]).read_bytes(), before)

    def test_first_csv_write_failure_preserves_generated_ownership_for_safe_reuse(self):
        batch, _, manifest = self.merged_fixture()
        record = batch.record()
        with patch.object(income_module, "validate_income_bundle", create=True, side_effect=self.bundle_validator), \
                patch.object(batch_service, "_validate_income_entry", side_effect=self.bundle_validator):
            with patch.object(service, "_write_csv", side_effect=PermissionError("synthetic CSV locked")):
                batch_service._build_delivery_in_record(manifest, record)
            self.assertEqual(record["delivery_status"], "partial", record["delivery_error"])
            self.assertIn("清单", record["delivery_error"])
            self.assertEqual(len(record["delivery_files"]), 1)
            self.assertEqual(len(record["delivery_ownership_files"]), 1)
            previous = record["delivery_files"][0]
            self.assertTrue(Path(previous["path"]).is_file())
            record = json.loads(json.dumps(record))
            batch_service._build_delivery_in_record(manifest, record)
            self.assertEqual(record["delivery_status"], "complete", record["delivery_error"])
            self.assertEqual(record["delivery_files"][0]["status"], "reused")
            self.assertEqual(record["delivery_files"][0]["sha256"], previous["sha256"])

    def test_rejected_formula_does_not_publish_partial_merged_file(self):
        batch, store, manifest = self.merged_fixture()
        xi = store["files"][0]["income_components"][1]
        workbook = load_workbook(xi["path"])
        workbook["Summary"]["A5"] = "=SUM(Income!B1:B2)"
        workbook.save(xi["path"])
        xi.update(sha256=_sha(Path(xi["path"]).read_bytes()), size=Path(xi["path"]).stat().st_size)
        with patch.object(income_module, "validate_income_bundle", create=True, side_effect=self.bundle_validator):
            result = service.build_finance_delivery(manifest, batch.record())
        self.assertEqual(result["delivery_status"], "failed")
        self.assertIn("公式", result["delivery_error"])
        self.assertFalse(list((self.root / "财务交付").rglob("*.xlsx")))

    @unittest.skipUnless(os.name == "nt", "Windows long-path regression")
    def test_long_paths_support_merge_copy_reuse_repair_and_normal_manifest_paths(self):
        batch, _, _ = self.merged_fixture()
        batch.add_store("id-2", "2026-10", store_name="测试-印尼006", rows=self.rows("Fee"),
                        invoices=[{"description": "Fee", "invoice_type": kind}
                                  for kind in (service.MASTER_TYPE, service.TAX_TYPE)])
        record = copy.deepcopy(batch.record())
        long_root = self.root / ("batch-" + "a" * 115) / ("month-" + "b" * 115)
        self.assertTrue(long_root.resolve().is_relative_to(self.root.resolve()))
        io_path(long_root).mkdir(parents=True)
        self.addCleanup(shutil.rmtree, io_path(long_root))
        copied = set()
        for store in record["stores"]:
            for entry in store["files"]:
                for source in [entry, *entry.get("income_components", []), *([entry["source_archive"]] if entry.get("source_archive") else [])]:
                    raw = Path(source["path"])
                    original = raw if raw.is_absolute() else self.root / raw
                    relative = original.relative_to(self.root)
                    destination = long_root / relative
                    if destination not in copied:
                        io_path(destination.parent).mkdir(parents=True, exist_ok=True)
                        io_path(destination).write_bytes(original.read_bytes())
                        copied.add(destination)
                    source["path"] = str(destination) if raw.is_absolute() else relative.as_posix()
        manifest = long_root / "manifest.json"
        io_path(manifest).write_text(json.dumps(record), encoding="utf-8")
        self.assertGreater(len(str(manifest)), 260)
        with patch.object(income_module, "validate_income_bundle", create=True, side_effect=self.bundle_validator):
            first = service.build_finance_delivery(manifest, record)
            self.assertEqual(first["delivery_status"], "complete", first["delivery_error"])
            self.assertEqual(len(first["delivery_files"]), 4)
            for entry in first["delivery_files"]:
                self.assertGreater(len(entry["path"]), 260)
                self.assertFalse(entry["path"].startswith("\\\\?\\"))
                self.assertEqual(service._sha256_file(Path(entry["path"])), (entry["sha256"], entry["size"]))
                for mapping in entry.get("sheet_mapping", []):
                    self.assertFalse(mapping["source_path"].startswith("\\\\?\\"))
                    self.assertTrue(Path(mapping["source_path"]).is_relative_to(long_root))
            record["delivery_files"] = first["delivery_files"]
            reused = service.build_finance_delivery(manifest, record)
            self.assertTrue(all(e["status"] == "reused" for e in reused["delivery_files"]))
            damaged = [e for e in first["delivery_files"] if e.get("generated") or e["invoice_type"] == service.MASTER_TYPE]
            for entry in damaged:
                io_path(entry["path"]).write_bytes(b"damaged")
            repaired = service.build_finance_delivery(manifest, record)
            self.assertEqual(repaired["delivery_status"], "complete", repaired["delivery_error"])
            self.assertEqual(sum(e["status"] == "repaired" for e in repaired["delivery_files"]), 2)
            self.assertTrue(io_path(long_root / "财务交付" / service.CSV_NAME).is_file())


if __name__ == "__main__":
    unittest.main()
