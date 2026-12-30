"""Exercise the portal and file transport without sending any HTTP or IMAP traffic."""

from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, Mock, call, patch
from urllib.parse import urlsplit

import requests

from backend.core import kec_client as kec

LOGIN = "/user/login"
SEND = "/user/sendLoginCode"
VERIFY = "/user/verifyCode"
WAREHOUSES = "/admin/settings/getAuthWarehouseList"
CODE = "012345"
TOKEN = "synthetic-session-token"
SIGNED_URL = f"https://{kec._FILE_HOST}/synthetic.xlsx?signature=example-only"
IDENTITY = {
    "username": "Demo.kec", "email": "demo-test@163.com", "token": TOKEN, "userId": 7, "org_code": "TEST",
}
ACTIVE = {"code": kec.WAREHOUSE, "is_active": True}
PERIOD = {"orderCreatedAtFrom": "2024-02-29 18:00:00", "orderCreatedAtTo": "2024-02-29 23:59:59"}


def reply(data=None, *, status=200, code=200, message="success", chunks=(), headers=None):
    response = MagicMock(status_code=status, headers=headers or {})
    response.__enter__.return_value = response
    response.json.return_value = {"code": code, "message": message, "data": data}
    response.iter_content.return_value = iter(chunks)
    return response


def challenge(email=IDENTITY["email"]):
    return reply({"code": 402, "springUser": {"user": {"email": email}}})


def order_row(number):
    return {
        "order": {"order_number": f"ORD-{number}", "order_created_at": PERIOD["orderCreatedAtFrom"]},
        "info": {"companyCode": "TEST", "virtualWarehouseCode": "WH-A", "accountCode": "COURIER-A"},
        "unneeded": "private-detail",
    }


def order_page(rows, *, total=1, number=0, size=500):
    response = reply(rows)
    response.json.return_value["page"] = {"total_records": total, "page_number": number, "page_size": size}
    return response


class KecClientTests(TestCase):
    def setUp(self):
        self.job = SimpleNamespace(username="demo.kec", password="synthetic-password",
                                   mail_address=IDENTITY["email"], mail_password="synthetic-mail-secret")
        self.script = []
        self.sent = []
        self.events = []
        self.enterContext(patch.object(requests.Session, "request", autospec=True, side_effect=self.request))
        self.baseline = self.enterContext(patch.object(kec.kec_mail, "mail_baseline", side_effect=self.mark))
        self.wait = self.enterContext(patch.object(kec.kec_mail, "wait_mail_code", side_effect=self.receive))
        self.manual = Mock(return_value="765432")
        self.progress = Mock()
        self.cancel = Mock()
        self.pause = Mock()
        self.client = kec.KecClient(self.progress, self.cancel, self.pause)
        self.addCleanup(self.client.close)

    def mark(self, *args):
        self.events.append("baseline")
        return "42", 123

    def receive(self, *args, **kwargs):
        self.events.append("receive")
        return CODE

    def request(self, session, method, url, **kwargs):
        # Snapshot mutable request data at send time, notably isCheckSuccess.
        path = urlsplit(url).path
        self.events.append(path)
        self.sent.append(SimpleNamespace(
            method=method.upper(), url=url, path=path, body=deepcopy(kwargs.get("json")),
            params=kwargs.get("params"), session=session, headers={**session.headers, **(kwargs.get("headers") or {})},
        ))
        self.assertFalse(kwargs["allow_redirects"])
        self.assertTrue(kwargs["timeout"])
        self.assertTrue(self.script, f"Unexpected request for {path}")
        result = self.script.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    def assert_safe(self, error=""):
        public = str(error) + str(self.progress.call_args_list)
        for value in (self.job.username, self.job.password, self.job.mail_address, self.job.mail_password,
                      CODE, TOKEN, "signature=example-only", "private-detail"):
            self.assertNotIn(value, public)

    def test_challenge_requires_verified_new_mail_before_second_login(self):
        self.script = [challenge(self.job.mail_address.upper()), reply(), reply(), reply(IDENTITY), reply([ACTIVE])]
        self.client.login(self.job, self.manual)
        self.assertEqual(self.events, [LOGIN, "baseline", SEND, "receive", VERIFY, LOGIN, WAREHOUSES])
        self.baseline.assert_called_once_with(self.job.mail_address, self.job.mail_password)
        self.wait.assert_called_once_with(self.job.mail_address, self.job.mail_password, ("42", 123),
                                          username=self.job.username, check_cancel=self.cancel)
        self.manual.assert_not_called()
        self.assertEqual([r.method for r in self.sent], ["POST", "POST", "POST", "POST", "GET"])
        self.assertIs(self.sent[0].body["isCheckSuccess"], False)
        self.assertEqual(self.sent[1].body, {"user_name": self.job.username})
        self.assertEqual(self.sent[2].body, {"user_name": self.job.username, "code": CODE})
        self.assertEqual(self.sent[3].body, {**self.sent[0].body, "isCheckSuccess": True})
        self.assertEqual(self.sent[4].headers["Authorization"], "Bearer " + TOKEN)
        self.assertEqual((self.client.user_id, self.client.org), (7, "TEST"))
        self.assert_safe()

    def test_email_mismatch_stops_before_reading_or_sending(self):
        for email in ("other@example.invalid", "", None):
            with self.subTest(email=email):
                self.events.clear()
                self.script = [challenge(email)]
                with self.assertRaisesRegex(kec.KecError, "邮箱") as caught:
                    self.client.login(self.job, self.manual)
                self.assertEqual(self.events, [LOGIN])
                self.assert_safe(caught.exception)
        self.baseline.assert_not_called()
        self.manual.assert_not_called()

    def test_failed_verification_never_performs_second_login(self):
        for failure in (reply(code=400, message=CODE), reply(message="private-detail"), requests.Timeout(CODE)):
            with self.subTest(), self.assertRaises(kec.KecError) as caught:
                self.events.clear()
                self.script = [challenge(), reply(), failure]
                self.client.login(self.job, self.manual)
            self.assertEqual(self.events, [LOGIN, "baseline", SEND, "receive", VERIFY])
            self.assert_safe(caught.exception)
        self.pause.assert_not_called()

    def test_no_mail_baseline_means_manual_only_not_recent_inbox(self):
        self.baseline.side_effect = ValueError(self.job.mail_password)
        self.script = [challenge(), reply(), reply(), reply(IDENTITY), reply([ACTIVE])]
        self.client.login(self.job, self.manual)
        self.wait.assert_not_called()
        self.manual.assert_called_once()
        self.assertTrue(0 < self.manual.call_args.args[0] <= 900)
        self.assertEqual(self.sent[2].body["code"], self.manual.return_value)
        self.assertNotIn(self.manual.return_value, str(self.progress.call_args_list))
        self.assert_safe()

    def test_automatic_timeout_and_invalid_manual_code_never_verify(self):
        self.wait.side_effect = TimeoutError("private-detail")
        for value in ("12345", "1234567", "１２３４５６", ""):
            with self.subTest(code=value):
                self.events.clear()
                self.script = [challenge(), reply()]
                self.manual.return_value = value
                with self.assertRaises(kec.KecError) as caught:
                    self.client.login(self.job, self.manual)
                self.assertEqual(self.events, [LOGIN, "baseline", SEND])
                self.assert_safe(caught.exception)

    def test_expired_code_never_sent(self):
        self.script = [challenge(), reply()]
        with patch.object(kec.time, "monotonic", side_effect=[100, 1000]), self.assertRaises(kec.KecError):
            self.client.login(self.job, self.manual)
        self.assertEqual(self.events, [LOGIN, "baseline", SEND, "receive"])

    def test_cancel_during_mail_wait_does_not_fall_back_to_manual(self):
        cancelled = RuntimeError("cancel")
        self.wait.side_effect = cancelled
        self.script = [challenge(), reply()]
        with self.assertRaises(RuntimeError) as caught:
            self.client.login(self.job, self.manual)
        self.assertIs(caught.exception, cancelled)
        self.assertEqual(self.events, [LOGIN, "baseline", SEND])
        self.manual.assert_not_called()

    def test_missing_authentication_or_wrong_final_identity_stops_before_warehouse(self):
        for changed in ({"username": "other.kec"}, {"email": "other@example.invalid"}, {"token": ""},
                        {"userId": None}, {"org_code": ""}):
            with self.subTest(field=next(iter(changed))):
                self.events.clear()
                self.script = [reply({**IDENTITY, **changed})]
                with self.assertRaises(kec.KecError) as caught:
                    self.client.login(self.job, self.manual)
                self.assertEqual(self.events, [LOGIN])
                self.assert_safe(caught.exception)

    def test_repeated_challenge_with_token_is_not_an_authenticated_session(self):
        self.script = [challenge(), reply(), reply(), reply({**IDENTITY, "code": 402})]
        with self.assertRaises(kec.KecError) as caught:
            self.client.login(self.job, self.manual)
        self.assertEqual(self.events, [LOGIN, "baseline", SEND, "receive", VERIFY, LOGIN])
        self.assertNotIn(TOKEN, self.client.session.headers.get("Authorization", ""))
        self.assert_safe(caught.exception)

    def test_only_one_enabled_target_warehouse_is_allowed(self):
        invalid = [[], [{**ACTIVE, "code": "OTHER"}], [ACTIVE, ACTIVE]]
        invalid.extend([{**ACTIVE, "is_active": flag}] for flag in (False, 0, "0", "false"))
        for rows in invalid:
            with self.subTest(rows=rows):
                self.events.clear()
                self.script = [reply(IDENTITY), reply(rows)]
                with self.assertRaisesRegex(kec.KecError, "仓"):
                    self.client.login(self.job, self.manual)
                self.assertEqual(self.events, [LOGIN, WAREHOUSES])
        self.baseline.assert_not_called()

    def test_read_only_retries_and_filters_task_owner(self):
        task = {"id": 11, "userId": 7, "orgCode": "TEST"}
        self.script = [
            reply(IDENTITY), reply([ACTIVE]), requests.Timeout("private-detail"), reply(status=502),
            reply([task, {**task, "userId": 8}, {**task, "orgCode": "OTHER"}, {**task, "id": True}]),
        ]
        self.client.login(self.job, self.manual)
        self.assertEqual(self.client.tasks(), [task])
        self.assertEqual(self.pause.call_args_list, [call(1), call(2)])
        for request in self.sent[-3:]:
            self.assertEqual(request.method, "GET")
            self.assertEqual(request.params["taskName"], ",".join(kec.TASK_NAMES.values()))
        self.assert_safe()

    def test_expired_or_forbidden_session_does_not_retry(self):
        for status in (401, 403):
            with self.subTest(status=status):
                self.script = [reply(status=status, message="private-detail")]
                with self.assertRaisesRegex(kec.KecError, "登录") as caught:
                    self.client.tasks()
                self.assert_safe(caught.exception)
        self.pause.assert_not_called()

    def test_no_automatic_retry_on_login_send_or_export_failure(self):
        self.script = [requests.Timeout(self.job.password)]
        with self.assertRaises(kec.KecNetworkError) as caught:
            self.client.login(self.job, self.manual)
        self.assert_safe(caught.exception)
        self.script = [challenge(), reply(status=503)]
        with self.assertRaises(kec.KecNetworkError):
            self.client.login(self.job, self.manual)
        bad_json = reply()
        bad_json.json.side_effect = ValueError("private-detail")
        for response in (bad_json, requests.ConnectionError(TOKEN), reply(status=502)):
            self.script = [response]
            with self.assertRaises(kec.KecNetworkError) as caught:
                self.client.submit("inbound", {"warehouse": kec.WAREHOUSE})
            self.assert_safe(caught.exception)
        self.assertEqual(self.events, [LOGIN, LOGIN, "baseline", SEND] + ["/whf/export"] * 3)
        self.pause.assert_not_called()
        self.wait.assert_not_called()

    def test_submit_requires_explicit_confirmation(self):
        self.script = [reply("success"), reply("private-detail")]
        self.client.submit("outbound", {"kind": "test"})
        self.assertEqual(self.sent[0].method, "POST")
        self.assertEqual(self.sent[0].params, {"taskName": kec.TASK_NAMES["outbound"]})
        self.assertEqual(self.sent[0].body, {"kind": "test"})
        with self.assertRaises(kec.KecError) as caught:
            self.client.submit("outbound", {"kind": "test"})
        self.assert_safe(caught.exception)

    def test_existing_task_limit_explains_wait_without_resubmitting(self):
        self.script = [reply(None, message="A maximum of one task type is supported")]
        with self.assertRaisesRegex(kec.KecError, "只允许一个同类.*等待现有任务完成后重试") as caught:
            self.client.submit("outbound", {"kind": "test"})
        self.assertNotIsInstance(caught.exception, kec.KecNetworkError)
        self.assertEqual(self.events, ["/whf/export"])
        self.pause.assert_not_called()

    def test_couriers_belong_to_the_logged_in_company_only(self):
        self.client.org = "TEST"
        self.script = [
            reply([{"orgCode": "OTHER", "id": 17}, {"orgCode": "TEST", "id": 23}]),
            reply([{"accountCode": code} for code in ("2", "10", " 2 ", "private-detail", "", None)]),
        ]
        self.assertEqual(self.client.courier_accounts(), ["10", "2", "private-detail"])
        self.assertEqual([(r.method, r.path, r.body) for r in self.sent], [
            ("GET", "/my/getOrganizations", None), ("POST", "/my/getCourierAccounts", {"orgIds": [23]}),
        ])
        self.assert_safe()

    def test_no_courier_query_without_unique_company_id(self):
        self.client.org = "TEST"
        match = {"orgCode": "TEST", "id": 23}
        for rows in (None, {}, [], [None], [match, match], [{"orgCode": "OTHER", "id": 23}],
                     [{"orgCode": "TEST"}], [{**match, "id": " "}], [{**match, "id": False}]):
            with self.subTest(rows=rows):
                self.events.clear()
                self.script = [reply(rows)]
                with self.assertRaises(kec.KecError):
                    self.client.courier_accounts()
                self.assertEqual(self.events, ["/my/getOrganizations"])

    def test_company_and_valid_period_are_required_before_querying_orders(self):
        with self.assertRaises(kec.KecError):
            self.client.courier_accounts()
        with self.assertRaises(kec.KecError):
            self.client.order_index(PERIOD, 1)
        self.client.org = "TEST"
        for params, expected in ((PERIOD, -1), (PERIOD, False), ({}, 1),
                                 ({**PERIOD, "orderCreatedAtTo": "2024-02-29 17:00:00"}, 1)):
            with self.subTest(params=params, expected=expected), self.assertRaises(kec.KecError):
                self.client.order_index(params, expected)
        self.assertFalse(self.sent)

    def test_missing_or_invalid_courier_list_does_not_expose_details(self):
        self.client.org = "TEST"
        for rows in (None, [], {}, [None], [{}], [{"accountCode": "   "}], [{"accountCode": ["private-detail"]}]):
            with self.subTest(rows=rows):
                self.script = [reply([{"orgCode": "TEST", "id": 23}]), reply(rows, message="private-detail")]
                with self.assertRaises(kec.KecError) as caught:
                    self.client.courier_accounts()
                self.assert_safe(caught.exception)

    def test_live_order_total_uses_matching_period_and_all_statuses(self):
        self.client.org = "TEST"
        params = PERIOD
        response = reply()
        response.json.return_value.update(page={"total_records": 28}, data=[{}] * 20)
        self.script = [requests.Timeout(), response]
        self.assertEqual(self.client.order_count(params), 28)
        sent = self.sent[-1]
        self.assertEqual((sent.path, sent.method), ("/whf/getSalesOrdersV2", "POST"))
        self.assertEqual(sent.body["companyCode"], "TEST")
        self.assertEqual(sent.body["timeQueryFrom"], params["orderCreatedAtFrom"])
        self.assertEqual(sent.body["timeQueryTo"], params["orderCreatedAtTo"])
        self.assertEqual(sent.body["status"], "")
        self.assertEqual(sent.body["timeQueryType"], "orderCreatedAt")
        for total, rows in ((0, [{}]), (1, []), (None, []), (False, []), (25, [{}])):
            response = reply()
            response.json.return_value.update(page={"total_records": total}, data=rows)
            self.script = [response]
            with self.assertRaises(kec.KecError):
                self.client.order_count(params)

    def test_order_index_pages_ascending_only_returns_matching_fields(self):
        self.client.org = "TEST"
        last = order_row(500)
        last["order"]["order_created_at"] = PERIOD["orderCreatedAtTo"]
        self.script = [
            order_page([order_row(i) for i in range(500)], total=501),
            order_page([last], total=501, number=1),
        ]
        index = self.client.order_index(PERIOD, 501)
        self.assertEqual(len(index), 501)
        self.assertEqual(index["ORD-0"], (PERIOD["orderCreatedAtFrom"], "WH-A", "COURIER-A"))
        self.assertEqual(index["ORD-500"], (PERIOD["orderCreatedAtTo"], "WH-A", "COURIER-A"))
        self.assertEqual([r.body["pageNumber"] for r in self.sent], [0, 1])
        for request in self.sent:
            self.assertEqual((request.method, request.path), ("POST", "/whf/getSalesOrdersV2"))
            self.assertEqual(request.body["pageSize"], 500)
            self.assertEqual(request.body["sortDirection"], "asc")
            self.assertEqual(request.body["companyCode"], self.client.org)
            self.assertEqual(request.body["timeQueryFrom"], PERIOD["orderCreatedAtFrom"])
            self.assertEqual(request.body["timeQueryTo"], PERIOD["orderCreatedAtTo"])
        self.assert_safe()

    def test_order_index_detects_repeated_orders_between_pages(self):
        self.client.org = "TEST"
        self.script = [
            order_page([order_row(i) for i in range(500)], total=501),
            order_page([order_row(100)], total=501, number=1),
        ]
        with self.assertRaisesRegex(kec.KecError, "重复") as caught:
            self.client.order_index(PERIOD, 501)
        self.assert_safe(caught.exception)

    def test_order_index_reports_counts_only_every_five_pages_and_at_end(self):
        self.client.org = "TEST"
        for total in (2500, 2501):
            with self.subTest(total=total):
                self.progress.reset_mock()
                rows = [order_row(i) for i in range(total)]
                self.script = [order_page(rows[i:i + 500], total=total, number=i // 500)
                               for i in range(0, total, 500)]
                self.client.order_index(PERIOD, total)
                self.assertEqual(self.progress.call_args_list, [
                    call(f"已核对订单列表 {count:,} / {total:,} 单") for count in sorted({2500, total})
                ])

    def test_order_index_verifies_empty_page_and_page_metadata(self):
        self.client.org = "TEST"
        self.script = [order_page([], total=0)]
        self.assertEqual(self.client.order_index(PERIOD, 0), {})
        rows = [order_row(1)]
        for response in (order_page(rows, total=2), order_page(rows, number=1), order_page(rows, size=20),
                         order_page(rows, number=False), order_page(rows, total=True), order_page([]),
                         order_page(rows * 2), reply(rows), order_page(None), order_page([None]), order_page([{}])):
            with self.subTest():
                self.script = [response]
                with self.assertRaises(kec.KecError):
                    self.client.order_index(PERIOD, 1)

    def test_order_index_rejects_untrusted_order_fields_or_invalid_dates(self):
        self.client.org = "TEST"
        for part, field, value in (
            ("order", "order_number", "  "), ("order", "order_number", 99),
            ("order", "order_created_at", "2024-02-29 17:59:59"),
            ("order", "order_created_at", "2024-03-01 00:00:00"),
            ("order", "order_created_at", "2024-02-29T19:00:00"),
            ("order", "order_created_at", "2024-02-29 19:60:00"),
            ("info", "companyCode", "private-detail"), ("info", "virtualWarehouseCode", ""),
            ("info", "accountCode", None), ("info", "accountCode", True),
        ):
            with self.subTest(field=field, value=value):
                row = order_row(1)
                row[part][field] = value
                self.script = [order_page([row])]
                with self.assertRaises(kec.KecError) as caught:
                    self.client.order_index(PERIOD, 1)
                self.assert_safe(caught.exception)

    def test_explicit_denial_inside_success_envelope_is_not_authenticated(self):
        self.script = [challenge(), reply(), reply(False)]
        with self.assertRaises(kec.KecError):
            self.client.login(self.job, self.manual)
        self.assertEqual(self.events, [LOGIN, "baseline", SEND, "receive", VERIFY])

    def test_rejects_untrusted_or_non_excel_download_before_request(self):
        host = kec._FILE_HOST
        for url in ("", f"http://{host}/test.xlsx", f"https://{host}.example.invalid/test.xlsx",
                    f"https://{host}@example.invalid/test.xlsx", f"https://{host}:1234/test.xlsx",
                    f"https://{host}/test.csv?file=test.xlsx"):
            with self.subTest(url=url), self.assertRaises(kec.KecError):
                self.client.download({"output": url}, Path("unused.xlsx"))
        self.assertFalse(self.sent)

    def test_download_does_not_share_session_or_authorization_header_and_retries_partial(self):
        self.client.session.headers["Authorization"] = "Bearer " + TOKEN
        self.client.session.cookies.set("portal", "private-detail")
        self.script = [
            reply(chunks=[b"truncated"], headers={"Content-Length": "51"}),
            reply(chunks=[b"abc", b"de"], headers={"Content-Length": "5"}),
        ]
        with TemporaryDirectory() as directory:
            path = Path(directory) / "test.xlsx"
            self.client.download({"output": SIGNED_URL}, path)
            self.assertEqual(path.read_bytes(), b"abcde")
        self.pause.assert_called_once_with(1)
        self.assertEqual(len(self.sent), 2)
        for request in self.sent:
            self.assertIsNot(request.session, self.client.session)
            self.assertNotIn("Authorization", request.headers)
            self.assertNotIn("portal", request.session.cookies)
            self.assertEqual((request.method, request.url), ("GET", SIGNED_URL))
        self.assert_safe()

    def test_download_rejects_redirects_empty_files_and_hides_signed_urls(self):
        self.script = [reply(status=302, headers={"Location": "https://example.invalid/"}), reply(),
                       requests.Timeout(SIGNED_URL)]
        with TemporaryDirectory() as directory, self.assertRaises(kec.KecNetworkError) as caught:
            self.client.download({"output": SIGNED_URL}, Path(directory) / "test.xlsx")
        self.assertEqual([r.url for r in self.sent], [SIGNED_URL] * 3)
        self.assert_safe(caught.exception)

    def test_download_cancellation_stops_stream_without_retry(self):
        cancelled = RuntimeError("cancel")
        self.cancel.side_effect = [None, None, cancelled]
        self.script = [reply(chunks=[b"one", b"two", b"three"])]
        with TemporaryDirectory() as directory, self.assertRaises(RuntimeError) as caught:
            self.client.download({"output": SIGNED_URL}, Path(directory) / "test.xlsx")
        self.assertIs(caught.exception, cancelled)
        self.assertEqual(len(self.sent), 1)
        self.pause.assert_not_called()
