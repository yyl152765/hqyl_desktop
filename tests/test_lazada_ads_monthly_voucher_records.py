"""Synthetic PH Voucher records preserve all eight-field reconciliation checks."""
from __future__ import annotations

import csv
import tempfile
import unittest
from copy import deepcopy
from decimal import Decimal
from pathlib import Path

from backend.services.lazada_ads_monthly_download import (
    DownloadError,
    compute_sha256,
    parse_coupon_file,
)
from backend.services.lazada_ads_monthly_verify import coupon_record


PAGE_HEADERS = [
    "Date & Time", "Wallet", "Transaction Type", "Amount",
    "Category", "Subcategory", "Top-up Methods", "Status",
]
EXPORT_HEADERS = [
    "Date & Time", "WalletType", "Segmentation", "Amount",
    "type", "subType", "Method", "Status",
]


class VoucherRecordTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "synthetic-voucher.csv"
        self.page_rows = [[
            "02/11/2026 08:09:10", "Voucher", "Top up", "12.34",
            "Grant", "Grant", "Coupon", "Success",
        ]]
        self.export_rows = [[
            "2026-11-02 08:09:10", "Coupon", "Top up", "12.34",
            "Grant", "Grant", "Coupon", "SUCCESS",
        ]]
        self.page_headers = list(PAGE_HEADERS)
        self.export_headers = list(EXPORT_HEADERS)

    def parse(self, *, reconcile=True):
        with self.path.open("w", encoding="utf8", newline="") as stream:
            csv.writer(stream).writerows([self.export_headers, *self.export_rows])
        checksum = compute_sha256(self.path)
        evidence = {
            "all_pages_verified": True,
            "page_count": 1,
            "start_date": "2026-11-01",
            "end_date": "2026-11-30",
            "expected_count": len(self.page_rows),
            "headers": self.page_headers,
            "rows": self.page_rows,
        } if reconcile else None
        result = parse_coupon_file(
            self.path, start_date="2026-11-01", end_date="2026-11-30",
            filters_verified=reconcile, expected_count=1, currency="PHP",
            page_evidence=evidence,
        )
        self.assertEqual(compute_sha256(self.path), checksum)
        return result

    def test_voucher_ui_and_coupon_or_voucher_export_reconcile_all_fields(self):
        for wallet in ("Coupon", "Voucher", "voucher"):
            with self.subTest(export_wallet=wallet):
                self.export_rows[0][1] = wallet
                amount, audit = self.parse()
                self.assertEqual(amount, Decimal("12.34"))
                self.assertEqual(audit.detail_rows_count, 1)
                self.assertTrue(audit.page_reconciliation["all_fields_match"])
                self.assertEqual(audit.page_reconciliation["matched_rows"], 1)
                self.assertEqual(coupon_record(self.page_headers, self.page_rows[0]),
                                 coupon_record(self.export_headers, self.export_rows[0]))

    def test_voucher_export_is_also_accepted_by_standalone_parser(self):
        self.export_rows[0][1] = "voucher"
        amount, audit = self.parse(reconcile=False)
        self.assertEqual(amount, Decimal("12.34"))
        self.assertEqual(audit.detail_rows_count, 1)
        self.assertEqual(audit.page_reconciliation, {})

    def test_different_amount_is_rejected_despite_wallet_alias_match(self):
        self.export_rows[0][1] = "Voucher"
        self.export_rows[0][3] = "12.35"
        with self.assertRaises(DownloadError) as error:
            self.parse()
        self.assertEqual(error.exception.code, "download_incomplete")

    def test_non_coupon_wallet_and_spend_are_rejected_even_when_both_sides_agree(self):
        for index, value in ((1, "Prepaid"), (1, "Voucher balance"), (2, "Spend")):
            with self.subTest(index=index, value=value):
                page_rows, export_rows = deepcopy(self.page_rows), deepcopy(self.export_rows)
                self.page_rows[0][index] = self.export_rows[0][index] = value
                with self.assertRaises(DownloadError) as error:
                    self.parse()
                self.assertEqual(error.exception.code, "filters_unverified")
                self.page_rows, self.export_rows = page_rows, export_rows

    def test_standalone_parser_still_rejects_other_wallet_or_transaction(self):
        for index, value in ((1, "Prepaid"), (1, "Voucher balance"), (2, "Spend")):
            with self.subTest(index=index, value=value):
                original = list(self.export_rows[0])
                self.export_rows[0][index] = value
                with self.assertRaises(DownloadError) as error:
                    self.parse(reconcile=False)
                self.assertEqual(error.exception.code, "filters_unverified")
                self.export_rows[0] = original

    def test_missing_method_on_either_side_is_not_treated_as_empty_method(self):
        for side in ("page", "export"):
            with self.subTest(side=side):
                headers = getattr(self, side + "_headers")
                rows = getattr(self, side + "_rows")
                original_headers, original_rows = list(headers), deepcopy(rows)
                headers.pop(6)
                rows[0].pop(6)
                with self.assertRaisesRegex(DownloadError, "缺少"):
                    self.parse()
                setattr(self, side + "_headers", original_headers)
                setattr(self, side + "_rows", original_rows)

    def test_duplicate_method_aliases_on_either_side_remain_ambiguous(self):
        for side, extra in (("page", "Method"), ("export", "Top-up Methods")):
            with self.subTest(side=side):
                headers = getattr(self, side + "_headers")
                rows = getattr(self, side + "_rows")
                headers.append(extra)
                rows[0].append("Coupon")
                with self.assertRaises(DownloadError) as error:
                    self.parse()
                self.assertEqual(error.exception.code, "column_ambiguous")
                headers.pop()
                rows[0].pop()


if __name__ == "__main__":
    unittest.main()
