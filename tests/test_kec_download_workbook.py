from __future__ import annotations

import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from openpyxl import load_workbook

from backend.services.kec_download_workbook import HEADERS, KecWorkbook


def fixture_row(kind="inbound", warehouse="KECVN-04"):
    row = [""] * len(HEADERS[kind])
    row[:2] = ["00000001", warehouse]
    if kind == "inbound":
        row[2] = "000098765432109876543210"
        row[9:16] = ["0005", "000010", "03", "2026-04-01 09:00:00", "2", "YES", "Return"]
        row[22] = "CONFIRMED"
    else:
        row[3:8] = ["000098765432109876543210", "000001", "", "CANCELLED", "不输出的字段"]
        row[23] = "SKU-1"
        row[28:30] = ["1", "0"]
        row[36:38] = ["快递", "000002"]
    return row


class KecWorkbookTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.target = self.folder / "test.xlsx"

    def writer(self, full=False, check_cancel=lambda: None):
        return KecWorkbook(self.target, full_columns=full, check_cancel=check_cancel)

    def test_compact_preserves_identifiers_and_all_lines_including_cancelled_orders(self):
        with self.writer() as result:
            result.add_sheet("inbound")
            result.add_sheet("outbound")
            self.assertTrue(result.append("inbound", fixture_row()))
            self.assertTrue(result.append("inbound", fixture_row()))
            self.assertFalse(result.append("inbound", fixture_row(warehouse="OTHER")))
            self.assertFalse(result.append("outbound", fixture_row("outbound", "KECVN-040")))
            order = fixture_row("outbound")
            result.append("outbound", order)
            order[23] = "SKU-2"
            result.append("outbound", order)
            self.assertEqual(result.counts, {"inbound": 2, "outbound": 2})
            self.assertEqual(result.excluded_count, 2)
            self.assertFalse(self.target.exists())
        self.assertEqual(list(self.folder.iterdir()), [self.target])
        with closing(load_workbook(self.target)) as book:
            self.assertEqual(book.sheetnames, ["入库明细", "出库明细"])
            inbound, outbound = book.worksheets
            self.assertEqual(inbound.auto_filter.ref, "A1:N3")
            self.assertEqual(outbound.auto_filter.ref, "A1:L3")
            self.assertEqual(inbound.freeze_panes, "C2")
            self.assertTrue(inbound["A1"].font.bold)
            self.assertEqual(inbound["C2"].value, "000098765432109876543210")
            self.assertEqual(inbound["F2"].value, "0005")
            self.assertEqual(inbound["G2"].value, "000010")
            self.assertEqual(inbound["H2"].value, 3)
            self.assertEqual(inbound["J2"].value, 2)
            self.assertEqual(inbound["N2"].value, "CONFIRMED")
            self.assertEqual(outbound["D2"].value, "000098765432109876543210")
            self.assertIsNone(outbound["F2"].value)
            self.assertEqual(outbound["G2"].value, "CANCELLED")
            self.assertEqual(outbound["H2"].value, "SKU-1")
            self.assertEqual(outbound["H3"].value, "SKU-2")
            self.assertEqual(outbound["I2"].value, 1)
            self.assertEqual(outbound["J2"].value, 0)
            self.assertEqual(outbound["L2"].value, "000002")
            self.assertNotIn("不输出的字段", [c.value for c in outbound[2]])

    def test_full_bilingual_headers_and_literal_values(self):
        literals = ("=1+2", "{=1+1}", "+hello", "-hello", "@demo", "https://example.invalid")
        with self.writer(full=True) as result:
            result.add_sheet("inbound")
            result.add_sheet("outbound")
            order = fixture_row("outbound")
            order[7:13] = literals
            order[34] = "12.50"
            result.append("outbound", order)
        with closing(load_workbook(self.target)) as book:
            inbound, outbound = book.worksheets
            self.assertEqual(inbound.max_column, 27)
            self.assertEqual(inbound.max_row, 1)
            self.assertEqual(outbound.max_column, 43)
            self.assertEqual(tuple(c.value for c in inbound[1]), HEADERS["inbound"])
            self.assertEqual(tuple(c.value for c in outbound[1]), HEADERS["outbound"])
            for column, value in enumerate(literals, 8):
                cell = outbound.cell(2, column)
                self.assertEqual(cell.value, value)
                self.assertEqual(cell.data_type, "s")
                self.assertIsNone(cell.hyperlink)
            self.assertEqual(outbound["AI2"].value, 12.5)

    def test_validation_failure_leaves_no_output(self):
        long = fixture_row()
        long[2] = "x" * 32768
        for invalid in (fixture_row(warehouse=" "), fixture_row()[:-1], long):
            with self.subTest(length=len(invalid)), self.assertRaises(ValueError), self.writer() as result:
                result.add_sheet("inbound")
                result.append("inbound", fixture_row())
                result.append("inbound", invalid)
            self.assertEqual(list(self.folder.iterdir()), [])
        with self.assertRaises(ValueError), self.writer():
            pass
        for kind in ("inbound", "unexpected"):
            with self.assertRaises(ValueError), self.writer() as result:
                result.add_sheet("inbound")
                result.add_sheet(kind)
        with self.assertRaisesRegex(ValueError, "行数校验"), self.writer() as result:
            result.add_sheet("inbound")
            result.counts["inbound"] += 1
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_cancel_before_and_after_rows_cleans_temp_files(self):
        stopped = False

        def check():
            if stopped:
                raise InterruptedError("任务取消")

        with self.assertRaises(InterruptedError), self.writer(check_cancel=check) as result:
            result.add_sheet("inbound")
            result.append("inbound", fixture_row())
            stopped = True
        self.assertEqual(list(self.folder.iterdir()), [])
        with self.assertRaises(InterruptedError), self.writer(check_cancel=check):
            self.fail("任务已取消")
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_never_overwrites_old_or_concurrently_created_output(self):
        with self.assertRaises(FileExistsError), self.writer() as result:
            result.add_sheet("outbound")
            result.append("outbound", fixture_row("outbound"))
            self.target.write_bytes(b"existing")
        with self.assertRaises(FileExistsError), self.writer():
            self.fail("目标文件已存在")
        self.assertEqual(self.target.read_bytes(), b"existing")
        self.assertEqual(list(self.folder.iterdir()), [self.target])

    def test_streaming_validation_across_chunks_and_excel_row_limit(self):
        with self.writer() as result:
            result.add_sheet("inbound")
            row = fixture_row()
            row[2] = "<row " + "0" * 1000
            for _ in range(1300):
                result.append("inbound", row)
        self.assertEqual(result.counts["inbound"], 1300)
        self.target = self.folder / "too-many.xlsx"
        with (
            patch("backend.services.kec_download_workbook._MAX_ROWS", 1),
            self.assertRaisesRegex(ValueError, "行数上限"),
            self.writer() as result,
        ):
            result.add_sheet("inbound")
            result.append("inbound", fixture_row())
            result.append("inbound", fixture_row())
        self.assertFalse(self.target.exists())


if __name__ == "__main__":
    unittest.main()
