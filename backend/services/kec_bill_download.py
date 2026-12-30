"""Orchestration for KEC detail downloads, independent of bill reconciliation."""

from __future__ import annotations

import calendar
import hashlib
import json
import os
import re
import time
from collections import Counter, defaultdict, deque
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from itertools import groupby
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile
from uuid import uuid4

from backend.config_store import ConfigStore, ensure_output_directory
from backend.core.kec_client import (
    TASK_NAMES,
    WAREHOUSE,
    KecClient,
    KecError,
    KecNetworkError,
)
from backend.services.kec_download_workbook import SHEET_NAMES, KecWorkbook
from backend.services.kec_source_rows import KecSourceError, read_kec_rows

_DAY = timedelta(days=1)
_BJT = timezone(timedelta(hours=8))
_MAX_WAIT = 75 * 60
_MAX_IDLE = 25 * 60


class _Stopped(Exception):
    pass


class _FailedReport(Exception):
    pass


@dataclass(frozen=True)
class KecJob:
    month: str
    inbound: bool
    outbound: bool
    before_days: int
    after_days: int
    full_columns: bool
    reuse_reports: bool
    output_dir: Path
    account_id: str
    mail_account_id: str
    username: str = field(repr=False)
    password: str = field(repr=False)
    mail_address: str = field(repr=False)
    mail_password: str = field(repr=False)

    def period(self, kind):
        start = date.fromisoformat(self.month + "-01")
        last = start.replace(day=calendar.monthrange(start.year, start.month)[1])
        if kind == "outbound":
            return start - self.before_days * _DAY, last + self.after_days * _DAY
        return start, last


def validate_kec_download(payload: dict) -> KecJob:
    month = str(payload.get("month") or "").strip()
    if not re.fullmatch(r"[1-9][0-9]{3}-(?:0[1-9]|1[0-2])", month) or month.startswith("9999"):
        raise ValueError("请选择有效的账单月份")
    flags = {name: payload.get(name, default) for name, default in (
        ("inbound", True), ("outbound", True), ("full_columns", False), ("reuse_reports", False),
    )}
    if not all(isinstance(flag, bool) for flag in flags.values()):
        raise ValueError("下载类型或列选项无效")
    if not (flags["inbound"] or flags["outbound"]):
        raise ValueError("请至少选择一种 KEC 明细")
    days = {name: payload.get(name, 3) if flags["outbound"] else 0 for name in ("before_days", "after_days")}
    if not all(type(n) is int and 0 <= n <= 31 for n in days.values()):
        raise ValueError("出库前后扩展天数必须是 0 至 31 之间的整数")
    credentials = {k: payload.get(k) for k in (
        "account_id", "mail_account_id", "username", "password", "mail_address", "mail_password",
    )}
    if not all(isinstance(value, str) and value.strip() for value in credentials.values()):
        raise ValueError("请先在设置中配置 KEC 账号、登录密码及关联邮箱")
    directory = payload.get("output_dir")
    if not isinstance(directory, str) or not directory.strip(' "'):
        raise ValueError("请指定报表保存目录")
    return KecJob(month=month, output_dir=ensure_output_directory(directory), **credentials, **days, **flags)


@dataclass(frozen=True)
class Batch:
    kind: str
    start: date
    end: date
    first_hour: int = 0
    until_hour: int = 24
    couriers: tuple[str, ...] = field(default=(), repr=False)

    @property
    def label(self):
        if self.couriers:
            return (f"出库补报 {self.start} {self.first_hour:02d}:00 至 "
                    f"{self.end} {self.until_hour - 1:02d}:59")
        if self.first_hour or self.until_hour != 24:
            return f"出库明细 {self.start} {self.first_hour:02d}:00 至 {self.until_hour - 1:02d}:59"
        return f"{SHEET_NAMES[self.kind]} {self.start} 至 {self.end}"

    @property
    def checkpoint_key(self):
        if not self.couriers:
            return self.label
        # Distinguish supplements with the same dates without storing courier identifiers.
        return self.label + "/" + hashlib.sha256(json.dumps(self.couriers).encode()).hexdigest()

    def params(self, org):
        if self.kind == "inbound":
            # The default ASN report collapses multiple receipts and omits Received at.
            return {
                "warehouseCode": WAREHOUSE, "orgCode": org, "filter": "confirmedTime",
                "from": str(self.start), "to": str(self.end), "isShowReceiveDetail": True,
                "status": None, "return_type": "", "actualArrivalDateFrom": "",
                "actualArrivalDateTo": "", "asnType": "",
            }
        return {
            "orderCreatedAtFrom": f"{self.start} {self.first_hour:02d}:00:00",
            "orderCreatedAtTo": f"{self.end} {self.until_hour - 1:02d}:59:59",
            "multipleSerialNumber": True, "orgCodes": org, "type": "zh",
            **({"accountCodes": ",".join(self.couriers)} if self.couriers else {}),
        }

    def matches(self, task, org):
        if task.get("taskName") != TASK_NAMES[self.kind]:
            return False
        try:
            return json.loads(task["input"]) == self.params(org)
        except (KeyError, ValueError, TypeError):
            return False

    def split(self, size):
        cursor = self.start
        while cursor <= self.end:
            end = min(self.end, cursor + (size - 1) * _DAY)
            yield Batch(self.kind, cursor, end)
            cursor = end + _DAY

    def smaller(self):
        days = (self.end - self.start).days + 1
        if days > 1:
            yield from self.split(5 if days > 5 else 2 if days > 2 else 1)
        elif self.kind == "outbound" and self.until_hour - self.first_hour > 1:
            hours = self.until_hour - self.first_hour
            step = 6 if hours == 24 else 3 if hours > 3 else 1
            for hour in range(self.first_hour, self.until_hour, step):
                yield Batch(self.kind, self.start, self.end, hour, min(hour + step, self.until_hour))


def _created_at(task):
    created = datetime.fromisoformat(task["createdAt"])
    return created.astimezone(_BJT).replace(tzinfo=None) if created.tzinfo else created


def _recent_outbound(tasks, org, start, end, now):
    """Accept only complete historical exports with the same user, org and exact report options."""
    candidates = {}
    for task in tasks:
        if task["progressStatus"] != "success" or task["taskName"] != TASK_NAMES["outbound"]:
            continue
        try:
            params = json.loads(task["input"])
            first = date.fromisoformat(params["orderCreatedAtFrom"][:10])
            last = date.fromisoformat(params["orderCreatedAtTo"][:10])
            created = _created_at(task)
        except (TypeError, ValueError, KeyError):
            continue
        batch = Batch("outbound", first, last)
        if (not start <= first <= last <= end or last >= created.date()
                or not timedelta(0) <= now - created <= timedelta(hours=48)
                or not batch.matches(task, org)):
            continue
        if first not in candidates or task["id"] > candidates[first][1]["id"]:
            candidates[first] = batch, task
    return candidates


def plan_batches(job, tasks, org, now):
    if job.inbound:
        yield Batch("inbound", *job.period("inbound")), None
    if job.outbound:
        start, end = job.period("outbound")
        candidates = _recent_outbound(tasks, org, start, end, now) if job.reuse_reports else {}
        cursor = start
        for first, (batch, task) in sorted(candidates.items()):
            if first < cursor:
                continue
            for part in Batch("outbound", cursor, first - _DAY).split(5):
                yield part, None
            yield batch, task
            cursor = batch.end + _DAY
        for part in Batch("outbound", cursor, end).split(5):
            yield part, None


class _Checkpoint:
    """Local submission boundary, report ID or split size. No tokens or source rows."""

    def __init__(self, job):
        scope = (job.account_id, job.month, job.inbound, job.outbound,
                 job.before_days, job.after_days, job.reuse_reports)
        key = hashlib.sha256(json.dumps(scope).encode()).hexdigest()
        self.path = ConfigStore().local_data_dir / "kec_download" / (key + ".json")
        self.tasks = {}
        try:
            modified = self.path.stat().st_mtime
            if -1 <= time.time() - modified <= 86400:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    for label, value in data.items():
                        if type(value) is int:
                            value = {"id": value}
                        if (isinstance(value, dict) and len(value) == 1
                                and value.keys() <= {"id", "before", "split"}
                                and all(type(n) is int and n >= 0 for n in value.values())):
                            self.tasks[label] = value
        except (OSError, ValueError):
            pass

    def put(self, batch, **state):
        self.tasks[batch.checkpoint_key] = state
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix("." + uuid4().hex + ".tmp")
        try:
            temp.write_text(json.dumps(self.tasks), encoding="utf-8")
            os.replace(temp, self.path)
        finally:
            temp.unlink(missing_ok=True)

    def clear(self):
        try:
            self.path.unlink(missing_ok=True)
        except OSError:
            pass


def _find_task(client, batch, checkpoint, cached):
    state = checkpoint.tasks.get(batch.checkpoint_key, {})
    if state.get("split") == 0:
        cached = None
    prior = state.get("id")
    before = state.get("before")
    tasks = client.tasks(find_id=prior, since_id=before)
    for task in tasks:
        if task["id"] != prior or not batch.matches(task, client.org):
            continue
        if cached and cached["id"] > prior:
            break
        if task["progressStatus"] in ("pending", "success"):
            if (_created_at(task).date() <= batch.end
                    and _created_at(task).date() != datetime.now(_BJT).date()):
                continue
            client.progress(f"{batch.label} 继续上次未完成的下载")
            return task
    if cached:
        client.progress(f"{batch.label} 复用已生成报表（生成于 {cached['createdAt']}）")
        return cached
    # No job ID in the submission response. Bind only an unambiguous new matching task.
    if before is not None:
        possible = [t for t in tasks if t["id"] > before and batch.matches(t, client.org)]
        if len(possible) > 1:
            raise KecError(f"{batch.label} 发现多个同条件任务，无法确定上次提交结果")
        if possible:
            checkpoint.put(batch, id=possible[0]["id"])
            return possible[0]
    previous_max = max((task["id"] for task in tasks), default=0)
    client.progress(f"{batch.label} 提交报表")
    checkpoint.put(batch, before=previous_max)
    try:
        client.submit(batch.kind, batch.params(client.org))
    except KecNetworkError:
        client.progress("提交响应超时，先核对 KEC 任务列表，避免重复提交")
    for attempt in range(12):
        if attempt:
            client.pause(3)
        matches = [task for task in client.tasks(since_id=previous_max)
                   if task["id"] > previous_max and batch.matches(task, client.org)]
        if len(matches) > 1:
            raise KecError(f"{batch.label} 同时生成了多份报表，无法确定本次任务，请稍后重试")
        if matches:
            checkpoint.put(batch, id=matches[0]["id"])
            return matches[0]
    raise KecError(f"{batch.label} 未能确认任务是否创建，请检查 KEC 导出记录后重试")


def _wait_for_report(client, batch, task):
    started = advanced = time.monotonic()
    last_progress = -1
    task_id = task["id"]
    while True:
        client.check_cancel()
        status = task["progressStatus"]
        if status == "success":
            if not task.get("output"):
                raise KecError(f"{batch.label} KEC 显示成功，但没有返回文件")
            return task
        if status == "fail":
            raise _FailedReport
        if status != "pending":
            raise KecError(f"{batch.label} 暂不可下载，请检查 KEC 导出权限和审批状态")
        now = time.monotonic()
        progress = int(task.get("progress") or 0)
        if progress > last_progress:
            last_progress, advanced = progress, now
            client.progress(f"{batch.label} KEC 正在生成报表（{progress}%）")
        if now - started > _MAX_WAIT or now - advanced > _MAX_IDLE:
            raise KecError(f"{batch.label} KEC 仍在处理中，稍后用相同条件重新运行即可继续")
        client.pause(5 if now - started < 60 else 15)
        task = next((t for t in client.tasks(find_id=task_id)
                     if t["id"] == task_id and batch.matches(t, client.org)), None)
        if not task:
            raise KecError(f"{batch.label} 未能找回本次导出任务，请检查登录身份或 KEC 导出记录")


def _order_groups(rows, expected, org):
    """A duplicate page repeats whole orders. Never deduplicate individual SKU/serial rows."""
    groups = {}
    count = 0
    for number, records in groupby(rows, key=lambda row: row[3]):
        details = tuple(tuple(row) for row in records)
        if any(row[0].strip() != org for row in details):
            raise _FailedReport
        if number in groups and groups[number] != details:
            raise _FailedReport
        groups[number] = details
        count += 1
    if count != expected:
        raise _FailedReport
    return groups


def _hourly_supplements(code, timestamps, index):
    # Rounding the missing orders out to whole hours can push a 1,000-order gap
    # above the portal's page size. Include the known overlapping orders in the limit.
    hourly = Counter(dt[:13] for dt, _, account in index.values() if account == code)
    missing_hours = sorted({datetime.fromisoformat(dt).replace(minute=0, second=0) for dt in timestamps})

    def split(hours):
        first, last = hours[0], hours[-1]
        lower, upper = first.isoformat(" ", timespec="hours"), last.isoformat(" ", timespec="hours")
        if sum(count for hour, count in hourly.items() if lower <= hour <= upper) <= 1000:
            yield Batch("outbound", first.date(), last.date(), first.hour, last.hour + 1, (code,))
        elif len(hours) == 1:
            raise _FailedReport
        else:
            pivot = len(hours) // 2
            yield from split(hours[:pivot])
            yield from split(hours[pivot:])

    yield from split(missing_hours)


def _supplements(batch, index, missing, available):
    """Limit each supplemental request to one KEC page, otherwise split the original batch."""
    volume = Counter(record[2] for record in index.values())
    by_account = defaultdict(list)
    for number in missing:
        timestamp, _, account = index[number]
        if not account or account not in available or "," in account:
            raise _FailedReport
        by_account[account].append(timestamp)
    # Short reports for low-volume accounts, then the affected hours of busier accounts.
    sparse = tuple(sorted(code for code in by_account if volume[code] <= 1000))
    if sparse:
        if sum(volume[code] for code in sparse) > 1000:
            raise _FailedReport
        yield Batch("outbound", batch.start, batch.end, batch.first_hour, batch.until_hour, sparse)
    for code in sorted(by_account.keys() - set(sparse)):
        yield from _hourly_supplements(code, by_account[code], index)


def _repair_outbound(client, batch, expected, staged, path, checkpoint):
    staged.seek(0)
    groups = _order_groups((json.loads(line) for line in staged), expected, client.org)
    client.progress(f"{batch.label} 发现重复订单，正在对照 KEC 订单列表定位缺单")
    index = client.order_index(batch.params(client.org), expected)
    if len(index) != expected or not groups.keys() <= index.keys():
        raise _FailedReport
    missing = index.keys() - groups.keys()
    parts = list(_supplements(batch, index, missing, client.courier_accounts()))
    if not parts or len(parts) > 4:
        raise _FailedReport
    client.progress(f"{batch.label} 缺少 {len(missing):,} 单，按物流账号和时间补取 {len(parts)} 份报表")
    for part in parts:
        params = part.params(client.org)
        needed = {key for key, (timestamp, _, account) in index.items()
                  if account in part.couriers and params["orderCreatedAtFrom"] <= timestamp <= params["orderCreatedAtTo"]}
        if not 0 < len(needed) <= 1000:
            raise _FailedReport
        task = _wait_for_report(client, part, _find_task(client, part, checkpoint, None))
        if type(task.get("submittedCount")) is not int or task["submittedCount"] != len(needed):
            raise _FailedReport
        client.download(task, path)
        rows = read_kec_rows(path, part.kind, part.start, part.end, check_cancel=client.check_cancel)
        extra = _order_groups(rows, len(needed), client.org)
        if extra.keys() != needed or any(groups[k] != extra[k] for k in groups.keys() & needed):
            raise _FailedReport
        groups.update(extra)
    if groups.keys() != index.keys():
        raise _FailedReport
    for number, details in groups.items():
        if any(index[number] != (row[2], row[1], row[36]) for row in details):
            raise _FailedReport
    # No writes to the destination until every order and every overlapping line matches.
    staged.seek(0)
    staged.truncate()
    for i, details in enumerate(groups.values()):
        if i % 512 == 0:
            client.check_cancel()
        for row in details:
            staged.write(json.dumps(row, ensure_ascii=False) + "\n")
    client.progress(f"{batch.label} 补报完成，全部 {len(groups):,} 单已逐单核对")


def _append_report(client, workbook, batch, task, path, order_count=None, checkpoint=None):
    expected = task.get("submittedCount")
    if type(expected) is not int or expected < 0:
        raise KecError(f"{batch.label} 缺少可核验的单据数，已停止合并")
    if order_count is not None and order_count != expected:
        client.progress(f"{batch.label} 列表 {order_count:,} 单，报表任务 {expected:,} 单，已丢弃此批")
        raise _FailedReport
    client.progress(f"{batch.label} 正在下载并核验明细")
    client.download(task, path)
    ids = set()
    source_id = 2 if batch.kind == "inbound" else 3
    before = workbook.counts[batch.kind]
    # A successful KEC job can still contain repeated pages in place of a thousand orders.
    # Stage the batch first: never append suspect rows and then append replacements on top.
    with TemporaryFile(mode="w+t", encoding="utf-8", dir=path.parent) as staged:
        for row in read_kec_rows(path, batch.kind, batch.start, batch.end, check_cancel=client.check_cancel):
            if row[0].strip() != client.org:
                raise KecError(f"{batch.label} 报表公司代码与登录公司不符，已停止合并")
            if batch.kind == "outbound" and not batch.first_hour <= int(row[2][11:13]) < batch.until_hour:
                raise KecError(f"{batch.label} 报表包含范围外订单，已停止合并")
            ids.add(row[source_id])
            staged.write(json.dumps(row, ensure_ascii=False) + "\n")
        # KEC submittedCount counts orders (or ASNs), not SKU detail rows.
        if (batch.kind == "outbound" and checkpoint is not None and order_count == expected
                and 0 < expected - len(ids) <= 1000):
            _repair_outbound(client, batch, expected, staged, path, checkpoint)
        elif expected != len(ids):
            client.progress(f"{batch.label} KEC 提交 {expected:,} 单，文件仅核到 {len(ids):,} 单，已丢弃此批")
            raise _FailedReport
        staged.seek(0)
        for line in staged:
            workbook.append(batch.kind, json.loads(line))
    count = workbook.counts[batch.kind] - before
    client.progress(f"{batch.label} 已核对 {expected:,} 个单据，保留本仓 {count:,} 行")


def _run(client, job, manual_code):
    client.login(job, manual_code)
    tasks = client.tasks(recent=True) if job.outbound and job.reuse_reports else []
    pending = deque(plan_batches(job, tasks, client.org, datetime.now(_BJT).replace(tzinfo=None)))
    checkpoint = _Checkpoint(job)
    if checkpoint.tasks:
        client.progress("检测到同一账号和日期范围的未完成下载，将重新核对任务与文件")
    name = f"KEC账单数据_{job.month.replace('-', '年')}月_{datetime.now(_BJT):%Y%m%d_%H%M%S_%f}.xlsx"
    target = job.output_dir / name
    with TemporaryDirectory(prefix="hqyl-kec-") as folder, KecWorkbook(
        target, full_columns=job.full_columns, check_cancel=client.check_cancel,
    ) as workbook:
        for kind in ("inbound", "outbound"):
            if getattr(job, kind):
                workbook.add_sheet(kind)
        while pending:
            client.check_cancel()
            batch, cached = pending.popleft()
            parts = list(batch.smaller())
            if parts and checkpoint.tasks.get(batch.label, {}).get("split"):
                pending.extendleft((part, None) for part in reversed(parts))
                continue
            order_count = None
            if batch.kind == "outbound":
                order_count = client.order_count(batch.params(client.org))
                if not order_count:
                    client.progress(f"{batch.label} KEC 订单列表为 0 单")
                    continue
            task = _find_task(client, batch, checkpoint, cached)
            path = Path(folder) / "report.xlsx"
            try:
                finished = _wait_for_report(client, batch, task)
                _append_report(client, workbook, batch, finished, path, order_count, checkpoint)
            except _FailedReport:
                if not parts:
                    checkpoint.put(batch, split=0)
                    raise KecError(f"{batch.label} 导出失败或单据数不符，未生成不完整文件") from None
                checkpoint.put(batch, split=1)
                client.progress(f"{batch.label} 报表不可用，拆成 {len(parts)} 批重新获取")
                pending.extendleft((part, None) for part in reversed(parts))
            except (KecSourceError, KecNetworkError):
                # A bad cached download must not prevent a fresh submission on the next attempt.
                checkpoint.put(batch, split=0)
                raise
            finally:
                path.unlink(missing_ok=True)
        client.progress("明细已核验，正在保存 Excel 并检查工作表行数")
    checkpoint.clear()
    return {
        "output_file": str(target), "inbound_count": workbook.counts["inbound"],
        "outbound_count": workbook.counts["outbound"], "excluded_count": workbook.excluded_count,
        "message": "已按 KECVN-04 胡志明仓汇总所选明细", "is_complete": True,
    }


def run_kec_download(job, progress, *, cancel_event, manual_code):
    def check_cancel():
        if cancel_event.is_set():
            raise _Stopped

    def pause(seconds):
        if cancel_event.wait(seconds):
            raise _Stopped

    client = KecClient(progress, check_cancel, pause)
    try:
        check_cancel()
        return _run(client, job, manual_code)
    except _Stopped:
        return {"stopped": True, "message": "已停止下载，未保存不完整的 Excel。已提交的报表可在重新运行时继续。"}
    except (KecError, KecSourceError) as error:
        reason = str(error)
    except OSError:
        reason = "保存报表或续传记录失败，请检查磁盘空间、目录权限以及文件占用"
    except Exception:  # noqa: BLE001 - never log provider exceptions or credential-bearing URLs
        reason = "KEC 数据处理异常，请确认报表结构和账号权限后重试"
    finally:
        client.close()
    progress(reason)
    return {"is_complete": False, "completion_message": reason}
