from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from openpyxl import Workbook, load_workbook

from backend import app_bridge
from backend.app_bridge import AppBridge
from backend.config_store import AppSettings, BoundAccount, ConfigStore
from backend.services import mabang_order_logistics_query as service


def write_xlsx(path: Path, rows: list[list[object]], sheet_name: str = "订单号") -> None:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = sheet_name
    for row in rows:
        sheet.append(row)
    workbook.save(path)


def make_raw_order(
    order_id: str,
    order_no: str,
    *,
    weight: object = 510,
    channel: str = "tiktok 线上发货（泰国剩下）",
    company: str = "TikTok线上发货",
    shipping_service: str = "J&T Express",
    track_number: str = "JTTH205976881773",
    warehouse: str = "TH04",
    shop: str = "裴鑫月-TK泰国本土052-TH005",
    platform: str = "TikTokShop",
    ship_time: str = "2026-09-30 16:19",
    status_text: str = "已发货",
    html_override: str | None = None,
) -> dict[str, object]:
    if html_override is None:
        title = f"{channel}【{company}】" if company else channel
        html = (
            f'<div class="all-content-box"><p class="mb0 logisticsChannelText" title="{title}">{title}</p></div>'
            f'<p class="mb0"><a data-field="trackNumber">{track_number}</a></p>'
        )
    else:
        html = html_override
    return {
        "id": order_id,
        "platformOrderId": order_no,
        "shopIdText": shop,
        "platformIdText": platform,
        "orderWeight": weight,
        "cansend1logisticsHtml": html,
        "shippingService": shipping_service,
        "trackNumber": track_number,
        "shippingWarehouse": warehouse,
        "expressTime": ship_time,
        "showOrderStatusText": status_text,
    }


class OrderLogisticsParsingTests(unittest.TestCase):
    def test_parse_pasted_orders_dedupes_skips_headers_and_limits_to_10000(self) -> None:
        raw = "\n".join(
            [
                "订单编号",
                "586332999930381510, 586327051757847582",
                "586332999930381510",
                "无效",
                "586325532570649767；586321683243435054",
            ]
        )
        numbers, duplicates, invalid = service.parse_pasted_order_numbers(raw)
        self.assertEqual(
            numbers,
            (
                "586332999930381510",
                "586327051757847582",
                "586325532570649767",
                "586321683243435054",
            ),
        )
        self.assertEqual(duplicates, 1)
        self.assertEqual(invalid, 1)

    def test_validate_paste_limit_10000_allowed_and_10001_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            orders_10000 = "\n".join(f"ORD{index:010d}" for index in range(10_000))
            job = service.validate_order_logistics_payload(
                {
                    "username": "u",
                    "password": "p",
                    "order_text": orders_10000,
                    "output_dir": temp_dir,
                }
            )
            self.assertEqual(len(job.order_numbers), 10_000)
            self.assertEqual(job.input_mode, "paste")

            orders_10001 = "\n".join(f"ORD{index:010d}" for index in range(10_001))
            with self.assertRaisesRegex(ValueError, "10000"):
                service.validate_order_logistics_payload(
                    {
                        "username": "u",
                        "password": "p",
                        "order_text": orders_10001,
                        "output_dir": temp_dir,
                    }
                )

    def test_validate_file_import(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            source = Path(temp_dir) / "orders.xlsx"
            write_xlsx(source, [["订单编号"], ["586332999930381510"], ["586327051757847582"]])
            job = service.validate_order_logistics_payload(
                {
                    "username": "u",
                    "password": "p",
                    "source_file": str(source),
                    "output_dir": temp_dir,
                }
            )
            self.assertEqual(job.order_numbers, ("586332999930381510", "586327051757847582"))
            self.assertEqual(job.input_mode, "file")

    def test_parse_logistics_html_variants_and_no_product_weight(self) -> None:
        row1 = service.order_row_from_raw(make_raw_order("1", "586332999930381510"))
        self.assertEqual(row1.logistics_channel, "tiktok 线上发货（泰国剩下）")
        self.assertEqual(row1.logistics_company, "TikTok线上发货")
        self.assertEqual(row1.order_weight, "510")
        self.assertEqual(row1.track_number, "JTTH205976881773")
        self.assertFalse(hasattr(row1, "product_weight"))

        # Channel without 【公司】 brackets
        row2 = service.order_row_from_raw(
            make_raw_order("2", "ORD002", company="", channel="SPX Express")
        )
        self.assertEqual(row2.logistics_channel, "SPX Express")
        self.assertEqual(row2.logistics_company, "")

        # Fallback when HTML is empty and '--' placeholders exist
        row3 = service.order_row_from_raw(
            {
                "id": "3",
                "platformOrderId": "ORD003",
                "shopIdText": "测试店",
                "platformIdText": "Shopee",
                "orderWeight": "--",
                "logisticsChannel": "Shopee标准渠道",
                "logisticsCompany": "Shopee物流",
                "shippingService": "--",
                "trackNumber": "--",
                "shippingWarehouse": "--",
                "expressTime": "--",
                "orderStatus": "4",
                "cansend1logisticsHtml": '<a data-field="trackNumber">SPX123456</a>',
            }
        )
        self.assertEqual(row3.order_weight, "")
        self.assertEqual(row3.logistics_channel, "Shopee标准渠道")
        self.assertEqual(row3.logistics_company, "Shopee物流")
        self.assertEqual(row3.shipping_service, "")
        self.assertEqual(row3.track_number, "SPX123456")
        self.assertEqual(row3.warehouse, "")
        self.assertEqual(row3.order_status, "配货中")


class OrderLogisticsExecutionAndWorkbookTests(unittest.TestCase):
    def test_multi_batch_and_page_count_total_records_with_xlsx_export(self) -> None:
        orders = [f"58633299993038{i:04d}" for i in range(2500)]
        calls: list[dict[str, object]] = []

        class FakeCookies:
            def __init__(self) -> None:
                self.values: dict[str, str] = {}

            def set(self, name: str, value: str) -> None:
                self.values[name] = value

        class FakeClient:
            def __init__(self, *_args, **_kwargs) -> None:
                self.client = type("Inner", (), {"cookies": FakeCookies()})()
                self._order_page_key = "page-key"
                self._order_tab_id = "222"

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def login(self, *_args) -> None:
                return None

        def fake_request_json(_client, _path, *, payload, retries=3, error_prefix=""):
            calls.append(dict(payload))
            batch_numbers = str(payload["platformTracknumberSearchtextarea"]).splitlines()
            page = int(payload["page"])
            if len(batch_numbers) == 2000:
                if page == 1:
                    # 2 total records returned across 2 pages (pageCount=2 means total records=2, NOT 2 pages of 500)
                    return {
                        "success": True,
                        "pageCount": "2",
                        "rowsPerPage": "1",
                        "hasMore": True,
                        "orderDataList": [make_raw_order("id-1", batch_numbers[0], weight=510)],
                        "notFoundPlatformOrderIds": [],
                    }
                return {
                    "success": True,
                    "pageCount": "2",
                    "rowsPerPage": "1",
                    "hasMore": False,
                    "orderDataList": [make_raw_order("id-2", batch_numbers[1], weight=130.5)],
                    "notFoundPlatformOrderIds": batch_numbers[2:],
                }
            # Second batch (500 orders), also include a split package sharing order_no
            return {
                "success": True,
                "pageCount": "2",
                "rowsPerPage": "500",
                "hasMore": False,
                "orderDataList": [
                    make_raw_order("id-3", batch_numbers[0], weight=963, track_number="JTTH001"),
                    make_raw_order("id-4", batch_numbers[0], weight=200, track_number="JTTH002"),
                ],
                "notFoundPlatformOrderIds": batch_numbers[1:],
            }

        with tempfile.TemporaryDirectory() as temp_dir:
            job = service.OrderLogisticsQueryJob(
                username="u",
                password="p",
                order_numbers=tuple(orders),
                output_dir=Path(temp_dir),
            )
            fake_client_instance = FakeClient()
            with (
                patch.object(service, "MabangClient", return_value=fake_client_instance),
                patch.object(service.order_client, "_get_order_page_html", return_value="var orderPageKey='k';"),
                patch.object(service.order_client, "_parse_order_context"),
                patch.object(service.order_client, "_request_order_json", side_effect=fake_request_json),
            ):
                result = service.run_mabang_order_logistics_query(job)

            self.assertEqual(fake_client_instance.client.cookies.values.get("order_rows_per_page_data_cookie"), "500")
            self.assertEqual(len(calls), 3)
            self.assertEqual(result.input_order_count, 2500)
            self.assertEqual(result.matched_order_count, 4)
            self.assertEqual(len(result.not_found_orders), 2497)
            self.assertTrue(result.output_file.is_file())

            book = load_workbook(result.output_file, read_only=True, data_only=True)
            try:
                self.assertEqual(book.sheetnames, ["订单重量与物流", "未查询到订单"])
                rows = list(book["订单重量与物流"].iter_rows(values_only=True))
                headers = tuple(rows[0])
                self.assertEqual(headers, service.HEADERS)
                self.assertNotIn("商品重量", headers)
                self.assertNotIn("商品总重量", headers)
                # 18-digit order numbers stay exact strings, weight is numeric
                self.assertEqual(rows[1][0], "586332999930380000")
                self.assertIsInstance(rows[1][0], str)
                self.assertEqual(rows[1][3], 510)
                self.assertEqual(rows[1][4], "tiktok 线上发货（泰国剩下）")
                self.assertEqual(rows[1][5], "TikTok线上发货")
                self.assertEqual(rows[2][3], 130.5)
                self.assertEqual(rows[3][0], "586332999930382000")
                self.assertEqual(rows[4][0], "586332999930382000")

                missing_rows = list(book["未查询到订单"].iter_rows(values_only=True))
                self.assertEqual(missing_rows[0], ("订单编号", "说明"))
                self.assertEqual(len(missing_rows) - 1, 2497)
                self.assertIsInstance(missing_rows[1][0], str)
            finally:
                book.close()


class OrderLogisticsBridgeTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory(prefix="mabang-order-logistics-bridge-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        store = ConfigStore(self.root / "settings.json")
        store.local_data_dir = self.root / "local"
        store.logs_dir = store.local_data_dir / "logs"
        self.enterContext(patch("backend.config_store._load_legacy_dingtalk_credentials", return_value={}))
        store.save(AppSettings(output_dir=str(self.root / "exports")))
        with patch.object(app_bridge, "ConfigStore", return_value=store):
            self.bridge = AppBridge()
        self.bridge.tasks = Mock()
        self.bridge.tasks.start.return_value = {"ok": True, "id": "task-1"}
        self.account = BoundAccount("mabang-1", "mabang", "测试马帮", "user", "secret")

    def test_app_info_and_tool_info(self) -> None:
        app_info = self.bridge.get_app_info()
        keys = [tool["key"] for tool in app_info["tools"]]
        self.assertIn(service.TOOL, keys)

        info = self.bridge.get_mabang_order_logistics_query_info()
        self.assertTrue(info["ok"])
        self.assertEqual(info["max_batch"], 2000)
        self.assertEqual(info["max_paste"], 10000)
        self.assertEqual(info["max_file"], 50000)
        self.assertEqual(tuple(info["headers"]), service.HEADERS)

    def test_start_requires_account_and_enforces_paste_limit(self) -> None:
        missing = self.bridge.start_mabang_order_logistics_query({"order_text": "586332999930381510"})
        self.assertFalse(missing["ok"])
        self.assertTrue(missing["requires_account"])

        self.bridge.config_store.save({"accounts": [self.account], "active_account_ids": {"mabang": self.account.id}})
        too_many = "\n".join(f"ORD{index:010d}" for index in range(10_001))
        rejected = self.bridge.start_mabang_order_logistics_query(
            {"order_text": too_many, "output_dir": str(self.root / "out")}
        )
        self.assertFalse(rejected["ok"])
        self.assertIn("10000", rejected["error"])

        started = self.bridge.start_mabang_order_logistics_query(
            {"order_text": "586332999930381510", "output_dir": str(self.root / "out")}
        )
        self.assertTrue(started["ok"])
        self.assertEqual(self.bridge.tasks.start.call_args.kwargs["tool"], service.TOOL)


if __name__ == "__main__":
    unittest.main()
