"""Batch lifecycle for Shopee ID monthly income XLSX and all Master/Tax Invoice PDFs."""
from __future__ import annotations

import copy
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from datetime import date, datetime, timedelta
import json
from pathlib import Path
import re
import shutil
import threading
from queue import Empty, Queue
from typing import Any, Callable, Mapping
import unicodedata
from uuid import uuid4

from backend.atomic_json import write_json

from backend.services.shopee_id_invoice_gateway import (
    InvoiceExportError,
    REQUIRED_ACTIONS,
    StoreCloseUnconfirmed,
    is_tax_only_row_description,
    safe_slug,
    validate_pdf,
    parse_month_label,
)
from backend.services.temu_on_sale_export import (
    batch_lock,
    writable_directory,
)
from backend.services.shopee_id_income_report import INCOME_REPORT_TYPE, validate_income_xlsx, validate_empty_income_evidence


SCHEMA = "shopee_id_monthly_invoice_v5"
V4_SCHEMA = "shopee_id_monthly_invoice_v4"
V3_SCHEMA = "shopee_id_monthly_invoice_v3"
PREVIOUS_SCHEMA = "shopee_id_monthly_invoice_v2"
LEGACY_SCHEMA = "shopee_id_monthly_invoice_v1"
TERMINAL = {"success", "unavailable", "empty_month"}
STORE_SCOPES = {"named", "all_indonesia"}
MAX_WORKERS = 5
RETRYABLE = {"pending", "running", "failed", "no_data"}


def validate_months(payload: Mapping[str, Any], *, today: date | None = None) -> list[str]:
    """Accept a month list, an inclusive range, or the legacy single month."""
    if "months" in payload:
        raw = payload["months"]
        if not isinstance(raw, list) or not raw:
            raise ValueError("请至少选择一个账单月份")
        return sorted({validate_month(value, today=today) for value in raw})
    if "start_month" in payload or "end_month" in payload:
        start = validate_month(payload.get("start_month"), today=today)
        end = validate_month(payload.get("end_month"), today=today)
        if start > end:
            raise ValueError("起始月份不能晚于结束月份")
        first = int(start[:4]) * 12 + int(start[5:]) - 1
        last = int(end[:4]) * 12 + int(end[5:]) - 1
        return [f"{index // 12:04d}-{index % 12 + 1:02d}" for index in range(first, last + 1)]
    raw_month = payload.get("month")
    return [validate_month(default_month(today) if raw_month is None else raw_month, today=today)]


def validate_workers(value: Any = MAX_WORKERS) -> int:
    if type(value) is not int or not 1 <= value <= MAX_WORKERS:
        raise ValueError("同时运行的店铺数须为 1 到 5")
    return value

_OTHER_COUNTRY_CN_RE = re.compile(
    r"泰国|菲律宾|越南|马来(?:西亚)?|新加坡|台湾|巴西|墨西哥|哥伦比亚|智利"
)
_OTHER_COUNTRY_CODE_RE = re.compile(
    r"(?:^|[\s\-_]|sp|shopee)(?:th|ph|vn|my|sg|tw|br|mx|co|cl)(?:\d+|[\s\-_]|$)",
    re.IGNORECASE,
)
_OTHER_PLATFORM_NAME_RE = re.compile(
    r"(?:^|[\s\-_])(?:lz|lazada|lzmall|lz跨境|temu|tk|tiktok|bigseller)(?=[\s\-_\d\u3400-\u9fff]|$)",
    re.IGNORECASE,
)
_INDONESIA_MARKER_RE = re.compile(
    r"印尼|印度尼西亚|\bindonesia\b|\.co\.id\b|(?:^|[\s\-_]|sp|shopee|虾皮)id(?:\d+|[\s\-_]|$)",
    re.IGNORECASE,
)
_ID_SHOP_NUMBER_PRIMARY_RE = re.compile(
    r"(?:印尼|印度尼西亚)(?:本土|跨境|仓发|企业|自营|官方|商城|mall|店|号|[\s\-_])*(?<!\d)(\d+)(?!\d)",
    re.IGNORECASE,
)
_ID_SHOP_NUMBER_FALLBACK_RE = re.compile(
    r"(?:^|[\s\-_])(?:sp|shopee|虾皮)?[\s\-_]*id(?:本土|跨境|仓发|企业|mall|店|号|[\s\-_])*(?<!\d)(\d+)(?!\d)",
    re.IGNORECASE,
)
_SHORTHAND_ID_RE = re.compile(
    r"^\s*(?:sp|shopee|虾皮)?[\s\-_]*(?:印尼|印度尼西亚|indonesia|id)"
    r"(?:本土|跨境|仓发|企业|自营|官方|商城|mall|[\s\-_])*(?<!\d)(\d+)(?!\d)[\s号店]*$",
    re.IGNORECASE,
)
_SHORTHAND_OTHER_COUNTRY_RE = re.compile(
    r"^\s*(?:lz|lazada|sp|shopee|虾皮|tk|tiktok)?[\s\-_]*"
    r"(?:泰国|菲律宾|越南|马来(?:西亚)?|新加坡|台湾|巴西|墨西哥|哥伦比亚|智利|th|ph|vn|my|sg|tw|br|mx|co|cl)"
    r"(?:本土|跨境|仓发|企业|自营|官方|商城|mall|[\s\-_])*(?<!\d)(\d+)(?!\d)[\s号店]*$",
    re.IGNORECASE,
)


def _normalize_text(value: Any) -> str:
    return " ".join(unicodedata.normalize("NFKC", str(value or "")).split()).strip()


def default_month(today: date | None = None) -> str:
    """Return the previous completed calendar month in YYYY-MM format."""
    current = today or date.today()
    last_month_end = current.replace(day=1) - timedelta(days=1)
    return last_month_end.strftime("%Y-%m")


def validate_month(value: Any, *, today: date | None = None) -> str:
    """Validate YYYY-MM and reject current uncompleted or future months."""
    text = str(value or "").strip()
    match = re.fullmatch(r"(\d{4})-(0[1-9]|1[0-2])", text)
    if not match:
        raise ValueError("账单月份格式必须为 YYYY-MM")
    year, month = int(match.group(1)), int(match.group(2))
    date(year, month, 1)
    current = today or date.today()
    if (year, month) >= (current.year, current.month):
        raise ValueError(f"所选月份 {text} 尚未完整结束，仅支持历史完整自然月")
    return f"{year:04d}-{month:02d}"


def parse_store_names(value: Any) -> list[str]:
    """Parse and deduplicate store names; lists are not capped at 200 stores."""
    if isinstance(value, str):
        raw_lines = value.splitlines()
    elif isinstance(value, (list, tuple)):
        raw_lines = list(value)
    else:
        raise ValueError("请输入店铺名称，每行一个")

    names: list[str] = []
    seen: set[str] = set()
    for item in raw_lines:
        cleaned = _normalize_text(item)
        if not cleaned:
            continue
        key = cleaned.casefold()
        if key not in seen:
            seen.add(key)
            names.append(cleaned)
    if not names:
        raise ValueError("请至少填写一个 Shopee 印尼店铺名或店号简称，每行一个")
    return names


def validate_store_selection(payload: Mapping[str, Any]) -> dict[str, Any]:
    # Older callers omit the scope and retain explicit-name behavior.
    scope = payload.get("store_scope", "named")
    if not isinstance(scope, str) or scope not in STORE_SCOPES:
        raise ValueError("店铺范围无效，请选择全部印尼 Shopee 店铺或指定店铺")
    if scope == "all_indonesia":
        return {"store_scope": scope, "store_names": []}
    raw_stores = payload.get("store_names")
    names = parse_store_names(raw_stores)
    raw_lines = raw_stores.splitlines() if isinstance(raw_stores, str) else raw_stores
    if len([line for line in raw_lines if _normalize_text(line)]) != len(names):
        raise ValueError("店铺名称不能重复，请删除重复项")
    return {"store_scope": scope, "store_names": names}


def validate_request(
    payload: Mapping[str, Any],
    *,
    default_output_dir: str = "",
    today: date | None = None,
) -> dict[str, Any]:
    if not isinstance(payload, Mapping):
        raise ValueError("请求参数必须是对象")
    months = validate_months(payload, today=today)

    selection = validate_store_selection(payload)

    raw_output = str(payload.get("output_dir") or default_output_dir or "").strip()
    output_dir = writable_directory(raw_output)
    return {
        "month": months[0],
        "months": months,
        "max_workers": validate_workers(payload.get("max_workers", MAX_WORKERS)),
        **selection,
        "output_dir": str(output_dir),
    }


def is_shopee_store(store: Mapping[str, Any]) -> bool:
    platform = _normalize_text(
        store.get("platform_name") or store.get("platformName") or store.get("platform") or ""
    ).casefold()
    store_name = _normalize_text(store.get("store_name") or store.get("browserName") or "")
    if not any(token in platform for token in ("shopee", "虾皮")):
        return False
    if _OTHER_PLATFORM_NAME_RE.search(store_name):
        return False
    return True


def classify_store_country(store: Mapping[str, Any]) -> str:
    platform = _normalize_text(store.get("platform_name") or "")
    if _OTHER_COUNTRY_CN_RE.search(platform) or _OTHER_COUNTRY_CODE_RE.search(platform):
        return "OTHER"
    explicit = _normalize_text(store.get("site") or store.get("country") or "").upper()
    if explicit and explicit not in {"ID", "INDONESIA", "印尼", "印度尼西亚"}:
        return "OTHER"
    store_name = _normalize_text(store.get("store_name") or store.get("browserName") or "")
    if _OTHER_COUNTRY_CN_RE.search(store_name) or _OTHER_COUNTRY_CODE_RE.search(store_name):
        return "OTHER"
    if (explicit in {"ID", "INDONESIA", "印尼", "印度尼西亚"}
            or _INDONESIA_MARKER_RE.search(platform) or _INDONESIA_MARKER_RE.search(store_name)):
        return "ID"
    return "UNKNOWN"


def extract_id_shop_numbers(store_name: str) -> set[int]:
    """Extract delimited Indonesia shop numbers from a ZiNiao store name.

    A complete digit token is required so 046 (46) never matches 0460 (460).
    """
    text = _normalize_text(store_name)
    if not text:
        return set()
    primary = {int(match.group(1)) for match in _ID_SHOP_NUMBER_PRIMARY_RE.finditer(text)}
    if primary:
        return primary
    return {int(match.group(1)) for match in _ID_SHOP_NUMBER_FALLBACK_RE.finditer(text)}


def _parse_shorthand(query: str) -> tuple[str, int] | None:
    text = _normalize_text(query)
    if not text:
        return None
    match_id = _SHORTHAND_ID_RE.match(text)
    if match_id:
        return ("ID", int(match_id.group(1)))
    match_other = _SHORTHAND_OTHER_COUNTRY_RE.match(text)
    if match_other:
        return ("OTHER", int(match_other.group(1)))
    if re.fullmatch(r"\d+", text):
        return ("MISSING_COUNTRY", int(text))
    return None


def _validated_catalog(catalog: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not isinstance(catalog, list):
        raise ValueError("紫鸟店铺列表结构无效")
    sanitized_catalog: list[dict[str, Any]] = []
    seen_catalog_ids: set[str] = set()
    for row in catalog:
        if not isinstance(row, dict):
            raise ValueError("紫鸟店铺列表包含无效记录")
        store_id = str(row.get("store_id") or "").strip()
        store_name = _normalize_text(row.get("store_name") or "")
        platform_name = _normalize_text(row.get("platform_name") or "")
        if not store_id or not store_name or store_id in seen_catalog_ids:
            raise ValueError("紫鸟店铺列表缺少稳定 ID、完整名称或存在重复 ID")
        seen_catalog_ids.add(store_id)
        sanitized_catalog.append({
            **row,
            "store_id": store_id,
            "store_name": store_name,
            "platform_name": platform_name,
        })
    return sanitized_catalog


def select_stores(selection: Mapping[str, Any], catalog: list[dict[str, Any]]) -> dict[str, Any]:
    selected = validate_store_selection(selection)
    if selected["store_scope"] == "named":
        return match_stores(selected["store_names"], catalog)
    stores = [store for store in _validated_catalog(catalog)
              if is_shopee_store(store) and classify_store_country(store) == "ID"]
    def ordering(store):
        numbers = extract_id_shop_numbers(store["store_name"])
        return (min(numbers) if len(numbers) == 1 else float("inf"),
                store["store_name"].casefold(), store["store_id"])
    stores.sort(key=ordering)
    return {
        "stores": [{**copy.deepcopy(s), "requested_name": s["store_name"]} for s in stores],
        "issues": [] if stores else [{"name": "全部印尼 Shopee 店铺", "error": "当前紫鸟账号下未找到可确认的印尼 Shopee 店铺", "candidates": []}],
        "can_start": bool(stores),
    }


def match_stores(names: Any, catalog: list[dict[str, Any]]) -> dict[str, Any]:
    """Match requested names against ZiNiao catalog by exact full name or unique ID shorthand."""
    requested = parse_store_names(names)
    sanitized_catalog = _validated_catalog(catalog)

    matched: list[dict[str, Any]] = []
    issues: list[dict[str, Any]] = []
    used_ids: set[str] = set()

    for name in requested:
        norm_key = _normalize_text(name).casefold()
        exact_matches = [
            store for store in sanitized_catalog
            if _normalize_text(store["store_name"]).casefold() == norm_key
        ]
        if len(exact_matches) > 1:
            issues.append({
                "name": name,
                "error": "存在同名店铺，请先在紫鸟中修改为不同名称后重试",
                "candidates": [store["store_name"] for store in exact_matches],
            })
            continue

        if len(exact_matches) == 1:
            store = exact_matches[0]
            if not is_shopee_store(store):
                issues.append({
                    "name": name,
                    "error": "紫鸟平台信息未确认是 Shopee",
                    "candidates": [store["store_name"]],
                })
                continue
            country = classify_store_country(store)
            if country == "OTHER":
                issues.append({
                    "name": name,
                    "error": "店铺站点不是印尼，仅支持 Shopee 印尼站点店铺",
                    "candidates": [store["store_name"]],
                })
                continue
            if country != "ID":
                issues.append({
                    "name": name,
                    "error": "店铺名称未确认为印尼站点，请核对紫鸟店铺名称",
                    "candidates": [store["store_name"]],
                })
                continue
            if store["store_id"] in used_ids:
                issues.append({
                    "name": name,
                    "error": "多个输入匹配到同一店铺，请删除重复项",
                    "candidates": [store["store_name"]],
                })
                continue
            matched.append({**copy.deepcopy(store), "requested_name": name})
            used_ids.add(store["store_id"])
            continue

        shorthand = _parse_shorthand(name)
        if shorthand is None:
            issues.append({
                "name": name,
                "error": "未匹配到完整紫鸟店铺名；如需按简称匹配请使用“印尼+店号”（例如 印尼046）",
                "candidates": [],
            })
            continue

        kind, target_number = shorthand
        if kind == "OTHER":
            issues.append({
                "name": name,
                "error": "仅支持 Shopee 印尼站点店铺，不支持其他国家站点",
                "candidates": [],
            })
            continue
        if kind == "MISSING_COUNTRY":
            issues.append({
                "name": name,
                "error": "店号简称必须包含印尼站点标识（例如 印尼046），不能仅输入纯数字",
                "candidates": [],
            })
            continue

        shopee_id_candidates = [
            store
            for store in sanitized_catalog
            if is_shopee_store(store)
            and classify_store_country(store) == "ID"
            and extract_id_shop_numbers(store["store_name"]) == {target_number}
        ]
        if len(shopee_id_candidates) > 1:
            candidate_names = [store["store_name"] for store in shopee_id_candidates]
            issues.append({
                "name": name,
                "error": f"简称匹配到多个 Shopee 印尼店铺（{'、'.join(candidate_names[:5])}），请填写完整紫鸟店铺名",
                "candidates": candidate_names,
            })
            continue

        if len(shopee_id_candidates) == 1:
            store = shopee_id_candidates[0]
            if store["store_id"] in used_ids:
                issues.append({
                    "name": name,
                    "error": "多个输入匹配到同一店铺，请删除重复项",
                    "candidates": [store["store_name"]],
                })
                continue
            matched.append({**copy.deepcopy(store), "requested_name": name})
            used_ids.add(store["store_id"])
            continue

        non_shopee_same_number = [
            store
            for store in sanitized_catalog
            if not is_shopee_store(store)
            and classify_store_country(store) == "ID"
            and extract_id_shop_numbers(store["store_name"]) == {target_number}
        ]
        if non_shopee_same_number:
            issues.append({
                "name": name,
                "error": "紫鸟平台信息未确认是 Shopee，不能跨平台匹配店铺",
                "candidates": [store["store_name"] for store in non_shopee_same_number],
            })
        else:
            issues.append({
                "name": name,
                "error": "当前紫鸟账号下未找到对应的 Shopee 印尼店铺，请核对店号或完整名称",
                "candidates": [],
            })

    return {
        "stores": matched,
        "issues": issues,
        "can_start": bool(matched) and not issues,
    }


def create_batch(
    output_dir: str | Path,
    profile: str,
    month: str,
    stores: list[dict[str, Any]],
    *,
    store_scope: str = "named",
    months: list[str] | None = None,
    max_workers: int = MAX_WORKERS,
) -> Path:
    if not isinstance(store_scope, str) or store_scope not in STORE_SCOPES:
        raise ValueError("店铺范围无效")
    if not stores:
        raise ValueError("批次没有可处理的店铺")
    selected_months = validate_months({"months": months} if months is not None else {"month": month})
    max_workers = validate_workers(max_workers)
    if len({str(s["store_id"]) for s in stores}) != len(stores):
        raise ValueError("批次包含重复店铺 ID")
    validated_month = selected_months[0]
    root_dir = writable_directory(output_dir)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    run_id = uuid4().hex[:10]
    period = validated_month if len(selected_months) == 1 else f"{validated_month}_{selected_months[-1]}"
    batch_dir = root_dir / period / f"{stamp}_{run_id[:6]}"
    batch_dir.mkdir(parents=True, exist_ok=False)
    (batch_dir / "invoices").mkdir()
    (batch_dir / "logs").mkdir()
    manifest_path = batch_dir / "manifest.json"
    record = {
        "schema": SCHEMA,
        "run_id": batch_dir.name,
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "profile": profile,
        "month": validated_month,
        "months": selected_months,
        "max_workers": max_workers,
        "store_scope": store_scope,
        "status": "pending",
        "error": "",
        "stores": [
            {
                "store_id": str(store["store_id"]),
                "month": selected_month,
                "store_name": str(store["store_name"]),
                "requested_name": str(store.get("requested_name") or store["store_name"]),
                "platform_name": str(store.get("platform_name") or "Shopee"),
                "status": "pending",
                "attempts": 0,
                "row_count": None,
                "file_count": 0,
                "income_report_count": 0,
                "master_invoice_count": 0,
                "tax_invoice_count": 0,
                "files": [],
                "rows": [],
                "evidence": {},
                "error": "",
            }
            for store in stores
            for selected_month in selected_months
        ],
    }
    write_json(manifest_path, record)
    return manifest_path


def load_batch(path: str | Path, profile: str | None = None) -> dict[str, Any]:
    manifest_path = Path(path).resolve()
    if manifest_path.name != "manifest.json":
        raise ValueError("请选择该批次的 manifest.json")
    try:
        record = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"无法读取税票批次清单：{exc}") from None
    if not isinstance(record, dict) or record.get("schema") not in {SCHEMA, V4_SCHEMA, V3_SCHEMA, PREVIOUS_SCHEMA, LEGACY_SCHEMA}:
        raise ValueError("不是有效的 Shopee 印尼月度税票批次清单")
    if profile is not None and record.get("profile") != profile:
        raise ValueError("所选紫鸟账号与此批次不一致，请切换回原账号或重新开始下载")
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", str(record.get("month") or "")):
        raise ValueError("批次月份格式无效")
    months = validate_months({"months": record.get("months", [record["month"]])})
    if record["month"] != months[0]:
        raise ValueError("批次首月与月份清单不一致")
    record["months"] = months
    record["max_workers"] = validate_workers(record.get("max_workers", MAX_WORKERS))
    stores = record.get("stores")
    if not isinstance(stores, list) or not stores:
        raise ValueError("批次店铺清单无效")
    scope = record.get("store_scope", "named")
    if not isinstance(scope, str) or scope not in STORE_SCOPES:
        raise ValueError("批次店铺范围无效")
    record["store_scope"] = scope
    invoices_root = (manifest_path.parent / "invoices").resolve()
    seen_ids: set[tuple[str, str]] = set()
    identities: dict[str, tuple[str, str]] = {}
    for store in stores:
        if not isinstance(store, dict) or not store.get("store_id") or not store.get("store_name"):
            raise ValueError("批次缺少稳定店铺 ID 或完整店铺名称")
        store_id = str(store["store_id"])
        store["store_id"] = store_id
        store.setdefault("month", record["month"])
        key = (store_id, store["month"])
        if store["month"] not in months or key in seen_ids:
            raise ValueError("批次包含无效月份或重复店铺月份")
        identity = (store["store_name"], store.get("platform_name", ""))
        if store_id in identities and identities[store_id] != identity:
            raise ValueError("同一店铺的跨月份身份不一致")
        identities[store_id] = identity
        seen_ids.add(key)
        if store.get("status") not in {"pending", "running", "success", "no_data", "failed", "unavailable", "empty_month"}:
            raise ValueError("批次店铺状态无效")
        for file_entry in store.get("files") or []:
            if not isinstance(file_entry, dict) or not file_entry.get("path"):
                raise ValueError("批次文件记录无效")
            rel = Path(str(file_entry["path"]))
            resolved = (manifest_path.parent / rel).resolve()
            if rel.is_absolute() or not resolved.is_relative_to(invoices_root):
                raise ValueError("税票文件路径超出该批次目录")
    if record["schema"] == LEGACY_SCHEMA:
        record.update(schema=SCHEMA, migrated_from=LEGACY_SCHEMA, status="incomplete",
                      error="此批次由旧版仅下载税票；请重试补齐整月收入 Excel，原文件保留")
        for store in stores:
            store["income_report_count"] = 0
            if store["status"] in {"success", "no_data"}:
                store.update(status="failed", error="旧版批次尚未下载整月收入 Excel")
    elif record["schema"] in {PREVIOUS_SCHEMA, V3_SCHEMA, V4_SCHEMA}:
        record.update(migrated_from=record["schema"], schema=SCHEMA)
    return record


def public_result(path: str | Path, record: dict[str, Any] | None = None) -> dict[str, Any]:
    manifest_path = Path(path).resolve()
    record = record or load_batch(manifest_path)
    stores = copy.deepcopy(record["stores"])
    output_files: list[str] = []
    for store in stores:
        store_dir = ""
        for file_entry in store.get("files") or []:
            if file_entry.get("path"):
                abs_path = (manifest_path.parent / file_entry["path"]).resolve()
                file_entry["path"] = str(abs_path)
                output_files.append(str(abs_path))
                if not store_dir:
                    # Both Income_Report/file.xlsx and row_N/Type/file.pdf live under attempt_N.
                    store_dir = str(next((p for p in abs_path.parents if re.fullmatch(r"attempt_\d+", p.name)), abs_path.parent))
        store["store_output_dir"] = store_dir

    count = lambda status: sum(store["status"] == status for store in stores)
    success_count = count("success")
    empty_month_count = count("empty_month")
    no_data_count = sum(s["status"] == "success" and (s.get("evidence") or {}).get("empty_text") == "No receipt found" for s in stores)
    failed_count = count("failed")
    unavailable_count = count("unavailable")
    completed_count = success_count + unavailable_count + empty_month_count
    total_rows = sum(int(store.get("row_count") or 0) for store in stores if store["status"] in TERMINAL)
    master_count = sum(int(store.get("master_invoice_count") or 0) for store in stores)
    tax_count = sum(int(store.get("tax_invoice_count") or 0) for store in stores)
    income_count = sum(int(store.get("income_report_count") or 0) for store in stores)
    file_count = sum(int(store.get("file_count") or 0) for store in stores)
    complete = record.get("status") == "complete" and success_count + empty_month_count == len(stores)
    available_saved = (record.get("status") == "complete_with_unavailable"
                       and unavailable_count > 0 and completed_count == len(stores))
    if complete or available_saved:
        try:
            for store in stores:
                _validate_completeness(store.get("files") or [], int(store.get("row_count") or 0),
                                       store.get("evidence") or {}, store.get("month", record["month"]))
                if store["status"] != _saved_status(store.get("files") or [], store.get("evidence") or {}):
                    raise ValueError("店铺状态与已保存文件及税票证据不一致")
        except (ValueError, TypeError, KeyError):
            complete = available_saved = False

    if complete:
        message = f"全部 {completed_count} 个店铺月份已处理：收入 Excel {income_count} 份，账单和税票 PDF {master_count + tax_count} 份"
        if empty_month_count:
            message += f"（{empty_month_count} 家当月无账单，已跳过）"
        if no_data_count:
            message += f"（其中 {no_data_count} 家当月无税票，收入 Excel 已保存）"
    elif available_saved:
        message = (f"全部 {completed_count} 个店铺月份已处理：收入 Excel {income_count} 份，"
                   f"账单和税票 PDF {master_count + tax_count} 份；其中 {unavailable_count} 个店铺月份可稍后补查税票")
    elif record.get("status") in {"pending", "running"}:
        message = f"正在下载：已处理 {completed_count}/{len(stores)} 个店铺月份"
    else:
        message = (
            record.get("error")
            or f"已处理 {completed_count}/{len(stores)} 个店铺月份（完整 {success_count}，当月无账单 {empty_month_count}，平台未提供税票 {unavailable_count}，失败 {failed_count}）；失败重试与补查税票可分别执行"
        )

    if record.get("cleanup_warnings"):
        message += "。窗口关闭待确认：" + "、".join(record["cleanup_warnings"])

    return {
        "run_id": record["run_id"],
        "profile": record["profile"],
        "month": record["month"],
        "months": record.get("months", [record["month"]]),
        "max_workers": record.get("max_workers", MAX_WORKERS),
        "store_scope": record.get("store_scope", "named"),
        "status": record["status"],
        "manifest_path": str(manifest_path),
        "output_dir": str(manifest_path.parent),
        "stores": stores,
        "output_files": output_files,
        "store_count": len({s["store_id"] for s in stores}),
        "task_count": len(stores),
        "running_count": count("running"),
        "success_count": success_count,
        "empty_month_count": empty_month_count,
        "no_data_count": no_data_count,
        "failed_count": failed_count,
        "unavailable_count": unavailable_count,
        "completed_count": completed_count,
        "row_count": total_rows,
        "file_count": file_count,
        "master_invoice_count": master_count,
        "tax_invoice_count": tax_count,
        "income_report_count": income_count,
        "pdf_count": master_count + tax_count,
        "is_complete": complete,
        "execution_complete": complete or available_saved,
        "completion_message": message,
        "can_retry": any(s["status"] in RETRYABLE for s in stores) and record.get("status") != "running",
        "can_supplement": unavailable_count > 0 and record.get("status") != "running",
    }


def fail_batch(path: str | Path, profile: str | None, error: str) -> dict[str, Any]:
    manifest_path = Path(path).resolve()
    record = load_batch(manifest_path, profile)
    record["status"] = "failed"
    record["error"] = str(error)
    for store in record["stores"]:
        if store["status"] in {"pending", "running"}:
            store["status"] = "failed"
            store["error"] = str(error)
    write_json(manifest_path, record)
    return public_result(manifest_path, record)


def _validate_completeness(files: list[dict[str, Any]], row_count: int, evidence: dict[str, Any], month: str | None = None) -> None:
    income_empty = "income_no_data" in evidence
    if income_empty and (not month or not validate_empty_income_evidence(evidence["income_no_data"], month)):
        raise ValueError("缺少目标整月收入报表无数据的有效证据")
    expected_income_count = 0 if income_empty else 1
    unavailable = evidence.get("unavailable_documents", [])
    if not isinstance(unavailable, list):
        raise ValueError("缺失税票的页面证据无效")
    missing_tax_rows = set()
    for item in unavailable:
        if not isinstance(item, dict):
            raise ValueError("缺失税票的页面证据无效")
        row = item.get("row_index")
        labels = item.get("observed_actions")
        if (type(row) is not int or row not in range(1, row_count + 1)
                or row in missing_tax_rows or item.get("invoice_type") != "tax_invoice"
                or item.get("reason") != "not_provided" or not isinstance(labels, list)
                or any(not isinstance(label, str) for label in labels)):
            raise ValueError("缺失税票的页面证据无效")
        normalized_labels = [label.strip().casefold() for label in labels]
        if (normalized_labels.count("master invoice") != 1
                or any(label not in {"master invoice", "itemised billing", "itemized billing"} for label in normalized_labels)):
            raise ValueError("缺失税票的页面证据未确认 Master Invoice 或含未知按钮")
        missing_tax_rows.add(row)
    tax_only_raw = evidence.get("tax_only_rows", [])
    if not isinstance(tax_only_raw, list):
        raise ValueError("仅含税票行的页面证据无效")
    tax_only_rows = set()
    for item in tax_only_raw:
        if not isinstance(item, dict):
            raise ValueError("仅含税票行的页面证据无效")
        row = item.get("row_index")
        labels = item.get("observed_actions")
        description = item.get("description")
        if (type(row) is not int or row not in range(1, row_count + 1)
                or row in tax_only_rows or row in missing_tax_rows
                or item.get("reason") != "tax_only_row"
                or not isinstance(description, str) or not is_tax_only_row_description(description)
                or not isinstance(labels, list) or any(not isinstance(label, str) for label in labels)):
            raise ValueError("仅含税票行的页面证据无效")
        normalized_labels = [label.strip().casefold() for label in labels]
        if (normalized_labels.count("tax invoice") != 1
                or any(label not in {"tax invoice", "itemised billing", "itemized billing"} for label in normalized_labels)):
            raise ValueError("仅含税票行的页面证据未确认唯一 Tax Invoice 或含未知按钮")
        tax_only_rows.add(row)
    if row_count < 0 or len(files) != expected_income_count + row_count * len(REQUIRED_ACTIONS) - len(missing_tax_rows) - len(tax_only_rows):
        raise ValueError("下载结果需包含一份整月收入 Excel，以及每行 Master Invoice 和 Tax Invoice PDF")
    income = [f for f in files if f["invoice_type"] == INCOME_REPORT_TYPE]
    if len(income) != expected_income_count or (income and income[0]["row_index"] != 0):
        raise ValueError("下载结果缺少唯一的整月收入 Excel")
    if len({f["path"] for f in files}) != len(files):
        raise ValueError("下载结果存在重复文件路径")
    by_row: dict[int, set[str]] = {}
    for item in files:
        if item["invoice_type"] != INCOME_REPORT_TYPE:
            by_row.setdefault(item["row_index"], set()).add(item["invoice_type"])
    if set(by_row) != set(range(1, row_count + 1)) or any(
        kinds != ({"tax_invoice"} if row in tax_only_rows else {"master_invoice"} if row in missing_tax_rows else set(REQUIRED_ACTIONS))
        for row, kinds in by_row.items()
    ):
        raise ValueError("部分税票行缺少 Master Invoice 或 Tax Invoice")
    if row_count == 0 and evidence.get("empty_text") != "No receipt found":
        raise ValueError("缺少页面 No receipt found 空状态确认")
    if income_empty and row_count == 0 and parse_month_label(evidence.get("selected_month")) != month:
        raise ValueError("无账单店铺缺少目标月份税票空状态确认")


def _verify_saved_store_files(batch_root: Path, store: dict[str, Any], month: str) -> None:
    files = store.get("files") or []
    _validate_completeness(files, int(store.get("row_count") or 0), store.get("evidence") or {}, month)
    if store.get("status") == "empty_month" and files:
        raise ValueError("无账单店铺存在文件，需重新核对")
    for entry in files:
        file_path = (batch_root / str(entry.get("path") or "")).resolve()
        info = (validate_income_xlsx(file_path, month) if entry["invoice_type"] == INCOME_REPORT_TYPE
                else validate_pdf(file_path))
        if info["sha256"] != entry.get("sha256"):
            raise ValueError(f"文件校验值发生变化：{file_path.name}")


def _normalize_store_files(
    batch_root: Path, attempt_dir: Path, files: list[dict[str, Any]], month: str,
) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for item in files:
        raw_path = Path(str(item.get("path") or "")).resolve()
        if not raw_path.is_relative_to(attempt_dir.resolve()):
            raise ValueError("下载的文件不在本店本次尝试目录内")
        kind = str(item.get("invoice_type") or "")
        if kind not in {*REQUIRED_ACTIONS, INCOME_REPORT_TYPE}:
            raise ValueError("下载文件类型无效")
        verified = validate_income_xlsx(raw_path, month) if kind == INCOME_REPORT_TYPE else validate_pdf(raw_path)
        if item.get("sha256") and verified["sha256"] != item["sha256"]:
            raise ValueError("下载文件 SHA-256 校验不一致")
        entry = {
            "row_index": int(item.get("row_index") or 0),
            "description": str(item.get("description") or ""),
            "amount": str(item.get("amount") or ""),
            "date": str(item.get("date") or ""),
            "invoice_type": kind,
            "invoice_label": str(item.get("invoice_label") or ""),
            "filename": verified["filename"],
            "path": str(raw_path.relative_to(batch_root)),
            "size": verified["size"],
            "sha256": verified["sha256"],
        }
        if kind == INCOME_REPORT_TYPE:
            source = item.get("report_source")
            if source not in {"history", "generated"}:
                raise ValueError("收入报表缺少历史复用或新建来源记录")
            entry.update(period_start=verified["period_start"], period_end=verified["period_end"],
                         currency=verified["currency"], report_source=source)
        normalized.append(entry)
    return normalized


def _file_counts(files: list[dict[str, Any]]) -> dict[str, int]:
    return {
        "file_count": len(files),
        "income_report_count": sum(f["invoice_type"] == INCOME_REPORT_TYPE for f in files),
        "master_invoice_count": sum(f["invoice_type"] == "master_invoice" for f in files),
        "tax_invoice_count": sum(f["invoice_type"] == "tax_invoice" for f in files),
    }


def _saved_status(files: list[dict], evidence: dict) -> str:
    if not files:
        return "empty_month"
    return "unavailable" if evidence.get("unavailable_documents") else "success"


def _legacy_saved_indexes(batch_root: Path, stores: list[dict]) -> set[int]:
    """Identify last-attempt receipts that legacy session cleanup may have overwritten."""
    labels = [f"{s['store_name']} [{s['month']}]" for s in stores]
    frequencies = Counter(labels)
    candidates = {
        label: index for index, (label, store) in enumerate(zip(labels, stores), 1)
        if frequencies[label] == 1 and store["status"] == "failed"
        and str(store.get("error") or "").startswith("店铺未确认关闭（")
        and store.get("row_count") is not None
        and type(store.get("attempts")) is int and store["attempts"] > 0
    }
    if not candidates:
        return set()
    starts = Counter()
    last_event = {}
    event_pattern = re.compile(r"\S+ (?:\[(\d+)/(\d+)\] )?(.+ \[\d{4}-\d{2}\])：(.*)")
    try:
        with (batch_root / "logs" / "run.log").open(encoding="utf-8") as stream:
            for line in stream:
                event = event_pattern.fullmatch(line.rstrip("\r\n"))
                if not event:
                    continue
                ordinal, total, label, message = event.groups()
                if label not in candidates:
                    continue
                if (ordinal == str(candidates[label]) and total == str(len(stores))
                        and message == "开始下载收入账单与税票"):
                    starts[label] += 1
                last_event[label] = message
    except (OSError, UnicodeError):
        return set()

    saved = set()
    for label, index in candidates.items():
        store = stores[index - 1]
        if starts[label] != store["attempts"]:
            continue
        attempt_dir = (batch_root / "invoices" / f"{index:03d}_{safe_slug(store['store_name'], 24)}"
                       / store["month"] / f"attempt_{store['attempts']}")
        files = store.get("files") or []
        if not attempt_dir.is_dir() or any(
            not (batch_root / entry["path"]).resolve().is_relative_to(attempt_dir) for entry in files
        ):
            continue
        evidence = store.get("evidence")
        if not isinstance(evidence, dict):
            continue
        counts = Counter(str(entry.get("invoice_type")) for entry in files)
        pdf_count = counts["master_invoice"] + counts["tax_invoice"]
        expected = (f"已保存收入 Excel {counts[INCOME_REPORT_TYPE]} 份、PDF {pdf_count} 份"
                    if files else "当月无账单，已跳过")
        missing = evidence.get("unavailable_documents") or []
        if isinstance(missing, list) and missing:
            expected += f"；平台未提供 {len(missing)} 份 Tax Invoice，已保存可用文件；可稍后补查税票"
        if last_event.get(label) == expected:
            saved.add(index)
    return saved


def run_batch(
    path: str | Path,
    gateway: Any = None,
    progress: Callable[[str], None] | None = None,
    *,
    retry_mode: str = "failed",
    profile: str | None = None,
    gateway_factory: Callable | None = None,
    prepare_workers: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Schedule whole stores; months within a store always share one worker.

    Each worker owns an independent browser. All manifest changes and log writes
    are serialized, while page operations and file validation run concurrently.
    Legacy/injected single gateways remain sequential.
    """
    if retry_mode not in {"failed", "supplement"}:
        raise ValueError("重试范围无效")
    if gateway is None and not (profile and gateway_factory):
        raise ValueError("缺少本次所选紫鸟账号或浏览器会话")
    manifest_path = Path(path).resolve()
    with batch_lock(manifest_path):
        record = load_batch(manifest_path, gateway.profile if gateway is not None else profile)
        backup_names = {LEGACY_SCHEMA: "manifest.tax_only_v1.json", PREVIOUS_SCHEMA: "manifest.v2.json",
                        V3_SCHEMA: "manifest.v3.json", V4_SCHEMA: "manifest.v4.json"}
        if record.get("migrated_from") in backup_names:
            backup = manifest_path.with_name(backup_names[record["migrated_from"]])
            if not backup.exists():
                shutil.copyfile(manifest_path, backup)
        state_lock = threading.RLock()
        log_lock = threading.Lock()
        launch_lock = threading.Lock()
        stop_event = threading.Event()
        stop_reason = ""

        def save() -> None:
            # Every caller holds state_lock, including progress transitions.
            record["updated_at"] = datetime.now().isoformat(timespec="seconds")
            write_json(manifest_path, record)

        def log(message: str) -> None:
            with log_lock:
                with (manifest_path.parent / "logs" / "run.log").open("a", encoding="utf-8") as stream:
                    stream.write(f"{datetime.now().isoformat(timespec='seconds')} {message}\n")
            if progress:
                try:
                    progress(message)
                except Exception:
                    # The persisted log/manifest remains authoritative even if
                    # the UI callback disconnects while downloads are running.
                    pass

        def halt(reason: str) -> None:
            nonlocal stop_reason
            stop_event.set()
            with state_lock:
                stop_reason = stop_reason or reason
                record["error"] = stop_reason

        with state_lock:
            legacy_saved = _legacy_saved_indexes(manifest_path.parent, record["stores"]) if retry_mode == "failed" else set()
            for index, store in enumerate(record["stores"], 1):
                legacy_close_failure = index in legacy_saved
                if retry_mode == "failed" and (store["status"] in {"success", "empty_month"} or legacy_close_failure):
                    try:
                        _verify_saved_store_files(manifest_path.parent, store, store["month"])
                    except Exception as exc:
                        store.update(status="failed", error=f"历史文件无法复用：{exc}")
                    else:
                        files = store.get("files") or []
                        store.update(**_file_counts(files))
                        if legacy_close_failure:
                            missing = len(store["evidence"].get("unavailable_documents") or [])
                            store.update(status=_saved_status(files, store["evidence"]),
                                         error=f"平台未提供 {missing} 份 Tax Invoice，可稍后补查税票" if missing else "")
                            log(f"{store['store_name']} [{store['month']}]：已复核上次关窗前保存的结果，无需重新下载")
                elif retry_mode == "failed" and store["status"] == "no_data":
                    store.update(status="failed", error="尚未确认整月收入 Excel，请重试补下载")
            selected = [(index, store) for index, store in enumerate(record["stores"], 1)
                        if (store["status"] == "unavailable" if retry_mode == "supplement"
                            else store["status"] in RETRYABLE)]
            record.update(status="running", error="", cleanup_warnings=[])
            save()

        grouped: dict[str, list[tuple[int, dict]]] = {}
        for index, store in selected:
            grouped.setdefault(store["store_id"], []).append((index, store))
        for group in grouped.values():
            group.sort(key=lambda item: item[1]["month"])
        queue: Queue = Queue()
        for group in grouped.values():
            queue.put(group)
        worker_count = min(record["max_workers"] if gateway_factory else 1, len(grouped))
        log(f"本次处理 {len(grouped)} 家店铺、{len(selected)} 个店铺月份，最多同时 {worker_count} 家；"
            f"跳过 {len(record['stores']) - len(selected)} 个非本次范围项")

        def execute_month(local_gateway, index: int, store: dict) -> None:
            month = store["month"]
            prefix = f"{store['store_name']} [{month}]"
            with state_lock:
                attempts = int(store.get("attempts") or 0) + 1
                # Preserve earlier file records until a replacement has been validated.
                previous_files = copy.deepcopy(store.get("files") or [])
                store.update(status="running", attempts=attempts, error="")
                save()
            slug = safe_slug(store["store_name"], 24)
            attempt_dir = (manifest_path.parent / "invoices" / f"{index:03d}_{slug}"
                           / month / f"attempt_{attempts}")
            log(f"[{index}/{len(record['stores'])}] {prefix}：开始下载收入账单与税票")
            result: dict[str, Any] = {}
            local_gateway.progress = lambda message: log(f"{prefix}：{message}")
            try:
                attempt_dir.mkdir(parents=True, exist_ok=False)
                result = local_gateway.export(store, month, attempt_dir)
                row_count = int(result.get("row_count") or 0)
                evidence = copy.deepcopy(result.get("evidence") or {})
                files = _normalize_store_files(manifest_path.parent, attempt_dir, result.get("files") or [], month)
                _validate_completeness(files, row_count, evidence, month)
                missing = len(evidence.get("unavailable_documents") or [])
                update = dict(
                    status=_saved_status(files, evidence),
                    row_count=row_count, **_file_counts(files), files=files,
                    rows=[{key: int(row.get(key) or 0) if key == "row_index" else str(row.get(key) or "")
                           for key in ("row_index", "description", "amount", "date")}
                          for row in (result.get("rows") or [])],
                    evidence=evidence,
                    error=f"平台未提供 {missing} 份 Tax Invoice，已保存可用文件；可稍后补查税票" if missing else "",
                )
                outcome = (f"{prefix}：" + ("当月无账单，已跳过" if not files else
                    f"已保存收入 Excel {update['income_report_count']} 份、PDF {update['master_invoice_count'] + update['tax_invoice_count']} 份")
                    + (f"；{update['error']}" if missing else ""))
            except Exception as exc:
                candidates = exc.partial_files if isinstance(exc, InvoiceExportError) else result.get("files") or []
                partial = []
                for item in candidates:
                    try:
                        entry = _normalize_store_files(manifest_path.parent, attempt_dir, [item], month)[0]
                        if not any(f["path"] == entry["path"] for f in partial):
                            partial.append(entry)
                    except Exception:
                        continue
                # Keep prior valid files of types/rows not replaced in this attempt.
                replaced = {(f["row_index"], f["invoice_type"]) for f in partial}
                for entry in previous_files:
                    if (entry["row_index"], entry["invoice_type"]) in replaced:
                        continue
                    try:
                        file_path = manifest_path.parent / entry["path"]
                        verified = (validate_income_xlsx(file_path, month) if entry["invoice_type"] == INCOME_REPORT_TYPE
                                    else validate_pdf(file_path))
                        if verified["sha256"] == entry.get("sha256"):
                            partial.append(entry)
                    except Exception:
                        continue
                update = dict(status="failed", **_file_counts(partial), files=partial, error=str(exc))
                outcome = f"{prefix}：失败 — {exc}"
            with state_lock:
                store.update(update)
                save()
            log(outcome)
            if getattr(local_gateway, "auth_failed", False) or getattr(local_gateway, "halted", False) is True:
                halt(getattr(local_gateway, "halt_reason", "紫鸟会话已停止，请恢复后重试"))

        def worker() -> None:
            active_group = []
            active_store = None
            try:
                with gateway_factory() if gateway_factory else nullcontext(gateway) as local_gateway:
                    local_gateway.progress = log
                    local_gateway.stop_event = stop_event
                    local_gateway.launch_lock = launch_lock
                    local_gateway.preflight([store for _, store in selected])
                    while not stop_event.is_set():
                        try:
                            active_group = queue.get_nowait()
                        except Empty:
                            return
                        active_store = active_group[0][1]
                        session = getattr(local_gateway, "store_session", None)
                        processed = set()
                        try:
                            with session(active_store) if callable(session) else nullcontext():
                                for index, store in active_group:
                                    if stop_event.is_set():
                                        break
                                    active_store = store
                                    execute_month(local_gateway, index, store)
                                    processed.add(index)
                        except StoreCloseUnconfirmed as exc:
                            with state_lock:
                                record["cleanup_warnings"].append(active_store["store_name"])
                                save()
                            log(f"{active_store['store_name']}：{exc}")
                            # Do not replace this worker: its window may still count towards max_workers.
                            return
                        except Exception as exc:
                            if stop_event.is_set():
                                halt(str(exc))
                            with state_lock:
                                for index, store in active_group:
                                    if index not in processed:
                                        store.update(status="failed", error=str(exc))
                                save()
                            log(f"{active_store['store_name']}：店铺会话失败 — {exc}")
                        if getattr(local_gateway, "auth_failed", False) or getattr(local_gateway, "halted", False) is True:
                            halt(getattr(local_gateway, "halt_reason", "紫鸟会话已停止，请恢复后重试"))
                        active_group = []
            except Exception as exc:
                halt(f"运行前检查或会话清理失败：{exc}")
                log(stop_reason)

        if worker_count:
            if prepare_workers is not None:
                prepare_workers()
            with ThreadPoolExecutor(max_workers=worker_count, thread_name_prefix="shopee-id") as pool:
                futures = [pool.submit(worker) for _ in range(worker_count)]
                for future in futures:
                    try:
                        future.result()
                    except Exception as exc:
                        # Join every worker before the final manifest is written.
                        halt(f"任务状态记录失败：{exc}")
        with state_lock:
            if not queue.empty() and not stop_event.is_set():
                halt("剩余店铺尚未处理，所有并发窗口均待确认关闭，请关闭残留窗口后继续本批次")
            if stop_event.is_set():
                for _, store in selected:
                    if store["status"] not in TERMINAL and store["status"] != "failed":
                        store.update(status="failed", error=stop_reason)
            complete = all(store["status"] in TERMINAL for store in record["stores"])
            if stop_event.is_set() and queue.qsize() == len(grouped):
                record["status"] = "failed"  # Workers could not start the first store.
            elif stop_event.is_set() or not complete:
                record["status"] = "incomplete"
            else:
                record["status"] = ("complete_with_unavailable" if any(s["status"] == "unavailable" for s in record["stores"])
                                    else "complete")
            save()
            result = public_result(manifest_path, record)
        log(result["completion_message"])
        return result
