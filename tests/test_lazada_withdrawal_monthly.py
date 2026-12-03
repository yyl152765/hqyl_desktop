from __future__ import annotations

import copy
import json
import re
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from backend.runtime_paths import ensure_superbrowser_import_path
from backend.services.lazada_withdrawal_monthly import (
    HEADERS, META_NAME, MonthlyWithdrawalRegistrar, MonthlySheetError, RuntimeSheetAPI, month_period,
)

PERIOD = "2026-11-01~2026-11-30"


def store(identity="1", country="TH", name=""):
    labels = {"PH": "菲律宾", "MY": "马来", "TH": "泰国", "VN": "越南"}
    return {"store_id": identity, "country": country, "store_name": name or f"LZ跨境{labels[country]}{identity}"}


def collection(entry, empty=False):
    currency = {"PH": "PHP", "MY": "MYR", "TH": "THB", "VN": "VND"}[entry["country"]]
    remark = f"3.00USD(1{currency} = 0.03000000USD)"
    return {"country": entry["country"], "store_name": entry["store_name"], "store_id": entry["store_id"],
            "merchant_id": "merchant-" + entry["store_id"],
            "start_date": "2026-11-01", "end_date": "2026-11-30",
            "outcome": "confirmed_empty" if empty else "complete", "collection_complete": True,
            "empty_confirmed": empty, "currency": currency, "record_count": 0 if empty else 1,
            "amount": "0.00" if empty else "100.00", "remark": "" if empty else remark,
            "transaction_records": [] if empty else [{"transaction_number": "synthetic-transaction", "time": "15 Nov 2026 08:22:49",
                "raw_amount": "-100.00", "amount_abs": "100.00", "currency": currency,
                "raw_remark": "提现成功\n" + remark, "remark": remark}]}


class SheetAPI:
    def __init__(self):
        self.sheets, self.writes = {}, []
        self.after_write = None
        self.timeout_after_apply = False

    def add(self, name, values):
        identity = f"synthetic-sheet-{len(self.sheets) + 1}"
        self.sheets[identity] = {"name": name, "values": copy.deepcopy(values)}
        return identity

    def list_sheets(self):
        return [{"sheetid": identity, "sheet_name": data["name"]} for identity, data in self.sheets.items()]

    def get_sheet(self, identity):
        data = self.sheets[identity]
        cells = [(y + 1, x + 1) for y, row in enumerate(data["values"]) for x, value in enumerate(row) if value not in (None, "")]
        return {"sheetid": identity, "sheet_name": data["name"],
                "last_non_empty_row": max((row for row, _ in cells), default=0),
                "last_non_empty_column": max((col for _, col in cells), default=0)}

    def create_sheet(self, name):
        identity = self.add(name, [])
        return {"sheetid": identity, "sheet_name": name}

    @staticmethod
    def coordinates(target):
        left, top, right, bottom = re.fullmatch(r"([A-Z]+)(\d+)(?::([A-Z]+)(\d+))?", target).groups()
        def col(text):
            result = 0
            for char in text:
                result = result * 26 + ord(char) - 64
            return result - 1
        return col(left), int(top) - 1, col(right or left), int(bottom or top) - 1

    def read(self, identity, target):
        left, top, right, bottom = self.coordinates(target)
        values = self.sheets[identity]["values"]
        return [[values[y][x] if y < len(values) and x < len(values[y]) else ""
                 for x in range(left, right + 1)] for y in range(top, bottom + 1)]

    def write(self, identity, target, rows):
        left, top, right, bottom = self.coordinates(target)
        values = self.sheets[identity]["values"]
        while len(values) <= bottom:
            values.append([])
        for y in range(top, bottom + 1):
            while len(values[y]) <= right:
                values[y].append("")
            values[y][left:right + 1] = copy.deepcopy(rows[y - top])
        self.writes.append((identity, target, copy.deepcopy(rows)))
        if self.after_write:
            self.after_write(identity, target)
        if self.timeout_after_apply:
            self.timeout_after_apply = False
            raise TimeoutError("simulated uncertain response")


class MonthlyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        ensure_superbrowser_import_path()
        from main.lazada import lazada_balance_withdrawal_operator_service
        cls.operator = lazada_balance_withdrawal_operator_service

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.api = SheetAPI()

    def registrar(self, run_id="test-run", folder=""):
        return MonthlyWithdrawalRegistrar(self.api, self.operator, month="2026-11",
                                          artifact_dir=Path(self.temp.name) / folder, run_id=run_id)

    def register(self, registrar, entry, data=None, **kwargs):
        options = {"evidence_url": "https://alidocs.dingtalk.com/i/nodes/synthetic-evidence", "evidence_complete": True,
                   "evidence_id": "synthetic-manifest-sha256", "merchant_id": "merchant-" + entry["store_id"]}
        options.update(kwargs)
        if data is None:
            data = collection(entry)
            data["merchant_id"] = options["merchant_id"]
        return registrar.register(entry, data, **options)

    def test_month_period_handles_cross_year_and_leap_february(self):
        self.assertEqual(month_period("2028-02"), ("2028-02-01", "2028-02-29"))
        self.assertEqual(month_period("2026-12"), ("2026-12-01", "2026-12-31"))

    def test_all_four_sites_create_full_year_month_sheets_and_write_usd(self):
        entries = [store(str(index), country) for index, country in enumerate(("PH", "MY", "TH", "VN"), 1)]
        registrar = self.registrar()
        mapping = registrar.prepare(entries)
        self.assertEqual(set(mapping), {entry["store_id"] for entry in entries})
        for entry in entries:
            result = self.register(registrar, entry)
            self.assertEqual(result["status"], "written", result)
            self.assertEqual(result["usd_total"], "3.00")
            self.assertEqual(self.api.read(result["sheet_id"], "C2:E2")[0][::2], ["100.00", "3.00"])
        self.assertTrue(all("2026-11" in row["sheet_name"] for row in mapping.values()))
        self.assertTrue(registrar.backups)
        self.assertTrue(any(row["status"] == "verified" for row in json.loads(registrar.receipt_file.read_text(encoding="utf-8"))))

    def test_blank_legacy_sheet_uses_exact_alias_preserves_manual_column_and_other_rows(self):
        identity = self.api.add("泰国11月", [HEADERS + ["人工备注"], ["泰国01", "", "", "", "", "不得改写"],
                                               ["旧表未匹配店铺", "", "", "", "", "保留行"]])
        registrar = self.registrar()
        entry = store()
        mapping = registrar.prepare([entry])["1"]
        self.assertEqual(mapping["sheet_id"], identity)
        result = self.register(registrar, entry)
        self.assertEqual(result["status"], "written", result)
        self.assertEqual(self.api.read(identity, "F2:F3"), [["不得改写"], ["保留行"]])
        self.assertEqual(self.api.read(identity, "A3"), [["旧表未匹配店铺"]])
        self.assertTrue(any(item.get("row_number") == 3 and "名单待核对" in item["reason"] for item in registrar.errors))
        self.assertFalse(any("B2:J2" == target for sid, target, _ in self.api.writes if sid == identity))

    def test_historical_same_month_year_is_not_changed(self):
        old = [HEADERS, ["泰国1", "2025-11-01~2025-11-30", "100", "legacy", "3"]]
        identity = self.api.add("泰国11月", old)
        registrar = self.registrar()
        mapping = registrar.prepare([store()])["1"]
        self.assertNotEqual(mapping["sheet_id"], identity)
        self.assertEqual(self.api.sheets[identity]["values"], old)

    def test_ambiguous_legacy_year_with_amount_and_no_period_is_blocked(self):
        identity = self.api.add("泰国11月", [HEADERS, ["泰国1", "", "100", "old", "3"]])
        before = copy.deepcopy(self.api.sheets[identity]["values"])
        registrar = self.registrar()
        self.assertEqual(registrar.prepare([store()]), {})
        self.assertIn("年份", registrar.errors[0]["reason"])
        self.assertEqual(self.api.sheets[identity]["values"], before)

    def test_two_target_month_candidates_are_blocked(self):
        self.api.add("泰国2026-11", [HEADERS])
        self.api.add("泰国11月", [HEADERS, ["泰国1", "", "", "", ""]])
        registrar = self.registrar()
        self.assertFalse(registrar.prepare([store()]))
        self.assertIn("多个候选", registrar.errors[0]["reason"])

    def test_same_month_rerun_renames_by_id_without_reordering_or_clearing_amounts(self):
        entries = [store("1"), store("2")]
        initial = self.registrar()
        initial.prepare(entries)
        self.assertEqual(self.register(initial, entries[0])["status"], "written")
        initial_row = initial.rows["1"]
        entry = store("1", name="新负责人-LZ跨境泰国1")
        resumed = self.registrar("second-run", "second")
        resumed.prepare([store("3"), entry])
        self.assertEqual(resumed.rows["1"]["row_number"], initial_row["row_number"])
        self.assertEqual(resumed.rows["3"]["row_number"], 4)
        self.assertEqual(self.api.read(initial_row["sheet_id"], "C2:E2")[0][::2], ["100.00", "3.00"])
        self.assertTrue(any(item.get("store_id") == "2" for item in resumed.errors))

    def test_manual_change_after_prepare_prevents_result_write(self):
        entry, registrar = store(), self.registrar()
        mapping = registrar.prepare([entry])["1"]
        self.api.write(mapping["sheet_id"], "C2", [["999"]])
        before = len(self.api.writes)
        result = self.register(registrar, entry)
        self.assertEqual(result["status"], "blocked_registration")
        self.assertEqual(len(self.api.writes), before)
        self.assertEqual(self.api.read(mapping["sheet_id"], "C2"), [["999"]])

    def test_failed_rerun_preserves_prior_amount_evidence_and_success_time(self):
        entry, registrar = store(), self.registrar()
        mapping = registrar.prepare([entry])["1"]
        self.assertEqual(self.register(registrar, entry)["status"], "written")
        before = self.api.read(mapping["sheet_id"], "A2:H2")[0]
        failure = registrar.record_failure(entry, "登录失败", "https://alidocs.dingtalk.com/i/nodes/diagnostic-later")
        self.assertEqual(failure["status"], "failure_recorded")
        self.assertFalse(failure["diagnostic_evidence_registered"])
        after = self.api.read(mapping["sheet_id"], "A2:H2")[0]
        self.assertEqual(before[:5], after[:5])
        self.assertEqual(before[6:], after[6:])
        self.assertIn("登录失败", after[5])

    def test_new_failed_row_gets_diagnostic_link_without_success_time(self):
        entry, registrar = store(), self.registrar()
        mapping = registrar.prepare([entry])["1"]
        url = "https://alidocs.dingtalk.com/i/nodes/synthetic-diagnostic"
        result = registrar.record_failure(entry, "页面未开放", url)
        self.assertEqual(result["status"], "failure_recorded", result)
        self.assertTrue(result["diagnostic_evidence_registered"])
        cells = self.api.read(mapping["sheet_id"], "C2:H2")[0]
        self.assertEqual(cells[:3], ["", "", ""])
        self.assertIn("诊断，非完整来源", cells[3])
        self.assertEqual(cells[4], url)
        self.assertEqual(cells[5], "")
        self.assertTrue(any(receipt.get("stage") == "failure_status" and receipt["status"] == "verified"
                            for receipt in registrar.receipts))

    def test_existing_diagnostic_link_is_not_replaced_by_next_failure(self):
        entry, registrar = store(), self.registrar()
        mapping = registrar.prepare([entry])["1"]
        first = "https://alidocs.dingtalk.com/i/nodes/first-diagnostic"
        self.assertEqual(registrar.record_failure(entry, "first", first)["status"], "failure_recorded")
        second = registrar.record_failure(entry, "second", "https://alidocs.dingtalk.com/i/nodes/second-diagnostic")
        self.assertFalse(second["diagnostic_evidence_registered"])
        self.assertEqual(self.api.read(mapping["sheet_id"], "G2:H2"), [[first, ""]])
        self.assertIn("诊断，非完整来源", self.api.read(mapping["sheet_id"], "F2")[0][0])

    def test_diagnostic_links_reject_temporary_external_or_noncanonical_urls(self):
        entry, registrar = store(), self.registrar()
        registrar.prepare([entry])
        count = len(self.api.writes)
        for url in ("https://example.test/i/nodes/doc", "http://alidocs.dingtalk.com/i/nodes/doc",
                    "https://alidocs.dingtalk.com/i/nodes/doc?signature=temporary",
                    "https://alidocs.dingtalk.com.evil.test/i/nodes/doc", "C:/screenshots/failed.png",
                    "https://user@alidocs.dingtalk.com/i/nodes/doc", "https://alidocs.dingtalk.com/download/doc"):
            with self.subTest(url=url):
                result = registrar.record_failure(entry, "失败", url)
                self.assertEqual(result["status"], "failure_unrecorded", result)
        self.assertEqual(len(self.api.writes), count)

    def test_legacy_amount_with_no_source_does_not_receive_misleading_diagnostic_source(self):
        entry = store()
        identity = self.api.add("泰国11月", [HEADERS, ["泰国1", PERIOD, "100.00", "legacy", "3.00"]])
        registrar = self.registrar()
        registrar.prepare([entry])
        result = registrar.record_failure(entry, "本次采集失败", "https://alidocs.dingtalk.com/i/nodes/diagnostic")
        self.assertEqual(result["status"], "failure_recorded")
        self.assertFalse(result["diagnostic_evidence_registered"])
        self.assertEqual(self.api.read(identity, "G2:H2"), [["", ""]])
        self.assertEqual(self.api.read(identity, "C2:E2"), [["100.00", "legacy", "3.00"]])

    def test_diagnostic_link_write_failure_is_returned_as_unrecorded(self):
        entry, registrar = store(), self.registrar()
        mapping = registrar.prepare([entry])["1"]
        original_write = self.api.write
        def fail_status(identity, target, values):
            if identity == mapping["sheet_id"] and target.startswith("F2:"):
                raise TimeoutError("not applied")
            return original_write(identity, target, values)
        self.api.write = fail_status
        result = registrar.record_failure(entry, "失败", "https://alidocs.dingtalk.com/i/nodes/diagnostic")
        self.assertEqual(result["status"], "failure_unrecorded")
        self.assertEqual(self.api.read(mapping["sheet_id"], "F2:H2"), [["", "", ""]])

    def test_true_empty_writes_zero_but_missing_proof_never_does(self):
        entry, registrar = store(), self.registrar()
        mapping = registrar.prepare([entry])["1"]
        data = collection(entry, empty=True)
        data["empty_confirmed"] = False
        self.assertEqual(self.register(registrar, entry, data)["status"], "blocked_registration")
        self.assertEqual(self.api.read(mapping["sheet_id"], "C2:E2"), [["", "", ""]])
        self.assertEqual(self.register(registrar, entry, collection(entry, empty=True))["status"], "written")
        self.assertEqual(self.api.read(mapping["sheet_id"], "C2:E2")[0][::2], ["0.00", "0.00"])

    def test_incomplete_details_or_usd_or_source_cannot_register(self):
        entry, registrar = store(), self.registrar()
        registrar.prepare([entry])
        for mutation in (lambda data: data.update(record_count=2),
                         lambda data: data["transaction_records"][0].update(raw_remark="无美元信息", remark="无美元信息")):
            data = collection(entry)
            mutation(data)
            self.assertEqual(self.register(registrar, entry, data)["status"], "blocked_registration")
        self.assertEqual(self.register(registrar, entry, evidence_complete=False)["status"], "blocked_registration")
        self.assertEqual(self.register(registrar, entry, evidence_url="https://example.test/file?signature=temporary")["status"], "blocked_registration")
        self.assertEqual(self.register(registrar, entry, merchant_id="")["status"], "blocked_registration")

    def test_vietnam_registers_verified_vnd_without_usd_and_clears_stale_usd(self):
        entry, registrar = store(country="VN"), self.registrar()
        mapping = registrar.prepare([entry])["1"]
        self.assertEqual(self.register(registrar, entry)["usd_total"], "3.00")
        data = collection(entry)
        data["remark"] = "提现成功，银行处理中"
        data["transaction_records"][0].update(raw_remark=data["remark"], remark=data["remark"])
        result = self.register(registrar, entry, data)
        self.assertEqual((result["status"], result["currency"], result["usd_total"]), ("written", "VND", ""))
        self.assertEqual(self.api.read(mapping["sheet_id"], "C2:E2")[0][::2], ["100.00", ""])
        self.assertEqual(self.api.read(mapping["sheet_id"], "F2"), [["已登记（VND，美元未确认）"]])
        self.assertIn("美元实付未确认", result["reason"])
        before = self.api.read(mapping["sheet_id"], "C2:H2")[0]
        failure = registrar.record_failure(entry, "synthetic later failure")
        self.assertTrue(failure["preserved_previous_result"])
        after = self.api.read(mapping["sheet_id"], "C2:H2")[0]
        self.assertEqual(after[:3], before[:3])
        self.assertEqual(after[4:], before[4:])

    def test_vietnam_missing_usd_does_not_relax_amount_currency_or_evidence_validation(self):
        entry, registrar = store(country="VN"), self.registrar()
        mapping = registrar.prepare([entry])["1"]
        for mutation in (lambda data: data.update(record_count=2),
                         lambda data: data.update(amount="0.00"),
                         lambda data: data.update(currency="THB")):
            with self.subTest(mutation=mutation):
                data = collection(entry)
                data["remark"] = "提现成功"
                data["transaction_records"][0].update(raw_remark=data["remark"], remark=data["remark"])
                mutation(data)
                self.assertEqual(self.register(registrar, entry, data)["status"], "blocked_registration")
        self.assertEqual(self.register(registrar, entry, evidence_complete=False)["status"], "blocked_registration")
        self.assertEqual(self.api.read(mapping["sheet_id"], "C2:E2"), [["", "", ""]])

    def test_other_countries_still_require_paid_usd_in_every_transaction(self):
        entries = [store(str(index), country) for index, country in enumerate(("PH", "MY", "TH"), 1)]
        registrar = self.registrar()
        mappings = registrar.prepare(entries)
        for entry in entries:
            with self.subTest(country=entry["country"]):
                data = collection(entry)
                data["remark"] = "提现成功"
                data["transaction_records"][0].update(raw_remark=data["remark"], remark=data["remark"])
                result = self.register(registrar, entry, data)
                self.assertEqual(result["status"], "blocked_registration")
                self.assertIn("美元实付", result["reason"])
                self.assertEqual(self.api.read(mappings[entry["store_id"]]["sheet_id"], "C2:E2"), [["", "", ""]])

    def test_vietnam_confirmed_empty_still_records_proven_zero(self):
        entry, registrar = store(country="VN"), self.registrar()
        mapping = registrar.prepare([entry])["1"]
        data = collection(entry, empty=True)
        data["empty_confirmed"] = False
        self.assertEqual(self.register(registrar, entry, data)["status"], "blocked_registration")
        result = self.register(registrar, entry, collection(entry, empty=True))
        self.assertEqual((result["status"], result["usd_total"]), ("written", "0.00"))
        self.assertEqual(self.api.read(mapping["sheet_id"], "C2:E2")[0][::2], ["0.00", "0.00"])

    def test_failed_vietnam_split_write_restores_previous_usd_and_vnd(self):
        entry = store(country="VN")
        identity = self.api.add("越南2026-11", [HEADERS + ["人工列"], [entry["store_name"], PERIOD, "", "", "", "keep"]])
        registrar = self.registrar()
        registrar.prepare([entry])
        self.assertEqual(self.register(registrar, entry)["status"], "written")
        before = self.api.read(identity, "A2:I2")
        data = collection(entry)
        data["remark"] = "提现成功"
        data["transaction_records"][0].update(raw_remark=data["remark"], remark=data["remark"])
        original_write = self.api.write
        def fail_status(sid, target, values):
            if sid == identity and target.startswith("G2:"):
                raise TimeoutError("synthetic status write failed")
            return original_write(sid, target, values)
        self.api.write = fail_status
        result = self.register(registrar, entry, data)
        self.assertTrue(result.get("restored_previous_result"), result)
        self.assertNotEqual(result["status"], "written")
        self.assertEqual(self.api.read(identity, "A2:I2"), before)

    def test_same_merchant_in_two_browser_configs_is_not_double_counted(self):
        one, two = store("1"), store("2")
        registrar = self.registrar()
        registrar.prepare([one, two])
        self.assertEqual(self.register(registrar, one, merchant_id="same-merchant")["status"], "written")
        result = self.register(registrar, two, merchant_id="same-merchant")
        self.assertEqual(result["status"], "blocked_registration")
        self.assertIn("重复统计", result["reason"])

    def test_timeout_after_applied_write_is_read_back_not_written_twice(self):
        entry, registrar = store(), self.registrar()
        registrar.prepare([entry])
        self.api.timeout_after_apply = True
        self.assertEqual(self.register(registrar, entry)["status"], "written")
        self.assertTrue(any(receipt.get("transport_error_type") == "TimeoutError" for receipt in registrar.receipts))

    def test_intervening_identity_change_is_caught_after_metadata_write(self):
        entry, registrar = store(), self.registrar()
        mapping = registrar.prepare([entry])["1"]
        def alter(identity, target):
            if identity == registrar.meta_sheet_id:
                self.api.sheets[mapping["sheet_id"]]["values"][1][0] = "他人的店铺"
        self.api.after_write = alter
        result = self.register(registrar, entry)
        self.assertEqual(result["status"], "recovery_required")
        self.assertEqual(self.api.read(mapping["sheet_id"], "C2:E2"), [["", "", ""]])

    def test_backup_is_not_replaced_on_resume_and_receipts_survive(self):
        entry, initial = store(), self.registrar()
        initial.prepare([entry])
        saved = {path: Path(path).read_bytes() for path in initial.backups}
        count = len(initial.receipts)
        resumed = self.registrar()
        resumed.prepare([entry])
        self.assertGreaterEqual(len(resumed.receipts), count)
        for path, value in saved.items():
            self.assertEqual(Path(path).read_bytes(), value)

    def test_empty_catalog_does_not_create_any_online_sheet(self):
        registrar = self.registrar()
        self.assertEqual(registrar.prepare([]), {})
        self.assertEqual(self.api.sheets, {})

    def test_wrong_current_period_does_not_mutate_existing_business_sheet(self):
        original = [HEADERS, ["泰国1", "2026-10-01~2026-10-31", "42.00", "old", "1.00"]]
        identity = self.api.add("泰国2026-11", original)
        registrar = self.registrar()
        self.assertFalse(registrar.prepare([store()]))
        self.assertEqual(self.api.sheets[identity]["values"], original)
        self.assertIn("其他交易期间", registrar.errors[0]["reason"])

    def test_reordering_existing_bound_rows_requires_review_instead_of_guessing(self):
        first = self.registrar()
        first.prepare([store("1"), store("2")])
        identity = first.rows["1"]["sheet_id"]
        data = self.api.sheets[identity]["values"]
        data[1], data[2] = data[2], data[1]
        original = copy.deepcopy(data)
        second = self.registrar("second-run", "second")
        self.assertFalse(second.prepare([store("1"), store("2")]))
        self.assertEqual(self.api.sheets[identity]["values"], original)
        self.assertTrue(all("身份发生变化" in item["reason"] for item in second.errors))

    def test_second_run_on_failed_write_can_continue_without_duplicate_rows(self):
        entry, first = store(), self.registrar()
        first.prepare([entry])
        identity = first.rows["1"]["sheet_id"]
        original_write = self.api.write
        def fail_business(sid, target, values):
            if sid == identity and target.startswith("B2:"):
                raise TimeoutError("simulated request not applied")
            return original_write(sid, target, values)
        self.api.write = fail_business
        self.assertEqual(self.register(first, entry)["status"], "blocked_registration")
        self.assertEqual(self.api.read(identity, "C2:E2"), [["", "", ""]])
        self.api.write = original_write
        second = self.registrar("second-run", "second")
        second.prepare([entry])
        self.assertEqual(second.rows["1"]["row_number"], 2)
        self.assertEqual(self.register(second, entry)["status"], "written")
        self.assertEqual(self.api.get_sheet(identity)["last_non_empty_row"], 2)

    def test_uncertain_create_never_retries_and_next_run_recovers_existing_sheet(self):
        entry = store()
        original_create = self.api.create_sheet
        def create_but_timeout(name):
            original_create(name)
            raise TimeoutError("created but reply lost")
        self.api.create_sheet = create_but_timeout
        initial = self.registrar()
        with self.assertRaisesRegex(MonthlySheetError, "未重试创建"):
            initial.prepare([entry])
        self.assertEqual(len(self.api.sheets), 1)
        self.api.create_sheet = original_create
        second = self.registrar()
        self.assertTrue(second.prepare([entry]))
        self.assertEqual(sum(item["sheet_name"] == META_NAME for item in self.api.list_sheets()), 1)

    def test_duplicate_legacy_alias_never_attaches_one_row_to_two_stores(self):
        identity = self.api.add("泰国11月", [HEADERS, ["泰国1", "", "", "", ""]])
        entries = [store("101", name="负责人甲-LZ跨境泰国001"), store("102", name="负责人乙-LZ跨境泰国001")]
        registrar = self.registrar()
        self.assertFalse(registrar.prepare(entries))
        self.assertEqual(self.api.read(identity, "A2:B2"), [["泰国1", ""]])
        self.assertEqual(sum(bool(item.get("store_id")) for item in registrar.errors), 2)

    def test_partial_scope_does_not_treat_other_bound_stores_as_missing(self):
        first = self.registrar()
        first.prepare([store("1"), store("2")])
        identity = first.rows["2"]["sheet_id"]
        before = self.api.read(identity, "A3:H3")
        second = self.registrar("selected-run", "selected")
        mapping = second.prepare([store("1")], partial_scope=True)
        self.assertEqual(set(mapping), {"1"})
        self.assertFalse(second.errors)
        self.assertTrue(second.summary()["partial_scope"])
        self.assertEqual(self.api.read(identity, "A3:H3"), before)

    def test_unknown_legacy_owner_name_blocks_possible_duplicate_append(self):
        identity = self.api.add("泰国11月", [HEADERS, ["旧负责人-LZ跨境泰国1", PERIOD, "100.00", "old remark", "3.00"]])
        original = self.api.read(identity, "A1:E2")
        registrar = self.registrar()
        mapping = registrar.prepare([store("1", name="新负责人-LZ跨境泰国1")])
        self.assertFalse(mapping)
        self.assertEqual(self.api.read(identity, "A1:E2"), original)
        self.assertEqual(self.api.get_sheet(identity)["last_non_empty_row"], 2)
        self.assertTrue(any(item.get("row_number") == 2 and "名单待核对" in item["reason"] for item in registrar.errors))
        self.assertTrue(any("禁止追加" in item["reason"] for item in registrar.errors))
        self.assertFalse(any(target.startswith("A2:") for sid, target, _ in self.api.writes if sid == identity))

    def test_known_legacy_match_can_prepare_while_unmatched_old_row_is_reported(self):
        identity = self.api.add("泰国11月", [HEADERS, ["泰国1", PERIOD, "100.00", "old", "3.00"],
                                               ["无法识别的旧店", PERIOD, "200.00", "keep", "6.00"]])
        registrar = self.registrar()
        mapping = registrar.prepare([store("1"), store("2")])
        self.assertEqual(set(mapping), {"1"})
        self.assertEqual(self.api.read(identity, "C2:E3"), [["100.00", "old", "3.00"], ["200.00", "keep", "6.00"]])
        self.assertEqual(self.api.get_sheet(identity)["last_non_empty_row"], 3)
        self.assertTrue(any(item.get("store_id") == "2" and "禁止追加" in item["reason"] for item in registrar.errors))

    def test_split_result_write_failure_restores_old_money_and_evidence(self):
        entry = store()
        identity = self.api.add("泰国2026-11", [HEADERS + ["人工列"], [entry["store_name"], PERIOD, "", "", "", "keep manual"]])
        registrar = self.registrar()
        registrar.prepare([entry])
        self.assertEqual(self.register(registrar, entry)["status"], "written")
        original = self.api.read(identity, "A2:I2")
        original_meta = copy.deepcopy(registrar.meta[("2026-11", "TH", "1")])
        source = collection(entry)
        source.update(amount="200.00", remark="6.00USD(1THB = 0.03000000USD)")
        source["transaction_records"][0].update(raw_amount="-200.00", amount_abs="200.00",
            raw_remark=source["remark"], remark=source["remark"])
        original_write = self.api.write
        def fail_evidence(sid, target, values):
            if sid == identity and target.startswith("G2:"):
                raise TimeoutError("evidence fields unavailable")
            return original_write(sid, target, values)
        self.api.write = fail_evidence
        result = self.register(registrar, entry, source, evidence_url="https://alidocs.dingtalk.com/i/nodes/new-evidence")
        self.assertNotEqual(result["status"], "written")
        self.assertTrue(result.get("restored_previous_result"), result)
        self.assertEqual(self.api.read(identity, "A2:I2"), original)
        self.assertEqual(registrar.meta[("2026-11", "TH", "1")], original_meta)
        self.assertTrue(any(item.get("stage") == "restore_failed_registration" for item in registrar.receipts))

    def test_recovery_never_overwrites_intervening_manual_value(self):
        entry = store()
        identity = self.api.add("泰国2026-11", [HEADERS + ["人工列"], [entry["store_name"], PERIOD, "", "", "", "keep"]])
        registrar = self.registrar()
        registrar.prepare([entry])
        original_write = self.api.write
        def fail_with_human_edit(sid, target, values):
            if sid == identity and target.startswith("G2:"):
                self.api.sheets[identity]["values"][1][2] = "human-value"
                raise TimeoutError("interrupted")
            return original_write(sid, target, values)
        self.api.write = fail_with_human_edit
        result = self.register(registrar, entry)
        self.assertEqual(result["status"], "recovery_required", result)
        self.assertEqual(self.api.read(identity, "C2"), [["human-value"]])
        self.assertEqual(registrar.record_failure(entry, "failed")["status"], "failure_unrecorded")
        self.assertTrue(registrar.summary()["errors"])

    def test_concurrent_worker_registration_serializes_merchant_guard_and_receipts(self):
        entries = [store("1"), store("2")]
        registrar = self.registrar()
        registrar.prepare(entries)
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(lambda entry: self.register(registrar, entry, merchant_id="one-merchant"), entries))
        self.assertEqual(sum(item["status"] == "written" for item in outcomes), 1)
        self.assertEqual(sum(item["status"] == "blocked_registration" for item in outcomes), 1)
        values = self.api.read(registrar.rows["1"]["sheet_id"], "C2:C3")
        self.assertEqual(sum(row[0] == "100.00" for row in values), 1)
        self.assertIsInstance(json.loads(registrar.receipt_file.read_text(encoding="utf-8")), list)

    def test_collection_ids_must_match_verified_runtime_identity(self):
        entry, registrar = store(), self.registrar()
        registrar.prepare([entry])
        for key in ("store_id", "merchant_id"):
            source = collection(entry)
            source[key] = "other-identity"
            result = self.register(registrar, entry, source)
            self.assertEqual(result["status"], "blocked_registration")
            self.assertIn("身份", result["reason"])

    def test_legacy_malformed_or_partial_month_period_is_not_treated_as_history(self):
        for period in ("2026-11-01~2026-11-31", "2025-11-01~2025-12-31", "2025-11-02~2025-11-30"):
            with self.subTest(period=period):
                self.api = SheetAPI()
                identity = self.api.add("泰国11月", [HEADERS, ["泰国1", period, "100", "old", "3"]])
                original = copy.deepcopy(self.api.sheets[identity]["values"])
                registrar = self.registrar(period.replace("~", "_"), period.replace("~", "_"))
                self.assertFalse(registrar.prepare([store()]))
                self.assertEqual(self.api.sheets[identity]["values"], original)
                self.assertIn("完整自然月", registrar.errors[0]["reason"])

    def test_runtime_adapter_mutations_use_one_sdk_attempt_not_retry_wrappers(self):
        ensure_superbrowser_import_path()
        from util import dingtalk_doc_api as runtime_api
        sdk = SimpleNamespace(
            create_sheet_with_options=Mock(side_effect=TimeoutError("uncertain create")),
            update_range_with_options=Mock(side_effect=TimeoutError("uncertain update")),
        )
        module = SimpleNamespace(client=sdk, doc_models=runtime_api.doc_models, util_models=runtime_api.util_models,
                                 create_sheet=Mock(), safe_update_range_by_sheet_id=Mock())
        adapter = RuntimeSheetAPI(module, "fixture-token", "fixture-user")
        with self.assertRaises(TimeoutError):
            adapter.create_sheet("泰国2026-11")
        with self.assertRaises(TimeoutError):
            adapter.write("fixture-sheet", "A1", [["value"]])
        module.create_sheet.assert_not_called()
        module.safe_update_range_by_sheet_id.assert_not_called()
        self.assertEqual(sdk.create_sheet_with_options.call_count, 1)
        self.assertEqual(sdk.update_range_with_options.call_count, 1)
        for call in (sdk.create_sheet_with_options.call_args, sdk.update_range_with_options.call_args):
            self.assertIs(call.args[-1].autoretry, False)
            self.assertEqual(call.args[-1].max_attempts, 1)


if __name__ == "__main__":
    unittest.main()
