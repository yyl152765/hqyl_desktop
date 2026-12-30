"""Offline regression for KEC calendar boundaries, report reuse and task identity."""

from __future__ import annotations

import json
import os
import time
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from backend.core.kec_client import TASK_NAMES, KecClient, KecError, KecNetworkError
from backend.services import kec_bill_download as service
from backend.services.kec_bill_download import (
    Batch,
    _Checkpoint,
    _find_task,
    plan_batches,
    validate_kec_download,
)

ORG = "demo-org"
USER_ID = 27
NOW = datetime.fromisoformat("2025-01-05 00:30:00")  # Portal wall time (UTC+8).
REPORT = Batch("outbound", date(2024, 12, 3), date(2024, 12, 7))


def task(identifier, batch=REPORT, **changes):
    return {
        "id": identifier, "userId": USER_ID, "orgCode": ORG,
        "taskName": TASK_NAMES[batch.kind], "input": json.dumps(batch.params(ORG), sort_keys=True),
        "createdAt": "2025-01-04 09:00:00", "progressStatus": "success",
        "output": "https://example.invalid/demo.xlsx", **changes,
    }


class KecPlanningTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(service, "ConfigStore", return_value=SimpleNamespace(local_data_dir=self.root)))
        self.enterContext(patch("requests.Session.request", side_effect=AssertionError("Unexpected network request")))
        self.options = {
            "month": "2024-12", "account_id": "kec-fixture", "mail_account_id": "mail-fixture",
            "username": "demo.kec", "password": "fixture-password", "mail_address": "mail@example.invalid",
            "mail_password": "fixture-mail-secret", "output_dir": str(self.root / "reports"),
        }
        self.client = KecClient(Mock(), Mock(), Mock())
        self.addCleanup(self.client.close)
        self.client.org = ORG
        self.client.user_id = USER_ID
        self.client.submit = Mock()

    def job(self, **changes):
        return validate_kec_download({**self.options, **changes})

    def assert_coverage(self, plan, start, end):
        # Test the server parameters so smaller fallback intervals cannot hide a time gap.
        cursor = datetime.fromisoformat(start)
        for batch, cached in plan:
            if batch.kind != "outbound":
                continue
            params = batch.params(ORG)
            self.assertEqual(datetime.fromisoformat(params["orderCreatedAtFrom"]), cursor)
            last = datetime.fromisoformat(params["orderCreatedAtTo"])
            self.assertGreaterEqual(last, cursor)
            if cached is None:
                self.assertLess(last - cursor, timedelta(days=5))
            cursor = last + timedelta(seconds=1)
        self.assertEqual(cursor, datetime.fromisoformat(end) + timedelta(days=1))

    def test_calendar_defaults_and_leap_years_cover_every_requested_second(self):
        for month, first, last, left, right in (
            ("2024-02", "2024-02-01", "2024-02-29", "2024-01-29", "2024-03-03"),
            ("2023-02", "2023-02-01", "2023-02-28", "2023-01-29", "2023-03-03"),
            ("2024-01", "2024-01-01", "2024-01-31", "2023-12-29", "2024-02-03"),
            ("2024-12", "2024-12-01", "2024-12-31", "2024-11-28", "2025-01-03"),
        ):
            with self.subTest(month=month):
                job = self.job(month=month)
                self.assertEqual((job.before_days, job.after_days), (3, 3))
                self.assertFalse(job.reuse_reports)
                self.assertFalse(job.full_columns)
                self.assertNotIn(self.options["password"], repr(job))
                self.assertNotIn(self.options["mail_password"], repr(job))
                plan = list(plan_batches(job, [], ORG, NOW))
                inbound = [batch for batch, _ in plan if batch.kind == "inbound"]
                self.assertEqual(len(inbound), 1)
                params = inbound[0].params(ORG)
                self.assertEqual((params["from"], params["to"]), (first, last))
                self.assertEqual(params["filter"], "confirmedTime")
                self.assertEqual(params["warehouseCode"], "KECVN-04")
                self.assertIs(params["isShowReceiveDetail"], True)
                self.assert_coverage(plan, left, right)

    def test_zero_extension_and_disabling_either_sheet(self):
        outbound = self.job(inbound=False, before_days=0, after_days=0)
        plan = list(plan_batches(outbound, [], ORG, NOW))
        self.assertTrue(all(batch.kind == "outbound" for batch, _ in plan))
        self.assert_coverage(plan, "2024-12-01", "2024-12-31")
        inbound = self.job(outbound=False, before_days=31, after_days=3)
        self.assertEqual((inbound.before_days, inbound.after_days), (0, 0))
        self.assertEqual([batch.kind for batch, _ in plan_batches(inbound, [], ORG, NOW)], ["inbound"])

    def test_hourly_exports_never_match_full_day_or_other_hour_checkpoints(self):
        day = date(2024, 12, 31)
        period = Batch("outbound", day, day)
        self.assertFalse(list(Batch("inbound", day, day).smaller()))
        pieces = list(period.smaller())
        checkpoint = _Checkpoint(self.job())
        reports = [task(i, batch) for i, batch in enumerate(pieces, 1)]
        for batch, report in zip(pieces, reports):
            checkpoint.put(batch, id=report["id"])
            self.assertFalse(batch.matches(task(9, period), ORG))
        restored = _Checkpoint(self.job())
        self.assertEqual(len(restored.tasks), len(pieces))
        self.assertNotIn(period.label, restored.tasks)
        self.client.tasks = Mock(return_value=list(reversed(reports)))
        for batch, report in zip(pieces, reports):
            self.assertEqual(_find_task(self.client, batch, restored, None), report)
        self.client.submit.assert_not_called()
        plan = list(plan_batches(self.job(reuse_reports=True), reports, ORG, NOW))
        self.assertFalse(any(record for _, record in plan))

    def test_validation_rejects_invalid_periods_options_and_missing_credentials(self):
        invalid = [
            {"month": "2024-00"}, {"month": "2024-13"}, {"month": "2024-2"}, {"month": "9999-12"},
            {"inbound": False, "outbound": False}, {"inbound": 1}, {"outbound": "true"},
            {"full_columns": 0}, {"reuse_reports": "false"}, {"before_days": -1},
            {"after_days": 32}, {"before_days": True}, {"after_days": 1.5}, {"output_dir": " "},
        ]
        invalid.extend({key: ""} for key in self.options if key not in ("month", "output_dir"))
        for changes in invalid:
            with self.subTest(field=next(iter(changes))), self.assertRaises(ValueError):
                self.job(**changes)

    def test_reuse_requires_opt_in_matches_exact_chinese_parameters_and_has_no_overlap(self):
        active = task(11, createdAt="2025-01-02T16:30:00+00:00")  # exactly 48 hours
        overlap = Batch("outbound", date(2024, 12, 6), date(2024, 12, 12))
        second = Batch("outbound", date(2024, 12, 20), date(2024, 12, 22))
        records = [task(10), active, task(12, overlap), task(13, second, createdAt="2025-01-04T23:00:00+08:00")]
        self.assertFalse(any(report for _, report in plan_batches(self.job(), records, ORG, NOW)))
        plan = list(plan_batches(self.job(reuse_reports=True), records, ORG, NOW))
        self.assertEqual([record["id"] for _, record in plan if record], [11, 13])
        self.assert_coverage(plan, "2024-11-28", "2025-01-03")
        self.assertTrue(all(batch.params(ORG)["type"] == "zh" and batch.params(ORG)["multipleSerialNumber"]
                            for batch, _ in plan if batch.kind == "outbound"))

    def test_reuse_excludes_stale_future_partial_or_incompatible_reports(self):
        wrong = [
            task(1, createdAt="2025-01-02T16:29:59+00:00"), task(2, createdAt="2025-01-05 00:30:01"),
            task(3, createdAt="unparseable"), task(4, progressStatus="pending"), task(5, progressStatus="fail"),
            task(6, taskName=TASK_NAMES["inbound"]), task(7, input="not-json"),
            task(8, Batch("outbound", date(2024, 11, 27), REPORT.end)),
            task(9, Batch("outbound", date(2024, 12, 29), date(2025, 1, 3)), createdAt="2025-01-03 22:13:00"),
            task(10, Batch("outbound", REPORT.start, date(2025, 1, 4))),
        ]
        for changes in ({"type": "en"}, {"multipleSerialNumber": False}, {"orgCodes": "other"},
                        {"orderCreatedAtFrom": "2024-12-03 00:00:01"}, {"status": "CANCELLED"}):
            wrong.append(task(len(wrong) + 1, input=json.dumps({**REPORT.params(ORG), **changes})))
        plan = list(plan_batches(self.job(reuse_reports=True), wrong, ORG, NOW))
        self.assertFalse(any(report for _, report in plan))
        self.assert_coverage(plan, "2024-11-28", "2025-01-03")

    def test_supplements_only_cover_affected_accounts_and_hours(self):
        index = {
            f"o{i}": ("2024-12-04 00:00:00", "WH", "busy")
            for i in range(1001)
        }
        index.update({
            "a": ("2024-12-03 10:59:50", "WH", "busy"),
            "b": ("2024-12-03 11:15:20", "WH", "busy"),
            "c": ("2024-12-05 00:00:00", "WH", "small"),
            "d": ("2024-12-06 19:20:00", "WH", "other"),
        })
        missing = {"a", "b", "c"}
        parts = list(service._supplements(REPORT, index, missing, ["busy", "small", "other"]))
        self.assertEqual(len(parts), 2)
        self.assertEqual(parts[0].params(ORG), {**REPORT.params(ORG), "accountCodes": "small"})
        self.assertEqual(parts[1].params(ORG), {
            **REPORT.params(ORG), "orderCreatedAtFrom": "2024-12-03 10:00:00",
            "orderCreatedAtTo": "2024-12-03 11:59:59", "accountCodes": "busy",
        })
        with self.assertRaises(service._FailedReport):
            list(service._supplements(REPORT, index, missing, ["small"]))

    def test_supplements_are_isolated_from_unfiltered_jobs_and_hide_account_codes(self):
        a = Batch("outbound", REPORT.start, REPORT.end, couriers=("example-private-1",))
        b = Batch("outbound", REPORT.start, REPORT.end, couriers=("example-private-2",))
        state = _Checkpoint(self.job())
        for i, part in enumerate((a, b, REPORT), 1):
            state.put(part, id=i)
            self.assertNotIn("example-private", repr(part) + part.label)
            for candidate in (a, b, REPORT):
                self.assertEqual(part.matches(task(i, candidate), ORG), part == candidate)
        self.assertNotIn("example-private", state.path.read_text(encoding="utf-8"))
        self.assertEqual(len(_Checkpoint(self.job()).tasks), 3)

    def test_overlapping_known_orders_count_toward_page_limit_when_rounding_to_hours(self):
        index = {
            str(i): (f"2024-12-04 {11 + i % 8:02d}:10:45", "WH", "busy")
            for i in range(1112)
        }
        missing = {str(i) for i in range(1000)}
        parts = list(service._supplements(REPORT, index, missing, ["busy"]))
        self.assertEqual([(part.first_hour, part.until_hour) for part in parts], [(11, 15), (15, 19)])
        self.assertTrue(all(part.start == part.end == date(2024, 12, 4) for part in parts))
        dense = {k: ("2024-12-04 12:22:37", "WH", "busy") for k in index}
        with self.assertRaises(service._FailedReport):
            list(service._supplements(REPORT, dense, missing, ["busy"]))

    def test_submission_ignores_old_and_wrong_tasks_and_checkpoints_exact_new_id(self):
        checkpoint = _Checkpoint(self.job())
        old, expected = task(10), task(12, progressStatus="pending")
        self.client.tasks = Mock(side_effect=[
            [old],
            [task(14, input="bad"), task(13, taskName=TASK_NAMES["inbound"]), expected,
             task(11, input=json.dumps(REPORT.params("other"))), old],
        ])
        self.assertEqual(_find_task(self.client, REPORT, checkpoint, None), expected)
        self.client.submit.assert_called_once_with("outbound", REPORT.params(ORG))
        restored = _Checkpoint(self.job())
        self.assertEqual(restored.tasks[REPORT.label]["id"], 12)
        raw = restored.path.read_text(encoding="utf-8")
        for private in ("fixture-password", "fixture-mail-secret", "example.invalid", "demo.kec", ORG):
            self.assertNotIn(private, raw)

    def test_inbound_matching_requires_completed_time_receipt_details_and_target_warehouse(self):
        inbound = Batch("inbound", date(2024, 12, 1), date(2024, 12, 31))
        params = inbound.params(ORG)
        wrong_options = (
            {"filter": "createdTime"}, {"warehouseCode": "OTHER"}, {"isShowReceiveDetail": False},
            {"status": "CONFIRMED"}, {"from": "2024-12-02"}, {"orgCode": "other"},
        )
        distractors = [
            task(i, inbound, input=json.dumps({**params, **changes}))
            for i, changes in enumerate(wrong_options, 2)
        ]
        self.client.tasks = Mock(side_effect=[[task(1)], [*distractors, task(10, inbound)]])
        found = _find_task(self.client, inbound, _Checkpoint(self.job()), None)
        self.assertEqual(found["id"], 10)
        self.client.submit.assert_called_once_with("inbound", params)

    def test_timeout_checks_for_late_result_without_second_post(self):
        checkpoint = _Checkpoint(self.job())

        def ambiguous_response(*_):
            self.assertEqual(_Checkpoint(self.job()).tasks[REPORT.label], {"before": 40})
            raise KecNetworkError("timeout")

        self.client.submit.side_effect = ambiguous_response
        self.client.tasks = Mock(side_effect=[[task(40)], [task(40)], [task(41)]])
        self.assertEqual(_find_task(self.client, REPORT, checkpoint, None)["id"], 41)
        self.client.submit.assert_called_once()
        self.assertEqual(_Checkpoint(self.job()).tasks[REPORT.label], {"id": 41})

    def test_timeout_with_no_task_keeps_boundary_and_restart_recovers_id(self):
        job = self.job()
        self.client.tasks = Mock(return_value=[task(40)])
        self.client.submit.side_effect = KecNetworkError("timeout")
        with self.assertRaises(KecError):
            _find_task(self.client, REPORT, _Checkpoint(job), None)
        self.client.tasks.return_value = [task(42), task(40)]
        self.assertEqual(_find_task(self.client, REPORT, _Checkpoint(job), None)["id"], 42)
        self.client.submit.assert_called_once()

    def test_ambiguous_new_reports_are_refused_before_and_after_restart(self):
        checkpoint = _Checkpoint(self.job())
        self.client.tasks = Mock(side_effect=[[task(50)], [task(52), task(51)], [task(52), task(51)]])
        with self.assertRaises(KecError):
            _find_task(self.client, REPORT, checkpoint, None)
        with self.assertRaises(KecError):
            _find_task(self.client, REPORT, _Checkpoint(self.job()), None)
        self.client.submit.assert_called_once()

    def test_restart_uses_recorded_id_or_newer_matching_cached_report(self):
        job = self.job()
        _Checkpoint(job).put(REPORT, id=9)
        self.client.tasks = Mock(return_value=[task(10), task(9, progressStatus="pending")])
        self.assertEqual(_find_task(self.client, REPORT, _Checkpoint(job), None)["id"], 9)
        self.client.tasks.return_value = [task(10), task(9)]
        self.assertEqual(_find_task(self.client, REPORT, _Checkpoint(job), task(10))["id"], 10)
        self.client.submit.assert_not_called()
        # A matching ID with the wrong organization or date must not resume.
        self.client.tasks.side_effect = [[task(9, input=json.dumps(REPORT.params("other")))], [task(11)]]
        self.assertEqual(_find_task(self.client, REPORT, _Checkpoint(job), None)["id"], 11)
        self.client.submit.assert_called_once()

    def test_restart_does_not_resume_a_previous_days_incomplete_period(self):
        checkpoint = _Checkpoint(self.job())
        checkpoint.put(REPORT, id=15)
        incomplete = task(15, createdAt="2024-12-07 08:30:00")
        self.client.tasks = Mock(side_effect=[[incomplete], [task(16), incomplete]])
        with patch.object(service, "datetime", wraps=datetime) as clock:
            clock.now.return_value = NOW
            self.assertEqual(_find_task(self.client, REPORT, checkpoint, None)["id"], 16)
        self.client.submit.assert_called_once()

    def test_rejected_cached_file_forces_a_fresh_submission_even_when_reuse_is_enabled(self):
        job = self.job(reuse_reports=True)
        invalid = task(70)
        _Checkpoint(job).put(REPORT, split=0)
        self.client.tasks = Mock(side_effect=[[invalid], [task(71), invalid]])
        found = _find_task(self.client, REPORT, _Checkpoint(job), invalid)
        self.assertEqual(found["id"], 71)
        self.client.submit.assert_called_once_with("outbound", REPORT.params(ORG))
        self.assertEqual(_Checkpoint(job).tasks[REPORT.label], {"id": 71})

    def test_checkpoint_expires_and_isolates_account_and_calendar_scope(self):
        job = self.job()
        checkpoint = _Checkpoint(job)
        checkpoint.put(REPORT, split=2)
        self.assertEqual(_Checkpoint(job).tasks[REPORT.label], {"split": 2})
        for changes in ({"account_id": "other"}, {"month": "2024-11"}, {"inbound": False}, {"before_days": 1}):
            self.assertFalse(_Checkpoint(self.job(**changes)).tasks)
        expired = time.time() - 90_000
        os.utime(checkpoint.path, (expired, expired))
        self.assertFalse(_Checkpoint(job).tasks)

    def test_windows_file_time_rounding_does_not_discard_a_fresh_checkpoint(self):
        job = self.job()
        checkpoint = _Checkpoint(job)
        checkpoint.put(REPORT, id=77)
        just_before = checkpoint.path.stat().st_mtime - 0.000001
        with patch.object(service.time, "time", return_value=just_before):
            self.assertEqual(_Checkpoint(job).tasks, {REPORT.label: {"id": 77}})

    def test_locate_owned_checkpoint_across_pages_without_fetching_more(self):
        checkpoint = _Checkpoint(self.job())
        checkpoint.put(REPORT, id=11)
        self.client._request = Mock(side_effect=[
            {"page": {"total_pages": 3}, "data": [task(15, userId=-1), task(14, orgCode="other")]},
            {"page": {"total_pages": 3}, "data": [task(12), task(11)]},
        ])
        self.assertEqual(_find_task(self.client, REPORT, checkpoint, None)["id"], 11)
        self.client.submit.assert_not_called()
        pages = [call.kwargs["params"]["pageNumber"] for call in self.client._request.call_args_list]
        self.assertEqual(pages, [0, 1])

    def test_paging_without_total_uses_unfiltered_count_and_rejects_repeated_page(self):
        foreign = [task(n, userId=-1) for n in range(200, 100, -1)]
        self.client._request = Mock(side_effect=[{"data": foreign}, {"data": [task(100), task(99)]}])
        records = self.client.tasks(since_id=99)
        self.assertEqual([item["id"] for item in records if item["id"] > 99], [100])
        self.client._request = Mock(side_effect=[{"data": foreign}, {"data": foreign}])
        with self.assertRaisesRegex(KecError, "分页"):
            self.client.tasks(find_id=99)

    def test_new_matching_task_on_second_page_does_not_trigger_another_submission(self):
        checkpoint = _Checkpoint(self.job())
        checkpoint.put(REPORT, before=50)
        self.client._request = Mock(side_effect=[
            {"page": {"total_pages": 3}, "data": [task(55, orgCode="other"), task(54, userId=-1)]},
            {"page": {"total_pages": 3}, "data": [task(51), task(50)]},
        ])
        self.assertEqual(_find_task(self.client, REPORT, checkpoint, None)["id"], 51)
        self.client.submit.assert_not_called()
        self.assertEqual(self.client._request.call_count, 2)

    def test_foreign_first_page_cannot_turn_old_matching_task_into_our_new_export(self):
        checkpoint = _Checkpoint(self.job())
        previous, fresh = task(50), task(56, progressStatus="pending")
        foreign = {"page": {"total_pages": 2}, "data": [task(55, orgCode="other"), task(54, userId=-1)]}
        old_page = {"page": {"total_pages": 2}, "data": [previous]}
        pages_before = []

        def reply(path, *, params):
            self.assertEqual(path, "/whf/getBackGroundTask")
            page = params["pageNumber"]
            if not self.client.submit.called:
                pages_before.append(page)
                return [foreign, old_page][page]
            # The old matching task is still in the list during the first poll.
            if self.client.pause.called:
                return {"page": {"total_pages": 1}, "data": [fresh, previous]}
            return [foreign, old_page][page]

        self.client._request = Mock(side_effect=reply)
        found = _find_task(self.client, REPORT, checkpoint, None)
        self.assertEqual(found["id"], fresh["id"])
        self.assertEqual(pages_before, [0, 1])
        self.client.submit.assert_called_once()


if __name__ == "__main__":
    unittest.main()
