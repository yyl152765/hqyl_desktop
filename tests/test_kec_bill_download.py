"""KEC batch integrity and recovery, on local synthetic workbooks only."""

from __future__ import annotations

import json
import threading
import unittest
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import openpyxl
import xlsxwriter

from backend.services import kec_bill_download as service
from backend.services.kec_download_workbook import HEADERS


class Portal:
    org = "TEST"

    def __init__(self):
        self.submitted = []
        self.reports = []
        self.broken = set()
        self.progress = Mock()
        self.check_cancel = Mock()
        self.pause = Mock()
        self.close = Mock()
        self.login = Mock()
        self.order_count = Mock(return_value=1)
        self.after_submit = lambda: None

    def tasks(self, **_):
        return self.reports[:]

    def submit(self, kind, params):
        self.submitted.append(params)
        report = {
            "id": 1 + len(self.reports), "input": json.dumps(params), "createdAt": "2024-05-01 18:25:00",
            "taskName": service.TASK_NAMES[kind], "progressStatus": "success", "submittedCount": 1,
            "output": "opaque",
        }
        self.reports.insert(0, report)
        self.after_submit()

    def download(self, task, path):
        inbound = task["taskName"] == service.TASK_NAMES["inbound"]
        kind = "inbound" if inbound else "outbound"
        params = json.loads(task["input"])
        with xlsxwriter.Workbook(path) as workbook:
            sheet = workbook.add_worksheet()
            sheet.write_row(0, 0, HEADERS[kind])
            for i in (1, 2):
                cols = [""] * len(HEADERS[kind])
                cols[0:2] = [self.org, service.WAREHOUSE]
                if inbound:
                    cols[2], cols[7], cols[9] = "00123", params["from"], f"Item-{i}"
                else:
                    cols[2], cols[3], cols[23] = params["orderCreatedAtFrom"], "ORD-" + str(task["id"]), f"SKU{i}"
                    cols[6] = "CANCELLED"
                    if task["id"] in self.broken:
                        # Repeat the wrong page. It must never be appended, even temporarily.
                        cols[3] = "BAD" + str(i)
                sheet.write_row(i, 0, cols)


class BatchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = self.enterContext(TemporaryDirectory())
        self.root = Path(self.tmp)
        self.enterContext(patch("backend.config_store._base_local_data_dir", return_value=self.root))
        self.portal = Portal()
        self.enterContext(patch.object(service, "KecClient", return_value=self.portal))
        self.cancel = threading.Event()
        self.job = service.validate_kec_download({
            "month": "2024-02", "username": "worker", "password": "private-password", "mail_address": "email",
            "mail_password": "private-key", "account_id": "a1", "mail_account_id": "a2", "output_dir": self.tmp,
        })

    def run_download(self):
        return service.run_kec_download(self.job, self.portal.progress, cancel_event=self.cancel, manual_code=Mock())

    def test_full_month_dual_sheet_and_incomplete_file_split_without_contamination(self):
        self.portal.broken.add(2)
        result = self.run_download()
        self.assertTrue(result["is_complete"], result)
        self.assertEqual((result["inbound_count"], result["outbound_count"]), (2, 18))
        self.assertEqual(len(self.portal.submitted), 11)
        self.assertTrue(self.portal.submitted[0]["isShowReceiveDetail"])
        self.assertEqual(self.portal.submitted[0]["filter"], "confirmedTime")
        self.assertEqual(self.portal.submitted[2]["orderCreatedAtFrom"], "2024-01-29 00:00:00")
        self.assertEqual(self.portal.submitted[-1]["orderCreatedAtTo"], "2024-03-03 23:59:59")
        book = openpyxl.load_workbook(result["output_file"], read_only=True)
        try:
            self.assertEqual(book.sheetnames, ["入库明细", "出库明细"])
            rows = list(book.worksheets[1].iter_rows(min_row=2, values_only=True))
            self.assertEqual(len(rows), 18)
            self.assertTrue(all(row[3].startswith("ORD-") for row in rows))
            self.assertEqual(set(Counter(row[3] for row in rows).values()), {2})
            self.assertTrue(all(row[5] is None and row[6] == "CANCELLED" for row in rows))
        finally:
            book.close()
        self.assertFalse(service._Checkpoint(self.job).path.exists())

    def test_repeated_invalid_reports_fail_closed_without_partial_output(self):
        self.portal.broken.update(range(2, 18))
        result = self.run_download()
        self.assertFalse(result["is_complete"])
        self.assertIn("单据数", result["completion_message"])
        self.assertFalse(list(self.root.glob("*.xlsx")))
        self.assertEqual(self.portal.submitted[-1]["orderCreatedAtTo"], "2024-01-29 00:59:59")
        self.portal.broken.clear()
        self.portal.submitted.clear()
        self.assertTrue(self.run_download()["is_complete"])
        self.assertEqual(self.portal.submitted[0]["orderCreatedAtTo"], "2024-01-29 00:59:59")

    def test_order_list_and_server_counts_must_agree_before_download(self):
        self.portal.order_count.return_value = 2
        result = self.run_download()
        self.assertFalse(result["is_complete"])
        self.assertFalse(list(self.root.glob("*.xlsx")))

    def test_empty_order_list_does_not_submit_empty_jobs(self):
        self.portal.order_count.return_value = 0
        result = self.run_download()
        self.assertEqual(result["outbound_count"], 0)
        self.assertEqual(len(self.portal.submitted), 1)

    def test_split_time_periods_are_contiguous(self):
        day = date(2024, 1, 31)
        parts = [service.Batch("outbound", day, day)]
        for count in (4, 8, 24):
            parts = [part for outer in parts for part in outer.smaller()]
            self.assertEqual(len(parts), count)
            cursor = datetime.fromisoformat("2024-01-31")
            for part in parts:
                params = part.params("TEST")
                self.assertEqual(datetime.fromisoformat(params["orderCreatedAtFrom"]), cursor)
                cursor = datetime.fromisoformat(params["orderCreatedAtTo"]) + timedelta(seconds=1)
            self.assertEqual(cursor, datetime.fromisoformat("2024-02-01"))
        self.assertFalse(list(parts[0].smaller()))

    def test_cancel_after_submission_and_continue_without_duplicate(self):
        def cancel_first():
            raise service._Stopped

        self.portal.after_submit = cancel_first
        self.assertTrue(self.run_download()["stopped"])
        self.assertFalse(list(self.root.glob("*.xlsx")))
        self.portal.after_submit = lambda: None
        self.assertTrue(self.run_download()["is_complete"])
        self.assertEqual(len(self.portal.submitted), 8)
        self.assertNotIn("private-", repr(self.job))

    def test_sensitive_exceptions_do_not_escape(self):
        self.portal.login.side_effect = RuntimeError("private-key")
        result = self.run_download()
        self.assertNotIn("private-key", str(result) + str(self.portal.progress.call_args_list))
        self.assertFalse(result["is_complete"])
        self.portal.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
