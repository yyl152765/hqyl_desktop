"""Month-scoped Lazada registration with durable intents and read-back guards.

No network work happens on import. The small API adapter is replaceable in tests.
Writes are optimistic, per-range operations, not a distributed transaction. Run
one executor per document/month; human changes are checked before every write.
"""
from __future__ import annotations

import calendar
import copy
import hashlib
import json
import os
import re
import threading
from datetime import date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from backend.services.lazada_withdrawal_catalog import (
    COUNTRY_CURRENCIES, COUNTRY_NAMES, legacy_aliases, normalize_legacy_name,
)

DOC_ID = "Y1OQX0akWm33a9rwSvLDb6nkJGlDd3mE"
DOC_URL = f"https://alidocs.dingtalk.com/i/nodes/{DOC_ID}"
HEADERS = ["店铺名", "交易时间", "金额（原币）", "备注（美金）", "合计（usd）"]
RESULT_HEADERS = ["采集状态", "来源凭证", "更新时间"]
META_NAME = "HQYL提现登记元数据"
META_HEADERS = ["schema", "month", "country", "store_id", "store_name", "sheet_id",
                "row_number", "merchant_id", "status", "evidence_id", "run_id", "updated_at"]


class MonthlySheetError(RuntimeError):
    pass


def month_period(month: str) -> tuple[str, str]:
    if not re.fullmatch(r"\d{4}-\d{2}", str(month)):
        raise ValueError("统计月份必须为 YYYY-MM")
    first = date.fromisoformat(f"{month}-01")
    return first.isoformat(), first.replace(day=calendar.monthrange(first.year, first.month)[1]).isoformat()


def _column(number: int) -> str:
    value = ""
    while number:
        number, remainder = divmod(number - 1, 26)
        value = chr(65 + remainder) + value
    return value


def _cell(value: Any) -> str:
    return "" if value is None else str(value)


def _matrix(values: Any, height: int, width: int) -> list[list[str]]:
    if values is None:
        values = []
    if not isinstance(values, list) or any(not isinstance(row, list) for row in values):
        raise MonthlySheetError("在线表区域返回格式异常")
    if len(values) > height or any(len(row) > width for row in values):
        raise MonthlySheetError("在线表区域返回尺寸异常")
    return [[_cell(values[y][x]) if y < len(values) and x < len(values[y]) else ""
             for x in range(width)] for y in range(height)]


def _range_shape(target: str) -> tuple[int, int]:
    match = re.fullmatch(r"([A-Z]+)(\d+)(?::([A-Z]+)(\d+))?", target)
    if not match:
        raise ValueError("无效表格区域")
    def index(column):
        result = 0
        for char in column:
            result = result * 26 + ord(char) - 64
        return result
    left, top, right, bottom = match.groups()
    return int(bottom or top) - int(top) + 1, index(right or left) - index(left) + 1


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _stable_dingtalk_link(value: str) -> bool:
    """Only a canonical document node is a durable diagnostic entry point."""
    try:
        parsed = urlsplit(value)
        return (parsed.scheme == "https" and parsed.netloc.casefold() == "alidocs.dingtalk.com"
                and not parsed.query and not parsed.fragment
                and re.fullmatch(r"/i/nodes/[A-Za-z0-9_-]+/?", parsed.path) is not None)
    except (TypeError, ValueError):
        return False


class RuntimeSheetAPI:
    """Adapter for the bundled dingtalk_doc_api; never stores credentials on disk."""
    def __init__(self, module, token: str, union_id: str, doc_id: str = DOC_ID):
        self.module, self.token, self.union_id, self.doc_id = module, token, union_id, doc_id

    def list_sheets(self):
        return self.module.get_all_sheets(self.token, self.union_id, self.doc_id)

    def get_sheet(self, sheet_id):
        return self.module.get_sheet_content(self.token, self.union_id, self.doc_id, sheet_id)

    def create_sheet(self, name):
        # The legacy helper is decorated with unconditional retries. Mutations
        # must use one SDK attempt, then let the registrar resolve uncertainty.
        headers = self.module.doc_models.CreateSheetHeaders()
        headers.x_acs_dingtalk_access_token = self.token
        request = self.module.doc_models.CreateSheetRequest(name=name, operator_id=self.union_id)
        response = self.module.client.create_sheet_with_options(
            self.doc_id, request, headers,
            self.module.util_models.RuntimeOptions(autoretry=False, max_attempts=1),
        )
        return {"sheetid": str(getattr(response.body, "id", "") or ""),
                "sheet_name": str(getattr(response.body, "name", "") or name)}

    def read(self, sheet_id, target):
        return self.module.read_range(self.doc_id, sheet_id, self.union_id, self.token, target)

    def write(self, sheet_id, target, values):
        # safe_update_range_by_sheet_id ultimately calls a @retry function too.
        headers = self.module.doc_models.UpdateRangeHeaders()
        headers.x_acs_dingtalk_access_token = self.token
        request = self.module.doc_models.UpdateRangeRequest(
            operator_id=self.union_id, values=values, number_format="@",
        )
        return self.module.client.update_range_with_options(
            self.doc_id, sheet_id, target, request, headers,
            self.module.util_models.RuntimeOptions(autoretry=False, max_attempts=1),
        )


def from_operator_service(operator_service, *, app_key: str, app_secret: str, user_id: str,
                          month: str, artifact_dir, run_id: str, api_module=None):
    if api_module is None:
        from backend.runtime_paths import ensure_superbrowser_import_path
        ensure_superbrowser_import_path()
        from util import dingtalk_doc_api as api_module
    token = operator_service.get_access_token(app_key, app_secret)
    union_id = operator_service.get_union_id(token, user_id)
    return MonthlyWithdrawalRegistrar(
        RuntimeSheetAPI(api_module, token, union_id), operator_service,
        month=month, artifact_dir=artifact_dir, run_id=run_id,
    )


class MonthlyWithdrawalRegistrar:
    def __init__(self, api, operator_service, *, month: str, artifact_dir, run_id: str,
                 doc_id: str = DOC_ID):
        self.api, self.operator = api, operator_service
        self.month, self.doc_id, self.run_id = month, doc_id, str(run_id)
        self.start_date, self.end_date = month_period(month)
        self.period = f"{self.start_date}~{self.end_date}"
        if not self.run_id:
            raise ValueError("缺少运行批次")
        self.artifact_dir = Path(artifact_dir) / "monthly_registration"
        self.artifact_dir.mkdir(parents=True, exist_ok=True)
        self.receipt_file = self.artifact_dir / "receipts.json"
        self.rows: dict[str, dict] = {}
        self.errors: list[dict] = []
        self.receipts: list[dict] = []
        self.backups: list[str] = []
        self.meta: dict[tuple, dict] = {}
        self.meta_sheet_id = ""
        self.meta_next_row = 2
        self.partial_scope = False
        self.recovery_required: set[str] = set()
        self._lock = threading.RLock()
        self._backed_up: set[str] = set()
        if (self.artifact_dir / "run.json").exists():
            prior = json.loads((self.artifact_dir / "run.json").read_text(encoding="utf-8"))
            if (prior.get("month"), prior.get("run_id"), prior.get("doc_id")) != (month, self.run_id, doc_id):
                raise MonthlySheetError("登记产物目录已属于另一批次")
            if self.receipt_file.exists():
                self.receipts = json.loads(self.receipt_file.read_text(encoding="utf-8"))
                if not isinstance(self.receipts, list):
                    raise MonthlySheetError("既有登记回执格式异常")
        self._save("run.json", {"schema": 1, "month": month, "period": self.period,
                               "run_id": self.run_id, "doc_id": doc_id})

    def _save(self, filename: str, payload: Any) -> Path:
        target = self.artifact_dir / filename
        temporary = target.with_suffix(target.suffix + ".tmp")
        temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temporary, target)
        return target

    def _read(self, sheet_id: str, target: str) -> list[list[str]]:
        height, width = _range_shape(target)
        return _matrix(self.api.read(sheet_id, target), height, width)

    @staticmethod
    def _sheet(item: dict) -> dict:
        return {"id": str(item.get("sheetid") or item.get("sheet_id") or item.get("id") or ""),
                "name": str(item.get("sheet_name") or item.get("name") or "")}

    def _list(self) -> list[dict]:
        result = [self._sheet(item) for item in self.api.list_sheets()]
        if any(not item["id"] or not item["name"] for item in result):
            raise MonthlySheetError("工作表列表缺少身份")
        if len({item["id"] for item in result}) != len(result):
            raise MonthlySheetError("工作表 ID 重复")
        return result

    def _snapshot(self, sheet_id: str) -> dict:
        info = self.api.get_sheet(sheet_id)
        actual = self._sheet(info)["id"]
        if actual != sheet_id:
            raise MonthlySheetError("工作表 ID 发生变化")
        rows = max(1, int(info.get("last_non_empty_row", 0) or 0))
        cols = max(5, int(info.get("last_non_empty_column", 0) or 0))
        if rows > 20000 or cols > 256:
            raise MonthlySheetError("工作表范围超出安全读取上限，未截断处理")
        return {"sheet_id": sheet_id, "name": self._sheet(info)["name"],
                "rows": rows, "columns": cols,
                "values": self._read(sheet_id, f"A1:{_column(cols)}{rows}")}

    def _backup(self, snapshot: dict) -> None:
        sheet_id = snapshot["sheet_id"]
        if sheet_id in self._backed_up:
            return
        digest = hashlib.sha256(sheet_id.encode()).hexdigest()[:20]
        path = self.artifact_dir / f"before-{digest}.json"
        if not path.exists():
            path = self._save(path.name, {"captured_at": _now(), **snapshot})
        self.backups.append(str(path))
        self._backed_up.add(sheet_id)

    def _write(self, sheet_id: str, target: str, before: list, after: list, stage: str) -> None:
        height, width = _range_shape(target)
        before, after = _matrix(before, height, width), _matrix(after, height, width)
        current = self._read(sheet_id, target)
        if current != before:
            raise MonthlySheetError(f"在线表 {target} 已变化，停止冲突写入")
        if before == after:
            return
        intent = {"sheet_id": sheet_id, "range": target, "stage": stage, "run_id": self.run_id,
                  "before": before, "after": after, "started_at": _now(), "status": "prepared"}
        self.receipts.append(intent)
        self._save("receipts.json", self.receipts)
        error = None
        try:
            self.api.write(sheet_id, target, after)
        except Exception as exc:
            error = type(exc).__name__
        try:
            observed = self._read(sheet_id, target)
        except Exception as exc:
            intent.update(status="readback_unknown", error_type=type(exc).__name__)
            self._save("receipts.json", self.receipts)
            raise MonthlySheetError("写入后无法回读，保留预备回执，禁止盲目重试") from exc
        intent["observed"] = observed
        if observed != after:
            intent.update(status="write_unconfirmed", error_type=error or "ReadbackMismatch")
            self._save("receipts.json", self.receipts)
            raise MonthlySheetError("写入未确认，保留回执供核对恢复")
        intent.update(status="verified", finished_at=_now())
        if error:
            intent["transport_error_type"] = error
        self._save("receipts.json", self.receipts)

    def _create(self, name: str) -> dict:
        if any(item["name"] == name for item in self._list()):
            raise MonthlySheetError("工作表已由另一操作创建，请重新读取")
        receipt = {"stage": "create_sheet", "name": name, "run_id": self.run_id,
                   "status": "prepared", "started_at": _now()}
        self.receipts.append(receipt)
        self._save("receipts.json", self.receipts)
        try:
            created = self._sheet(self.api.create_sheet(name))
        except Exception as exc:
            receipt.update(status="creation_unknown", error_type=type(exc).__name__)
            self._save("receipts.json", self.receipts)
            raise MonthlySheetError("创建工作表响应不确定，须重新列出工作表后恢复，未重试创建") from exc
        matching = [item for item in self._list() if item["name"] == name]
        if len(matching) != 1 or matching[0]["id"] != created["id"]:
            receipt.update(status="creation_unconfirmed")
            self._save("receipts.json", self.receipts)
            raise MonthlySheetError("创建工作表后身份不唯一")
        receipt.update(status="verified", sheet_id=created["id"], finished_at=_now())
        self._save("receipts.json", self.receipts)
        return matching[0]

    def _load_meta(self) -> None:
        candidates = [item for item in self._list() if item["name"] == META_NAME]
        if len(candidates) > 1:
            raise MonthlySheetError("登记元数据工作表重复")
        sheet = candidates[0] if candidates else self._create(META_NAME)
        self.meta_sheet_id = sheet["id"]
        snapshot = self._snapshot(sheet["id"])
        self._backup(snapshot)
        header = self._read(sheet["id"], f"A1:{_column(len(META_HEADERS))}1")
        if not any(header[0]) and snapshot["rows"] == 1:
            self._write(sheet["id"], f"A1:{_column(len(META_HEADERS))}1", header,
                        [META_HEADERS], "metadata_headers")
        elif header != [META_HEADERS]:
            raise MonthlySheetError("登记元数据表结构不符，未覆盖已有内容")
        self.meta_next_row = max(2, snapshot["rows"] + 1)
        if snapshot["rows"] < 2:
            return
        values = self._read(sheet["id"], f"A2:{_column(len(META_HEADERS))}{snapshot['rows']}")
        occupied = set()
        for row_number, row in enumerate(values, 2):
            if not any(row):
                continue
            data = dict(zip(META_HEADERS, row))
            if data["schema"] != "1" or not all(data[key] for key in ("month", "country", "store_id", "sheet_id", "row_number")):
                raise MonthlySheetError("登记元数据行无效")
            try:
                month_period(data["month"])
                valid = data["country"] in COUNTRY_NAMES and int(data["row_number"]) >= 2
            except (ValueError, TypeError):
                valid = False
            if not valid:
                raise MonthlySheetError("登记元数据月份、国家或行号无效")
            key = (data["month"], data["country"], data["store_id"])
            location = (data["sheet_id"], data["row_number"])
            if key in self.meta or location in occupied:
                raise MonthlySheetError("登记元数据包含重复身份或行绑定")
            occupied.add(location)
            data.update(meta_row=row_number, original=row)
            self.meta[key] = data

    def _write_meta(self, mapping: dict, *, status: str, merchant_id: str | None = None,
                    evidence_id: str | None = None) -> None:
        key = (self.month, mapping["country"], mapping["store_id"])
        old = self.meta.get(key)
        row_number = old["meta_row"] if old else self.meta_next_row
        payload = ["1", self.month, mapping["country"], mapping["store_id"], mapping["store_name"],
                   mapping["sheet_id"], str(mapping["row_number"]),
                   (old or {}).get("merchant_id", "") if merchant_id is None else merchant_id, status,
                   (old or {}).get("evidence_id", "") if evidence_id is None else evidence_id, self.run_id, _now()]
        before = [old["original"]] if old else [[""] * len(META_HEADERS)]
        self._write(self.meta_sheet_id, f"A{row_number}:{_column(len(META_HEADERS))}{row_number}",
                    before, [payload], "metadata")
        data = dict(zip(META_HEADERS, payload))
        data.update(meta_row=row_number, original=payload)
        self.meta[key] = data
        if not old:
            self.meta_next_row += 1

    def _resolve_sheet(self, country: str) -> dict:
        labels = [COUNTRY_NAMES[country]] + (["马来西亚"] if country == "MY" else [])
        names = {label + self.month for label in labels}
        legacy_names = {f"{label}{int(self.month[-2:])}月" for label in labels}
        exact, legacy = [], []
        for sheet in self._list():
            if sheet["name"] in names:
                exact.append(sheet)
            elif sheet["name"] in legacy_names:
                snap = self._snapshot(sheet["id"])
                periods = {row[1].strip() for row in snap["values"][1:] if row[1].strip()}
                blank = all(not any(row[1:5]) for row in snap["values"][1:])
                for period in periods:
                    try:
                        start, end = period.split("~")
                        actual = month_period(start[:7])
                        valid_period = (start, end) == actual and start[5:7] == self.month[5:7]
                    except (ValueError, TypeError):
                        valid_period = False
                    if not valid_period:
                        raise MonthlySheetError("旧月份表交易期间不是对应月份的完整自然月")
                if len(periods) > 1:
                    raise MonthlySheetError("旧月份表包含多个年份或交易期间，无法唯一确定月份")
                if periods == {self.period} or blank:
                    legacy.append(sheet)
                elif self.period in periods:
                    raise MonthlySheetError("旧月份表同时包含本次和其他交易期间")
                elif not periods or any(not re.fullmatch(r"\d{4}-\d{2}-\d{2}~\d{4}-\d{2}-\d{2}", value) for value in periods):
                    raise MonthlySheetError("旧月份表有数据但年份/期间无法确认")
        candidates = exact + legacy
        if len(candidates) > 1:
            raise MonthlySheetError("同国家同年月存在多个候选工作表")
        if candidates:
            if any(item["sheet_id"] == candidates[0]["id"] and item["month"] != self.month for item in self.meta.values()):
                raise MonthlySheetError("目标工作表已绑定其他统计月份，禁止跨月复用")
            return candidates[0]
        return self._create(COUNTRY_NAMES[country] + self.month)

    def _prepare_country(self, country: str, stores: list[dict]) -> None:
        sheet = self._resolve_sheet(country)
        snapshot = self._snapshot(sheet["id"])
        self._backup(snapshot)
        values = snapshot["values"]
        if not any(values[0]) and snapshot["rows"] == 1:
            self._write(sheet["id"], "A1:E1", [values[0][:5]], [HEADERS], "business_headers")
            values[0][:5] = HEADERS
        elif values[0][:5] != HEADERS:
            raise MonthlySheetError("A～E 表头与提现登记字段不一致")
        periods = {row[1].strip() for row in values[1:] if row[1].strip()}
        if periods - {self.period}:
            raise MonthlySheetError("目标月份表包含其他交易期间，停止写入")
        if any(any(row[2:5]) and row[1].strip() != self.period for row in values[1:]):
            raise MonthlySheetError("旧结果缺少可核对的交易期间")
        columns = {}
        header = values[0]
        missing = []
        for title in RESULT_HEADERS:
            matches = [index + 1 for index, cell in enumerate(header) if cell == title]
            if len(matches) > 1:
                raise MonthlySheetError("状态或凭证字段重复")
            if matches:
                columns[title] = matches[0]
            else:
                missing.append(title)
        if missing:
            start = snapshot["columns"] + 1
            target = f"{_column(start)}1:{_column(start + len(missing) - 1)}1"
            self._write(sheet["id"], target, [[""] * len(missing)], [missing], "result_headers")
            for offset, title in enumerate(missing):
                columns[title] = start + offset
        width = max(snapshot["columns"], *columns.values())
        values = self._read(sheet["id"], f"A1:{_column(width)}{snapshot['rows']}")
        aliases = {store["store_id"]: {normalize_legacy_name(value) for value in legacy_aliases(store)} for store in stores}
        alias_counts = {}
        for options in aliases.values():
            for option in options:
                alias_counts[option] = alias_counts.get(option, 0) + 1
        # Resolve every existing identity before changing A/B. A renamed legacy
        # store without a stable binding must not silently become an added row.
        used_rows = set()
        plans = []
        for store in stores:
            store_id, name = str(store["store_id"]), str(store["store_name"])
            key = (self.month, country, store_id)
            old = self.meta.get(key)
            try:
                if old:
                    if old["sheet_id"] != sheet["id"]:
                        raise MonthlySheetError("稳定身份已绑定其他工作表，禁止重新绑定")
                    row_number = int(old["row_number"])
                    if row_number < 2 or row_number > len(values):
                        raise MonthlySheetError("已登记店铺行被移除")
                    if values[row_number - 1][0] != old["store_name"]:
                        raise MonthlySheetError("已登记店铺行身份发生变化，需人工核对")
                else:
                    candidates = [index for index, row in enumerate(values[1:], 2)
                                  if normalize_legacy_name(row[0]) in aliases[store_id]]
                    if len(candidates) > 1:
                        raise MonthlySheetError("旧表店铺名匹配到多行")
                    row_number = candidates[0] if candidates else None
                    if candidates and alias_counts[normalize_legacy_name(values[row_number - 1][0])] > 1:
                        raise MonthlySheetError("旧表简称对应多个稳定店铺身份")
                    if row_number is not None and any(item["sheet_id"] == sheet["id"] and int(item["row_number"]) == row_number
                           for item in self.meta.values()):
                        raise MonthlySheetError("旧表目标行已绑定其他稳定身份")
                if row_number is not None and row_number in used_rows:
                    raise MonthlySheetError("两个店铺不能写入同一行")
                plans.append((store, old, row_number))
                if row_number is not None:
                    used_rows.add(row_number)
            except (MonthlySheetError, ValueError) as exc:
                self.errors.append({"country": country, "store_id": store_id, "reason": str(exc)})

        bound_rows = {int(item["row_number"]) for item in self.meta.values() if item["sheet_id"] == sheet["id"]}
        unbound_rows = []
        for row_number, row in enumerate(values[1:], 2):
            if (row[0].strip() or any(row[2:5])) and row_number not in bound_rows | used_rows:
                unbound_rows.append(row_number)
                self.errors.append({"country": country, "sheet_id": sheet["id"], "row_number": row_number,
                                    "store_name": row[0], "reason": "名单待核对：旧表店铺行无法建立唯一稳定身份，保留原行与结果"})

        for store, old, row_number in plans:
            store_id, name = str(store["store_id"]), str(store["store_name"])
            try:
                if row_number is None:
                    if unbound_rows:
                        raise MonthlySheetError("旧表仍有未绑定身份的店铺行，禁止追加可能重复的店铺；请先核对旧行")
                    row_number = len(values) + 1
                if row_number > len(values):
                    values.append([""] * width)
                row = values[row_number - 1]
                before_ab = [row[:2]]
                after_ab = [[name, self.period]]
                self._write(sheet["id"], f"A{row_number}:B{row_number}", before_ab, after_ab, "store_period")
                row[:2] = after_ab[0]
                mapping = {"store_id": store_id, "store_name": name, "country": country,
                           "sheet_id": sheet["id"], "sheet_name": sheet["name"], "row_number": row_number,
                           "columns": columns, "width": width, "expected": list(row)}
                self._write_meta(mapping, status=(old or {}).get("status") or "待采集")
                self.rows[store_id] = mapping
            except (MonthlySheetError, ValueError) as exc:
                self.errors.append({"country": country, "store_id": store_id, "reason": str(exc)})
        # No deletion, reordering, or business-cell rewrite for missing stores.
        active_ids = {str(store["store_id"]) for store in stores}
        for key, old in list(self.meta.items()):
            if not self.partial_scope and key[:2] == (self.month, country) and key[2] not in active_ids:
                self.errors.append({"country": country, "store_id": key[2], "reason": "名单变化待核对，保留原行与结果"})

    def prepare(self, stores: list[dict], *, partial_scope: bool = False) -> dict[str, dict]:
        with self._lock:
            if self.meta_sheet_id:
                raise MonthlySheetError("同一登记实例不能重复初始化名单")
            self.partial_scope = bool(partial_scope)
            clean = [{"store_id": str(item.get("store_id") or ""), "store_name": str(item.get("store_name") or ""),
                      "country": str(item.get("country") or "").upper()} for item in stores]
            if any(not item["store_id"] or not item["store_name"] or item["country"] not in COUNTRY_NAMES for item in clean):
                raise MonthlySheetError("名单缺少稳定身份、店名或国家")
            if len({item["store_id"] for item in clean}) != len(clean):
                raise MonthlySheetError("名单稳定身份重复")
            names = [(item["country"], normalize_legacy_name(item["store_name"])) for item in clean]
            if len(set(names)) != len(names):
                raise MonthlySheetError("同国家店名对应多个稳定 ID，在线行身份无法唯一核对")
            self._save("catalog.json", clean)
            if not clean:
                return self.rows
            self._load_meta()
            for country in COUNTRY_NAMES:
                country_stores = [item for item in clean if item["country"] == country]
                if not country_stores:
                    continue
                try:
                    self._prepare_country(country, country_stores)
                except MonthlySheetError as exc:
                    self.errors.append({"country": country, "reason": str(exc)})
            self._save("prepared.json", self.summary())
            return self.rows

    def _mapping(self, store: dict) -> dict:
        if str(store.get("store_id") or "") in self.recovery_required:
            raise MonthlySheetError("该店铺有尚未确认的登记恢复操作，须核对回执后再继续")
        mapping = self.rows.get(str(store.get("store_id") or ""))
        if not mapping or any(str(store.get(key) or "") != mapping[key] for key in ("country", "store_name")):
            raise MonthlySheetError("店铺身份与本次名单不一致或未完成在线初始化")
        live = self._snapshot(mapping["sheet_id"])
        if live["values"][0][:5] != HEADERS:
            raise MonthlySheetError("在线表表头发生变化")
        for name, column in mapping["columns"].items():
            if column > len(live["values"][0]) or live["values"][0][column - 1] != name:
                raise MonthlySheetError("状态或凭证字段发生变化")
        if any(row[1].strip() not in ("", self.period) for row in live["values"][1:]):
            raise MonthlySheetError("在线表交易期间发生变化")
        row_number = mapping["row_number"]
        current = self._read(mapping["sheet_id"], f"A{row_number}:{_column(mapping['width'])}{row_number}")[0]
        controlled = set(range(5)) | {column - 1 for column in mapping["columns"].values()}
        if any(current[index] != mapping["expected"][index] for index in controlled):
            raise MonthlySheetError("店铺身份或受控单元格被修改，停止冲突写入")
        # Unmanaged cells are intentionally ignored and never sent in a write.
        return mapping

    def _write_cells(self, mapping: dict, updates: dict[int, str], stage: str) -> None:
        indices = sorted(updates)
        groups: list[list[int]] = []
        for index in indices:
            if not groups or index != groups[-1][-1] + 1:
                groups.append([index])
            else:
                groups[-1].append(index)
        row = mapping["row_number"]
        for group in groups:
            # Recheck identity and every managed cell between disjoint writes.
            # This detects intervening edits without rewriting manual columns.
            self._mapping(mapping)
            left, right = group[0], group[-1]
            target = f"{_column(left)}{row}:{_column(right)}{row}"
            before = [[mapping["expected"][index - 1] for index in group]]
            after = [[updates[index] for index in group]]
            self._write(mapping["sheet_id"], target, before, after, stage)
            for index in group:
                mapping["expected"][index - 1] = updates[index]

    def _restore_registration(self, mapping: dict, original_row: list, original_meta: dict,
                              updates: dict[int, str], receipt_start: int) -> None:
        """Compensate a split write only while every managed cell is provable.

        This is not a transaction: compensation itself has a receipt and may
        fail. Unknown/manual values stop recovery rather than being overwritten.
        """
        row = mapping["row_number"]
        current = self._read(mapping["sheet_id"], f"A{row}:{_column(mapping['width'])}{row}")[0]
        controlled = set(range(5)) | {column - 1 for column in mapping["columns"].values()}
        for index in controlled:
            if current[index] not in {original_row[index], str(updates.get(index + 1, original_row[index]))}:
                raise MonthlySheetError("恢复时发现人工修改或未知值，未覆盖现场")
        restore = {index + 1: original_row[index] for index in controlled if current[index] != original_row[index]}
        mapping["expected"] = current
        if restore:
            self._write_cells(mapping, restore, "restore_failed_registration")
        meta_row = original_meta["meta_row"]
        target = f"A{meta_row}:{_column(len(META_HEADERS))}{meta_row}"
        observed = self._read(self.meta_sheet_id, target)
        allowed = [[original_meta["original"]]]
        allowed.extend(receipt["after"] for receipt in self.receipts[receipt_start:]
                       if receipt.get("sheet_id") == self.meta_sheet_id and receipt.get("range") == target
                       and "after" in receipt)
        if observed not in allowed:
            raise MonthlySheetError("恢复时元数据被修改，保留现场与回执")
        self._write(self.meta_sheet_id, target, observed, [original_meta["original"]], "restore_metadata")
        key = (self.month, mapping["country"], mapping["store_id"])
        self.meta[key] = original_meta
        mapping["expected"] = list(original_row)

    def register(self, store: dict, collection: dict, *, evidence_url: str, evidence_complete: bool,
                 evidence_id: str = "", merchant_id: str = "") -> dict:
        with self._lock:
            mutation_started = False
            updates = {}
            try:
                mapping = self._mapping(store)
                parsed = urlsplit(evidence_url)
                if evidence_complete is not True or parsed.scheme != "https" or not parsed.hostname or parsed.query or parsed.fragment:
                    raise MonthlySheetError("来源凭证未完整归档或不是稳定 HTTPS 入口")
                if not evidence_id:
                    raise MonthlySheetError("缺少来源证据清单标识")
                if not merchant_id:
                    raise MonthlySheetError("缺少真实页面核实的商户身份")
                previous = self.meta.get((self.month, mapping["country"], mapping["store_id"]))
                if previous and previous.get("merchant_id") not in ("", merchant_id):
                    raise MonthlySheetError("真实商户身份与既有登记不一致")
                if any(key[:2] == (self.month, mapping["country"]) and key[2] != mapping["store_id"]
                       and item.get("merchant_id") == merchant_id for key, item in self.meta.items()):
                    raise MonthlySheetError("另一紫鸟配置已绑定同一国家商户，停止重复统计")
                record = dict(collection)
                expected = (mapping["country"], mapping["store_name"], self.start_date, self.end_date)
                if tuple(str(record.get(key) or "") for key in ("country", "store_name", "start_date", "end_date")) != expected:
                    raise MonthlySheetError("采集结果国家、店铺或月份与名单不一致")
                if str(record.get("store_id") or "") != mapping["store_id"] or str(record.get("merchant_id") or "") != merchant_id:
                    raise MonthlySheetError("逐笔明细稳定店铺 ID 或商户身份与本次页面核验不一致")
                record["collection_outcome"] = record.get("collection_outcome") or record.get("outcome")
                record["trade_time"] = self.period
                record["status"] = "no_withdrawal" if record["collection_outcome"] == "confirmed_empty" else "success"
                consistent, reason = self.operator.withdrawal_module.validate_transaction_record_consistency(record)
                if not consistent:
                    raise MonthlySheetError(reason)
                decision = self.operator._withdrawal_write_decision({"status": record["status"], "record": record})
                if not decision.get("write"):
                    raise MonthlySheetError(str(decision.get("reason") or "完整性验证失败"))
                if record.get("currency") != COUNTRY_CURRENCIES[mapping["country"]]:
                    raise MonthlySheetError("币种与国家不一致")
                usd = self.operator._withdrawal_usd_total(record)
                vnd_without_usd = mapping["country"] == "VN" and usd is None
                if usd is None and not vnd_without_usd:
                    raise MonthlySheetError("逐笔备注缺少唯一可核实的美元实付金额")
                # Vietnam's withdrawal statements can confirm VND without a paid
                # USD value. Blank deliberately replaces any stale prior USD;
                # it must never be estimated from an exchange rate or set to 0.
                if vnd_without_usd:
                    usd = ""
                status = "已确认无提现" if record["status"] == "no_withdrawal" else "已登记"
                if vnd_without_usd:
                    status = "已登记（VND，美元未确认）"
                original_row = list(mapping["expected"])
                original_meta = copy.deepcopy(previous)
                receipt_start = len(self.receipts)
                updates = {2: self.period, 3: str(decision["amount"]), 4: str(decision["remark"]), 5: usd,
                           mapping["columns"]["采集状态"]: status,
                           mapping["columns"]["来源凭证"]: evidence_url,
                           mapping["columns"]["更新时间"]: _now()}
                # Keep the previous successful evidence pointer until every
                # business field has been read back. The lock also serializes
                # merchant deduplication across worker threads.
                mutation_started = True
                self._write_meta(mapping, status="登记中", merchant_id=merchant_id)
                self._write_cells(mapping, updates, "withdrawal_result")
                self._write_meta(mapping, status=status, merchant_id=merchant_id, evidence_id=evidence_id)
                reason = "越南盾金额登记及回读成功；美元实付未确认" if vnd_without_usd else "写表及回读成功"
                result = {"status": "written", "reason": reason, "sheet_id": mapping["sheet_id"],
                          "row_number": mapping["row_number"], "amount": str(decision["amount"]),
                          "currency": record["currency"], "usd_total": usd,
                          "evidence_url": evidence_url, "receipt_file": str(self.receipt_file),
                          "online_sheet_url": f"https://alidocs.dingtalk.com/i/nodes/{self.doc_id}"}
            except Exception as exc:
                result = {"status": "write_failed" if not isinstance(exc, MonthlySheetError) else "blocked_registration",
                          "reason": str(exc) if isinstance(exc, MonthlySheetError) else f"登记接口失败：{type(exc).__name__}",
                          "receipt_file": str(self.receipt_file)}
                if mutation_started:
                    try:
                        self._restore_registration(mapping, original_row, original_meta, updates, receipt_start)
                        result["restored_previous_result"] = True
                    except Exception as restore_error:
                        self.recovery_required.add(mapping["store_id"])
                        detail = str(restore_error) if isinstance(restore_error, MonthlySheetError) else type(restore_error).__name__
                        result.update(status="recovery_required", reason=result["reason"] + "；恢复未确认：" + detail)
                        self.errors.append({"country": mapping["country"], "store_id": mapping["store_id"],
                                            "reason": result["reason"], "receipt_file": str(self.receipt_file)})
            self._save("last-result.json", result)
            return result

    def record_failure(self, store: dict, reason: str, evidence_url: str = "") -> dict:
        """Preserve successful evidence; expose diagnostics on unfilled new rows."""
        with self._lock:
            try:
                mapping = self._mapping(store)
                evidence_url = str(evidence_url or "").strip()
                if evidence_url and not _stable_dingtalk_link(evidence_url):
                    raise MonthlySheetError("诊断凭证必须是无临时参数的稳定钉钉文档链接")
                columns, current = mapping["columns"], mapping["expected"]
                old_status = current[columns["采集状态"] - 1]
                old_evidence = current[columns["来源凭证"] - 1]
                old_updated = current[columns["更新时间"] - 1]
                meta_status = self.meta[(self.month, mapping["country"], mapping["store_id"])]["status"]
                success_states = {"已登记", "已确认无提现", "已登记（VND，美元未确认）"}
                # A legacy amount or successful timestamp is also evidence of
                # a prior result, even if its source link was manually cleared.
                prior_result = (old_status in success_states or meta_status in success_states
                                or bool(old_updated) or bool(current[2] or current[4]))
                write_diagnostic = bool(evidence_url) and not old_evidence and not prior_result
                diagnostic_present = write_diagnostic or (
                    bool(old_evidence) and "诊断，非完整来源" in old_status
                )
                prefix = "待补跑（诊断，非完整来源）：" if diagnostic_present else "待补跑："
                failure_status = prefix + str(reason)
                updates = {columns["采集状态"]: failure_status}
                if write_diagnostic:
                    updates[columns["来源凭证"]] = evidence_url
                self._write_cells(mapping, updates, "failure_status")
                self._write_meta(mapping, status=failure_status)
                failure = {"status": "failure_recorded", "reason": reason, "store_id": mapping["store_id"],
                           "diagnostic_evidence_url": evidence_url, "recorded_at": _now(),
                           "diagnostic_evidence_registered": write_diagnostic,
                           "preserved_previous_result": prior_result}
                self._save(f"failure-{hashlib.sha256(mapping['store_id'].encode()).hexdigest()[:16]}.json", failure)
                return failure
            except Exception as exc:
                return {"status": "failure_unrecorded", "reason": str(exc) if isinstance(exc, MonthlySheetError)
                        else f"登记接口失败：{type(exc).__name__}"}

    def summary(self) -> dict:
        with self._lock:
            return copy.deepcopy({"month": self.month, "period": self.period, "run_id": self.run_id,
                    "partial_scope": self.partial_scope,
                    "rows": self.rows, "errors": self.errors, "backup_files": self.backups,
                    "receipt_file": str(self.receipt_file), "metadata_sheet_id": self.meta_sheet_id})
