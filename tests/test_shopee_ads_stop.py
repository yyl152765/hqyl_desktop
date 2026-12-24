from __future__ import annotations

import ast
import functools
import logging
import sys
import tempfile
import threading
import time
import unittest
from contextlib import ExitStack, nullcontext
from decimal import Decimal
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch

try:
    from playwright.sync_api import Error as PlaywrightError, expect, sync_playwright
except ImportError:
    sync_playwright = None


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SUPERBROWSER_ROOT = PROJECT_ROOT / "runtime" / "superbrowser_process"
FRONTEND_DIR = PROJECT_ROOT / "frontend"

if str(SUPERBROWSER_ROOT) not in sys.path:
    sys.path.insert(0, str(SUPERBROWSER_ROOT))

from backend.app_bridge import AppBridge
from backend.services import shopee_ads_recharge as service_router
from backend.task_manager import TaskManager
from implement.shopee import (
    id_shopee_ads_recharge as id_impl,
    my_shopee_ads_recharge as my_impl,
    ph_shopee_ads_recharge as ph_impl,
    th_shopee_ads_recharge as th_impl,
    vn_shopee_ads_recharge as vn_impl,
)
from main.shopee import (
    ads_recharge_guard,
    id_shopee_ads_recharge_operator_service as id_op,
    my_shopee_ads_recharge_operator_service as my_op,
    ph_shopee_ads_recharge_operator_service as ph_op,
    th_shopee_ads_recharge_operator_service as th_op,
    vn_shopee_ads_recharge_operator_service as vn_op,
)
from main.super_browser_desktop import LoadSuperBrowser
from util.stop_control import StopRequestedError


class _QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, *_args):
        pass


class _DummyWebdriverUtil:
    def __init__(self, driver):
        self.driver = driver
        self.clicks = []
        self.sent_keys = []

    def move_to_click(self, element):
        self.clicks.append(element)
        if hasattr(element, "click"):
            element.click()

    def move_to_send_key(self, element, value):
        self.sent_keys.append((element, value))

    def find_element(self, _by, xpath):
        return self.driver.find_element(_by, xpath)

    def find_elements(self, _by, xpath):
        return self.driver.find_elements(_by, xpath)


class TaskManagerStopTests(unittest.TestCase):
    def wait_finished(self, manager: TaskManager, task_id: str) -> dict:
        for _ in range(300):
            snap = manager.snapshot(task_id)
            if snap.get("status") in {"success", "failed", "stopped"}:
                return snap
            time.sleep(0.01)
        self.fail("Task did not finish")

    def test_request_stop_sets_event_transitions_to_stopped_and_releases_gates(self):
        manager = TaskManager()
        stop_event = threading.Event()
        started = threading.Event()

        def runner(progress):
            started.set()
            stop_event.wait(3)
            return {"success": False, "stopped": True, "message": "已手动停止运行"}

        task = manager.start("广告充值", runner, tool="shopee_ads", cancel_event=stop_event)
        self.assertTrue(task["ok"])
        self.assertTrue(task["cancellable"])
        self.assertFalse(task["stop_requested"])
        self.assertTrue(started.wait(2))

        stop_resp = manager.request_stop(task["id"])
        self.assertTrue(stop_resp["ok"])
        self.assertTrue(stop_resp["stop_requested"])
        self.assertTrue(stop_event.is_set())
        self.assertTrue(any("已收到停止运行请求" in line for line in stop_resp["logs"]))

        done = self.wait_finished(manager, task["id"])
        self.assertEqual(done["status"], "stopped")
        self.assertEqual(done["result"]["message"], "已手动停止运行")

        # Stopped status must release exclusive / active gates.
        next_task = manager.start("后续独占任务", lambda _: {"ok": True}, exclusive=True)
        self.assertTrue(next_task["ok"])
        self.wait_finished(manager, next_task["id"])

    def test_request_stop_rejects_non_cancellable_and_handles_already_finished(self):
        manager = TaskManager()
        task = manager.start("普通任务", lambda _: {"ok": True})
        self.wait_finished(manager, task["id"])
        rejected = manager.request_stop(task["id"])
        self.assertFalse(rejected["ok"])
        self.assertIn("不支持停止", rejected["error"])

        stop_event = threading.Event()
        cancellable = manager.start("可停止任务", lambda _: {"ok": True}, cancel_event=stop_event)
        self.wait_finished(manager, cancellable["id"])
        finished_resp = manager.request_stop(cancellable["id"])
        self.assertTrue(finished_resp["ok"])
        self.assertTrue(finished_resp["already_finished"])


class AppBridgeAndRouterStopTests(unittest.TestCase):
    def test_bridge_start_and_stop_shopee_ads_recharge(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = AppBridge()
            bridge.config_store = Mock()
            bridge.config_store.local_data_dir = Path(tmp)
            bridge.build_profile = {"name": "full"}

            started_gate = threading.Event()
            seen_events: list[threading.Event] = []

            def fake_run(job, progress=None, stop_event=None):
                seen_events.append(stop_event)
                started_gate.set()
                stop_event.wait(3)
                return {"success": False, "stopped": True, "message": "已手动停止运行"}

            payload = {
                "site_code": "my",
                "company": "comp",
                "username": "user",
                "password": "pwd",
                "recharge_mode": "custom",
                "custom_recharge_items": [{"store_name": "马来101", "amount": "100"}],
            }
            with (
                patch.object(bridge, "_payload_with_account", return_value=payload),
                patch("backend.app_bridge.run_shopee_ads_recharge", side_effect=fake_run),
            ):
                task = bridge.start_shopee_ads_recharge(payload)
                self.assertTrue(task["ok"])
                self.assertTrue(task["cancellable"])
                self.assertTrue(started_gate.wait(2))

                # Empty task_id should resolve latest running shopee_ads task.
                stop_resp = bridge.stop_shopee_ads_recharge("")
                self.assertTrue(stop_resp["ok"])
                self.assertTrue(stop_resp["stop_requested"])
                self.assertTrue(seen_events[0].is_set())

                for _ in range(200):
                    snap = bridge.get_task_status(task["id"])
                    if snap["status"] == "stopped":
                        break
                    time.sleep(0.01)
                self.assertEqual(snap["status"], "stopped")

            # Non-shopee_ads task should be rejected.
            other_event = threading.Event()
            other_task = bridge.tasks.start("其他任务", lambda _: {}, tool="group_sales", cancel_event=other_event)
            wrong_tool = bridge.stop_shopee_ads_recharge(other_task["id"])
            self.assertFalse(wrong_tool["ok"])
            self.assertIn("不是广告充值任务", wrong_tool["error"])

    def test_router_returns_stopped_immediately_when_event_already_set(self):
        job = service_router.validate_shopee_ads_payload({
            "site_code": "id",
            "company": "c",
            "username": "u",
            "password": "p",
            "recharge_mode": "custom",
            "custom_recharge_items": [{"store_name": "印尼001", "amount": "50000"}],
        })
        stop_event = threading.Event()
        stop_event.set()
        logs: list[str] = []
        with patch.object(service_router, "prepare_runtime_database") as prepare_db:
            result = service_router.run_shopee_ads_recharge(job, logs.append, stop_event=stop_event)

        self.assertFalse(result["success"])
        self.assertTrue(result["stopped"])
        self.assertEqual(result["message"], "已手动停止运行")
        prepare_db.assert_not_called()
        self.assertTrue(any("已收到停止运行请求" in line for line in logs))


class SuperBrowserAndGuardStopTests(unittest.TestCase):
    def test_load_super_browser_stops_before_killing_or_starting_client(self):
        stop_event = threading.Event()
        stop_event.set()
        loader = LoadSuperBrowser(
            func_dict={},
            pcfg={"ziniao": {"user_info": {"company": "c", "username": "u", "password": "p"}}, "dingtalk": {"agent": {}}, "task": []},
            cfg={"ziniao": {"browser": {"webdriver_path": "d", "client_path": __file__, "socket_port": 16851, "version": "v6"}}},
            log=logging.getLogger("test-loader-stop"),
            stop_event=stop_event,
        )
        with (
            patch.object(loader, "kill_process") as kill_proc,
            patch.object(loader, "start_browser") as start_browser,
        ):
            with self.assertRaises(StopRequestedError):
                loader.load_super_browser()
        kill_proc.assert_not_called()
        start_browser.assert_not_called()

    def test_thread_pool_skips_queued_stores_and_closes_already_opened_store_on_stop(self):
        stop_event = threading.Event()
        opened_stores: list[str] = []
        closed_stores: list[str] = []
        called_funcs: list[str] = []

        loader = LoadSuperBrowser(
            func_dict={"task_a": lambda d, s, p: called_funcs.append(s) or {"status": "success"}},
            pcfg={"ziniao": {"user_info": {"company": "c", "username": "u", "password": "p"}}, "dingtalk": {"agent": {}}, "task": ["task_a"], "thread_num": 1},
            cfg={"ziniao": {"browser": {"webdriver_path": "d", "client_path": __file__, "socket_port": 16851, "version": "v6"}}},
            log=logging.getLogger("test-pool-stop"),
            stop_event=stop_event,
        )

        class _FakeDriver:
            def set_page_load_timeout(self, _t): pass
            def set_script_timeout(self, _t): pass
            def implicitly_wait(self, _t): pass

        def fake_open_store(oauth):
            opened_stores.append(oauth)
            # Trigger stop right after store-1 opens, before running script.
            stop_event.set()
            return {"browserOauth": oauth, "ipDetectionPage": "http://ip", "launcherPage": "http://home", "downloadPath": "C:\\dl"}

        with (
            patch.object(loader, "open_store", side_effect=fake_open_store),
            patch.object(loader, "get_driver", return_value=_FakeDriver()),
            patch.object(loader, "close_store", side_effect=lambda oauth: closed_stores.append(oauth)),
            patch.object(loader, "close_driver_window_safely"),
            patch.object(loader, "quit_driver_safely"),
        ):
            loader.use_all_browser_run_task_with_thread_pool([
                {"browserName": "店铺1", "browserOauth": "oauth-1"},
                {"browserName": "店铺2", "browserOauth": "oauth-2"},
            ])

        self.assertEqual(opened_stores, ["oauth-1"])
        self.assertEqual(closed_stores, ["oauth-1"])
        self.assertEqual(called_funcs, [])

    def test_quota_guard_stops_before_reserve_and_releases_once_if_stopped_after_reserve(self):
        stop_event = threading.Event()
        fake_module = Mock()
        original = Mock(return_value=(True, "ok"))
        fake_module.recharge_ads = original

        ctx = ads_recharge_guard.install_recharge_quota_guard(
            fake_module, "my", enable_quota_limit=True, log=logging.getLogger("test-guard"), stop_event=stop_event
        )
        try:
            # Stop triggered while reading balance before reserve.
            stop_event.set()
            with patch.object(ads_recharge_guard, "reserve_quota") as reserve:
                with self.assertRaises(StopRequestedError):
                    fake_module.recharge_ads(_DummyWebdriverUtil(object()), "马来101", 100)
                reserve.assert_not_called()
                original.assert_not_called()

            # Stop triggered after reserve_quota succeeds -> reservation released once and popped.
            stop_event.clear()
            reservation = ads_recharge_guard.QuotaReservation(site_code="my", quota_date=ads_recharge_guard.date.today(), amount=Decimal("100"), enabled=True)

            def reserve_then_stop(*_args, **_kwargs):
                stop_event.set()
                return reservation

            with (
                patch.object(ads_recharge_guard, "_read_balance_before_with_retries", return_value=Decimal("50")),
                patch.object(ads_recharge_guard, "reserve_quota", side_effect=reserve_then_stop),
                patch.object(ads_recharge_guard, "release_quota") as release,
            ):
                with self.assertRaises(StopRequestedError):
                    fake_module.recharge_ads(_DummyWebdriverUtil(object()), "马来101", 100)
                release.assert_called_once_with(reservation)
                original.assert_not_called()
                self.assertEqual(ctx.pop("马来101"), {})
        finally:
            ctx.restore()

    def test_ads_recharge_guard_preserves_packaging_ast_invariants(self):
        guard_path = SUPERBROWSER_ROOT / "main" / "shopee" / "ads_recharge_guard.py"
        tree = ast.parse(guard_path.read_bytes())
        vars_by_name = {
            t.id: n.value
            for n in tree.body
            if isinstance(n, ast.Assign)
            for t in n.targets
            if isinstance(t, ast.Name)
        }
        self.assertIsInstance(vars_by_name["BUILTIN_DB_PASSWORD"], ast.Constant)
        self.assertEqual(vars_by_name["BUILTIN_DB_PASSWORD"].value, "")
        self.assertIsInstance(vars_by_name["GUARD_DB_CONFIG"], ast.Dict)
        funcs = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
        self.assertEqual([a.arg for a in funcs["check_permission"].args.args], ["site_code", "recharge_mode"])
        self.assertFalse(funcs["get_guard_connection"].args.args)
        self.assertFalse(funcs["_ensure_guard_tables_once"].args.args)


class ImplementPrePaymentStopTests(unittest.TestCase):
    def test_all_five_sites_never_click_confirm_btn_when_stopped_before_submit(self):
        cases = (
            (id_impl, "100000"),
            (ph_impl, "1000"),
            (vn_impl, "500000"),
            (my_impl, "100"),
            (th_impl, "1000"),
        )
        for module, amount in cases:
            with self.subTest(site=module.SITE_CODE), ExitStack() as stack:
                stop_event = threading.Event()
                confirm_button = Mock()

                class _Timeouts:
                    implicit_wait = 60

                class _Driver:
                    def __init__(self):
                        self.window_handles = ["w1"]
                        self.timeouts = _Timeouts()

                    def find_element(self, _by, xpath):
                        if xpath == module.CONFIRM_BTN:
                            # User hits stop right as checkout confirm button is located.
                            stop_event.set()
                            return confirm_button
                        return Mock()

                    def find_elements(self, _by, _xpath):
                        return []

                    def implicitly_wait(self, _seconds):
                        return None

                def fake_wait_for_visible(_driver, xpaths, timeout=20):
                    if xpaths == [module.CONFIRM_BTN]:
                        stop_event.set()
                        return confirm_button
                    return Mock()

                driver = _Driver()
                wdu = _DummyWebdriverUtil(driver)
                stack.enter_context(patch.object(module, "stop_event", stop_event))
                stack.enter_context(patch.object(module.time, "sleep"))
                stack.enter_context(patch.object(module, "close_alert"))
                stack.enter_context(patch.object(module, "_wait_for_visible_element_by_xpaths", side_effect=fake_wait_for_visible))
                stack.enter_context(patch.object(module, "wait_for_recharge_principal", return_value=int(amount)))
                stack.enter_context(patch.object(module, "_wait_for_visible_text_by_xpaths", return_value="100.00"))
                stack.enter_context(patch.object(module, "_ensure_credit_card_payment_selected", return_value=(True, "")))
                if module in (my_impl, th_impl):
                    stack.enter_context(patch.object(module, "payment_card_type", "payoneer"))
                    stack.enter_context(patch.object(module, "_select_payment_card", return_value=(True, "")))
                    stack.enter_context(patch.object(module, "_TemporaryRemoteTimeout", side_effect=lambda _: nullcontext()))
                else:
                    stack.enter_context(patch.object(module, "_select_first_payoneer_card", return_value=(True, "")))
                if module is th_impl:
                    stack.enter_context(patch.object(module, "_fill_custom_amount"))
                    stack.enter_context(
                        patch.object(module, "_new_payment_confirmation_context", return_value={"existing_handles": ["w1"]})
                    )

                with self.assertRaises(StopRequestedError):
                    module.recharge_ads(wdu, f"{module.SITE_CODE}-shop-1", amount)

                confirm_button.click.assert_not_called()
                self.assertNotIn(confirm_button, wdu.clicks)


def _close_logger_handlers(logger_name: str) -> None:
    logger = logging.getLogger(logger_name)
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        try:
            handler.close()
        except Exception:
            pass


class OperatorServiceStopAndSafetyTests(unittest.TestCase):
    def test_all_five_operator_services_stop_cleanly_and_reset_module_stop_event(self):
        services = (
            (id_op, id_impl, "id", "印尼001"),
            (my_op, my_impl, "my", "马来001"),
            (ph_op, ph_impl, "ph", "菲律宾001"),
            (th_op, th_impl, "th", "泰国001"),
            (vn_op, vn_impl, "vn", "越南001"),
        )
        for op_service, impl_module, site_code, store_name in services:
            with self.subTest(site=site_code), tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
                stack.callback(_close_logger_handlers, op_service.PROCESS_NAME)
                stop_event = threading.Event()
                finish_calls = []
                store_log_calls = []

                settings = op_service.AdsRechargeSettings(
                    company="comp",
                    username="user",
                    password="pwd",
                    store_names=[store_name, f"{store_name}-2"],
                    client_path=__file__,
                    webdriver_path=tmp,
                    sync_database=False,
                    recharge_mode="custom",
                    custom_recharge_items=[
                        {"store_name": store_name, "amount": "200"},
                        {"store_name": f"{store_name}-2", "amount": "300"},
                    ],
                )
                stack.enter_context(patch.object(op_service, "load_runtime_configs", return_value=(
                    {"ziniao": {"user_info": {}}, "dingtalk": {"agent": {}, "doc_config": {}}, "operator": {}, "shopee": {}},
                    {"ziniao": {"browser": {"version": "v6", "client_path": __file__, "webdriver_path": tmp, "socket_port": 16851}, "script": {"output_path": tmp}}, "email_config": {"userinfo": {}}},
                    Mock(runtime_root=tmp),
                )))
                stack.enter_context(patch.object(op_service, "_prepare_log_directory", return_value=tmp))
                stack.enter_context(patch.object(op_service.yingdao_util, "get_ip", return_value="10.0.0.2"))
                stack.enter_context(patch.object(op_service.ads_recharge_guard, "create_run_log", return_value="run-1"))
                stack.enter_context(patch.object(op_service.ads_recharge_guard, "check_permission"))
                stack.enter_context(patch.object(op_service.ads_recharge_guard, "finish_run_log", side_effect=lambda *args: finish_calls.append(args)))
                stack.enter_context(patch.object(op_service.ads_recharge_guard, "write_store_log", side_effect=lambda *args: store_log_calls.append(args)))
                verify_balance = stack.enter_context(patch.object(op_service.ads_recharge_guard, "verify_recharge_status_with_balance_check"))
                if site_code in {"id", "vn"}:
                    stack.enter_context(patch.object(op_service, "with_ads_store_lock", lambda *_a, **_kw: (lambda fn: fn)))

                class _FakeBrowserLoader:
                    def __init__(self, func_dict, pcfg, cfg, log, stop_event=None):
                        self.func_dict = func_dict
                        self.stop_event = stop_event

                    def load_super_browser(self):
                        return [
                            {"browserName": store_name, "platform_name": "Shopee", "browserOauth": "o1"},
                            {"browserName": f"{store_name}-2", "platform_name": "Shopee", "browserOauth": "o2"},
                        ]

                    def use_all_browser_run_task_with_thread_pool(self, stores):
                        func = next(iter(self.func_dict.values()))
                        # First store stops mid-execution (pre-payment); second store sees stop_event already set.
                        func(object(), stores[0]["browserName"], tmp)
                        func(object(), stores[1]["browserName"], tmp)

                    def get_exit(self):
                        return None

                stack.enter_context(patch.object(op_service, "LoadSuperBrowser", _FakeBrowserLoader))

                def stop_before_payment(_driver, _store_name, _amount, *, attempt=None):
                    if site_code in {"id", "vn"}:
                        self.assertIsInstance(attempt, impl_module.PaymentAttempt)
                        self.assertFalse(attempt.submitted)
                    stop_event.set()
                    raise StopRequestedError(f"{_store_name}: 已收到停止运行请求，未提交支付")

                stack.enter_context(patch.object(op_service, "_run_custom_ads_recharge", side_effect=stop_before_payment))
                send_text = stack.enter_context(patch.object(op_service, "send_completion_text"))

                result = op_service.run_ads_recharge(settings=settings, stop_event=stop_event)

                self.assertFalse(result.success)
                self.assertTrue(result.stopped)
                self.assertIn("已手动停止运行", result.message)
                self.assertEqual([r["status"] for r in result.records], ["skipped_stopped", "skipped_stopped"])
                self.assertEqual(finish_calls[-1][1], "stopped")
                self.assertEqual(len(store_log_calls), 2)
                verify_balance.assert_not_called()
                send_text.assert_not_called()
                self.assertIsNone(impl_module.stop_event)

    def test_post_payment_store_finishes_verification_while_queued_store_stops(self):
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            stack.callback(_close_logger_handlers, id_op.PROCESS_NAME)
            stop_event = threading.Event()
            finish_calls = []
            verified_stores = []
            confirmed_quotas = []

            settings = id_op.AdsRechargeSettings(
                company="comp",
                username="user",
                password="pwd",
                store_names=["印尼001", "印尼002"],
                client_path=__file__,
                webdriver_path=tmp,
                sync_database=False,
                recharge_mode="custom",
                custom_recharge_items=[
                    {"store_name": "印尼001", "amount": "100000"},
                    {"store_name": "印尼002", "amount": "200000"},
                ],
            )
            stack.enter_context(patch.object(id_op, "load_runtime_configs", return_value=(
                {"ziniao": {"user_info": {}}, "dingtalk": {"agent": {}, "doc_config": {}}, "operator": {}, "shopee": {}},
                {"ziniao": {"browser": {"version": "v6", "client_path": __file__, "webdriver_path": tmp, "socket_port": 16851}, "script": {"output_path": tmp}}, "email_config": {"userinfo": {}}},
                Mock(runtime_root=tmp),
            )))
            stack.enter_context(patch.object(id_op, "_prepare_log_directory", return_value=tmp))
            stack.enter_context(patch.object(id_op.yingdao_util, "get_ip", return_value="10.0.0.2"))
            stack.enter_context(patch.object(id_op.ads_recharge_guard, "create_run_log", return_value="run-2"))
            stack.enter_context(patch.object(id_op.ads_recharge_guard, "check_permission"))
            stack.enter_context(patch.object(id_op.ads_recharge_guard, "finish_run_log", side_effect=lambda *args: finish_calls.append(args)))
            stack.enter_context(patch.object(id_op.ads_recharge_guard, "write_store_log"))
            stack.enter_context(patch.object(id_op, "append_success_recharge_log", return_value="2026-12-08"))

            reservation = ads_recharge_guard.QuotaReservation(
                site_code="id",
                quota_date=ads_recharge_guard.date.today(),
                amount=Decimal("100000"),
                enabled=True,
            )
            stack.enter_context(patch.object(ads_recharge_guard, "_read_balance_before_with_retries", return_value=Decimal("50000")))
            stack.enter_context(patch.object(ads_recharge_guard, "reserve_quota", return_value=reservation))
            stack.enter_context(patch.object(ads_recharge_guard, "confirm_quota", side_effect=lambda res: confirmed_quotas.append(res)))

            def fake_verify(**kwargs):
                self.assertTrue(stop_event.is_set())
                self.assertEqual(kwargs["balance_before"], Decimal("50000"))
                self.assertEqual(kwargs["recharge_amount"], reservation.amount)
                self.assertEqual(kwargs["site_code"], "id")
                verified_stores.append(kwargs["store_name"])
                return {
                    "status": "success",
                    "message": "页面提示成功，余额复查确认到账",
                    "balance_after": Decimal("150000"),
                    "retry_balance_check": True,
                    "corrected_to_success": False,
                }

            stack.enter_context(patch.object(id_op.ads_recharge_guard, "verify_recharge_status_with_balance_check", side_effect=fake_verify))

            class _FakeBrowserLoader:
                def __init__(self, func_dict, pcfg, cfg, log, stop_event=None):
                    self.func_dict = func_dict

                def load_super_browser(self):
                    return [
                        {"browserName": "印尼001", "platform_name": "Shopee", "browserOauth": "o1"},
                        {"browserName": "印尼002", "platform_name": "Shopee", "browserOauth": "o2"},
                    ]

                def use_all_browser_run_task_with_thread_pool(self, stores):
                    func = self.func_dict["id_shopee_ads_recharge"]
                    func(object(), stores[0]["browserName"], tmp)
                    func(object(), stores[1]["browserName"], tmp)

                def get_exit(self):
                    return None

            stack.enter_context(patch.object(id_op, "LoadSuperBrowser", _FakeBrowserLoader))

            def fake_recharge_ads(_wdu, store_name, _amount):
                # Only the first store crosses the real submit boundary before stopping.
                self.assertIsInstance(_wdu._ads_payment_attempt, id_impl.PaymentAttempt)
                _wdu._ads_payment_attempt.before_click(store_name, _wdu.driver, _amount)
                self.assertTrue(_wdu._ads_payment_attempt.submitted)
                stop_event.set()
                return True, f"支付成功！【{store_name}】"

            stack.enter_context(patch.object(id_impl, "recharge_ads", side_effect=fake_recharge_ads))
            stack.enter_context(patch.object(id_impl, "_ensure_login", return_value=True))
            stack.enter_context(patch.object(id_impl, "close_alert"))
            stack.enter_context(patch.object(id_impl, "_write_success"))
            stack.enter_context(patch.object(id_op, "with_ads_store_lock", lambda *_a, **_kw: (lambda fn: fn)))
            stack.enter_context(patch.object(id_op, "WebdriverUtil", return_value=Mock()))
            stack.enter_context(patch.object(id_op, "sleep_or_stop"))
            stack.enter_context(patch.object(id_op.time, "sleep"))

            result = id_op.run_ads_recharge(settings=settings, stop_event=stop_event)

            self.assertTrue(result.stopped)
            self.assertEqual(verified_stores, ["印尼001"])
            self.assertEqual(confirmed_quotas, [reservation])
            by_store = {r["store_name"]: r for r in result.records}
            self.assertEqual(by_store["印尼001"]["status"], "success")
            self.assertEqual(by_store["印尼002"]["status"], "skipped_stopped")
            self.assertEqual(finish_calls[-1][1], "stopped")
            self.assertIn("已处理 1 家，已停止 1 家", result.message)


class ShopeeAdsFrontendStopBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if sync_playwright is None:
            raise unittest.SkipTest("Playwright is unavailable")
        cls.playwright = sync_playwright().start()
        cls.addClassCleanup(cls.playwright.stop)
        for options in ({"channel": "msedge"}, {}):
            try:
                cls.browser = cls.playwright.chromium.launch(headless=True, **options)
                break
            except PlaywrightError:
                continue
        else:
            raise unittest.SkipTest("Chromium/Edge is unavailable")
        cls.addClassCleanup(cls.browser.close)
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(_QuietHandler, directory=str(FRONTEND_DIR)))
        cls.server.daemon_threads = True
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.addClassCleanup(cls.server.server_close)
        cls.addClassCleanup(cls.server.shutdown)
        cls.base_url = f"http://127.0.0.1:{cls.server.server_port}/pages/"

    def setUp(self):
        self.context = self.browser.new_context(viewport={"width": 1280, "height": 800})
        self.addCleanup(self.context.close)
        self.page = self.context.new_page()
        self.page.set_default_timeout(5000)

    def test_budget_days_are_independent_for_vietnam_and_indonesia_sheet_mode(self):
        self.page.goto(self.base_url + "shopee-ads.html?preview=1&account=ziniao")
        self.page.evaluate("""() => {
            const api = window.pywebview.api;
            const info = api.get_shopee_ads_info;
            api.get_shopee_ads_info = async () => ({ ...await info(), budget_days_by_site: {vn: 18, id: 20} });
            window.saves = [];
            api.save_shopee_ads_config = async (payload) => { window.saves.push(payload); return {ok: true}; };
            const start = api.start_shopee_ads_recharge;
            api.start_shopee_ads_recharge = async (payload) => {
                window.runPayload = payload;
                await new Promise(resolve => { window.finishStart = resolve; });
                return start(payload);
            };
        }""")
        days = self.page.get_by_label("预算天数", exact=True)
        site = self.page.locator("#shopeeAdsSite")
        save = self.page.locator("#shopeeAdsSaveBtn")
        site.select_option("id")
        expect(days).to_have_value("10")
        days.fill("14")
        site.select_option("vn")
        expect(days).to_have_value("10")
        days.fill("7")
        self.page.click("#shopeeAdsRefreshBtn")
        expect(days).to_have_value("7")
        save.click()
        self.assertEqual(self.page.evaluate("window.saves[0].budget_days"), 7)
        self.page.select_option("#shopeeAdsMode", "custom")
        expect(days).to_be_hidden()
        expect(days).to_be_disabled()
        save.click()
        self.page.select_option("#shopeeAdsMode", "sheet")
        expect(days).to_have_value("7")
        site.select_option("th")
        expect(days).to_be_hidden()
        save.click()
        self.assertEqual(self.page.evaluate("window.saves.map(p => 'budget_days' in p)"), [True, False, False])
        site.select_option("id")
        expect(days).to_have_value("14")
        self.page.fill("#shopeeAdsStores", "示例仓发印尼001")
        self.page.click("#shopeeAdsRunBtn")
        self.assertEqual(self.page.evaluate("window.runPayload.budget_days"), 14)
        expect(days).to_be_disabled()
        self.page.evaluate("window.finishStart()")
        expect(self.page.locator("#taskBadge")).to_have_text("已完成")
        expect(days).to_be_enabled()

    def test_invalid_budget_days_block_save_and_start(self):
        self.page.goto(self.base_url + "shopee-ads.html?preview=1&account=ziniao")
        self.page.evaluate("""() => {
            window.calls = 0;
            window.pywebview.api.save_shopee_ads_config = window.pywebview.api.start_shopee_ads_recharge =
                async () => { window.calls++; return {ok: false}; };
        }""")
        self.page.select_option("#shopeeAdsSite", "vn")
        self.page.fill("#shopeeAdsStores", "示例仓发越南001")
        for value in ("", "0", "-1", "1.5", "1e2", "9007199254740992"):
            with self.subTest(value=value):
                self.page.fill("#shopeeAdsBudgetDays", value)
                self.page.click("#shopeeAdsSaveBtn")
                self.page.click("#shopeeAdsRunBtn")
                self.assertEqual(self.page.evaluate("window.calls"), 0)

    def test_stop_button_lifecycle_in_shopee_ads_page(self):
        self.page.goto(self.base_url + "shopee-ads.html?preview=1&account=ziniao")
        run_btn = self.page.locator("#shopeeAdsRunBtn")
        stop_btn = self.page.locator("#shopeeAdsStopBtn")
        badge = self.page.locator("#taskBadge")

        expect(run_btn).to_be_enabled()
        expect(stop_btn).to_be_disabled()
        expect(stop_btn).to_have_text("停止运行")

        # Install controlled mock for start / poll / stop inside preview bridge.
        self.page.evaluate("""() => {
            window.__stopCalls = [];
            window.__mockTask = {
                ok: true,
                id: 'ads-stop-test-1',
                tool: 'shopee_ads',
                status: 'running',
                cancellable: true,
                stop_requested: false,
                logs: ['任务已启动'],
                result: null,
            };
            window.pywebview.api.start_shopee_ads_recharge = async () => ({ ...window.__mockTask });
            window.pywebview.api.get_task_status = async () => ({ ...window.__mockTask });
            window.pywebview.api.stop_shopee_ads_recharge = async (taskId) => {
                window.__stopCalls.push(taskId);
                window.__mockTask = {
                    ...window.__mockTask,
                    stop_requested: true,
                    logs: [...window.__mockTask.logs, '已收到停止运行请求'],
                };
                return { ...window.__mockTask };
            };
        }""")

        self.page.fill("#shopeeAdsStores", "马来101")
        run_btn.click()

        expect(badge).to_have_text("运行中")
        expect(run_btn).to_be_disabled()
        expect(stop_btn).to_be_enabled()

        stop_btn.click()
        stop_calls = self.page.evaluate("() => window.__stopCalls")
        self.assertEqual(stop_calls, ["ads-stop-test-1"])
        expect(stop_btn).to_be_disabled()
        expect(stop_btn).to_have_text("正在停止...")

        # Next poll shows stop_requested while still running -> "停止中"
        self.page.wait_for_timeout(1200)
        expect(badge).to_have_text("停止中")

        # Transition backend mock to final stopped state -> "已停止" and buttons restored.
        self.page.evaluate("""() => {
            window.__mockTask = {
                ...window.__mockTask,
                status: 'stopped',
                result: {
                    stopped: true,
                    message: '已手动停止运行',
                    matched_store_count: 1,
                    processed_store_count: 1,
                    output_dir: 'C:\\\\Preview',
                },
            };
        }""")

        expect(badge).to_have_text("已停止")
        expect(self.page.locator("#statusText")).to_have_text("已手动停止运行")
        expect(run_btn).to_be_enabled()
        expect(stop_btn).to_be_disabled()
        expect(stop_btn).to_have_text("停止运行")

    def test_picker_submits_only_checked_store_with_custom_amount(self):
        self.page.goto(self.base_url + "shopee-ads.html?preview=1&account=ziniao")
        self.page.evaluate("""() => {
            const start = window.pywebview.api.start_shopee_ads_recharge;
            window.pywebview.api.start_shopee_ads_recharge = async (payload) => {
                window.__storeSelection = payload.selected_stores;
                return start(payload);
            };
        }""")
        self.page.select_option("#shopeeAdsSite", "th")
        self.page.select_option("#shopeeAdsStoreSource", "catalog")
        self.page.select_option("#shopeeAdsMode", "custom")
        self.page.click("#shopeeAdsListStoresBtn")

        run_btn = self.page.locator("#shopeeAdsRunBtn")
        expect(run_btn).to_be_disabled()
        self.page.get_by_label("示例仓发泰国001 · 1", exact=True).check()
        expect(run_btn).to_be_disabled()
        self.page.get_by_label("示例仓发泰国001充值金额").fill("180")
        self.page.fill("#shopeeAdsStoreSearch", "本土")
        self.page.press("#shopeeAdsStoreSearch", "Enter")
        self.assertIsNone(self.page.evaluate("window.__storeSelection"))
        expect(self.page.locator("#shopeeAdsStoreSummary")).to_have_text("显示 1 / 2 家，已选 1 家")
        run_btn.click()

        self.page.wait_for_function("Array.isArray(window.__storeSelection)")
        self.assertEqual(self.page.evaluate("window.__storeSelection"), [{
            "store_id": "1",
            "store_name": "示例仓发泰国001",
            "platform_name": "Shopee",
            "amount": "180",
        }])
        expect(self.page.locator("#taskBadge")).to_have_text("已完成")
        self.page.select_option("#shopeeAdsSite", "ph")
        expect(run_btn).to_be_disabled()
        expect(self.page.locator("#shopeeAdsStoreList")).to_be_hidden()


if __name__ == "__main__":
    unittest.main()
