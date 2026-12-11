from datetime import datetime
from pathlib import Path
import os
import shutil
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch
import xml.etree.ElementTree as ET
from zipfile import ZipFile

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

from backend.services import shopee_monthly_income_workbook as service
from backend.services.shopee_monthly_paths import io_path


class MergedIncomeWorkbookTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def books(self):
        paths = []
        for label, sheets in (("main", ["Summary", "Income - 1", "Income - 2", "Adjustment", "Service Fee Details"]),
                              ("xi", ["Summary", "Income", "Service Fee Details"])):
            workbook = Workbook()
            workbook.remove(workbook.active)
            for index, name in enumerate(sheets):
                sheet = workbook.create_sheet(name)
                sheet.append([label, index, True, datetime(2026, 10, 31), "00123"])
                sheet["B1"].number_format = '#,##0.00;[Red](#,##0.00)'
                sheet["D1"].number_format = "yyyy-mm-dd"
                sheet["A1"].font = Font(name="Calibri", bold=True, color="FF123456")
                sheet["A1"].fill = PatternFill("solid", fgColor="FFFFFF00")
                sheet["A1"].alignment = Alignment(wrap_text=True, horizontal="center")
                sheet["A1"].border = Border(bottom=Side(style="thin", color="FF000000"))
                sheet["B3"] = -500
                sheet["A4"] = "Merged heading"
                sheet.merge_cells("A4:C4")
                sheet.column_dimensions["A"].width = 30
                sheet.column_dimensions["B"].hidden = True
                sheet.row_dimensions[1].height = 24
                sheet.freeze_panes = "B2"
            path = self.root / (label + ".xlsx")
            workbook.save(path)
            paths.append(path)
        return paths

    def test_merges_every_sheet_without_summing_and_roundtrips_types_and_formats(self):
        main, xi = self.books()
        before = [service.file_digest(p) for p in (main, xi)]
        output = self.root / "merged.xlsx"
        result = service.merge_income_workbooks(main, xi, output)
        workbook = load_workbook(output)
        self.assertEqual(workbook.sheetnames, ["Summary", "Income - 1", "Income - 2", "Adjustment", "Service Fee Details",
                                               "XI Summary", "XI Income", "XI Service Fee Details"])
        self.assertEqual(workbook["Summary"]["A1"].value, "main")
        self.assertEqual(workbook["XI Summary"]["A1"].value, "xi")
        self.assertEqual(workbook["XI Income"]["E1"].value, "00123")
        self.assertEqual(workbook["XI Income"]["B3"].value, -500)
        self.assertEqual(workbook["XI Summary"].freeze_panes, "B2")
        self.assertEqual(workbook["XI Summary"].column_dimensions["A"].width, 30)
        self.assertEqual(result["verification"]["method"], "full_cell_roundtrip")
        self.assertEqual(len(result["sheet_mapping"]), 8)
        self.assertEqual([service.file_digest(p) for p in (main, xi)], before)
        self.assertEqual(service.file_digest(output), (result["sha256"], result["size"]))

    def test_xi_names_are_unique_case_insensitively_and_within_31_characters(self):
        main, xi = self.books()
        wb = load_workbook(main)
        wb.create_sheet("XI Summary")
        wb.save(main)
        wb = load_workbook(xi)
        wb.create_sheet("A" * 31)
        wb.create_sheet("A" * 30 + "B")
        wb.save(xi)
        result = service.merge_income_workbooks(main, xi, self.root / "merged.xlsx")
        names = [m["target_sheet"] for m in result["sheet_mapping"]]
        self.assertIn("XI Summary (2)", names)
        self.assertTrue(all(len(name) <= 31 for name in names))
        self.assertEqual(len(names), len({name.casefold() for name in names}))

    def test_formula_and_external_structures_fail_before_output(self):
        main, xi = self.books()
        workbook = load_workbook(xi)
        workbook["Summary"]["A7"] = "='Income'!B1"
        workbook.save(xi)
        output = self.root / "merged.xlsx"
        with self.assertRaisesRegex(ValueError, "公式"):
            service.merge_income_workbooks(main, xi, output)
        self.assertFalse(output.exists())

    def test_memory_limit_and_source_target_alias_are_rejected(self):
        main, xi = self.books()
        with patch.object(service, "MAX_CELLS", 1), self.assertRaisesRegex(ValueError, "内存上限"):
            service.merge_income_workbooks(main, xi, self.root / "merged.xlsx")
        with self.assertRaisesRegex(ValueError, "覆盖原收入"):
            service.merge_income_workbooks(main, xi, main)

    def test_roundtrip_corruption_cannot_be_reported_as_verified(self):
        main, xi = self.books()
        copy_sheet = service._copy_sheet
        def corrupt(source, target):
            copy_sheet(source, target)
            target["B1"] = 987654321
        with patch.object(service, "_copy_sheet", side_effect=corrupt), self.assertRaisesRegex(ValueError, "回读校验失败"):
            service.merge_income_workbooks(main, xi, self.root / "merged.xlsx")

    def test_explicit_string_typed_blank_is_preserved_in_saved_xml(self):
        main, xi = self.books()
        modified = self.root / "typed.xlsx"
        with ZipFile(main) as source, ZipFile(modified, "w") as target:
            for item in source.infolist():
                data = source.read(item)
                if item.filename == "xl/worksheets/sheet1.xml":
                    root = ET.fromstring(data)
                    row = ET.SubElement(root.find(service.NS + "sheetData"), service.NS + "row", {"r": "9"})
                    ET.SubElement(row, service.NS + "c", {"r": "B9", "t": "s"})
                    empty = ET.SubElement(row, service.NS + "c", {"r": "C9", "t": "inlineStr"})
                    ET.SubElement(ET.SubElement(empty, service.NS + "is"), service.NS + "t")
                    data = ET.tostring(root)
                target.writestr(item, data)
        modified.replace(main)
        output = self.root / "merged.xlsx"
        result = service.merge_income_workbooks(main, xi, output)
        workbook = load_workbook(output, read_only=True)
        try:
            rows = list(workbook["Summary"].iter_rows())
            self.assertIsNone(rows[8][1].value)
            self.assertEqual(rows[8][1].data_type, "s")
            self.assertEqual(rows[8][2].value, "")
            self.assertEqual(rows[8][2].data_type, "s")
        finally:
            workbook.close()
        self.assertGreater(result["verification"]["typed_blanks_restored"], 0)

    def test_explicit_column_style_zero_is_not_replaced_by_implicit_default(self):
        main, xi = self.books()
        workbook = load_workbook(main)
        workbook._cell_styles[0].alignmentId = workbook._alignments.add(
            Alignment(horizontal="general", vertical="bottom"))
        workbook.save(main)
        modified = self.root / "stylezero.xlsx"
        with ZipFile(main) as source, ZipFile(modified, "w") as target:
            for item in source.infolist():
                data = source.read(item)
                if item.filename == "xl/worksheets/sheet1.xml":
                    root = ET.fromstring(data)
                    root.find(service.NS + "cols")[0].set("style", "0")
                    data = ET.tostring(root)
                target.writestr(item, data)
        modified.replace(main)
        output = self.root / "merged.xlsx"
        service.merge_income_workbooks(main, xi, output)
        workbook = load_workbook(output)
        self.assertEqual(workbook["Summary"].column_dimensions["A"].alignment.horizontal, "general")
        self.assertEqual(workbook["Summary"].column_dimensions["A"].alignment.vertical, "bottom")
        workbook.close()

    @skipUnless(os.name == "nt", "Windows long-path regression")
    def test_long_source_and_target_paths_preserve_sources_and_normal_mapping(self):
        main, xi = self.books()
        long_root = self.root / ("sources-" + "a" * 114) / ("output-" + "b" * 114)
        self.assertTrue(long_root.resolve().is_relative_to(self.root.resolve()))
        io_path(long_root).mkdir(parents=True)
        self.addCleanup(shutil.rmtree, io_path(long_root))
        sources = []
        for source in (main, xi):
            destination = long_root / source.name
            io_path(destination).write_bytes(source.read_bytes())
            sources.append(destination)
        output = long_root / "merged.xlsx"
        self.assertTrue(all(len(str(p)) > 260 for p in [*sources, output]))
        before = [service.file_digest(p) for p in sources]
        result = service.merge_income_workbooks(*sources, output)
        self.assertEqual([service.file_digest(p) for p in sources], before)
        self.assertEqual(service.file_digest(output), (result["sha256"], result["size"]))
        self.assertEqual(len(result["sheet_mapping"]), 8)
        self.assertEqual({m["source_path"] for m in result["sheet_mapping"]}, {str(p) for p in sources})
        workbook = load_workbook(io_path(output))
        self.assertEqual(workbook["XI Income"]["E1"].value, "00123")
        workbook.close()
