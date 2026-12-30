"""Offline KEC task integration. Only the service and local settings are faked."""
from __future__ import annotations

import json
import sys
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from backend.app_bridge import AppBridge
from backend.config_store import AppSettings, BoundAccount
from backend.output_paths import directory_scope_key
from backend.services import kec_bill_download as service

TOOL = "kec_bill_download"
SCOPE = "kec_bill_download:output"
OPTIONS = {"month": "2024-02", "inbound": True, "outbound": True, "before_days": 3, "after_days": 0,
               "full_columns": False, "reuse_reports": False}


class KecDownloadBridgeTests(unittest.TestCase):
    def setUp(self):
        self.settings = AppSettings(
            accounts=[
                BoundAccount("k1", "kec", "测试一", "worker", "test-password", {"mail_account_id": "m1"}),
                BoundAccount("k2", "kec", "测试二", "unselected", "wrong", {"mail_account_id": "m2"}),
                BoundAccount("m1", "mail", "绑定邮箱", "linked@example.com", "test-token"),
                BoundAccount("m2", "mail", "其他邮箱", "other@example.com", "wrong"),
            ],
            active_account_ids={"kec": "k1", "mail": "m2"},
            tool_output_dirs={SCOPE: "C:/Configured", "mabang_order_weight_export:output": "C:/Other"},
        )
        self.enterContext(patch("backend.config_store.desktop_path", return_value=Path("C:/Desktop")))
        self.enterContext(patch("backend.app_bridge.get_group_options", return_value=[]))
        with patch("backend.app_bridge.ConfigStore"):
            self.bridge = AppBridge()
        self.store = self.bridge.config_store
        self.store.load.return_value = self.settings
        self.store.save.side_effect = self.save
        self.enterContext(patch.object(service, "ensure_output_directory", side_effect=Path))
        self.validate = self.enterContext(patch.object(service, "validate_kec_download", wraps=service.validate_kec_download))
        self.real_run = service.run_kec_download
        self.run = self.enterContext(patch.object(service, "run_kec_download", return_value={
            "output_file": "C:/Configured/result.xlsx", "inbound_count": 1,
        }))
        self.addCleanup(self.stop_running)

    def save(self, payload):
        self.settings.tool_output_dirs.update(payload["tool_output_dirs"])
        return self.settings

    def stop_running(self):
        current = self.bridge.get_latest_task_status(TOOL)
        if current.get("status") in {"pending", "running"}:
            self.bridge.stop_kec_bill_download(current["id"])
            self.await_task(current["id"])

    def await_task(self, task_id, *, waiting=False):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            task = self.bridge.get_task_status(task_id)
            if waiting and task.get("waiting_for_code"):
                return task
            if task.get("status") not in {"pending", "running"}:
                self.assertFalse(waiting, task)
                return task
            time.sleep(0.005)
        self.fail("KEC task failed to reach expected state")

    def test_tool_and_output_directory_are_independent(self):
        info = self.bridge.get_app_info()
        self.assertEqual([tool["vendor"] for tool in info["tools"] if tool["key"] == TOOL], ["kec"])
        self.assertEqual(info[TOOL]["output_dir"], "C:/Configured")
        self.assertEqual(info[TOOL]["default_output_dir"], str(Path("C:/Desktop/log/KEC账单数据下载")))
        self.assertEqual(directory_scope_key(TOOL, "VN"), SCOPE)
        dialog = Mock(return_value=["C:/Chosen"])
        fake = SimpleNamespace(FOLDER_DIALOG=1, windows=[SimpleNamespace(create_file_dialog=dialog)])
        with patch.dict(sys.modules, {"webview": fake}):
            chosen = self.bridge.choose_scoped_output_dir({"tool": TOOL})
        self.assertEqual(chosen["output_dir"], "C:/Chosen")
        dialog.assert_called_once_with(1, directory="C:/Configured")
        self.assertEqual(self.settings.tool_output_dirs["mabang_order_weight_export:output"], "C:/Other")

    def test_uses_only_active_kec_and_its_linked_mail_and_public_context(self):
        self.run.return_value.update(password="test-password", internal_token="test-token")
        task = self.bridge.start_kec_bill_download({
            **OPTIONS, "account_id": "k2", "mail_account_id": "m2", "mail_address": "wrong",
            "username": "wrong", "password": "wrong", "mail_password": "wrong", "code": "123456",
            "url": "https://example.invalid/", "warehouse": "other",
        })
        result = self.await_task(task["id"])
        self.assertEqual(result["status"], "success")
        self.validate.assert_called_once_with({
            **OPTIONS, "account_id": "k1", "username": "worker", "password": "test-password",
            "mail_account_id": "m1", "mail_address": "linked@example.com", "mail_password": "test-token",
            "output_dir": "C:/Configured",
        })
        self.assertEqual(result["context"], {**OPTIONS, "output_dir": str(Path("C:/Configured")), "account_id": "k1"})
        self.store.save.assert_called_once_with({"tool_output_dirs": {SCOPE: str(Path("C:/Configured"))}})
        self.assertEqual(result["result"]["inbound_count"], 1)
        self.assertFalse(result["waiting_for_code"])
        for value in ("test-password", "test-token", "linked@example.com", "123456", "mail_account_id"):
            self.assertNotIn(value, json.dumps([task, result]))

    def test_missing_accounts_or_invalid_parameters_never_schedule(self):
        self.assertFalse(self.bridge.start_kec_bill_download([])["ok"])
        self.assertIn("月份", self.bridge.start_kec_bill_download(dict(OPTIONS, month="2024-13"))["error"])
        self.assertFalse(self.bridge.start_kec_bill_download(dict(OPTIONS, before_days=32))["ok"])
        self.assertFalse(self.bridge.start_kec_bill_download(dict(OPTIONS, reuse_reports="true"))["ok"])
        self.settings.accounts = [self.settings.accounts[0]]
        self.assertEqual(self.bridge.start_kec_bill_download(OPTIONS)["vendor"], "mail")
        self.settings.accounts.clear()
        self.assertEqual(self.bridge.start_kec_bill_download(OPTIONS)["vendor"], "kec")
        self.store.save.assert_not_called()
        self.run.assert_not_called()
        self.assertTrue(self.bridge.get_latest_task_status(TOOL)["empty"])

    def test_defaults_and_report_reuse_survive_task_restoration(self):
        started = self.bridge.start_kec_bill_download({"month": "2024-11"})
        first = self.await_task(started["id"])
        self.assertFalse(first["context"]["reuse_reports"])
        self.assertEqual(first["context"]["after_days"], 3)
        next_task = self.bridge.start_kec_bill_download(dict(OPTIONS, reuse_reports=True))
        self.await_task(next_task["id"])
        self.assertTrue(self.run.call_args.args[0].reuse_reports)
        self.assertTrue(self.bridge.get_latest_task_status(TOOL)["context"]["reuse_reports"])

    def test_simultaneous_launches_have_one_code_window_with_no_replay(self):
        received = []

        def runner(job, progress, *, manual_code, cancel_event):
            received.append(manual_code(10))
            return {"output_file": "C:/Configured/test.xlsx"}

        self.run.side_effect = runner
        with ThreadPoolExecutor(max_workers=2) as pool:
            attempts = list(pool.map(self.bridge.start_kec_bill_download, [OPTIONS, OPTIONS]))
        self.assertEqual(sum(started["ok"] for started in attempts), 1)
        task_id = next(item["id"] for item in attempts if item["ok"])
        self.await_task(task_id, waiting=True)
        self.assertTrue(self.bridge.get_latest_task_status(TOOL)["waiting_for_code"])
        self.assertFalse(self.bridge.submit_kec_mail_code("other", "012345")["ok"])
        for value in ("", "０１２３４５", "12345", "1234567", "00000x", " 123456", 123456, None):
            self.assertFalse(self.bridge.submit_kec_mail_code(task_id, value)["ok"])
        self.assertTrue(self.bridge.submit_kec_mail_code(task_id, "012345")["ok"])
        self.assertFalse(self.bridge.submit_kec_mail_code(task_id, "012345")["ok"])
        result = self.await_task(task_id)
        self.assertEqual(received, ["012345"])
        self.assertNotIn("012345", json.dumps(result))
        self.assertFalse(result["waiting_for_code"])
        self.store.save.assert_called_once()
        self.run.assert_called_once()

    def test_stop_wakes_waiter_and_does_not_affect_other_tools_or_next_run(self):
        self.run.side_effect = self.real_run
        challenge = {"data": {"code": 402, "springUser": {"user": {"email": "linked@example.com"}}}}
        transport = self.enterContext(patch.object(service.KecClient, "_request", return_value=challenge))
        self.enterContext(patch("backend.core.kec_mail.mail_baseline", side_effect=TimeoutError))
        task = self.bridge.start_kec_bill_download(OPTIONS)
        self.await_task(task["id"], waiting=True)
        other_cancel = threading.Event()
        other_done = threading.Event()
        self.addCleanup(other_done.set)
        other = self.bridge.tasks.start("其他", lambda _: (other_done.wait(5), {})[1], tool="other", cancel_event=other_cancel)
        self.assertFalse(self.bridge.stop_kec_bill_download(other["id"])["ok"])
        self.assertNotIn("waiting_for_code", self.bridge.get_task_status(other["id"]))
        stopped = self.bridge.stop_kec_bill_download(task["id"])
        self.assertTrue(stopped["stop_requested"])
        self.assertFalse(stopped["waiting_for_code"])
        self.assertFalse(other_cancel.is_set())
        self.assertFalse(self.bridge.submit_kec_mail_code(task["id"], "123456")["ok"])
        result = self.await_task(task["id"])
        self.assertEqual(result["status"], "stopped")
        self.assertNotIn("支付", str(result["logs"]))
        again = self.bridge.start_kec_bill_download(OPTIONS)
        self.await_task(again["id"], waiting=True)
        self.assertFalse(self.bridge.submit_kec_mail_code(task["id"], "123456")["ok"])
        self.assertTrue(self.bridge.stop_kec_bill_download(task["id"])["already_finished"])
        self.assertTrue(self.bridge.get_task_status(again["id"])["waiting_for_code"])
        self.bridge.stop_kec_bill_download(again["id"])
        self.assertEqual(self.await_task(again["id"])["status"], "stopped")
        self.assertEqual([call.args[0] for call in transport.call_args_list], ["/user/login", "/user/sendLoginCode"] * 2)

    def test_timeout_and_unexpected_errors_do_not_leak_or_hold_the_slot(self):
        self.run.side_effect = lambda *a, manual_code, **kw: manual_code(0.01)
        task = self.bridge.start_kec_bill_download(OPTIONS)
        result = self.await_task(task["id"])
        self.assertEqual(result["status"], "failed")
        self.assertFalse(result["waiting_for_code"])
        self.assertIn("超时", result["error"])
        self.assertFalse(self.bridge.submit_kec_mail_code(task["id"], "123456")["ok"])
        self.run.side_effect = RuntimeError("sensitive-session")
        result = self.await_task(self.bridge.start_kec_bill_download(OPTIONS)["id"])
        self.assertEqual(result["status"], "failed")
        self.assertNotIn("sensitive-session", json.dumps(result))
        self.assertNotIn("Traceback", result["error"])
