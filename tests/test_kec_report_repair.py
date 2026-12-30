"""Synthetic KEC duplicate-page repair. No external requests or stored credentials."""

from __future__ import annotations

import unittest
from collections import Counter
from contextlib import closing
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import xlsxwriter
from openpyxl import load_workbook

from backend.services import kec_bill_download as service
from backend.services.kec_download_workbook import HEADERS, KecWorkbook

ORG = "TEST"
DAY_RANGE = service.Batch("outbound", date(2024, 4, 1), date(2024, 4, 5))
EXPECTED = 6


def line(number, account, sku, warehouse="KECVN-04"):
    row = [""] * len(HEADERS["outbound"])
    row[:4] = [ORG, warehouse, f"2024-04-02 09:{number:02d}:30", f"000{number}"]
    row[6], row[23], row[28], row[29], row[36] = "CANCELLED", sku, "1", "0", account
    return tuple(row)


def change(row, column, value):
    return (*row[:column], value, *row[column + 1:])


class KecReportRepairTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch("requests.Session.request", side_effect=AssertionError("No HTTP in this test")))
        self.client = Mock(org=ORG)
        self.client.courier_accounts.return_value = ["CHANNEL-A", "CHANNEL-B", "CHANNEL-C"]
        self.checkpoint = Mock()
        self.main = {"id": 1, "submittedCount": EXPECTED}
        self.supplement = {"id": 2, "submittedCount": 3}
        self.find = self.enterContext(patch.object(service, "_find_task", return_value=self.supplement))
        self.wait = self.enterContext(patch.object(service, "_wait_for_report", return_value=self.supplement))

        # Six consecutive order groups, but the first group is repeated verbatim
        # in place of order 6. Within a group even identical lines must survive.
        self.first = (line(1, "CHANNEL-A", "SKU-01"), line(1, "CHANNEL-A", "SKU-02"))
        self.second = line(2, "CHANNEL-B", "SKU-03")
        self.third = line(3, "CHANNEL-A", "SKU-04")
        self.other = line(4, "CHANNEL-A", "SKU-05", warehouse="OTHER")
        self.fifth = line(5, "CHANNEL-B", "SKU-06")
        self.missing = line(6, "CHANNEL-B", "SKU-07")
        self.original = [*self.first, self.second, self.third, self.third, self.other, self.fifth, *self.first]
        self.extra = [self.second, self.fifth, self.missing, self.missing]
        self.expected = [*self.first, self.second, self.third, self.third, self.other,
                         self.fifth, self.missing, self.missing]
        self.index = {row[3]: (row[2], row[1], row[36]) for row in self.expected}
        self.client.order_index.return_value = self.index
        self.client.download.side_effect = self.download

    def download(self, task, path):
        self.assertIn(task["id"], (1, 2))
        with xlsxwriter.Workbook(path) as source:
            sheet = source.add_worksheet("Order Detail Report")
            sheet.write_row(0, 0, HEADERS["outbound"])
            for i, row in enumerate(self.original if task["id"] == 1 else self.extra, 1):
                sheet.write_row(i, 0, row)

    def append(self, writer):
        service._append_report(
            self.client, writer, DAY_RANGE, self.main, self.folder / "source.xlsx",
            order_count=self.main["submittedCount"], checkpoint=self.checkpoint,
        )

    def assert_rejected(self):
        writer = Mock(counts={"outbound": 19})
        with self.assertRaises(service._FailedReport):
            self.append(writer)
        writer.append.assert_not_called()
        self.assertEqual(writer.counts["outbound"], 19)

    def test_complete_group_repair_preserves_repeated_sku_rows_and_filters_other_warehouse_last(self):
        output = self.folder / "final.xlsx"
        with KecWorkbook(output, full_columns=True, check_cancel=self.client.check_cancel) as writer:
            writer.add_sheet("outbound")
            self.append(writer)
        self.client.order_index.assert_called_once_with(DAY_RANGE.params(ORG), EXPECTED)
        self.client.courier_accounts.assert_called_once()
        self.find.assert_called_once()
        part = self.find.call_args.args[1]
        self.assertEqual(part.couriers, ("CHANNEL-B",))
        self.assertEqual(part.params(ORG), {**DAY_RANGE.params(ORG), "accountCodes": "CHANNEL-B"})
        self.wait.assert_called_once_with(self.client, part, self.supplement)
        self.assertEqual(writer.counts["outbound"], 8)
        self.assertEqual(writer.excluded_count, 1)
        with closing(load_workbook(output, read_only=True)) as book:
            rows = list(book.worksheets[0].iter_rows(min_row=2, values_only=True))
        observed = Counter((row[3], row[23]) for row in rows)
        self.assertEqual(observed, Counter((r[3], r[23]) for r in self.expected if r[1] == "KECVN-04"))
        self.assertEqual(observed[("0003", "SKU-04")], 2)
        self.assertEqual(observed[("0006", "SKU-07")], 2)
        self.assertTrue(all(row[5] is None and row[6] == "CANCELLED" for row in rows))

    def test_two_sparse_couriers_share_one_supplement_and_keep_separate_checkpoint_identity(self):
        fifth = change(self.fifth, 36, "CHANNEL-C")
        self.index[fifth[3]] = (fifth[2], fifth[1], fifth[36])
        self.original = [*self.first, self.second, self.third, self.third, self.other,
                         *self.first, self.third, self.third]
        self.extra = [self.second, fifth, self.missing, self.missing]
        writer = Mock(counts={"outbound": 0})
        self.append(writer)
        self.find.assert_called_once()
        part = self.find.call_args.args[1]
        self.assertEqual(part.couriers, ("CHANNEL-B", "CHANNEL-C"))
        self.assertEqual(part.params(ORG)["accountCodes"], "CHANNEL-B,CHANNEL-C")
        another = service.Batch("outbound", part.start, part.end, couriers=("CHANNEL-A",))
        self.assertNotEqual(part.checkpoint_key, another.checkpoint_key)
        self.assertNotIn("CHANNEL-B", part.checkpoint_key)
        self.assertNotIn("CHANNEL-C", str(self.client.progress.call_args_list))
        self.assertEqual(writer.append.call_count, len(self.expected))

    def test_busy_courier_retries_only_the_missing_hour_and_checks_existing_orders_in_that_hour(self):
        # Fill the remaining dates in memory to cross the 1,000-order page limit.
        # The only missing order and its two overlaps are still on April 2 at 09:xx.
        additional = [
            change(change(self.second, 2, "2024-04-03 11:00:00"), 3, f"extra-{i}")
            for i in range(1000)
        ]
        self.index.update({row[3]: (row[2], row[1], row[36]) for row in additional})
        self.main["submittedCount"] = len(self.index)
        self.client.download.side_effect = None
        writer = Mock(counts={"outbound": 0})
        with patch.object(service, "read_kec_rows", side_effect=[self.original + additional, self.extra]):
            self.append(writer)
        self.find.assert_called_once()
        part = self.find.call_args.args[1]
        self.assertEqual(part.couriers, ("CHANNEL-B",))
        self.assertEqual(part.params(ORG)["orderCreatedAtFrom"], "2024-04-02 09:00:00")
        self.assertEqual(part.params(ORG)["orderCreatedAtTo"], "2024-04-02 09:59:59")
        self.assertEqual(writer.append.call_count, len(self.expected) + len(additional))

    def test_conflicting_duplicate_group_or_incorrect_group_count_cannot_be_repaired(self):
        baseline = self.original
        for original in (
            [*baseline[:-1], change(baseline[-1], 28, "2")],
            baseline[:-1],  # missing one SKU in the duplicate
            baseline[:-2],  # missing the entire duplicate
        ):
            with self.subTest(rows=len(original)):
                self.original = original
                self.assert_rejected()
        self.client.order_index.assert_not_called()
        self.find.assert_not_called()

    def test_incomplete_index_and_unauthorized_courier_stop_before_supplement(self):
        wrong_key = dict(self.index)
        wrong_key["unrelated"] = wrong_key.pop(self.second[3])
        for index in ({}, wrong_key, {**self.index, self.missing[3]: (self.missing[2], "KECVN-04", "NO-ACCESS")}):
            with self.subTest(size=len(index)):
                self.client.order_index.return_value = index
                self.assert_rejected()
        self.find.assert_not_called()

    def test_complete_counts_do_not_hide_index_time_warehouse_or_courier_mismatch(self):
        for number in (self.first[0][3], self.missing[3]):
            for column, replacement in enumerate(("2024-04-02 14:59:00", "OTHER", "CHANNEL-C")):
                with self.subTest(order=number, mismatched_field=column):
                    self.client.order_index.return_value = {**self.index, number: change(
                        self.index[number], column, replacement,
                    )}
                    self.assert_rejected()

    def test_bad_supplement_leaves_every_source_row_uncommitted(self):
        variants = {
            "missing order": [self.second, self.fifth],
            "repeated instead of missing": [self.second, self.fifth, self.second],
            "wrong order": [self.second, self.fifth, change(self.missing, 3, "unrelated")],
            "changed overlap": [change(self.second, 23, "changed"), self.fifth, self.missing],
            "changed second line": [self.second, self.fifth, self.missing, change(self.missing, 1, "OTHER")],
        }
        for reason, extra in variants.items():
            with self.subTest(reason=reason):
                self.extra = extra
                self.assert_rejected()
        self.supplement["submittedCount"] = 2
        self.extra = [self.second, self.fifth, self.missing]
        self.assert_rejected()


if __name__ == "__main__":
    unittest.main()
