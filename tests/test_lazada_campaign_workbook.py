from __future__ import annotations

import json
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.comments import Comment
from openpyxl.worksheet.table import Table, TableStyleInfo
from openpyxl.worksheet.datavalidation import DataValidation

from backend.services.lazada_campaign_workbook import (
    CampaignWorkbookJob, export_campaign_template, inspect_campaign_files, run_campaign_batch, validate_campaign_payload,
)


INVITED = ["Seller SKU", "Sku ID", "Shop Sku", "Product Name", "Current Price", "Current Stock", "Campaign Price", "Recommended Price"]
REGULAR = ["Seller SKU", "Sku ID", "Shop Sku", "Product Name", "Product Url", "Sales Price", "Campaign Price (Mandatory)", "Recommended Price"]
HELP = "Campaign Price is the price you submit to be eligible to join campaigns. If you have submitted the same deal, the lowest one will apply."


class CampaignWorkbookTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def write(self, name="活动.xlsx", rows=(), *, mode="invited", title="商品", extra=None):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        book = Workbook()
        sheet = book.active
        sheet.title = title
        sheet.append(INVITED if mode == "invited" else REGULAR)
        if mode == "regular":
            sheet.append([None] * 6 + [HELP, "Campaign Recommended Price is the price range that you may submit to join this campaign."])
            sheet.row_dimensions[2].height = 118
        for row in rows:
            sheet.append(row)
        if extra:
            extra(book)
        book.save(path)
        book.close()
        return path

    def run_job(self, sources, **kwargs):
        payload = {"source_files": [str(path) for path in sources], "output_dir": str(self.root / "结果"), **kwargs}
        return run_campaign_batch(validate_campaign_payload(payload))

    def output(self, result, index=0):
        book = load_workbook(result["files"][index]["processed_file"])
        self.addCleanup(book.close)
        return book

    def reference(self, rows, name="SKU价格表.xlsx"):
        source = self.root / name
        book = Workbook()
        book.active.append(["SKU", "价格"])
        for row in rows:
            book.active.append(row)
        book.save(source)
        book.close()
        return source

    def test_equal_campaign_prices_are_adjusted_before_discount_and_sku_checks(self):
        source = self.write(mode="regular", rows=[
            ["same", "1", "s1", "商品", "", 132, "132", "<=132"],
            ["sku-floor", "2", "s2", "商品", "", 119, 119, "<=119"],
            ["above", "3", "s3", "商品", "", 100, 97, "<=95"],
            ["at-threshold", "4", "s4", "商品", "", 100, 95, "<=95"],
            ["below", "5", "s5", "商品", "", 100, 94.99, "<=95"],
            ["fill", "6", "s6", "商品", "", 100, None, "0 < Price <= 100"],
        ])
        reference = self.reference([["sku-floor", 113.06], ["below", 100]])
        original = source.read_bytes()

        default = self.run_job([source], sku_price_file=reference)
        self.assertEqual(self.output(default).active["G3"].value, "132")
        self.assertEqual(default["sku_removed_rows"], 0)

        result = self.run_job([source], threshold="0.95", sku_price_file=reference, reprice_equal_prices=True)
        self.assertTrue(result["is_complete"], result)
        self.assertEqual([result[key] for key in ("updated_rows", "kept_rows", "removed_rows", "sku_removed_rows")],
                         [3, 4, 1, 1])
        sheet = self.output(result).active
        self.assertEqual([(row[0], row[6]) for row in sheet.iter_rows(min_row=3, values_only=True)],
                         [("same", 125.4), ("above", 97), ("at-threshold", 95), ("fill", 95)])
        self.assertEqual(sheet["G3"].data_type, "n")
        removed = result["files"][0]["removed_sku_preview"]
        self.assertEqual([(row["sku"], row["activity_price"]) for row in removed], [("sku-floor", "113.05")])
        self.assertEqual(source.read_bytes(), original)

    def test_filled_equal_prices_use_custom_discount_before_sku_comparison(self):
        reference = self.reference([["sku-floor", 90.01], ["below", 1000]])
        for source_kind in ("recommended", "maximum", "invited", "extraction"):
            with self.subTest(source_kind=source_kind):
                source = self.root / f"{source_kind}.xlsx"
                book = Workbook()
                sheet = book.active
                base_header = "当前价格" if source_kind == "invited" else "售价"
                fill_header = "最高活动价" if source_kind == "maximum" else "推荐价格"
                sheet.append(["卖家SKU", base_header, "大促价格 (必填)", fill_header])
                for row, (sku, base, recommended) in enumerate([
                    ("equal", 352, 352), ("sku-floor", 100, 100), ("above", 100, 94),
                    ("boundary", 100, 90), ("below", 100, 89.99),
                ], 2):
                    price = f'=TEXTAFTER(D{row},"<=")' if source_kind == "extraction" else None
                    value = recommended if source_kind == "maximum" else f"<= {recommended}"
                    sheet.append([sku, base, price, value])
                book.save(source)
                book.close()
                original = source.read_bytes()

                default = self.run_job([source], threshold="0.90", sku_price_file=reference)
                self.assertEqual(self.output(default).active["C2"].value, 352)
                result = self.run_job([source], threshold="0.90", reprice_equal_prices=True,
                                      sku_price_file=reference)
                self.assertTrue(result["is_complete"], result)
                self.assertEqual((result["kept_rows"], result["removed_rows"], result["sku_removed_rows"]), (3, 1, 1))
                output = self.output(result).active
                self.assertEqual([(r[0], r[2]) for r in output.iter_rows(min_row=2, values_only=True)],
                                 [("equal", 316.8), ("above", 94), ("boundary", 90)])
                self.assertTrue(all(output.cell(row, 3).data_type == "n" for row in range(2, 5)))
                removed = result["files"][0]["removed_sku_preview"]
                self.assertEqual([(r["sku"], Decimal(r["activity_price"])) for r in removed],
                                 [("sku-floor", Decimal("90"))])
                self.assertEqual(source.read_bytes(), original)

    def test_repriced_excel_values_pass_the_same_threshold_when_read_back(self):
        source = self.write(mode="regular", rows=[
            ["large", "1", "s1", "商品", "", 123456789012345, 123456789012345, None],
            ["decimal", "2", "s2", "商品", "", 129.99, 129.99, None],
            ["small", "3", "s3", "商品", "", 0.0001, 0.0001, None],
        ])
        result = self.run_job([source], threshold="0.9505", reprice_equal_prices=True)
        self.assertTrue(result["is_complete"], result)
        sheet = self.output(result).active
        values = [Decimal(str(sheet[f"G{row}"].value)) for row in (3, 4, 5)]
        self.assertEqual(values, [Decimal("117345677956234"), Decimal("123.555495"), Decimal("0.00009505")])
        reopened = self.run_job([Path(result["files"][0]["processed_file"])], threshold="0.9505")
        self.assertEqual((reopened["kept_rows"], reopened["removed_rows"], reopened["unparseable_rows"]), (3, 0, 0))

    def test_sku_floor_runs_after_discount_and_records_separate_reasons(self):
        source = self.write(rows=[
            ["A", "1", "shop1", "低于底价", 100, 5, None, "<=95"],
            ["B", "2", "shop2", "等于底价", 100, 5, None, "<=95"],
            ["C", "3", "shop3", "高于底价", 100, 5, None, "<=95"],
            ["D", "4", "shop4", "未匹配", 100, 5, None, "<=95"],
            ["E", "5", "shop5", "折扣不合格", 100, 5, None, "<=94"],
            ["F", "6", "shop6", "价格异常", 0, 5, None, "<=95"],
            [None, "7", "shop7", "没有SKU", 100, 5, None, "<=95"],
        ])
        reference = self.reference([["A", 96], ["B", 95], ["C", 94], ["E", 99], ["F", 100], ["OTHER", 1000]])
        before = (source.read_bytes(), reference.read_bytes())
        result = self.run_job([source], sku_price_file=reference)
        self.assertTrue(result["is_complete"], result)
        self.assertEqual([result[key] for key in ("total_rows", "kept_rows", "removed_rows", "sku_removed_rows", "unparseable_rows")], [7, 4, 1, 1, 1])
        self.assertEqual(result["total_rows"], sum(result[key] for key in ("kept_rows", "removed_rows", "sku_removed_rows", "unparseable_rows")))
        self.assertEqual([self.output(result).active.cell(row, 1).value for row in range(2, 6)], ["B", "C", "D", None])
        self.assertEqual(result["sku_reference"]["sku_count"], 6)
        self.assertEqual(result["files"][0]["sheets"][0]["sku_removed_rows"], 1)
        report = load_workbook(result["output_file"])
        self.addCleanup(report.close)
        reasons = list(report["筛除与异常明细"].values)[1:]
        self.assertEqual([row[5] for row in reasons], ["SKU价格筛除", "折扣筛除", "异常"])
        self.assertIn("SKU A", reasons[0][6])
        self.assertIn("95", reasons[0][6])
        self.assertIn("96", reasons[0][6])
        self.assertIn("SKU价格筛除行", [cell.value for cell in report["处理汇总"][1]])
        self.assertEqual(report["SKU价格筛选设置"]["A2"].value, str(reference))
        file = result["files"][0]
        self.assertEqual(file["removed_sku_preview"], [{"sku": "A", "worksheet": "商品", "source_row": 2,
                                                       "activity_price": "95", "reference_price": "96",
                                                       "reason": "SKU A：活动价 95 低于参考价格 96"}])
        removed_book = load_workbook(file["removed_sku_file"])
        self.addCleanup(removed_book.close)
        rows = list(removed_book.active.values)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0][:5], ("SKU", "活动价", "参考价格", "工作表", "原始行号"))
        self.assertEqual(rows[1][:5], ("A", 95, 96, "商品", 2))
        with ZipFile(result["archive_file"]) as archive:
            self.assertIn(Path(file["removed_sku_file"]).name, archive.namelist())
        self.assertEqual((source.read_bytes(), reference.read_bytes()), before)

    def test_removed_sku_preview_is_bounded_but_export_includes_all_sheets_and_rows(self):
        def extra(book):
            second = book.create_sheet("第二活动")
            second.append(INVITED)
            second.append(["0000", "again", "sku", "重复SKU不同活动行", 100, 1, None, "<=95"])
        source = self.write(rows=[[f"{index:04d}", str(index), "sku", "商品", 100, 1, None, "<=95"]
                                  for index in range(120)], extra=extra)
        reference = self.reference([[f"{index:04d}", 96] for index in range(120)])
        result = self.run_job([source], sku_price_file=reference)
        file = result["files"][0]
        self.assertEqual(file["sku_removed_rows"], 121)
        self.assertEqual(len(file["removed_sku_preview"]), 100)
        self.assertEqual(file["removed_sku_preview"][0]["sku"], "0000")
        book = load_workbook(file["removed_sku_file"])
        self.addCleanup(book.close)
        self.assertEqual(book.active.max_row, 122)
        self.assertEqual(book.active["A2"].value, "0000")
        self.assertEqual(book.active["A2"].data_type, "s")
        self.assertEqual(book.active["B2"].data_type, "n")
        self.assertEqual((book.active["A122"].value, book.active["D122"].value, book.active["E122"].value), ("0000", "第二活动", 2))

    def test_no_sku_removal_does_not_create_empty_detail_export(self):
        source = self.write(rows=[["0001", "1", "sku", "商品", 100, 5, None, "<=95"]])
        result = self.run_job([source], sku_price_file=self.reference([["0001", 95]]))
        file = result["files"][0]
        self.assertEqual((file["removed_sku_file"], file["removed_sku_preview"]), ("", []))
        self.assertEqual(len(result["output_files"]), 3)

    def test_sku_detail_export_failure_keeps_processed_excel_and_audit(self):
        source = self.write(rows=[["A", "1", "sku", "商品", 100, 5, None, "<=95"]])
        reference = self.reference([["A", 96]])
        with patch("backend.services.lazada_campaign_workbook._write_removed_skus", side_effect=PermissionError("locked")):
            result = self.run_job([source], sku_price_file=reference)
        self.assertFalse(result["is_complete"])
        self.assertEqual(result["success_count"], 1)
        file = result["files"][0]
        self.assertTrue(Path(file["processed_file"]).is_file())
        self.assertTrue(Path(file["audit_file"]).is_file())
        self.assertEqual((file["removed_sku_file"], len(file["removed_sku_preview"])), ("", 1))
        self.assertIn("删除SKU明细", result["completion_message"])
        self.assertIn("保存失败", file["error"])

    def test_reference_is_loaded_once_for_all_files_and_each_sku_row_compared(self):
        source = self.write(rows=[
            ["A", "1", "sku", "商品", 100, 5, None, "<=95"],
            ["A", "2", "sku", "商品", 100, 5, None, "<=97"],
        ])
        second = self.write("second.xlsx", mode="regular", rows=[
            ["A", "3", "sku", "商品", "url", 100, 95, "0 < Price <= 99"],
        ])
        reference = self.reference([["A", 96]])
        from backend.services.campaign_sku_prices import load_sku_prices
        with patch("backend.services.lazada_campaign_workbook.load_sku_prices", wraps=load_sku_prices) as read:
            result = self.run_job([source, second], sku_price_file=reference)
        read.assert_called_once_with(reference)
        self.assertEqual((result["success_count"], result["sku_removed_rows"], result["kept_rows"]), (2, 2, 1))
        self.assertEqual(self.output(result).active["G2"].value, 97)

    def test_no_reference_keeps_legacy_behavior_and_missing_sku_only_fails_when_enabled(self):
        source = self.root / "无SKU列.xlsx"
        book = Workbook()
        book.active.append(["原价", "活动价"])
        book.active.append([100, 95])
        book.save(source)
        book.close()
        legacy = self.run_job([source])
        self.assertEqual((legacy["kept_rows"], legacy["sku_removed_rows"]), (1, 0))
        self.assertFalse(legacy["sku_reference"]["enabled"])
        reference = self.reference([["A", 95]])
        inspected = inspect_campaign_files({"source_files": [str(source)], "sku_price_file": str(reference)})
        self.assertFalse(inspected["files"][0]["ok"])
        result = self.run_job([source], sku_price_file=reference)
        self.assertEqual(result["failed_count"], 1)
        self.assertIn("SKU", result["files"][0]["error"])

    def test_sku_matching_preserves_case_zeros_and_prefers_seller_sku_over_id(self):
        source = self.write(rows=[
            ["0001", "ID-A", "SHOP-A", "前导零", 100, 5, None, "<=95"],
            ["ABC", "ID-B", "SHOP-B", "大写", 100, 5, None, "<=95"],
            ["abc", "ID-C", "SHOP-C", "小写", 100, 5, None, "<=95"],
            ["Z", "ABC", "SHOP-D", "ID相同不可代替SKU", 100, 5, None, "<=95"],
        ])
        reference = self.reference([["1", 1000], ["ABC", 96], ["ID-A", 1000]])
        result = self.run_job([source], sku_price_file=reference)
        self.assertEqual((result["sku_removed_rows"], result["kept_rows"]), (1, 3))
        self.assertEqual([self.output(result).active.cell(row, 1).value for row in range(2, 5)], ["0001", "abc", "Z"])

    def test_sku_reference_conflict_blocks_before_creating_any_batch(self):
        source = self.write(rows=[["A", "1", "sku", "商品", 100, 5, None, "<=95"]])
        reference = self.reference([["A", 95], ["A", 96]])
        with self.assertRaises(ValueError):
            inspect_campaign_files({"source_files": [str(source)], "sku_price_file": str(reference)})
        with self.assertRaises(ValueError):
            self.run_job([source], sku_price_file=reference)
        self.assertFalse((self.root / "结果").exists())

    def test_invalid_sku_is_checked_only_after_discount_and_blank_is_unmatched(self):
        source = self.write(rows=[
            ["=1+1", "1", "sku", "折扣失败先移除", 100, 5, None, "<=94"],
            ["=1+1", "2", "sku", "SKU公式无法验证", 100, 5, None, "<=95"],
            [None, "3", "sku", "空SKU不匹配", 100, 5, None, "<=95"],
        ])
        reference = self.reference([["A", 96]])
        result = self.run_job([source], sku_price_file=reference)
        self.assertEqual((result["removed_rows"], result["unparseable_rows"], result["kept_rows"], result["sku_removed_rows"]), (1, 1, 1, 0))

    def test_reference_validation_and_reordered_sku_price_columns(self):
        source = self.root / "换列.xlsx"
        book = Workbook()
        book.active.append(["活动价", "备注", "原价", "卖家SKU"])
        book.active.append([95, "删除", 100, "A"])
        book.active.append([95, "保留", 100, "B"])
        book.save(source)
        book.close()
        reference = self.reference([["A", 96], ["B", 95]])
        result = self.run_job([source], sku_price_file=reference)
        self.assertEqual((result["kept_rows"], result["sku_removed_rows"]), (1, 1))
        self.assertEqual(self.output(result).active["D2"].value, "B")
        for value in ([], False, "not-found.xlsx", str(source)):
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_campaign_payload({"source_files": [str(source)], "sku_price_file": value})

    def test_invited_fills_numeric_price_and_keeps_threshold_boundary(self):
        path = self.write(rows=[
            ["001", "1", "s1", "A", 100, 10, None, "<=95"],
            ["002", "2", "s2", "B", 100, 10, 96, "≤94.99"],
            ["003", "3", "s3", "C", "PHP 1,000.00", 10, 1, "<= ₱ 960.5"],
        ])
        original = path.read_bytes()
        result = self.run_job([path])
        self.assertTrue(result["is_complete"])
        self.assertEqual([result[key] for key in ("total_rows", "updated_rows", "removed_rows", "unparseable_rows", "kept_rows")], [3, 3, 1, 0, 2])
        sheet = self.output(result).active
        self.assertEqual(sheet["A2"].value, "001")
        self.assertEqual(sheet["G2"].value, 95)
        self.assertEqual(sheet["G3"].value, 960.5)
        self.assertEqual(path.read_bytes(), original)
        report = load_workbook(result["output_file"])
        self.addCleanup(report.close)
        audit = report["筛除与异常明细"]
        self.assertEqual(audit["D2"].value, 3)
        self.assertEqual(json.loads(audit["K2"].value)[6], 96)

    def test_document_invited_example_289_recommended_282_93_is_retained(self):
        path = self.write(rows=[["document-sku", "1", "s1", "A", 289, 10, None, "<=282.93"]])
        result = self.run_job([path])
        self.assertEqual(result["kept_rows"], 1)
        self.assertEqual(result["removed_rows"], 0)
        self.assertEqual(result["updated_rows"], 1)
        self.assertEqual(self.output(result).active["G2"].value, 282.93)

    def test_localized_invited_market_campaign_price_uses_recommendation_in_column_i(self):
        source = self.root / "中文特邀.xlsx"
        book = Workbook()
        sheet = book.active
        sheet.append(["Sku ID", "卖家SKU", "产品名称", "提醒", "当前价格", "当前存货",
                      "市场活动价", "流量加权价", "推荐价格", "Is Hero Product"])
        sheet.append(["1", "0001", "保留商品", None, 100, 5, None, 1, "<=95", "No"])
        sheet.append(["2", "0002", "剔除商品", None, 100, 5, 97, 999, "<=94.99", "No"])
        sheet.append(["3", "0003", "异常商品", None, 0, 5, None, 50, "<=95", "No"])
        sheet.append(["4", "0004", "已有活动价", None, 100, 5, 96, 20, None, "No"])
        book.save(source)
        book.close()
        original = source.read_bytes()
        inspection = inspect_campaign_files({"source_files": [str(source)]})
        self.assertTrue(inspection["files"][0]["ok"], inspection)
        self.assertEqual(inspection["files"][0]["sheets"][0]["columns"],
                         {"base_price": 5, "campaign_price": 7, "recommended_price": 9})
        result = self.run_job([source])
        self.assertTrue(result["is_complete"], result)
        self.assertEqual(result["files"][0]["mode"], "invited")
        self.assertEqual([result[key] for key in ("total_rows", "updated_rows", "kept_rows", "removed_rows", "unparseable_rows")], [4, 2, 2, 1, 1])
        output = self.output(result).active
        self.assertEqual((output["G1"].value, output["H1"].value, output["I1"].value), ("市场活动价", "流量加权价", "推荐价格"))
        self.assertEqual((output["G2"].value, output["H2"].value, output["I2"].value), (95, 1, "<=95"))
        self.assertEqual((output["B3"].value, output["G3"].value, output["H3"].value), ("0004", 96, 20))
        self.assertEqual(source.read_bytes(), original)

    def test_market_campaign_price_alias_keeps_ambiguity_checks_and_ignores_traffic_price(self):
        for title, campaign_headers, successful in (
            ("市场价格全称", ["市场活动价格（PHP）"], True),
            ("活动价重复", ["市场活动价", "Campaign Price"], False),
            ("只有流量价", ["流量加权价"], False),
        ):
            with self.subTest(title=title):
                source = self.root / f"{title}.xlsx"
                book = Workbook()
                book.active.append(["SKU", "当前价格", *campaign_headers, "推荐价格"])
                book.active.append(["0001", 100, *([95] * len(campaign_headers)), "<=95"])
                book.save(source)
                book.close()
                result = self.run_job([source])
                self.assertEqual(result["success_count"], int(successful), result)

    def test_actual_regular_sales_price_range_preserves_instruction_and_prefilled_price(self):
        path = self.write(mode="regular", rows=[
            ["001", "1", "s1", "A", "url", 158, 151.36, "0 < Price <= 151.36"],
            ["002", "2", "s2", "B", "url", 100, 94, "0 < Price <= 99"],
        ])
        result = self.run_job([path])
        self.assertEqual(result["files"][0]["mode"], "regular")
        self.assertEqual(result["total_rows"], 2)
        self.assertEqual(result["updated_rows"], 0)
        self.assertEqual(result["removed_rows"], 1)
        self.assertEqual(result["unparseable_rows"], 0)
        sheet = self.output(result).active
        self.assertEqual(sheet["G2"].value, HELP)
        self.assertEqual(sheet.row_dimensions[2].height, 118)
        self.assertEqual(sheet["G3"].value, 151.36)
        self.assertEqual(sheet["H3"].value, "0 < Price <= 151.36")

    def test_regular_missing_price_uses_recommended_upper_bound_with_maximum_column_priority(self):
        path = self.write(mode="regular", rows=[
            ["001", "1", "s1", "A", "url", 100, None, "0 < Price <= 99"],
            ["002", "2", "s2", "B", "url", 100, 96, "0 < Price <= 97"],
        ])
        result = self.run_job([path])
        self.assertEqual(result["unparseable_rows"], 0)
        self.assertEqual(result["kept_rows"], 2)
        self.assertEqual(result["updated_rows"], 1)
        self.assertEqual(self.output(result).active["G3"].value, 99)
        self.assertEqual(self.output(result).active["G4"].value, 96)
        book = load_workbook(path)
        book.active["I1"] = "Maximum Campaign Price (PHP)"
        book.save(path)
        book.close()
        maximum_blank = self.run_job([path])
        self.assertEqual(self.output(maximum_blank).active["G3"].value, 99)
        book = load_workbook(path)
        book.active["I3"] = 98
        book.save(path)
        book.close()
        filled = self.run_job([path])
        self.assertEqual(filled["unparseable_rows"], 0)
        self.assertEqual(filled["updated_rows"], 1)
        self.assertEqual(self.output(filled).active["G3"].value, 98)
        book = load_workbook(path)
        book.active["I3"] = 0
        book.save(path)
        book.close()
        maximum_invalid = self.run_job([path])
        self.assertEqual((maximum_invalid["unparseable_rows"], maximum_invalid["kept_rows"]), (1, 1))

    def test_regular_chinese_range_fills_activity_and_preserves_instruction_row(self):
        source = self.root / "范围价普通.xlsx"
        book = Workbook()
        sheet = book.active
        sheet.append(["卖家SKU", "Sku ID", "店铺sku", "商品名", "商品链接", "售价",
                      "大促价格 (必填)", "推荐价格", "库存"])
        help_text = "大促价格是你提到到这个活动的商品价格。如果你同一商品在相同的时间段提报了2个价格，提报的最低价会被应用。"
        sheet.append([None] * 6 + [help_text, "大促推荐价是你可以提报这个活动价格范围", "库存代表当前库存并显示在买方页面上"])
        sheet.row_dimensions[2].height = 118
        sheet.append(["0001", "1", "shop1", "保留", "url", 100, None, "0 < Price <= 95", 5])
        sheet.append(["0002", "2", "shop2", "剔除", "url", 100, None, "0 < Price <= 94.99", 5])
        sheet.append(["0003", "3", "shop3", "已有价", "url", 100, 96, "0 < Price <= 1", 5])
        sheet.append(["0004", "4", "shop4", "异常", "url", 0, None, "0 < Price <= 95", 5])
        book.save(source)
        book.close()
        before = source.read_bytes()
        for mode in ("auto", "invited", "plain"):
            with self.subTest(mode=mode):
                inspection = inspect_campaign_files({"source_files": [str(source)], "mode": mode})["files"][0]
                self.assertEqual(inspection["total_rows"], 4)
                self.assertEqual(inspection["sheets"][0]["first_data_row"], 3)
                result = self.run_job([source], mode=mode)
                self.assertTrue(result["is_complete"], result)
                output = self.output(result).active
                self.assertEqual(output["G2"].value, help_text)
                self.assertEqual(output.row_dimensions[2].height, 118)
                if mode == "plain":
                    self.assertEqual((result["kept_rows"], result["updated_rows"], result["unparseable_rows"]), (1, 0, 3))
                    self.assertEqual(output["A3"].value, "0003")
                else:
                    self.assertEqual(output["G3"].value, 95)
                    self.assertEqual(output["H3"].value, "0 < Price <= 95")
                    self.assertEqual(result["unparseable_rows"], 1)
                    self.assertEqual(result["updated_rows"], 3 if mode == "invited" else 2)
                    self.assertEqual(result["kept_rows"], 1 if mode == "invited" else 2)
        self.assertEqual(source.read_bytes(), before)

    def test_recommended_ranges_are_strict_and_malformed_rows_are_audited(self):
        valid = ("0 < Price <= 95", "0<price≤95", "<=95", "95")
        invalid = ("0 < Price < 95", "1 < Price <= 95", "0 < Price <= 95 or 99", "0 < Price <= NaN",
                   "0 < Price <= Infinity", "0 < Price <= 0", "0 < Price <= -95", "price 95", "=95", None)
        for mode in ("auto", "invited"):
            with self.subTest(mode=mode):
                source = self.write(name=f"范围校验_{mode}.xlsx", mode="regular", rows=[
                    [str(index), str(index), "sku", "商品", "url", 100, None, value]
                    for index, value in enumerate((*valid, *invalid))
                ])
                result = self.run_job([source], mode=mode)
                self.assertEqual(result["total_rows"], len(valid) + len(invalid))
                self.assertEqual((result["kept_rows"], result["updated_rows"], result["unparseable_rows"]),
                                 (len(valid), len(valid), len(invalid)))
                output = self.output(result).active
                self.assertEqual([output.cell(row, 7).value for row in range(3, 3 + len(valid))], [95] * len(valid))

    def test_same_row_textafter_price_formulas_are_materialized_without_excel(self):
        source = self.write(mode="regular", rows=[
            ["0001", "1", "sku1", "商品", "url", 100, '=TRIM(_xlfn.TEXTAFTER(H3,"<=",-1))', "0 < Price <= 95"],
            ["0002", "2", "sku2", "商品", "url", 100, '=TEXTAFTER($H$4,"<=")', "0 < Price <= 94"],
            ["0003", "3", "sku3", "商品", "url", 100, '=trim(TEXTAFTER(h5,"≤",1))', "0 < Price ≤ 96"],
        ])
        before = source.read_bytes()
        inspection = inspect_campaign_files({"source_files": [str(source)]})["files"][0]
        self.assertEqual(inspection["unparseable_rows"], 0)
        result = self.run_job([source])
        self.assertTrue(result["is_complete"], result)
        self.assertEqual((result["updated_rows"], result["kept_rows"], result["removed_rows"], result["unparseable_rows"]), (3, 2, 1, 0))
        output = self.output(result).active
        self.assertEqual([output.cell(row, 7).value for row in (3, 4)], [95, 96])
        self.assertEqual(output["G3"].data_type, "n")
        self.assertEqual(source.read_bytes(), before)

    def test_textafter_formula_must_reference_recommended_price_in_same_row(self):
        formulas = ('=TEXTAFTER(H4,"<=")', '=TEXTAFTER(F3,"<=")', '=TEXTAFTER(Other!H3,"<=")',
                    '=TEXTAFTER(H3,"<=")+1', '=TEXTAFTER(H3,"<=",2)', '=TRIM(H3)', '=95',
                    '=TEXTAFTER(H3,"≤")', '=TEXTAFTER(H3,"<=",-1,0,0,"95")')
        for index, formula in enumerate(formulas):
            with self.subTest(formula=formula):
                source = self.write(name=f"拒绝公式{index}.xlsx", mode="regular", rows=[
                    ["0001", "1", "sku1", "商品", "url", 100, formula, "0 < Price <= 95"],
                ])
                result = self.run_job([source])
                self.assertEqual((result["kept_rows"], result["unparseable_rows"]), (0, 1))

    def test_plain_mode_keeps_price_formula_guard_and_recommendation_formula_is_not_evaluated(self):
        source = self.write(mode="regular", rows=[
            ["0001", "1", "sku1", "商品", "url", 100, '=TRIM(TEXTAFTER(H3,"<="))', "0 < Price <= 95"],
        ])
        plain = self.run_job([source], mode="plain")
        self.assertEqual((plain["kept_rows"], plain["unparseable_rows"]), (0, 1))
        book = load_workbook(source)
        book.active["H3"] = '="0 < Price <= 95"'
        book.save(source)
        book.close()
        result = self.run_job([source])
        self.assertEqual((result["kept_rows"], result["unparseable_rows"]), (0, 1))

    def test_instruction_detection_does_not_skip_incomplete_product_row(self):
        def extra(book):
            book.active.delete_rows(2)
        for index, first_row in enumerate((
            ["0001", "1", "s1", "商品", "url", None, HELP, "0 < Price <= 95"],
            ["库存代表当前商品SKU", None, None, None, None, None, HELP, "0 < Price <= 95"],
            ["0001", None, None, None, None, "请填写原价", "请填写活动价", None],
        )):
            with self.subTest(index=index):
                source = self.write(name=f"不完整商品{index}.xlsx", mode="regular", rows=[
                    first_row,
                    ["0002", "2", "s2", "商品", "url", 100, 95, "0 < Price <= 95"],
                ], extra=extra)
                result = self.run_job([source])
                self.assertEqual((result["total_rows"], result["unparseable_rows"], result["kept_rows"]), (2, 1, 1))

    def test_all_matching_sheets_and_other_sheets_are_preserved(self):
        def extra(book):
            regular = book.create_sheet("普通")
            regular.append(REGULAR)
            regular.append([None] * 6 + [HELP, "Campaign Recommended Price describes the range"])
            regular.append(["0002", "2", "s2", "B", "url", 100, 96, "0 < Price <= 96"])
            notes = book.create_sheet("说明")
            notes["A1"] = "保留说明内容"
        path = self.write(rows=[["0001", "1", "s1", "A", 100, 10, None, "<=95"]], extra=extra)
        result = self.run_job([path])
        self.assertEqual(result["total_rows"], 2)
        self.assertEqual(result["files"][0]["mode"], "mixed")
        self.assertEqual(len(result["files"][0]["sheets"]), 2)
        book = self.output(result)
        self.assertEqual(book.sheetnames, ["商品", "普通", "说明"])
        self.assertEqual(book["说明"]["A1"].value, "保留说明内容")

    def test_hidden_rows_styles_ids_nonprice_formulas_filter_and_table_ranges(self):
        def extra(book):
            sheet = book.active
            sheet["A4"].number_format = "@"
            sheet["A4"].font = Font(bold=True, color="AA0011")
            sheet["A4"].fill = PatternFill("solid", fgColor="FFFF00")
            sheet["B4"] = "=1+1"
            sheet.row_dimensions[3].hidden = True
            sheet.row_dimensions[4].height = 25
            sheet.auto_filter.ref = "A1:H4"
            table = Table(displayName="CampaignTable", ref="A1:H4")
            table.tableStyleInfo = TableStyleInfo(name="TableStyleMedium9", showRowStripes=True)
            sheet.add_table(table)
        path = self.write(rows=[
            ["0001", "1", "s1", "A", 100, 10, None, "<=95"],
            ["0002", "2", "s2", "B", 100, 10, None, "<=90"],
            ["0003", "3", "s3", "C", 100, 10, None, "<=96"],
        ], extra=extra)
        result = self.run_job([path])
        sheet = self.output(result).active
        self.assertEqual(result["removed_rows"], 1)
        self.assertEqual(sheet["A3"].value, "0003")
        self.assertTrue(sheet["A3"].font.bold)
        self.assertEqual(sheet["A3"].fill.fgColor.rgb, "00FFFF00")
        self.assertEqual(sheet["A3"].number_format, "@")
        self.assertEqual(sheet["B3"].value, "=1+1")
        self.assertEqual(sheet.auto_filter.ref, "A1:H3")
        self.assertEqual(sheet.tables["CampaignTable"].ref, "A1:H3")
        self.assertFalse(sheet.row_dimensions[3].hidden)
        self.assertEqual(sheet.row_dimensions[3].height, 25)

    def test_formula_and_unparseable_prices_are_excluded_with_original_formula_in_audit(self):
        path = self.write(rows=[
            ["001", "1", "s1", "A", "=50*2", 10, None, "<=95"],
            ["002", "2", "s2", "B", 100, 10, "=95", "<=96"],
            ["003", "3", "s3", "C", 100, 10, None, "<=NaN"],
            ["004", "4", "s4", "D", 100, 10, None, "<=price 97 is maximum"],
            ["005", "5", "s5", "E", -100, 10, None, "<=95"],
            ["006", "6", "s6", "F", 100, 10, None, "<=95"],
        ])
        result = self.run_job([path])
        self.assertEqual(result["unparseable_rows"], 5)
        self.assertEqual(result["kept_rows"], 1)
        sheet = self.output(result).active
        self.assertEqual(sheet["A2"].value, "006")
        report = load_workbook(result["output_file"])
        self.addCleanup(report.close)
        audit = report["筛除与异常明细"]
        self.assertIn("公式", audit["G2"].value)
        self.assertEqual(json.loads(audit["K2"].value)[4], "=50*2")
        self.assertEqual(audit["I2"].data_type, "s")
        self.assertEqual(audit["I2"].value, "=50*2")

    def test_duplicate_price_headers_fail_and_generic_headers_use_existing_price(self):
        valid = self.write("valid.xlsx", rows=[["001", "1", "s1", "A", 100, 10, None, "<=95"]])
        duplicate = self.write("duplicate.xlsx", rows=[])
        book = load_workbook(duplicate)
        book.active["I1"] = "Current Price (PHP)"
        book.save(duplicate)
        book.close()
        ambiguous = self.write("ambiguous.xlsx", rows=[])
        book = load_workbook(ambiguous)
        book.active["E1"] = "Original Price"
        book.active["F1"] = "Stock"
        book.save(ambiguous)
        book.close()
        result = self.run_job([valid, duplicate, ambiguous])
        self.assertFalse(result["is_complete"])
        self.assertEqual(result["success_count"], 2)
        self.assertEqual(result["failed_count"], 1)
        self.assertIn("歧义", result["files"][1]["error"])
        self.assertEqual(result["files"][2]["mode"], "plain")
        explicit = self.run_job([ambiguous], mode="invited")
        self.assertTrue(explicit["is_complete"])

    def test_header_position_and_chinese_currency_suffixes(self):
        path = self.root / "中文.xlsx"
        book = Workbook()
        sheet = book.active
        sheet.append(["活动信息"])
        sheet.append(["SKU", "当前价格（PHP）", "活动价格（选填）", "推荐价格\n此处填写平台推荐值"])
        sheet.append(["0003", 100, None, "≤95"])
        book.save(path)
        book.close()
        result = self.run_job([path])
        self.assertEqual(result["kept_rows"], 1)
        self.assertEqual(self.output(result).active["C3"].value, 95)
        self.assertEqual(result["files"][0]["sheets"][0]["header_row"], 2)

    def test_inspection_matches_processing_and_keeps_source_unchanged(self):
        path = self.write(mode="regular", rows=[["001", "1", "s1", "A", "url", 100, None, "0 < Price <= 95"]])
        corrupt = self.root / "bad.xlsx"
        corrupt.write_bytes(b"this is not a workbook")
        before = path.read_bytes()
        result = inspect_campaign_files({"source_files": [str(path), str(corrupt)]})
        self.assertEqual(result["file_count"], 2)
        self.assertTrue(result["files"][0]["ok"])
        self.assertFalse(result["files"][1]["ok"])
        self.assertEqual(result["files"][0]["unparseable_rows"], 0)
        self.assertEqual(result["files"][0]["missing_price_rows"], 1)
        self.assertEqual(result["files"][0]["sheets"][0]["first_data_row"], 3)
        self.assertEqual(path.read_bytes(), before)
        self.assertFalse((self.root / "Lazada活动处理").exists())

    def test_same_named_files_unique_batches_archive_and_progress(self):
        first = self.write("one/shop.xlsx", rows=[["001", "1", "s1", "A", 100, 10, None, "<=95"]])
        second = self.write("two/shop.xlsx", rows=[["002", "2", "s2", "B", 100, 10, None, "<=96"]])
        job = validate_campaign_payload({"source_files": [first, second], "output_dir": self.root / "结果"})
        messages = []
        result = run_campaign_batch(job, messages.append)
        next_result = run_campaign_batch(job)
        self.assertNotEqual(result["output_dir"], next_result["output_dir"])
        self.assertNotEqual(result["files"][0]["processed_file"], result["files"][1]["processed_file"])
        self.assertEqual(len(messages), 4)
        with ZipFile(result["archive_file"]) as archive:
            self.assertEqual(len(archive.namelist()), 3)
            self.assertIn("Excel折扣筛选汇总与异常明细.xlsx", archive.namelist())

    def test_invalid_payloads_and_thresholds(self):
        path = self.write()
        payload = {"source_files": [str(path)]}
        bad = [None, [], {}, {"source_files": str(path)}, {"source_files": [None]},
               {"source_files": [str(self.root / "none.xlsx")]}, {**payload, "mode": []},
               {**payload, "mode": "wrong"}, {**payload, "output_dir": ""},
               {**payload, "source_files": [str(path)] * 101}]
        bad += [{**payload, "threshold": value} for value in (0, 1.1, -0.1, "NaN", "Infinity", True, None, "x", [])]
        bad += [{**payload, "reprice_equal_prices": value} for value in ("false", 1, None)]
        for value in bad:
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_campaign_payload(value)
        self.assertEqual(validate_campaign_payload({**payload, "threshold": "1"}).threshold, Decimal("1"))
        self.assertEqual(len(validate_campaign_payload({"source_files": [str(path), path]}).source_files), 1)
        with patch("backend.services.lazada_campaign_workbook.MAX_FILE_BYTES", 1), self.assertRaises(ValueError):
            validate_campaign_payload(payload)

    def test_macro_binary_and_extension_are_preserved(self):
        source = self.write(rows=[["001", "1", "s1", "A", 100, 10, None, "<=95"]])
        target = source.with_suffix(".xlsm")
        with ZipFile(source) as original, ZipFile(target, "w", ZIP_DEFLATED) as macro:
            for item in original.infolist():
                macro.writestr(item, original.read(item.filename))
            macro.writestr("xl/vbaProject.bin", b"macro-preservation-test")
        result = self.run_job([target])
        self.assertTrue(result["is_complete"])
        output = Path(result["files"][0]["processed_file"])
        self.assertEqual(output.suffix, ".xlsm")
        with ZipFile(output) as bundle:
            self.assertEqual(bundle.read("xl/vbaProject.bin"), b"macro-preservation-test")

    def test_auxiliary_field_description_sheet_is_ignored(self):
        def extra(book):
            note = book.create_sheet("字段说明")
            note.append(["Field", "Description"])
            note.append(["Campaign Price", "Price submitted to a campaign"])
        path = self.write(rows=[["001", "1", "s1", "A", 100, 10, None, "<=95"]], extra=extra)
        result = self.run_job([path])
        self.assertTrue(result["is_complete"])
        self.assertEqual(self.output(result)["字段说明"]["A2"].value, "Campaign Price")

    def test_reference_formula_with_deletions_fails_safely_and_source_stays_unchanged(self):
        def extra(book):
            book.active["B3"] = "=A3"
        path = self.write(rows=[
            ["001", "1", "s1", "A", 100, 10, None, "<=94"],
            ["002", "2", "s2", "B", 100, 10, None, "<=96"],
        ], extra=extra)
        original = path.read_bytes()
        result = self.run_job([path])
        self.assertEqual(result["failed_count"], 1)
        self.assertIn("引用公式", result["files"][0]["error"])
        self.assertEqual(result["files"][0]["processed_file"], "")
        self.assertEqual(path.read_bytes(), original)

    def test_large_formatted_dimensions_fail_before_processing(self):
        def extra(book):
            book.active["A100001"] = "out of bounds"
        path = self.write(extra=extra)
        result = self.run_job([path])
        self.assertEqual(result["failed_count"], 1)
        self.assertIn("100,000", result["files"][0]["error"])

    def test_price_precision_rejects_loss_and_decimal_threshold_is_exact(self):
        path = self.write(rows=[
            ["001", "1", "s1", "A", 100, 10, None, "<=95"],
            ["002", "2", "s2", "B", "10000000000000000", 10, None, "<=10000000000000000"],
        ])
        result = self.run_job([path], threshold="0.9500000000000000000000000000000001")
        self.assertEqual(result["removed_rows"], 1)
        self.assertEqual(result["unparseable_rows"], 1)
        self.assertEqual(result["kept_rows"], 0)

    def test_data_validation_ranges_move_with_removed_rows(self):
        def extra(book):
            validation = DataValidation(type="decimal", operator="greaterThan", formula1="0")
            book.active.add_data_validation(validation)
            validation.add("G3")
        path = self.write(rows=[
            ["001", "1", "s1", "A", 100, 10, None, "<=94"],
            ["002", "2", "s2", "B", 100, 10, None, "<=96"],
        ], extra=extra)
        result = self.run_job([path])
        self.assertEqual(str(self.output(result).active.data_validations.dataValidation[0].sqref), "G2")

    def test_report_export_failure_returns_created_templates_and_recovery_details(self):
        path = self.write(rows=[["001", "1", "s1", "A", 100, 10, None, "<=95"]])
        with patch("backend.services.lazada_campaign_workbook._report", side_effect=PermissionError("locked report")):
            result = self.run_job([path])
        self.assertFalse(result["is_complete"])
        self.assertEqual(result["success_count"], 1)
        self.assertIn("汇总", result["completion_message"])
        self.assertTrue(Path(result["files"][0]["processed_file"]).is_file())
        self.assertTrue(Path(result["archive_file"]).is_file())
        self.assertEqual(result["output_file"], "")

    def test_zip_export_failure_returns_report_and_created_templates(self):
        path = self.write(rows=[["001", "1", "s1", "A", 100, 10, None, "<=95"]])
        with patch("backend.services.lazada_campaign_workbook.ZipFile", side_effect=PermissionError("locked zip")):
            result = self.run_job([path])
        self.assertFalse(result["is_complete"])
        self.assertIn("ZIP", result["completion_message"])
        self.assertTrue(Path(result["output_file"]).is_file())
        self.assertEqual(result["files"][0]["audit_file"], result["output_file"])
        self.assertEqual(result["archive_file"], "")

    def test_valid_and_malformed_activity_sheets_fail_as_a_whole(self):
        def extra(book):
            malformed = book.create_sheet("缺少原价")
            malformed.append(["Seller SKU", "Campaign Price", "Recommended Price"])
            malformed.append(["unscreened-sku", 1, "<=1"])
        path = self.write(rows=[["001", "1", "s1", "A", 100, 10, None, "<=95"]], extra=extra)
        result = self.run_job([path])
        self.assertEqual(result["failed_count"], 1)
        self.assertIn("缺少原价", result["files"][0]["error"])
        self.assertEqual(result["files"][0]["processed_file"], "")

    def test_unused_regular_recommended_reference_formula_blocks_unsafe_row_move(self):
        path = self.write(mode="regular", rows=[
            ["001", "1", "s1", "A", "url", 100, 94, "0 < Price <= 94"],
            ["002", "2", "s2", "B", "url", 100, 96, "=F4*0.97"],
        ])
        result = self.run_job([path])
        self.assertEqual(result["failed_count"], 1)
        self.assertIn("H4", result["files"][0]["error"])

    def test_removed_price_formula_does_not_block_other_valid_sheets(self):
        def extra(book):
            regular = book.create_sheet("普通")
            regular.append(REGULAR)
            regular.append([None] * 6 + [HELP, "Campaign Recommended Price describes the range"])
            regular.append(["002", "2", "s2", "B", "url", 100, "=F3*0.96", "0 < Price <= 96"])
        path = self.write(rows=[["001", "1", "s1", "A", 100, 10, None, "<=94"]], extra=extra)
        result = self.run_job([path])
        self.assertTrue(result["is_complete"])
        self.assertEqual(result["removed_rows"], 1)
        self.assertEqual(result["unparseable_rows"], 1)

    def test_large_alternating_exclusions_preserve_order_links_and_metadata(self):
        size = 1000
        def extra(book):
            sheet = book.active
            sheet.merge_cells("I1:J1")
            sheet["I1"] = "保留标题"
            sheet["I1"].font = Font(bold=True)
            sheet.merge_cells("I1000:J1000")
            sheet["I1000"] = "保留合并备注"
            sheet["I1000"].font = Font(bold=True)
            sheet["A1000"].hyperlink = "https://example.org/product/998"
            sheet["A1000"].font = Font(bold=True, color="FF0011")
            sheet["D1000"].comment = Comment("保留商品备注", "test")
            sheet["C1000"] = "=1+1"
            sheet.row_dimensions[1000].height = 33
            sheet.row_dimensions[1000].hidden = True
            sheet.auto_filter.ref = "A1:J1001"
            table = Table(displayName="LargeCampaignTable", ref="A1:H1001")
            table.tableStyleInfo = TableStyleInfo(name="TableStyleMedium9", showRowStripes=True)
            sheet.add_table(table)
            validation = DataValidation(type="decimal", operator="greaterThan", formula1="0")
            sheet.add_data_validation(validation)
            validation.add("G1000")
        rows = [[f"SKU-{index:05d}", str(index), f"shop-{index}", "商品", 100, 10, None,
                 "<=95" if index % 2 == 0 else "<=90"] for index in range(size)]
        path = self.write(rows=rows, extra=extra)
        original = path.read_bytes()
        result = self.run_job([path])
        self.assertEqual(result["kept_rows"], 500)
        self.assertEqual(result["removed_rows"], 500)
        self.assertEqual(result["updated_rows"], 1000)
        sheet = self.output(result).active
        self.assertEqual([sheet.cell(row, 1).value for row in range(2, 502)],
                         [f"SKU-{index:05d}" for index in range(0, size, 2)])
        self.assertEqual(sheet["A501"].hyperlink.ref, "A501")
        self.assertEqual(sheet["A501"].hyperlink.target, "https://example.org/product/998")
        self.assertTrue(sheet["A501"].font.bold)
        self.assertEqual(sheet["D501"].comment.text, "保留商品备注")
        self.assertEqual(sheet["C501"].value, "=1+1")
        self.assertTrue(sheet.row_dimensions[501].hidden)
        self.assertEqual(sheet.row_dimensions[501].height, 33)
        self.assertEqual(sheet.auto_filter.ref, "A1:J501")
        self.assertEqual(sheet.tables["LargeCampaignTable"].ref, "A1:H501")
        self.assertEqual(str(sheet.data_validations.dataValidation[0].sqref), "G501")
        self.assertIn("I1:J1", {str(ref) for ref in sheet.merged_cells.ranges})
        self.assertEqual(sheet["I1"].value, "保留标题")
        self.assertIn("I501:J501", {str(ref) for ref in sheet.merged_cells.ranges})
        self.assertEqual(sheet["I501"].value, "保留合并备注")
        self.assertTrue(sheet["I501"].font.bold)
        self.assertEqual(path.read_bytes(), original)

    def test_blank_generic_template_can_be_filled_and_filtered_in_auto_mode(self):
        exported = export_campaign_template({"output_dir": self.root / "模板"})
        source = Path(exported["output_file"])
        self.assertTrue(exported["ok"])
        book = load_workbook(source)
        sheet = book.active
        self.assertEqual(sheet.max_row, 1)
        self.assertEqual([cell.value for cell in sheet[1]], ["SKU", "商品名称", "原价", "活动价", "推荐价"])
        self.assertEqual(sheet.freeze_panes, "A2")
        sheet.append(["0001", "保留商品", 100, 95, "<=1"])
        sheet.append(["0002", "剔除商品", 100, 94.99, 100])
        book.save(source)
        book.close()
        before = source.read_bytes()
        result = self.run_job([source])
        self.assertTrue(result["is_complete"], result)
        self.assertEqual(result["files"][0]["mode"], "plain")
        self.assertEqual((result["kept_rows"], result["removed_rows"], result["updated_rows"]), (1, 1, 0))
        sheet = self.output(result).active
        self.assertEqual((sheet["A2"].value, sheet["D2"].value), ("0001", 95))
        self.assertIn("字段说明", self.output(result).sheetnames)
        self.assertEqual(source.read_bytes(), before)
        self.assertNotEqual(export_campaign_template({"output_dir": self.root / "模板"})["path"], str(source))

    def test_generic_english_and_chinese_aliases(self):
        for index, (base, price) in enumerate((("Base Price", "Discount Price"), ("List Price", "Sale Price"),
                                              ("商品原价", "折后价"), ("原售价", "促销价"))):
            with self.subTest(base=base, price=price):
                source = self.root / f"generic{index}.xlsx"
                book = Workbook()
                book.active.append(["SKU", base, price])
                book.active.append(["001", 100, 95])
                book.save(source)
                book.close()
                result = self.run_job([source])
                self.assertTrue(result["is_complete"], result)
                self.assertEqual(result["kept_rows"], 1)
                self.assertEqual(result["files"][0]["mode"], "plain")

    def test_plain_ignores_optional_recommended_headers_and_does_not_fill_missing(self):
        source = self.root / "已有价.xlsx"
        book = Workbook()
        book.active.append(["SKU", "原价", "活动价", "推荐价", "Recommended Price", "最高活动价"])
        book.active.append(["001", 100, 95, "无效推荐", "0 < Price <= 50", 99])
        book.active.append(["002", 100, None, 99, 99, 99])
        book.save(source)
        book.close()
        result = self.run_job([source], mode="plain")
        self.assertTrue(result["is_complete"], result)
        self.assertEqual((result["kept_rows"], result["unparseable_rows"], result["updated_rows"]), (1, 1, 0))
        self.assertEqual(self.output(result).active["C2"].value, 95)
        report = load_workbook(result["output_file"])
        self.addCleanup(report.close)
        self.assertIn("缺少活动价", report["筛除与异常明细"]["G2"].value)

    def test_explicit_recommended_mode_fills_generic_template(self):
        source = Path(export_campaign_template({"output_dir": self.root})["path"])
        book = load_workbook(source)
        book.active.append(["001", "商品", 100, None, "<=95"])
        book.save(source)
        book.close()
        result = self.run_job([source], mode="invited")
        self.assertEqual((result["kept_rows"], result["updated_rows"]), (1, 1))
        self.assertEqual(self.output(result).active["D2"].value, 95)

    def test_blank_template_has_no_sample_products_and_export_validation(self):
        source = Path(export_campaign_template({"output_dir": self.root})["path"])
        result = self.run_job([source])
        self.assertTrue(result["is_complete"], result)
        self.assertEqual((result["total_rows"], result["unparseable_rows"]), (0, 0))
        for payload in (None, [], {}, {"output_dir": ""}, {"output_dir": source}):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                export_campaign_template(payload)


if __name__ == "__main__":
    unittest.main()
