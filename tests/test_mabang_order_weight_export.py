from __future__ import annotations

from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import parse_qs

import httpx
from openpyxl import Workbook, load_workbook

from backend.core.mabang_client import MabangApiError, MabangClient
from backend.services import mabang_order_weight_api as api
from backend.services import mabang_order_weight_export as service


NAMES = {"101": "LZ泰国001", "102": "LZ跨境泰国002", "201": "LZ跨境马来001", "301": "SP泰国001"}
FIELDS = ("uq135", "uq101", "uq255", "uq143", "uq169", "uq194")


def native_excel(rows, headers=api.HEADERS):
    book = Workbook()
    book.active.append(headers)
    for row in rows:
        book.active.append(row)
    stream = BytesIO()
    book.save(stream)
    book.close()
    return stream.getvalue()


class OrderAPI:
    def __init__(self):
        self.queries = []
        self.exports = []
        self.download = b""
        self.orders = [
            # 跨店的相同订单号均须保留，零重量和空重量须区分。
            ("101", "00012345678901234567891", "2024-02-29 22:00:00", "0", None, "-5.25%", "否"),
            ("102", "00012345678901234567891", "2024-02-29 22:01:00", "201.5", "250", "0%", "是"),
            ("102", "00012345678901234567892", "2024-02-29 22:02:00", "11", "12", "2.5%", "否"),
            ("201", "00012345678901234567893", "2024-03-01 00:30:05", "310", "320", None, "是"),
            ("301", "excluded-platform", "2024-03-01 00:30:05", "1", "2", None, "否"),
        ]
        self.break_query = ""
        self.drop_last = False

    def handle(self, request):
        mod = request.url.params.get("mod", "")
        form = parse_qs(request.content.decode(), keep_blank_values=True)
        if mod == "main.doLogin":
            return httpx.Response(200, json={"success": True})
        if mod == "order.list":
            options = "".join(f'<label><input name="shopIdMultiple[]" value="{key}" '
                              f'data-platform-id="{17 if key == "301" else 7}"><span class="text">{name}</span></label>'
                              for key, name in NAMES.items())
            return httpx.Response(200, text=(
                "<script>var orderPageKey = 'test-key';</script>"
                '<li class="active" data-id="4">已发货</li>'
                '<label><input name="platformId[]" value="7"><span>Lazada</span></label>'
                '<label><input name="platformId[]" value="17"><span>Shopee</span></label>' + options + options
            ))
        if mod == "order.oTc":
            self.queries.append(form)
            page, size = int(form["page"][0]), int(form["rowsPerPage"][0])
            filtered = [r for r in self.orders if r[0] in form["Order.shops[]"]
                        and form["startTime1"][0] <= r[2] <= form["endTime1"][0]]
            batch = filtered[(page - 1) * size:page * size]
            if self.break_query == "short":
                batch = batch[:1]
            if self.break_query == "duplicate" and page > 1:
                batch = filtered[:len(batch)]
            rows = [{"shopId": r[0], "shopIdText": NAMES[r[0]], "platformId": "7",
                     "id": r[0] + r[1], "platformOrderId": r[1], "expressTime": r[2][:16]} for r in batch]
            if self.break_query == "wrong shop" and rows:
                rows[0]["shopId"] = "301"
            if self.break_query == "wrong month" and rows:
                rows[0]["expressTime"] = "2024-04-01 00:00"
            return httpx.Response(200, json={"success": True, "pageCount": len(filtered),
                                            "rowsPerPage": size, "page": page, "orderDataList": rows})
        if mod == "order.exportOrderByTemplate":
            fields = "".join(f'<label><input name="fieldlabel" value="{code}"><span>{name}</span></label>'
                             for code, name in zip(FIELDS, api.HEADERS))
            return httpx.Response(200, text='<form id="theform"><input type="hidden" name="templateId" value="0">'
                                            + fields + "</form>")
        if mod == "order.doExportByTemplateData":
            if "step1" in form:
                self.exports.append(form)
                numbers = form["orderIds"][0].splitlines()
                rows = [(NAMES[r[0]], r[1], *r[3:]) for r in self.orders if r[1] in numbers]
                self.download = native_excel(rows[:-1] if self.drop_last else rows)
                return httpx.Response(200, json={"success": True, "success_type": 2, "sn": "test", "subtask_num": 1})
            if "step2" in form:
                return httpx.Response(200, json={"success": True})
            if "step3" in form:
                return httpx.Response(200, json={"success": True, "async": "true", "taskId": "test"})
            if "step4" in form:
                return httpx.Response(200, json={"success": True, "state": True, "file_url": "/test.xlsx"})
        if request.url.path == "/test.xlsx":
            return httpx.Response(200, content=self.download)
        if request.method == "GET" and (request.url.path == "/index.htm" or mod == "main.plogin"):
            return httpx.Response(200, text="")
        raise AssertionError(f"Unexpected test endpoint {mod}")


class WeightExportTests(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.server = OrderAPI()
        transport = httpx.Client(transport=httpx.MockTransport(self.server.handle))
        self.addCleanup(transport.close)
        client = MabangClient("https://erp.example", client=transport)
        self.enterContext(patch.object(service, "MabangClient", return_value=client))
        self.enterContext(patch.object(api, "PAGE_SIZE", 2))
        self.enterContext(patch.object(api, "EXPORT_BATCH", 2))
        self.payload = dict(username="test", password="test", platform_ids=["7"], countries=["TH", "MY", "PH"],
                            start_time="2024-02-29T22:00", end_time="2024-03-01T00:30:05", output_dir=str(self.folder))

    def run_job(self, **changes):
        return service.run_export(service.validate_job({**self.payload, **changes}), lambda _: None)

    def test_default_previous_month_in_beijing_and_full_boundaries(self):
        self.assertEqual(service.default_period(datetime(2024, 2, 29, 17, tzinfo=timezone.utc)), {
            "start_time": "2024-02-01 00:00:00", "end_time": "2024-02-29 23:59:59"})
        self.assertEqual(service.default_period(datetime(2026, 1, 4))["start_time"], "2025-12-01 00:00:00")
        for changes in ({"countries": []}, {"countries": ["XX"]}, {"platform_ids": []},
                        {"start_time": "2023-02-29 00:00"}, {"end_time": "2024-02-28 23:59:59"}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.run_job(**changes)
        self.assertFalse(self.server.queries)

    def test_site_aliases_and_ambiguous_names(self):
        for name, expected in (("LZ跨境泰国001", {"TH"}), ("SP跨境菲律宾", {"PH"}), ("SP-MY12", {"MY"}),
                               ("TK印度尼西亚", {"ID"}), ("LZVN007", {"VN"}), ("LZ泰国-PH001", {"TH", "PH"}),
                               ("LZ-VideoShop", set())):
            self.assertEqual(service.shop_countries(name), expected)
        options = service.platform_options("test", "test")
        self.assertEqual(options[0]["shops"]["TH"], 2)
        with patch.dict(NAMES, {"101": "LZ泰国-PH001"}), self.assertRaisesRegex(MabangApiError, "多个站点"):
            self.run_job()

    def test_cross_month_export_and_real_template_fields(self):
        with patch.object(service, "SHEET_CAPACITY", 2):
            result = self.run_job()
        self.assertEqual(result["order_count"], 4)
        self.assertEqual([item["orders"] for item in result["summary"]], [3, 0, 0, 0, 1, 0])
        book = load_workbook(result["output_file"])
        self.addCleanup(book.close)
        self.assertEqual(book.sheetnames, ["2024-02", "2024-02_2", "2024-03"])
        for sheet in book:
            self.assertEqual(tuple(c.value for c in sheet[1]), api.HEADERS)
        ws = book.worksheets[0]
        self.assertEqual(ws["B2"].value, "00012345678901234567891")
        self.assertEqual(ws["B3"].value, ws["B2"].value)
        self.assertNotEqual(ws["A2"].value, ws["A3"].value)
        self.assertEqual(ws["C2"].value, 0)
        self.assertIsNone(ws["D2"].value)
        self.assertAlmostEqual(ws["E2"].value, -0.0525)
        self.assertEqual(ws["E2"].number_format, "0.00%")
        for query in self.server.queries:
            self.assertEqual(query["queryTime"], ["expressTime"])
            self.assertEqual(query["tabId"], ["222"])
            self.assertEqual(query["Order.orderStatus"], [""])
            self.assertEqual(query["platformId[]"], ["7"])
            self.assertEqual(query["Order.shops[]"], query["shopIdMultiple[]"])
            self.assertNotIn("301", query["Order.shops[]"])
        self.assertEqual(self.server.queries[0]["endTime1"], ["2024-02-29 23:59:59"])
        self.assertEqual(self.server.queries[-1]["startTime1"], ["2024-03-01 00:00:00"])
        for form in self.server.exports:
            self.assertEqual(form["map-uq[]"], list(FIELDS))
            self.assertEqual(form["map-name[]"], list(api.HEADERS))

    def test_incomplete_results_never_publish_partial_file(self):
        for reason in ("short", "duplicate", "wrong shop", "wrong month"):
            self.server.break_query = reason
            with self.subTest(reason=reason), self.assertRaises(MabangApiError):
                self.run_job()
            self.assertEqual(list(self.folder.iterdir()), [])
        self.server.break_query = ""
        self.server.drop_last = True
        with self.assertRaisesRegex(MabangApiError, "订单编号不一致"):
            self.run_job()
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_no_shops_cannot_broaden_query_and_empty_month_has_headers(self):
        with self.assertRaisesRegex(MabangApiError, "没有匹配"):
            self.run_job(countries=["VN", "ID"])
        self.assertFalse(self.server.queries)
        result = self.run_job(start_time="2024-04-01T00:00", end_time="2024-04-30T23:59:59")
        self.assertEqual(result["order_count"], 0)
        self.assertFalse(self.server.exports)
        book = load_workbook(result["output_file"])
        self.addCleanup(book.close)
        self.assertEqual(list(book.active.values), [api.HEADERS])

    def test_missing_native_fields_cannot_shift_values(self):
        content = native_excel([["Example", "001", "0"]], headers=("店铺名", "订单编号", "重量"))
        with self.assertRaisesRegex(MabangApiError, "六个字段"):
            api.read_weight_rows(content, [("Example", "001")])

    def test_native_export_can_return_the_same_number_from_another_shop(self):
        rows = [("Selected", "001", 12, 10, "2%", "是"), ("Another", "001", 10, 20, "0%", "否")]
        self.assertEqual(api.read_weight_rows(native_excel(rows), [("Selected", "001")]), [rows[0]])
        with self.assertRaisesRegex(MabangApiError, "订单编号不一致"):
            api.read_weight_rows(native_excel(rows[1:]), [("Selected", "001")])
