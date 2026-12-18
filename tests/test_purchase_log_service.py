from __future__ import annotations

import unittest
from pathlib import Path
from unittest.mock import patch

from backend.core.mabang_client import MabangApiError
from backend.services.purchase_log import (
    OUTPUT_COLUMNS,
    PurchaseLogQuery,
    parse_datetime,
    parse_purchase_log_rows,
    parse_sku_text,
    query_purchase_logs,
    validate_query_payload,
)


def log_row(number, date="2026-06-08"):
    cells = ["TEST", str(number), "采购", date, "供货方", "1", "2", "仓库", ""]
    return "<tr>" + "".join(f"<td>{cell}</td>" for cell in cells) + "</tr>"


class PurchaseLogServiceTests(unittest.TestCase):
    def test_parse_sku_text_deduplicates_lines(self) -> None:
        self.assertEqual(parse_sku_text("A\n\nB\nA\n C "), ("A", "B", "C"))

    def test_parse_datetime_accepts_common_formats(self) -> None:
        self.assertEqual(parse_datetime("2026/06/18 09:30").strftime("%Y-%m-%d %H:%M"), "2026-06-18 09:30")

    def test_parse_purchase_log_rows_maps_columns(self) -> None:
        html = "<tr>" + "".join(f"<td>{column}</td>" for column in OUTPUT_COLUMNS) + "</tr>"
        rows = parse_purchase_log_rows(html)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["采购单号"], "采购单号")

    def _logs(self, *pages, lookup=None):
        job = PurchaseLogQuery("u", "p", ("TEST",), "2026-06-01", "2026-06-18", Path.cwd())
        if lookup is None:
            lookup = {"success": True, "stockData": [{"stockSku": "TEST", "id": 123}], "pageHtml": "共1条 1/1页"}
        with (
            patch("backend.services.purchase_log.MabangClient"),
            patch("backend.services.purchase_log.open_iframe", return_value=("https://example.test", "")),
            patch("backend.services.purchase_log.post_form_json", side_effect=[lookup, *pages]) as post,
        ):
            rows = query_purchase_logs(job)
        self.assertEqual([int(dict(call.args[2])["page"]) for call in post.call_args_list[1:]],
                         list(range(1, len(pages) + 1)))
        return rows

    def test_purchase_server_caps_each_page_to_ten_before_date_filter(self):
        html = [log_row(i) for i in range(47)] + [log_row(47, date="2026-05-31")]
        rows = self._logs(*[
            {"success": True, "message": "".join(html[start:start + 10]), "totalNum": "48"}
            for start in range(0, 48, 10)
        ])
        self.assertEqual([row["采购单号"] for row in rows], list(map(str, range(47))))

    def test_purchase_rejects_bad_pages_before_export(self):
        first = {"success": True, "message": log_row(1) + log_row(2), "totalNum": 4}
        last = {"success": True, "message": log_row(3) + log_row(4), "totalNum": 4}
        for page in [
            first, dict(last, message=log_row(3) + log_row(2)), dict(last, message=""),
            dict(last, totalNum=3), dict(last, totalNum=None), dict(last, page=1),
            dict(last, message=log_row(3) + log_row(4) + log_row(5)),
            dict(last, message=log_row(3) + "<tr><td>缺列</td></tr>"),
            dict(last, message=log_row(3) + log_row(4, "无效日期")),
            dict(last, message=log_row(3) + log_row("")),
            {"success": True, "totalNum": 4},
        ]:
            with self.subTest(page=page), self.assertRaises(MabangApiError):
                self._logs(first, page)

    def test_purchase_distinguishes_empty_results_from_missing_data(self):
        self.assertEqual(self._logs({"success": True, "totalNum": "0", "message": ""}), [])
        self.assertEqual(self._logs(lookup={"success": True, "stockData": []}), [])
        self.assertEqual(self._logs(lookup={"success": True, "pageHtml": False, "message": "暂无内容！"}), [])
        for lookup in [
            {"success": True}, {"success": True, "stockData": [{}]},
            {"success": True, "stockData": [{"stockSku": "TEST", "id": 1}, {"stockSku": "TEST", "id": 2}]},
        ]:
            with self.subTest(lookup=lookup), self.assertRaises(MabangApiError):
                self._logs(lookup=lookup)

    def test_validate_query_payload_requires_sku(self) -> None:
        with self.assertRaises(ValueError):
            validate_query_payload(
                {
                    "username": "u",
                    "password": "p",
                    "sku_text": "",
                    "start_date": "2026-06-01",
                    "end_date": "2026-06-18",
                    "output_dir": str(Path.cwd()),
                }
            )


if __name__ == "__main__":
    unittest.main()
