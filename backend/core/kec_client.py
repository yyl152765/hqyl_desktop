"""KEC FOMS account login and report transport. Only use the configured portal's exports."""

from __future__ import annotations

import re
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

import requests

from backend.core import kec_mail

API = "http://47.119.160.122:8091"
PORTAL = "http://47.119.160.122:8092"
WAREHOUSE = "KECVN-04"
TASK_NAMES = {"inbound": "export-excel-asn", "outbound": "export-excel-order-report"}
_FILE_HOST = "prod-foms-sg.s3-accelerate.amazonaws.com"


class KecError(Exception):
    """Only safe, locally authored messages may cross the desktop bridge."""


class KecNetworkError(KecError):
    pass


def _order_time(value) -> datetime:
    if isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}", value):
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            pass
    raise KecError("KEC 订单时间格式异常，无法核对订单")


class KecClient:
    def __init__(self, progress, check_cancel, pause):
        self.progress = progress
        self.check_cancel = check_cancel
        self.pause = pause
        self.session = requests.Session()
        self.session.headers.update({"Origin": PORTAL, "Referer": PORTAL + "/", "Authorization": "Bearer null"})

    def close(self):
        self.session.close()

    def _request(self, path, *, body=None, params=None):
        # Retrying a POST can send another OTP or submit a duplicate report.
        attempts = 3 if body is None or path in ("/whf/getSalesOrdersV2", "/my/getCourierAccounts") else 1
        for attempt in range(attempts):
            self.check_cancel()
            try:
                with self.session.request(
                    "GET" if body is None else "POST", API + path, json=body, params=params,
                    timeout=(8, 35), allow_redirects=False,
                ) as response:
                    if response.status_code in (401, 403):
                        raise KecError("KEC 登录已失效或账号缺少报表权限，请检查账号后重新运行")
                    if response.status_code != 200:
                        raise KecNetworkError("KEC 接口暂时不可用，请稍后重试")
                    data = response.json()
            except (requests.RequestException, ValueError, KecNetworkError):
                if attempt + 1 < attempts:
                    self.pause(2 ** attempt)
                    continue
                raise KecNetworkError("连接 KEC 失败，请检查网络后重试") from None
            self.check_cancel()
            if not isinstance(data, dict) or data.get("code") != 200:
                if path == "/user/login":
                    raise KecError("KEC 登录失败，请检查设置中的账号、密码及账号状态")
                if path == "/user/verifyCode":
                    raise KecError("KEC 验证码无效或已过期，请重新启动下载")
                if path == "/user/sendLoginCode":
                    raise KecError("KEC 未能发送登录验证码，请稍后重试")
                raise KecError("KEC 未接受请求，请检查登录状态和报表权限")
            return data

    def login(self, job, manual_code):
        self.progress("正在登录 KEC")
        form = {"username": job.username, "password": job.password, "isCheckSuccess": False}
        data = self._request("/user/login", body=form).get("data") or {}
        if not isinstance(data, dict):
            raise KecError("KEC 登录响应异常")
        if data.get("code") == 402:
            user = ((data.get("springUser") or {}).get("user") or {})
            if str(user.get("email") or "").strip().lower() != job.mail_address.lower():
                raise KecError("KEC 绑定的收件邮箱与所选邮箱不一致，请在设置中重新关联")
            self._verify(job, manual_code)
            # The portal requires a second sign-in after a successful /verifyCode.
            form["isCheckSuccess"] = True
            data = self._request("/user/login", body=form).get("data") or {}
        if (not isinstance(data, dict) or data.get("code") not in (None, 200)
                or not data.get("token") or not data.get("userId") or not data.get("org_code")):
            raise KecError("KEC 登录失败，请检查账号、密码及登录验证状态")
        if (str(data.get("username", "")).casefold() != job.username.casefold()
                or str(data.get("email", "")).casefold() != job.mail_address.casefold()):
            raise KecError("KEC 登录身份或绑定邮箱不符，本次已停止")
        self.user_id = data["userId"]
        self.org = str(data["org_code"])
        self.session.headers["Authorization"] = "Bearer " + data["token"]
        warehouses = self._request("/admin/settings/getAuthWarehouseList").get("data") or []
        matches = [w for w in warehouses if w.get("code") == WAREHOUSE and w.get("is_active") is True]
        if len(matches) != 1:
            raise KecError("KEC 账号未唯一匹配启用的 KECVN-04 胡志明仓，请检查仓库权限")
        self.progress("KEC 登录成功，已核实 KECVN-04 胡志明仓")

    def _verify(self, job, manual_code):
        try:
            baseline = kec_mail.mail_baseline(job.mail_address, job.mail_password)
        except (ValueError, TimeoutError):
            baseline = None
        challenge = {"user_name": job.username}
        started = time.monotonic()
        self._request("/user/sendLoginCode", body=challenge)
        self.progress("已请求 KEC 邮箱验证码，正在等待本次登录邮件")
        code = None
        if baseline:
            try:
                code = kec_mail.wait_mail_code(
                    job.mail_address, job.mail_password, baseline, username=job.username,
                    check_cancel=self.check_cancel,
                )
            except (ValueError, TimeoutError):
                pass
        if not code:
            self.check_cancel()
            self.progress("暂未自动取得验证码，请在下载页手动输入本次邮件的 6 位验证码")
            try:
                code = manual_code(max(0, 15 * 60 - (time.monotonic() - started)))
            except TimeoutError:
                self.check_cancel()
                raise KecError("等待验证码超时，请重新开始下载") from None
        self.check_cancel()
        if not re.fullmatch(r"[0-9]{6}", code or "") or time.monotonic() - started >= 900:
            raise KecError("验证码格式错误或已超时，请重新开始下载")
        result = self._request("/user/verifyCode", body={**challenge, "code": code})
        if result.get("data") is False or str(result.get("message", "")).lower() != "success":
            raise KecError("KEC 验证码校验未通过，请重新开始下载")
        self.progress("邮箱验证通过")

    def tasks(self, *, find_id=None, since_id=None, recent=False):
        page = 0
        found = {}
        seen = set()
        while True:
            result = self._request("/whf/getBackGroundTask", params={
                "taskName": ",".join(TASK_NAMES.values()), "chargeType": "EXTERNAL",
                "pageNumber": page, "pageSize": 100, "sortDirection": "desc", "progressStatus": "",
            })
            data = result.get("data")
            if not isinstance(data, list):
                raise KecError("无法获取 KEC 导出任务列表")
            ids = {t["id"] for t in data if type(t.get("id")) is int}
            if data and not ids.difference(seen):
                raise KecError("KEC 导出任务分页重复，请重试")
            seen.update(ids)
            found.update({t["id"]: t for t in data if t.get("userId") == self.user_id
                          and str(t.get("orgCode")) == self.org and type(t.get("id")) is int})
            page += 1
            pages = (result.get("page") or {}).get("total_pages")
            if not data or (pages is not None and page >= int(pages)) or (pages is None and len(data) < 100):
                break
            if find_id in found or (since_id is not None and ids and min(ids) <= since_id):
                break
            if find_id is None and since_id is None and found and (not recent or page >= 3):
                break
        return list(found.values())

    def submit(self, kind, params):
        result = self._request("/whf/export", body=params, params={"taskName": TASK_NAMES[kind]})
        if result.get("data") != "success":
            if str(result.get("message", "")).strip().casefold() == "a maximum of one task type is supported":
                raise KecError("KEC 同一时间只允许一个同类导出任务，请等待现有任务完成后重试")
            raise KecError("KEC 未确认报表任务，请稍后重试")

    def courier_accounts(self) -> list[str]:
        if not getattr(self, "org", None):
            raise KecError("尚未确认 KEC 登录公司，无法查询物流账号")
        organizations = self._request("/my/getOrganizations").get("data")
        if not isinstance(organizations, list) or not all(isinstance(row, dict) for row in organizations):
            raise KecError("无法读取 KEC 公司列表")
        ids = [row.get("id") for row in organizations if row.get("orgCode") == self.org]
        if len(ids) != 1 or type(ids[0]) not in (int, str) or not str(ids[0]).strip():
            raise KecError("未能唯一匹配 KEC 登录公司，请检查公司权限")
        accounts = self._request("/my/getCourierAccounts", body={"orgIds": ids}).get("data")
        if not isinstance(accounts, list):
            raise KecError("无法读取 KEC 物流账号列表")
        codes = set()
        for item in accounts:
            if not isinstance(item, dict) or "accountCode" not in item:
                raise KecError("KEC 物流账号数据异常")
            value = item["accountCode"]
            if value is None:
                continue
            if type(value) not in (int, str):
                raise KecError("KEC 物流账号数据异常")
            if code := str(value).strip():
                codes.add(code)
        if not codes:
            raise KecError("KEC 当前公司没有可用的物流账号，请检查权限")
        return sorted(codes)

    def _order_page(self, params, *, number, size, direction):
        if not getattr(self, "org", None):
            raise KecError("尚未确认 KEC 登录公司，无法核对订单")
        result = self._request("/whf/getSalesOrdersV2", body={
            "pageNumber": number, "pageSize": size, "sortDirection": direction, "sortBy": "orderCreatedAt",
            "bathQueryType": "orderNumber", "bathQueryValue": "", "singleQueryType": "skuCode",
            "singleQueryValue": "", "timeQueryType": "orderCreatedAt", "companyCode": self.org,
            "status": "", "orderTagType": "", "shipmentTerm": "", "platformType": "", "holdReason": "",
            "isLableurl": "", "isValidationRemark": False,
            "timeQueryFrom": params["orderCreatedAtFrom"], "timeQueryTo": params["orderCreatedAtTo"],
        })
        page, rows = result.get("page"), result.get("data")
        if (not isinstance(page, dict) or type(page.get("total_records")) is not int
                or page["total_records"] < 0 or not isinstance(rows, list)):
            raise KecError("无法核实 KEC 订单列表总数")
        return page, rows

    def order_count(self, params):
        page, rows = self._order_page(params, number=0, size=20, direction="desc")
        total = page["total_records"]
        if len(rows) != min(total, 20):
            raise KecError("KEC 订单列表的条数与分页不符，请稍后重试")
        return total

    def order_index(self, params, expected: int) -> dict[str, tuple[str, str, str]]:
        """Identify missing orders only. The list's SKU summary cannot replace the export."""
        if type(expected) is not int or expected < 0 or not isinstance(params, dict):
            raise KecError("无法确认 KEC 订单核对条件")
        start = _order_time(params.get("orderCreatedAtFrom"))
        end = _order_time(params.get("orderCreatedAtTo"))
        if start > end:
            raise KecError("KEC 订单核对时间范围无效")
        size = 500
        orders = {}
        pages = max(1, (expected + size - 1) // size)
        for number in range(pages):
            page, rows = self._order_page(params, number=number, size=size, direction="asc")
            if (page["total_records"] != expected
                    or type(page.get("page_number")) is not int or page["page_number"] != number
                    or type(page.get("page_size")) is not int or page["page_size"] != size
                    or len(rows) != min(size, expected - number * size)):
                raise KecError("KEC 订单总数或分页信息不符，请重新核对")
            for row in rows:
                if (not isinstance(row, dict) or not isinstance(row.get("order"), dict)
                        or not isinstance(row.get("info"), dict)):
                    raise KecError("KEC 订单列表结构异常")
                order, info = row["order"], row["info"]
                if info.get("companyCode") != self.org:
                    raise KecError("KEC 订单所属公司与登录公司不符")
                key, created = order.get("order_number"), order.get("order_created_at")
                warehouse, account = info.get("virtualWarehouseCode"), info.get("accountCode")
                if not all(isinstance(value, str) and value.strip() for value in (key, created, warehouse, account)):
                    raise KecError("KEC 订单编号、时间、仓库或物流账号缺失")
                if not start <= _order_time(created) <= end:
                    raise KecError("KEC 订单创建时间超出核对范围")
                if key in orders:
                    raise KecError("KEC 订单列表存在重复订单，请重新核对")
                orders[key] = (created, warehouse, account)
            if (number + 1) % 5 == 0 or number + 1 == pages:
                self.progress(f"已核对订单列表 {len(orders):,} / {expected:,} 单")
        if len(orders) != expected:
            raise KecError("KEC 唯一订单数量与预期不符，请重新核对")
        return orders

    def download(self, task, path: Path):
        url = task.get("output") or ""
        try:
            dest = urlsplit(url if isinstance(url, str) else "")
        except ValueError:
            raise KecError("KEC 文件链接异常") from None
        if (dest.scheme != "https" or dest.netloc != _FILE_HOST or not dest.path.lower().endswith(".xlsx")):
            raise KecError("KEC 返回的报表下载地址异常，已停止下载")
        for attempt in range(3):
            self.check_cancel()
            try:
                # Deliberately separate from the authenticated portal session.
                with requests.get(url, timeout=(10, 40), stream=True, allow_redirects=False) as response:
                    if response.status_code != 200:
                        raise KecNetworkError("KEC 报表下载未成功")
                    with path.open("wb") as out:
                        for chunk in response.iter_content(256 * 1024):
                            self.check_cancel()
                            out.write(chunk)
                        length = response.headers.get("Content-Length")
                        if not out.tell() or (length and not response.headers.get("Content-Encoding")
                                              and str(out.tell()) != length):
                            raise KecNetworkError("KEC 报表下载不完整")
                return
            except (requests.RequestException, KecNetworkError):
                if attempt == 2:
                    raise KecNetworkError("KEC 报表下载失败，请检查网络后重试") from None
                self.pause(2 ** attempt)
