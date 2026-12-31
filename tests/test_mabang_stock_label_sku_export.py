from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import httpx
import openpyxl

from backend.app_bridge import AccountRequiredError, AppBridge
from backend.core.mabang_client import MabangApiError, MabangClient
from backend.output_paths import default_output_directories, directory_scope_key
from backend.services.mabang_stock_label_sku_export import (
    DETAIL_HEADERS,
    MAX_ROWS_PER_PAGE,
    SKU_ONLY_HEADERS,
    SUMMARY_SHEET_NAME,
    StockLabelOption,
    StockLabelSkuExportJob,
    TOOL,
    build_stock_label_query_payload,
    build_workbook,
    collect_label_rows,
    parse_stock_label_options,
    safe_sheet_name,
    validate_export_payload,
)

STOCK_PAGE_HTML = """
<html><body>
  <ul class="logistics-ul" id="logistics-ul-label">
    <li class="active stock-search-form-click" onclick="$('#labelId').val('');"><a>全部</a></li>
    <li class="stock-search-form-click" onclick="$('#labelId').val('0');"><a>分类未设置</a></li>
    <li class="stock-search-form-click" data-id="1050520" onclick="$('#labelId').val('1050520');"><a>菲律宾4.5/kg</a></li>
    <li class="stock-search-form-click" data-id="1056185" onclick="$('#labelId').val('1056185');"><a>菲律宾7.5/kg</a></li>
    <li class="stock-search-form-click" data-id="1050520" onclick="$('#labelId').val('1050520');"><a>重复标签</a></li>
    <li class="stock-search-form-click" data-id="1042303" onclick="$('#labelId').val('1042303');"><a>菲律宾猫砂2/kg</a></li>
  </ul>
  <ul class="dropdown-menu">
    <li data-id="创建时间"><a>创建时间</a></li>
    <li data-id="库存sku排序"><a>库存sku排序</a></li>
  </ul>
</body></html>
"""


def _make_stock_row(sku: str, idx: int = 1) -> dict:
    return {
        "stockSku": sku,
        "nameCN": f"商品{idx}",
        "salesSkuNew": f"00MAIN{idx}" if idx % 2 else "--",
        "status": "3",
        "statusText": "正常销售",
        "developerIdText": "A0101-测试开发",
        "salesIdText": "--",
        "defaultCost": "12.50",
        "weight": "350.00",
        "stockQuantity": 42,
        "timeCreated": "2026-01-15 10:00:00",
        "labelName": "菲律宾4.5/kg",
    }


class ParseLabelOptionsTests(unittest.TestCase):
    def test_parses_only_label_container_and_skips_unrelated_dropdowns(self) -> None:
        options = parse_stock_label_options(STOCK_PAGE_HTML)
        self.assertEqual([o.id for o in options], ["1050520", "1056185", "1042303"])
        self.assertEqual([o.name for o in options], ["菲律宾4.5/kg", "菲律宾7.5/kg", "菲律宾猫砂2/kg"])

    def test_falls_back_to_onclick_labelid_when_ul_id_missing(self) -> None:
        html = '<ul><li data-id="9001" onclick="$(\'#labelId\').val(\'9001\');"><a>泰国2.5/kg</a></li></ul>'
        options = parse_stock_label_options(html)
        self.assertEqual([(o.id, o.name) for o in options], [("9001", "泰国2.5/kg")])

    def test_raises_when_no_labels_found(self) -> None:
        with self.assertRaises(MabangApiError):
            parse_stock_label_options("<html><body>无权限页面</body></html>")


class PayloadValidationTests(unittest.TestCase):
    def _payload(self, **overrides) -> dict:
        data = {
            "username": "u",
            "password": "p",
            "label_ids": ["1050520", "1050520", "1042303"],
            "output_dir": "C:/out",
        }
        data.update(overrides)
        return data

    def test_validates_defaults_and_deduplicates_label_ids(self) -> None:
        job = validate_export_payload(self._payload())
        self.assertEqual(job.label_ids, ("1050520", "1042303"))
        self.assertEqual(job.status, "")
        self.assertEqual(job.export_mode, "per_label_sheet")
        self.assertEqual(job.column_mode, "sku_only")
        self.assertFalse(job.include_summary_sheet)

    def test_rejects_invalid_inputs(self) -> None:
        cases = (
            ({"username": ""}, "请输入马帮账号"),
            ({"password": ""}, "请输入马帮密码"),
            ({"label_ids": []}, "至少选择一个"),
            ({"status": "99"}, "商品状态"),
            ({"export_mode": "bad"}, "分表方式"),
            ({"column_mode": "bad"}, "导出列模式"),
            ({"output_dir": "relative/path"}, "完整的输出目录"),
        )
        for overrides, msg in cases:
            with self.subTest(msg=msg):
                with self.assertRaisesRegex(ValueError, msg):
                    validate_export_payload(self._payload(**overrides))

    def test_query_payload_clamps_rows_per_page_to_100(self) -> None:
        pairs = dict(build_stock_label_query_payload(label_id="1050520", status="3", page=2, rows_per_page=500))
        self.assertEqual(pairs["labelId"], "1050520")
        self.assertEqual(pairs["status"], "3")
        self.assertEqual(pairs["page"], "2")
        self.assertEqual(pairs["rowsPerPage"], str(MAX_ROWS_PER_PAGE))


class PaginationIntegrityTests(unittest.TestCase):
    def _client_with_responses(self, responses: list[dict]) -> MabangClient:
        iterator = iter(responses)

        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=next(iterator))

        client = MabangClient(
            "https://900853.private.mabangerp.com",
            client=httpx.Client(transport=httpx.MockTransport(handler)),
        )
        client._logged_in = True
        return client

    def test_paginates_across_100_row_cap(self) -> None:
        page1_rows = [_make_stock_row(f"000SKU{i:04d}", i) for i in range(100)]
        page2_rows = [_make_stock_row(f"000SKU{i:04d}", i) for i in range(100, 125)]
        client = self._client_with_responses([
            {"success": True, "stockData": page1_rows, "pageHtml": "<div>共 125 条 1/2 页</div>"},
            {"success": True, "stockData": page2_rows, "pageHtml": "<div>共 125 条 2/2 页</div>"},
        ])
        try:
            rows, _ = collect_label_rows(
                client,
                referer="https://private-amz.mabangerp.com/index.php?mod=stock.list",
                label=StockLabelOption("1050520", "菲律宾4.5/kg"),
            )
            self.assertEqual(len(rows), 125)
            self.assertEqual(rows[0]["库存SKU"], "000SKU0000")
            self.assertEqual(rows[-1]["库存SKU"], "000SKU0124")
        finally:
            client.close()

    def test_handles_empty_category_cleanly(self) -> None:
        client = self._client_with_responses([
            {"success": True, "pageHtml": False, "message": "<div>暂无内容！</div>"},
        ])
        try:
            rows, _ = collect_label_rows(
                client,
                referer="https://private-amz.mabangerp.com/index.php?mod=stock.list",
                label=StockLabelOption("1099999", "空分类"),
            )
            self.assertEqual(rows, [])
        finally:
            client.close()

    def test_retries_whole_label_when_total_changes_mid_pagination(self) -> None:
        batch1 = [_make_stock_row(f"SKU{i:04d}", i) for i in range(100)]
        batch2 = [_make_stock_row(f"SKU{i:04d}", i) for i in range(100, 110)]
        client = self._client_with_responses([
            # Attempt 1: total changes from 110 to 111 on page 2
            {"success": True, "stockData": batch1, "pageHtml": "<div>共 110 条 1/2 页</div>"},
            {"success": True, "stockData": batch2, "pageHtml": "<div>共 111 条 2/2 页</div>"},
            # Attempt 2: stable 110
            {"success": True, "stockData": batch1, "pageHtml": "<div>共 110 条 1/2 页</div>"},
            {"success": True, "stockData": batch2, "pageHtml": "<div>共 110 条 2/2 页</div>"},
        ])
        try:
            with patch("backend.services.mabang_stock_label_sku_export.time.sleep"):
                rows, _ = collect_label_rows(
                    client,
                    referer="https://private-amz.mabangerp.com/index.php?mod=stock.list",
                    label=StockLabelOption("1050520", "菲律宾4.5/kg"),
                )
            self.assertEqual(len(rows), 110)
        finally:
            client.close()

    def test_rejects_early_truncated_pagination(self) -> None:
        client = self._client_with_responses([
            {"success": True, "stockData": [_make_stock_row("SKU1")], "pageHtml": "<div>共 50 条 1/1 页</div>"},
        ])
        try:
            with self.assertRaisesRegex(MabangApiError, "提前结束"):
                collect_label_rows(
                    client,
                    referer="https://private-amz.mabangerp.com/index.php?mod=stock.list",
                    label=StockLabelOption("1050520", "菲律宾4.5/kg"),
                )
        finally:
            client.close()


class WorkbookGenerationTests(unittest.TestCase):
    def test_per_label_sheet_sanitizes_names_and_preserves_leading_zeros(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "out.xlsx"
            job = StockLabelSkuExportJob(
                username="u",
                password="p",
                label_ids=("1", "2"),
                output_dir=Path(tmp),
                export_mode="per_label_sheet",
                column_mode="sku_only",
                include_summary_sheet=False,
            )
            exported = [
                (StockLabelOption("1", "菲律宾4.5/kg"), [{"库存SKU": "037166123472"}, {"库存SKU": "000123"}]),
                (StockLabelOption("2", "菲律宾猫砂2/kg"), [{"库存SKU": "037166123472"}]),
            ]
            summaries, total, unique = build_workbook(output_path=out, job=job, exported=exported)

            self.assertEqual(total, 3)
            self.assertEqual(unique, 2)
            self.assertEqual([s.sheet_name for s in summaries], ["菲律宾4.5／kg", "菲律宾猫砂2／kg"])
            wb = openpyxl.load_workbook(out)
            try:
                self.assertEqual(wb.sheetnames, ["菲律宾4.5／kg", "菲律宾猫砂2／kg"])
                ws = wb["菲律宾4.5／kg"]
                self.assertEqual(ws.cell(1, 1).value, SKU_ONLY_HEADERS[0])
                self.assertEqual(ws.cell(2, 1).value, "037166123472")
                self.assertEqual(ws.cell(2, 1).data_type, "s")
                self.assertEqual(ws.cell(3, 1).value, "000123")
            finally:
                wb.close()

    def test_single_sheet_with_details_and_summary_sheet(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "single.xlsx"
            job = StockLabelSkuExportJob(
                username="u",
                password="p",
                label_ids=("1",),
                output_dir=Path(tmp),
                status="3",
                export_mode="single_sheet",
                column_mode="with_details",
                include_summary_sheet=True,
            )
            row = {
                "库存SKU": "00998877",
                "商品中文名称": "测试商品",
                "主SKU": "001122",
                "状态": "正常销售",
                "开发员": "A0101-开发",
                "销售员": "",
                "统一成本价": "12.50",
                "重量(g)": "350.00",
                "库存数量": "42",
                "创建时间": "2026-01-01 00:00:00",
                "所属自定义分类": "菲律宾4.5/kg",
            }
            summaries, total, unique = build_workbook(
                output_path=out,
                job=job,
                exported=[(StockLabelOption("1", "菲律宾4.5/kg"), [row])],
                failed=[{"label_id": "2", "label_name": "失败分类", "error": "超时"}],
            )
            self.assertEqual((len(summaries), total, unique), (1, 1, 1))
            wb = openpyxl.load_workbook(out)
            try:
                self.assertEqual(wb.sheetnames, [SUMMARY_SHEET_NAME, "自定义分类SKU汇总"])
                data_ws = wb["自定义分类SKU汇总"]
                headers = tuple(data_ws.cell(1, c).value for c in range(1, len(DETAIL_HEADERS) + 2))
                self.assertEqual(headers, ("自定义分类", *DETAIL_HEADERS))
                self.assertEqual(data_ws.cell(2, 2).value, "00998877")
                self.assertEqual(data_ws.cell(2, 2).data_type, "s")
                self.assertEqual(data_ws.cell(2, 8).value, 12.5)
                self.assertEqual(data_ws.cell(2, 10).value, 42)
            finally:
                wb.close()

    def test_safe_sheet_name_deduplicates_collisions(self) -> None:
        used: set[str] = set()
        first = safe_sheet_name("A/B", used)
        second = safe_sheet_name("A／B", used)
        self.assertEqual(first, "A／B")
        self.assertEqual(second, "A／B_2")


class BridgeAndOutputPathTests(unittest.TestCase):
    def test_output_path_scope_registered(self) -> None:
        self.assertEqual(directory_scope_key(TOOL), f"{TOOL}:output")
        self.assertIn("马帮自定义分类SKU导出", default_output_directories(TOOL)["output_dir"])

    def test_bridge_starts_task_and_handles_missing_account(self) -> None:
        bridge = AppBridge.__new__(AppBridge)
        bridge.config_store = Mock()
        bridge.config_store.load.return_value = Mock(tool_output_dirs={})
        bridge.tasks = Mock()
        bridge.tasks.start.return_value = {"ok": True, "task_id": "t-1"}

        with patch.object(
            AppBridge,
            "_payload_with_account",
            side_effect=AccountRequiredError("mabang", "请先绑定并选择马帮账号"),
        ):
            missing = bridge.start_stock_label_sku_export({})
        self.assertFalse(missing["ok"])
        self.assertTrue(missing["requires_account"])

        payload = {
            "username": "u",
            "password": "p",
            "label_ids": ["1050520"],
            "output_dir": "C:/out",
        }
        with patch.object(AppBridge, "_payload_with_account", return_value=payload):
            started = bridge.start_stock_label_sku_export({"account_id": "acc-1"})
        self.assertTrue(started["ok"])
        self.assertEqual(bridge.tasks.start.call_args.kwargs["tool"], TOOL)


if __name__ == "__main__":
    unittest.main()
