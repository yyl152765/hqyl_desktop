from __future__ import annotations

import re
import unittest
from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

import xlsxwriter

from backend.services.kec_download_workbook import HEADERS
from backend.services.kec_source_rows import KecSourceError, read_kec_rows

START = date(2026, 11, 8)
END = date(2026, 11, 12)


def _fixture(kind: str) -> list:
    fields = [""] * len(HEADERS[kind])
    fields[:2] = ["demo", "KECVN-04"]
    if kind == "inbound":
        fields[2:4] = ["00001234567890123456789", "2026/10/16 16:15:14"]
        fields[7] = "2026/11/08 00:00:00"
        fields[9] = "SKU-test"
        fields[13] = 2
    else:
        fields[2:5] = ["2026/11/12 23:59:59", "000000007", "PLATFORM"]
        fields[6] = "CANCELLED"
        fields[23] = "SKU-test"
        fields[28:30] = ["1", "0"]
    return fields


class SourceRowsTests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.path = folder / "report.xlsx"

    def _write(self, kind, *rows, headers=None, streaming=True, extra=False, mac=False):
        with xlsxwriter.Workbook(self.path, {"constant_memory": streaming, "date_1904": mac}) as book:
            sheet = book.add_worksheet("test")
            if headers is None:
                headers = HEADERS[kind]
            sheet.write_row(0, 0, headers)
            for index, row in enumerate(rows, 1):
                sheet.write_row(index, 0, row)
            if extra:
                book.add_worksheet("other")

    def _xml(self, transform):
        source = self.path.with_name("source.xlsx")
        self.path.replace(source)
        with ZipFile(source) as archive, ZipFile(self.path, "w") as result:
            for part in archive.namelist():
                data = archive.read(part)
                if part == "xl/worksheets/sheet1.xml":
                    original = data
                    data = transform(data)
                    self.assertNotEqual(original, data)
                result.writestr(part, data)

    def _all(self, kind="inbound", *, check_cancel=lambda: None):
        return list(read_kec_rows(self.path, kind, START, END, check_cancel=check_cancel))

    def test_false_a1_dimensions_cross_month_and_exact_source_numbers(self):
        original = _fixture("inbound")
        original[11] = 128
        other = _fixture("inbound")
        other[1] = "OTHER"
        headers = [label.replace("\n", " \r\n\t") for label in HEADERS["inbound"]]
        self._write("inbound", original, other, headers=headers)
        self._xml(lambda data: re.sub(rb'<dimension ref="[^"]+"', b'<dimension ref="A1"', data)
                  .replace(b"<v>128</v>", b"<v>1.234567890123456789E+18</v>"))
        first, second = self._all()
        self.assertEqual(len(first), 27)
        self.assertEqual(first[2], "00001234567890123456789")
        self.assertEqual(first[3], "2026-10-16 16:15:14")
        self.assertEqual(first[7], "2026-11-08 00:00:00")
        self.assertEqual(first[11], "1234567890123456789")
        self.assertEqual(first[13], "2")
        self.assertEqual(first[-1], "")
        self.assertEqual(second[1], "OTHER")

    def test_shared_strings_cancelled_orders_and_sparse_cells(self):
        row = _fixture("outbound")
        self._write("outbound", row, row, streaming=False)
        first, second = self._all("outbound")
        self.assertEqual(first, second)
        self.assertEqual(len(first), 43)
        self.assertEqual(first[2], "2026-11-12 23:59:59")
        self.assertEqual(first[3], "000000007")
        self.assertEqual(first[5:7], ("", "CANCELLED"))
        self.assertEqual(first[28:30], ("1", "0"))

    def test_excel_dates_1900_and_1904(self):
        for mac in (False, True):
            with self.subTest(mac=mac):
                row = _fixture("inbound")
                row[7] = datetime.fromisoformat("2026-11-10 10:11:12")
                self._write("inbound", row, mac=mac)
                self.assertEqual(self._all()[0][7], "2026-11-10 10:11:12")

    def test_header_shape_and_workbook_errors(self):
        self._write("inbound")
        self.assertEqual(self._all(), [])
        self._write("inbound", extra=True)
        with self.assertRaisesRegex(KecSourceError, "一张"):
            self._all()
        for headers in ([], HEADERS["inbound"][:-1], HEADERS["inbound"][::-1],
                        HEADERS["outbound"], (*HEADERS["inbound"], "unexpected")):
            with self.subTest(columns=len(headers)), self.assertRaises(KecSourceError):
                self._write("inbound", headers=headers)
                self._all()
        self.path.write_bytes(b"<html>authentication expired</html>")
        with self.assertRaisesRegex(KecSourceError, "无法读取"):
            self._all()

    def test_dates_keys_and_formulas_rejected_even_in_unused_columns(self):
        for kind, columns in (("inbound", (1, 2, 7, 9)), ("outbound", (1, 2, 3, 23))):
            for col in columns:
                with self.subTest(kind=kind, col=col), self.assertRaises(KecSourceError):
                    row = _fixture(kind)
                    row[col] = "  "
                    self._write(kind, row)
                    self._all(kind)
            for invalid in ("2026-11-07 23:59:59", "2026/11/13 00:00:00", "invalid"):
                with self.subTest(kind=kind, invalid=invalid), self.assertRaisesRegex(KecSourceError, "日期|格式"):
                    row = _fixture(kind)
                    row[7 if kind == "inbound" else 2] = invalid
                    self._write(kind, row)
                    self._all(kind)
            row = _fixture(kind)
            row[-1] = "=1+1"
            self._write(kind, row)
            with self.assertRaisesRegex(KecSourceError, "公式"):
                self._all(kind)
            row[-1] = ""
            row.append("unmapped")
            self._write(kind, row)
            with self.assertRaisesRegex(KecSourceError, "列数"):
                self._all(kind)

    def test_duplicate_row_bad_coordinates_and_error_cells(self):
        for match, replacement, expected in (
            (b'<row r="3"', b'<row r="2"', "行号"),
            (b'<row r="2"', b'<row r="7"', "行号"),
            (b'<c r="J2"', b'<c r="J3"', "坐标"),
            (b'<c r="J2"', b'<c r="H2"', "坐标"),
            (b'<c r="N2"', b'<c r="N2" t="e"', "错误"),
        ):
            with self.subTest(expected=expected):
                row = _fixture("inbound")
                self._write("inbound", row, row)
                self._xml(lambda data, old=match, new=replacement: data.replace(old, new, 1))
                with self.assertRaisesRegex(KecSourceError, expected):
                    self._all()

    def test_streaming_and_cancellation(self):
        row = _fixture("outbound")
        self._write("outbound", *([row] * 500))
        self.assertEqual(len(self._all("outbound")), 500)
        count = 0

        def cancel():
            nonlocal count
            count += 1
            if count > 8:
                raise InterruptedError("cancel")

        with self.assertRaisesRegex(InterruptedError, "cancel"):
            self._all("outbound", check_cancel=cancel)
        self.path.unlink()  # Windows will refuse removal if the report is still open.


if __name__ == "__main__":
    unittest.main()
